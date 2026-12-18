"""Offline pyz manager for the isolated dsh-search service. No shell or package manager."""
import argparse
import base64
import ssl
import fcntl
import grp
import hashlib
import http.client
import io
import json
import os
from pathlib import Path
import platform
import pwd
import re
import secrets
import shutil
import socket
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import zipfile

BASE = Path("/opt/dsh-search")
REL = BASE / "releases"
CURRENT = BASE / "current"
STATE = BASE / "installed.json"
ETC = Path("/etc/dsh-search")
UNIT = Path("/etc/systemd/system/dsh-search.service")
NAME = UNIT.name
PORT = 18763
EXTERNAL = 18764
HTTPS = ETC/"https.json"
OWNER = "dsh-search-v1"
SC = "/usr/bin/systemctl"


class Problem(Exception):
    pass


def require(ok, message):
    if not ok:
        raise Problem(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def read_hash(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def ctl(*args, check=True):
    res = subprocess.run([SC, *args], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                         text=True, timeout=45, env={"PATH":"/usr/sbin:/usr/bin:/sbin:/bin","LC_ALL":"C"})
    require(not check or not res.returncode, "systemctl " + args[0] + " failed")
    return res.stdout.strip()


def prop(name):
    return ctl("show", NAME, "--property="+name, "--value")


def atomic(path, data, mode=0o600):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        temp = Path(f.name)
        os.fchmod(f.fileno(),mode)
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    try:
        os.replace(temp,path)
    finally:
        temp.unlink(missing_ok=True)


def secure(path, directory=False, private=False):
    st = path.lstat()
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    require(kind(st.st_mode) and not st.st_uid and not st.st_mode & (0o077 if private else 0o022),
            "unsafe path, owner or permissions: " + str(path))


def check_os():
    require(os.geteuid()==0, "use sudo python3 -I")
    os.umask(0o077)
    require(sys.version_info[:2]==(3,12) and platform.machine()=="x86_64" and
            platform.freedesktop_os_release().get("ID")=="ubuntu" and
            platform.freedesktop_os_release().get("VERSION_ID")=="24.04", "requires Ubuntu 24.04 amd64, Python 3.12")
    require(Path("/run/systemd/system").is_dir() and Path(SC).is_file() and Path("/usr/bin/python3.12").is_file(),
            "systemd and system Python 3.12 required")
    for p in (BASE.parent, ETC.parent, UNIT.parent):
        secure(p,True)
    require(not prop("DropInPaths") and not Path(str(UNIT)+".d").exists(), "unit has external overrides")
    for path in ("/etc/passwd","/etc/group"):
        require(not any(x.startswith("dsh-search:") for x in Path(path).read_text().splitlines()),
                "static dsh-search account or group already exists")


def release_path(key):
    require(isinstance(key,str) and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+-[0-9a-f]{16}",key),"invalid release id")
    return REL/key


def verify(key, manifest_hash, full=False):
    dest = release_path(key)
    secure(dest,True)
    manifest = dest/"manifest.json"
    secure(manifest)
    require(read_hash(manifest)==manifest_hash,"release manifest changed")
    files = json.loads(manifest.read_bytes())
    for name in (files if full else ("dsh-search",NAME,"VERSION")):
        path=dest/name
        secure(path)
        require(read_hash(path)==files[name],"release files changed")
    if full:
        allowed = {dest/"manifest.json"}
        for name in files:
            p = dest/name
            allowed.add(p)
            while p.parent!=dest:
                p=p.parent
                allowed.add(p)
        for p in dest.rglob("*"):
            require(p in allowed and not p.is_symlink() and not p.is_mount(), "unmanaged release content")
    return dest


def installed():
    if not os.path.lexists(BASE):
        require(not any(os.path.lexists(p) for p in (ETC,UNIT,UNIT.parent/"multi-user.target.wants"/NAME))
                and prop("LoadState")=="not-found", "existing directory or service")
        for lookup in (pwd.getpwnam,grp.getgrnam):
            try:
                lookup("dsh-search")
            except KeyError:
                continue
            raise Problem("existing account or group")
        return None
    for p in (BASE,REL,ETC):
        secure(p,True,p==ETC)
    for p in (STATE,ETC/"token",ETC/"config.json",UNIT):
        secure(p,private=p!=UNIT)
    data=json.loads(STATE.read_bytes())
    require(data["owner"]==OWNER and CURRENT.is_symlink() and CURRENT.readlink()==release_path(data["current"]),
            "unmanaged installation")
    dest=verify(data["current"], data["owned"][data["current"]])
    require(UNIT.read_bytes()==(dest/NAME).read_bytes() and prop("FragmentPath")==str(UNIT),
            "service unit was modified outside installer")
    require(re.fullmatch(r"[0-9a-f]{64}",(ETC/"token").read_text().strip()), "invalid access token")
    if data.get("manages_https"):
        secure(HTTPS,private=True)
    else:
        require(not os.path.lexists(HTTPS),"unmanaged https.json")
    return data


def our_listener(key,port=PORT):
    pid=prop("MainPID")
    if not pid.isdecimal() or pid=="0":
        return False
    proc=Path("/proc")/pid
    try:
        if (proc/"exe").readlink()!=release_path(key)/"dsh-search":
            return False
        ids={p.readlink().as_posix() for p in (proc/"fd").iterdir() if p.is_symlink()}
        addr="0100007F" if port==PORT else "00000000"
        return any(x[1]==f"{addr}:{port:04X}" and x[3]=="0A" and "socket:["+x[9]+"]" in ids
                   for x in (line.split() for line in Path("/proc/net/tcp").read_text().splitlines()[1:]))
    except OSError:
        return False


def port_check(data):
    if data and our_listener(data["current"]):
        return
    with socket.socket() as sock:
        try:
            sock.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
            sock.bind(("127.0.0.1",PORT))
        except OSError:
            raise Problem(f"127.0.0.1:{PORT} is occupied") from None


def tls_material(hostname):
    require(len(hostname)<=180 and re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", hostname),
            "expected a DNS name without scheme, path or port")
    require(Path("/usr/bin/openssl").is_file(), "HTTPS requires /usr/bin/openssl")
    with tempfile.TemporaryDirectory(prefix="dsh-key-",dir="/tmp") as name:
        private, cert=Path(name)/"key.pem",Path(name)/"cert.pem"
        subprocess.run(["/usr/bin/openssl","req","-x509","-noenc","-newkey","ec",
                        "-pkeyopt","ec_paramgen_curve:prime256v1","-sha256","-days","730",
                        "-subj","/CN=DSH Search","-addext","subjectAltName=DNS:"+hostname,
                        "-addext","basicConstraints=critical,CA:FALSE",
                        "-addext","extendedKeyUsage=serverAuth",
                        "-keyout",str(private),"-out",str(cert)],
                       stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                       check=True,timeout=15,env={"PATH":"/usr/bin:/bin"})
        return json.dumps({"hostname":hostname,"key":private.read_text("ascii"),
                           "cert":cert.read_text("ascii"),"clients":{"pc1":secrets.token_hex(32)}}).encode()


def tls_ready(key):
    if not HTTPS.exists() or b"LoadCredential=https.json:" not in (release_path(key)/NAME).read_bytes():
        return True
    info=json.loads(HTTPS.read_bytes())
    if not info:
        return True
    if not our_listener(key,EXTERNAL):
        return False
    host=info["hostname"]
    ctx=ssl.create_default_context(cadata=info["cert"])
    with socket.create_connection(("127.0.0.1",EXTERNAL),timeout=2) as raw:
        with ctx.wrap_socket(raw,server_hostname=host) as stream:
            require(stream.getpeercert(binary_form=True)==ssl.PEM_cert_to_DER_cert(info["cert"]),
                    "unexpected HTTPS certificate")
            conn=http.client.HTTPConnection(host,EXTERNAL,timeout=2)
            conn.sock=stream
            conn.request("GET","/health",headers={"Authorization":"Bearer "+next(iter(info["clients"].values()))})
            res=conn.getresponse()
            return res.status==200 and json.loads(res.read(2048)).get("version")==key.split("-")[0]


def show_pair(data,label=None):
    require(data and data.get("manages_https") and b"LoadCredential=https.json:" in UNIT.read_bytes(),
            "run https HOST first")
    info=json.loads(HTTPS.read_bytes())
    require(info and healthy(data["current"],5),"HTTPS is not enabled or unhealthy")
    print("HTTPS ready on https://"+info["hostname"]+":18764 (verified on server only).")
    print("External reachability depends on your network. No firewall rules were changed.")
    if not sys.stdout.isatty():
        print("Pairing code hidden outside terminal. Use pair from a private terminal.")
        return
    cert=base64.b64encode(ssl.PEM_cert_to_DER_cert(info["cert"])).decode("ascii")
    label=label or next(iter(info["clients"]))
    require(label in info["clients"], "unknown device")
    print("Private Windows pairing code for "+label+". Do not send it to chat or logs.")
    print("DSH1:"+info["hostname"]+":"+cert+":"+info["clients"][label])


def check_external_port(data):
    if data and our_listener(data["current"],EXTERNAL):
        return
    with socket.socket() as test:
        try:
            test.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
            test.bind(("0.0.0.0",EXTERNAL))
            test.listen(1)
        except OSError:
            raise Problem("TCP 18764 is occupied") from None


def healthy(key,wait=1):
    deadline=time.monotonic()+wait
    while time.monotonic()<deadline:
        if our_listener(key):
            conn=http.client.HTTPConnection("127.0.0.1",PORT,timeout=2)
            try:
                conn.request("GET","/health",headers={"Authorization":"Bearer "+(ETC/"token").read_text().strip()})
                res=conn.getresponse()
                reply=json.loads(res.read(2048))
                if res.status==200 and reply.get("service")=="dsh-search" and reply.get("version")==key.split("-")[0] and tls_ready(key):
                    return True
            except (OSError,ValueError,http.client.HTTPException):
                pass
            finally:
                conn.close()
        time.sleep(.4)
    return False


def print_stats(stats):
    # Never print arbitrary JSON or HTTP error bodies from the local service.
    def line(name, row, fields):
        if isinstance(row, dict):
            values = [f"{k}={row[k]}" for k in fields if type(row.get(k)) is int and row[k] >= 0]
            if values:
                print(name, *values)
    if not isinstance(stats, dict) or not isinstance(stats.get("engines"), dict):
        return
    line("search", stats, ("queue_busy", "request_timeouts"))
    for engine in ("freeserp", "github", "crates", "searchgo", "wiby", "mwmbl-v2"):
        line(engine, stats["engines"].get(engine),
             ("attempts", "ok", "timeouts", "unavailable", "invalid_responses", "limited",
              "skipped", "last_ms", "max_ms", "total_ms", "retry_after_s"))


def show_search_status(key):
    if not our_listener(key):
        return
    conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=2)
    try:
        conn.request("GET", "/v1/status", headers={"Authorization":"Bearer "+(ETC/"token").read_text().strip()})
        res = conn.getresponse()
        if res.status == 200:
            print_stats(json.loads(res.read(8192)))
        elif res.status != 404:  # Older releases support only /health.
            print("Search counters unavailable")
    except (OSError, ValueError, http.client.HTTPException):
        print("Search counters unavailable")
    finally:
        conn.close()


def bundle():
    with zipfile.ZipFile(sys.argv[0]) as z:
        info=json.loads(z.read("release.json"))
        raw=z.read("payload.tar.gz")
        require(sha(raw)==info["sha256"],"payload SHA-256 mismatch")
        key=info["version"]+"-"+info["sha256"][:16]
        release_path(key)
        return key,raw,z.read("defaults.json")


def stage(key,raw):
    dest=release_path(key)
    require(not os.path.lexists(dest),"unmanaged release directory")
    with tempfile.TemporaryDirectory(dir=REL) as temp:
        path=Path(temp)
        with tarfile.open(fileobj=io.BytesIO(raw),mode="r:gz") as src:
            for t in src:
                require(t.isfile() and not t.name.startswith("/") and ".." not in Path(t.name).parts,
                        "unsafe archive")
                file=path/t.name
                file.parent.mkdir(parents=True,exist_ok=True)
                with file.open("xb") as out:
                    shutil.copyfileobj(src.extractfile(t),out)
                file.chmod(0o755 if t.name=="dsh-search" else 0o644)
        for root,dirs,_ in os.walk(path):
            Path(root).chmod(0o755)
        manifest=read_hash(path/"manifest.json")
        path.rename(dest)
    try:
        verify(key,manifest,full=True)
    except Exception:
        shutil.rmtree(dest)
        raise
    return manifest


def activate(key):
    dest=release_path(key)
    pending=BASE/(".switch-"+secrets.token_hex(8))
    pending.symlink_to(dest)
    os.replace(pending,CURRENT)
    atomic(UNIT,(dest/NAME).read_bytes(),0o644)
    ctl("daemon-reload")
    ctl("reset-failed",NAME,check=False)
    ctl("enable",NAME)
    ctl("restart",NAME)
    require(healthy(key,60) and ctl("is-enabled",NAME)=="enabled","health or autostart check failed")


def stop_remove_unit():
    ctl("disable","--now",NAME)
    UNIT.unlink()
    ctl("daemon-reload")


def uninstall(data):
    require(data,"not installed")
    contents={"config.json","token"}
    if data.get("manages_https"):
        contents.add("https.json")
    require(set(p.name for p in ETC.iterdir())==contents and
            set(p.name for p in BASE.iterdir())=={"current","installed.json","releases"} and
            set(p.name for p in REL.iterdir())==set(data["owned"]), "unmanaged files; nothing removed")
    for key,h in data["owned"].items():
        verify(key,h,full=True)
    stop_remove_unit()
    CURRENT.unlink()
    STATE.unlink()
    for key in data["owned"]:
        shutil.rmtree(release_path(key))
    REL.rmdir()
    BASE.rmdir()
    for p in contents:
        (ETC/p).unlink()
    ETC.rmdir()
    print("Removed dsh-search and its configuration")


def install(action,data,hostname=None):
    original=HTTPS.read_bytes() if data and data.get("manages_https") else None
    target=original or b"null"
    current=json.loads(target)
    if action=="https":
        hostname=hostname.lower()
        require(not current or current["hostname"]==hostname, "use local before switching hostnames")
        check_external_port(data)
        if not current:
            target=tls_material(hostname)
    if action in ("add","rotate","revoke","renew"):
        require(current,"enable https first")
        devices=current["clients"]
        if action=="renew":
            current=json.loads(tls_material(current["hostname"]))
            current["clients"]=devices
        elif action=="revoke":
            require(hostname in devices,"unknown device")
            require(len(devices)>1,"last device: use local to disable HTTPS")
            del devices[hostname]
        elif action=="add":
            require(hostname in devices or len(devices)<32,"device count limit")
            devices.setdefault(hostname,secrets.token_hex(32))
        else:
            require(hostname in devices,"unknown device")
            devices[hostname]=secrets.token_hex(32)
        target=json.dumps(current).encode()
    if action=="local":
        require(data and original,"HTTPS configuration not managed")
        target=b"null"
    if action in ("local","rotate","add","revoke","renew"):
        require(b"LoadCredential=https.json:" in UNIT.read_bytes(),"current release does not support HTTPS")
    changed=original!=target
    if action=="rollback":
        require(data and data["previous"],"no previous release")
        key=data["previous"]
        verify(key,data["owned"][key],full=True)
    else:
        key,raw,defaults=bundle()
        require(action!="update" or data, "not installed")
        if action in ("local","rotate","add","revoke","renew"):
            key=data["current"]
        if data and key==data["current"] and not changed:
            verify(key,data["owned"][key],full=True)
            if not healthy(key) or ctl("is-enabled",NAME,check=False)!="enabled":
                activate(key)
            print("Already installed and healthy",key)
            return
        require(not data or action in ("update","https","local","rotate","add","revoke","renew"), "use update to change the installed release")
        require(shutil.disk_usage(BASE.parent).free>=48*1024*1024, "need 48 MiB of free space")
    old=data["current"] if data else None
    owned=dict(data["owned"]) if data else {}
    created = []
    wrote_tls = False
    staged = False
    switching = False
    try:
        if not data:
            for p in (BASE,REL,ETC):
                p.mkdir()
                created.append(p)
                p.chmod(0o700 if p==ETC else 0o755)
            atomic(ETC/"config.json",defaults)
            atomic(ETC/"token",(secrets.token_hex(32)+"\n").encode())
        if key not in owned:
            owned[key]=stage(key,raw)
            staged=True
        else:
            verify(key,owned[key],full=True)
        if changed:
            atomic(HTTPS,target)
            wrote_tls=True
        switching=True
        activate(key)
        previous=data["previous"] if old==key else old
        new={"owner":OWNER,"current":key,"previous":previous,"owned":owned,"manages_https":True}
        atomic(STATE,json.dumps(new).encode())
    except (Exception,KeyboardInterrupt):
        if wrote_tls:
            if original is None:
                HTTPS.unlink(missing_ok=True)
            else:
                atomic(HTTPS,original)
        if switching:
            if old:
                print("Restoring previous release",old,flush=True)
                activate(old)
            else:
                if UNIT.is_file():
                    stop_remove_unit()
                CURRENT.unlink(missing_ok=True)
        if staged:
            shutil.rmtree(release_path(key))
        if ETC in created:
            (ETC/"token").unlink(missing_ok=True)
            (ETC/"config.json").unlink(missing_ok=True)
        for p in reversed(created):
            p.rmdir()
        raise
    print("Healthy, autostart enabled",key)
    for expired in list(owned):
        if expired not in (key,previous):
            verify(expired,owned[expired],full=True)
            shutil.rmtree(release_path(expired))
            del owned[expired]
            atomic(STATE,json.dumps(new).encode())


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("action",nargs="?",default="install", choices=["check","install","update","rollback","status","uninstall","https","local","rotate","pair","add","revoke","devices","renew"])
    parser.add_argument("hostname",nargs="?")
    args=parser.parse_args()
    action=args.action
    if action in ("https","add","rotate","revoke"):
        require(args.hostname,"expected hostname or device label")
    elif action!="pair":
        require(not args.hostname,"unexpected argument")
    if args.hostname and action!="https":
        require(re.fullmatch(r"[a-zA-Z0-9_-]{1,32}",args.hostname),"expected short device label")
    check_os()
    lock=os.open(BASE.parent,os.O_DIRECTORY|os.O_RDONLY)
    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    data=installed()
    if action=="uninstall":
        return uninstall(data)
    port_check(data)
    if action=="devices":
        info=json.loads(HTTPS.read_bytes()) if data and data.get("manages_https") else None
        print("Configured devices:", ", ".join(info["clients"]) if info else "none")
        return
    if action=="pair":
        return show_pair(data,args.hostname)
    if action=="check":
        bundle()
        print("Preflight passed, Ubuntu 24.04 amd64, loopback TCP",PORT)
    elif action=="status":
        require(data and healthy(data["current"],5),"not healthy")
        print(data["current"],"healthy",ctl("is-enabled",NAME),"memory (bytes)",prop("MemoryCurrent"))
        show_search_status(data["current"])
    else:
        install(action,data,args.hostname)
        if action in ("https","rotate","add"):
            show_pair(installed(),None if action=="https" else args.hostname)
        elif action=="renew":
            print("Certificate renewed. Run pair NAME for each device.")


if __name__=="__main__":
    try:
        main()
    except Problem as ex:
        sys.exit("dsh-search: "+str(ex))
    except (Exception,KeyboardInterrupt) as ex:
        sys.exit("dsh-search: operation failed ("+type(ex).__name__+")")
