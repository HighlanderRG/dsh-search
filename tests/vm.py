"""Build a NoCloud seed ISO for the disposable Ubuntu machine. No host administration."""
import hashlib
import io
import json
from pathlib import Path
import sys
import zipfile
import subprocess
import tarfile

LAB = Path(".lab").resolve()
sys.path.insert(0,str(LAB/"py"))
import pycdlib

image=LAB/"ubuntu.img"
assert hashlib.file_digest(image.open("rb"),"sha256").hexdigest()=="998917f30f02a11770923b651ee0b8526b54096b375981b4b3d1fbf232e59b60"
install=Path(sys.argv[1]).read_bytes()
online="--online" in sys.argv
upgrade_https="--upgrade-https" in sys.argv
upgrade="--upgrade" in sys.argv or upgrade_https
if upgrade_https:
    assert online == ("--published" in sys.argv)
reboot_only="--reboot" in sys.argv


def variant(fail):
    with zipfile.ZipFile(io.BytesIO(install)) as src:
        content={name:src.read(name) for name in src.namelist()}
    data=io.BytesIO()
    with tarfile.open(fileobj=io.BytesIO(content["payload.tar.gz"]),mode="r:gz") as old, \
         tarfile.open(fileobj=data,mode="w:gz",compresslevel=2) as new:
        for record in old:
            if record.name=="manifest.json":
                manifest=json.load(old.extractfile(record))
                manifest[modified]=digest
                b=json.dumps(manifest,sort_keys=True).encode()
            elif record.name==("dsh-search.service" if fail else "RUST-NOTICES.txt"):
                modified=record.name
                b=old.extractfile(record).read()
                if fail:
                    b=b.replace(b"ExecStart=/opt/dsh-search/current/dsh-search", b"ExecStart=/usr/bin/false")
                else:
                    b+=b"\n# test release\n"
                digest=hashlib.sha256(b).hexdigest()
            else:
                new.addfile(record,old.extractfile(record))
                continue
            record.size=len(b)
            new.addfile(record,io.BytesIO(b))
    content["payload.tar.gz"]=data.getvalue()
    meta=json.loads(content["release.json"])
    meta["sha256"]=hashlib.sha256(data.getvalue()).hexdigest()
    content["release.json"]=json.dumps(meta).encode()
    out=io.BytesIO()
    with zipfile.ZipFile(out,"w") as archive:
        for name,value in content.items():
            archive.writestr(name,value)
    return out.getvalue()


iso=pycdlib.PyCdlib()
iso.new(interchange_level=3,vol_ident="cidata",rock_ridge="1.09")
def add(iso_name,name,data):
    iso.add_fp(io.BytesIO(data),len(data),"/"+iso_name+";1",rr_name=name)
add("META.","meta-data",b"instance-id: dsh-lab\nlocal-hostname: lab\n")
add("USER.","user-data",b"""#!/bin/bash
set -eu
mkdir -p /root/lab /mnt/seed
mount -o ro /dev/sr0 /mnt/seed
cp /mnt/seed/{app.pyz,next.pyz,bad.pyz,guest.sh} /root/lab/
cat >/etc/systemd/system/dsh-test.service <<'EOF'
[Unit]
After=network.target
[Service]
Type=oneshot
TimeoutStartSec=1800
ExecStart=/bin/bash /root/lab/guest.sh
EOF
systemctl daemon-reload
mkdir -p /var/lib/cloud/scripts/per-boot
printf '#!/bin/sh\n/usr/bin/systemctl start --no-block dsh-test\n' >/var/lib/cloud/scripts/per-boot/qa
chmod +x /var/lib/cloud/scripts/per-boot/qa
systemctl start --no-block dsh-test
""")
guest=Path("tests/upgrade-https-guest.sh" if upgrade_https else "tests/upgrade-guest.sh" if upgrade else "tests/online-guest.sh" if online else "tests/guest.sh").read_bytes().replace(b"\r\n",b"\n")
if "--published" in sys.argv:
    assert online
    bootstrap=b"curl -fsSL https://raw.githubusercontent.com/HighlanderRG/dsh-search/v0.3.1/install.sh | bash"
    if upgrade_https:
        guest=guest.replace(b"published=0",b"published=1")
        guest=guest.replace(b"python3 -I app.pyz update",bootstrap+b" -s -- update")
        guest=guest.replace(b"python3 -I app.pyz status |",bootstrap+b" -s -- status |")
    elif upgrade:
        guest=guest.replace(b"python3 -I app.pyz https lab.example.org",bootstrap+b" -s -- https lab.example.org")
    else:
        guest=guest.replace(b"python3 -I app.pyz install",bootstrap)
    assert bootstrap in guest
add("GUEST.SH","guest.sh",guest)
add("APP.PYZ","app.pyz",install)
if upgrade:
    version, digest = (
        ("0.3.0", "30de7d394fb32da49bb5e0c76fcb587ba53b1f8195e684ae2100c752e95f2acd")
        if upgrade_https else
        ("0.2.0", "79e41b4f669824c9d771b7e4283dd3d90a7a6e53aedb965612e169a6b28cb052")
    )
    old=Path(f"dist/dsh-search-{version}-ubuntu24.04-amd64.pyz").read_bytes()
    assert hashlib.sha256(old).hexdigest()==digest
    add("NEXT.PYZ","next.pyz",old)
else:
    add("NEXT.PYZ","next.pyz",b"" if online or reboot_only else variant(False))
add("BAD.PYZ","bad.pyz",b"" if upgrade or online or reboot_only else variant(True))
run_id = str(int(sys.argv[2])) if len(sys.argv)>2 and sys.argv[2].isdecimal() else ("-net" if online else "")
seed,log=f"seed{run_id}.iso",f"guest{run_id}.log"
iso.write(str(LAB/seed))
iso.close()
print("VM booting",flush=True)
kernel = LAB/"vmlinuz-6.8.0-155-generic"
if kernel.is_file():
    assert hashlib.sha256(kernel.read_bytes()).hexdigest()=="83c9ad01c3198d234cdf451e416bb10f969c369b04855be1b5bcf9133b0c13cd"
args = ["-kernel",str(kernel),"-append","root=/dev/vda1 ro console=ttyS0 systemd.mask=systemd-networkd-wait-online.service"] if kernel.is_file() else []
subprocess.run([str(LAB/"qemu/qemu-system-x86_64.exe"),"-L",str(LAB/"qemu/share"),
    "-accel","tcg,thread=multi","-cpu","max","-smp","2","-m","1152",
    "-smbios","type=1,serial=dsh-search-disposable","-display","none","-monitor","none",
    "-serial","file:"+log,"-nic","user,model=virtio-net-pci,ipv6=off" if online else "none","-drive","file=ubuntu.img,format=qcow2,if=virtio,snapshot=on",
    "-cdrom",seed,"-device","virtio-rng-pci","-boot","c",*args],cwd=LAB,check=True,timeout=2400)
if "LAB ALL PASSED" not in (LAB/log).read_text(errors="replace"):
    raise SystemExit("VM scenario failed; see "+log)
