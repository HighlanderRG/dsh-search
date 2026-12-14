"""Offline pyz manager for the isolated dsh-search service. No shell or package manager."""
import argparse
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
    return data


def our_listener(key):
    pid=prop("MainPID")
    if not pid.isdecimal() or pid=="0":
        return False
    proc=Path("/proc")/pid
    try:
        if (proc/"exe").readlink()!=release_path(key)/"dsh-search":
            return False
        ids={p.readlink().as_posix() for p in (proc/"fd").iterdir() if p.is_symlink()}
        return any(x[1]==f"0100007F:{PORT:04X}" and x[3]=="0A" and "socket:["+x[9]+"]" in ids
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


def healthy(key,wait=1):
    deadline=time.monotonic()+wait
    while time.monotonic()<deadline:
        if our_listener(key):
            conn=http.client.HTTPConnection("127.0.0.1",PORT,timeout=2)
            try:
                conn.request("GET","/health",headers={"Authorization":"Bearer "+(ETC/"token").read_text().strip()})
                res=conn.getresponse()
                reply=json.loads(res.read(2048))
                if res.status==200 and reply.get("service")=="dsh-search" and reply.get("version")==key.split("-")[0]:
                    return True
            except (OSError,ValueError,http.client.HTTPException):
                pass
            finally:
                conn.close()
        time.sleep(.4)
    return False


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
    require(set(p.name for p in ETC.iterdir())=={"config.json","token"} and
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
    for p in (ETC/"token",ETC/"config.json"):
        p.unlink()
    ETC.rmdir()
    print("Removed dsh-search and its configuration")


def install(action,data):
    if action=="rollback":
        require(data and data["previous"],"no previous release")
        key=data["previous"]
        verify(key,data["owned"][key],full=True)
    else:
        key,raw,defaults=bundle()
        require(action!="update" or data, "not installed")
        if data and key==data["current"]:
            verify(key,data["owned"][key],full=True)
            if not healthy(key) or ctl("is-enabled",NAME,check=False)!="enabled":
                activate(key)
            print("Already installed and healthy",key)
            return
        require(not data or action=="update", "use update to change the installed release")
        require(shutil.disk_usage(BASE.parent).free>=48*1024*1024, "need 48 MiB of free space")
    old=data["current"] if data else None
    owned=dict(data["owned"]) if data else {}
    created = []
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
        switching=True
        activate(key)
        new={"owner":OWNER,"current":key,"previous":old,"owned":owned}
        atomic(STATE,json.dumps(new).encode())
    except (Exception,KeyboardInterrupt):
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
        if expired not in (key,old):
            verify(expired,owned[expired],full=True)
            shutil.rmtree(release_path(expired))
            del owned[expired]
            atomic(STATE,json.dumps(new).encode())


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("action",nargs="?",default="install", choices=["check","install","update","rollback","status","uninstall"])
    action=parser.parse_args().action
    check_os()
    lock=os.open(BASE.parent,os.O_DIRECTORY|os.O_RDONLY)
    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    data=installed()
    if action=="uninstall":
        return uninstall(data)
    port_check(data)
    if action=="check":
        bundle()
        print("Preflight passed, Ubuntu 24.04 amd64, loopback TCP",PORT)
    elif action=="status":
        require(data and healthy(data["current"],5),"not healthy")
        print(data["current"],"healthy",ctl("is-enabled",NAME),"memory (bytes)",prop("MemoryCurrent"))
    else:
        install(action,data)


if __name__=="__main__":
    try:
        main()
    except Problem as ex:
        sys.exit("dsh-search: "+str(ex))
    except (Exception,KeyboardInterrupt) as ex:
        sys.exit("dsh-search: operation failed ("+type(ex).__name__+")")
