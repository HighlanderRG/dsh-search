"""Static checks. Reads five public source files. Never execute VPN scripts."""
import hashlib
from pathlib import Path
import subprocess
import urllib.request

PIN = "1b65fe1df0a43e71fec5d88d1fae43791f3cda12"
FILES = {
    "README.md":"aaecda0e85a612bac49d914760bdcd486d753e6f2666e48b75fe5d3bd67b8c9e",
    "setup.sh":"65ad4c7a51a177f3d5c3bdd13e2e959a78dd7fa0d0c1a23c25ef3c0b2adb9893",
    "setup/etc/systemd/system/antizapret.service":"7c67349fd0ff4804a9cb4d8f0efa87ed9e45754e3de8100b93f50861ca05d5d7",
    "setup/root/antizapret/up.sh":"03269e69693f3fe9cb233190665c81a08ad08ad9d3d7467f5f0fbe0e427df157",
    "setup/root/antizapret/down.sh":"207b12d1821ffecc2b75ae9cf262e5ca8d6cacfd6cd5f8cd6f0bad8361853a18",
}

def check():
    head=subprocess.check_output(["git","ls-remote","https://github.com/GubernievS/AntiZapret-VPN.git","HEAD"],text=True).split()[0]
    if head!=PIN:
        raise SystemExit("Upstream changed. Review five paths before claiming compatibility: "+head)
    contents={}
    for path,sha in FILES.items():
        url=f"https://raw.githubusercontent.com/GubernievS/AntiZapret-VPN/{PIN}/{path}"
        with urllib.request.urlopen(url,timeout=15) as r:
            data=r.read(128*1024)
        assert hashlib.sha256(data).hexdigest()==sha, path
        contents[path]=data.decode()
        assert all(word not in contents[path] for word in ("18763","18764","dsh-search"))
    for port in (80,443,504,508,540,580,50080,50443,51080,51443,52080,52443):
        assert str(port) in contents["README.md"]
    assert "rm -rf /root/antizapret" in contents["setup.sh"]
    assert "reboot" in contents["setup.sh"]
    assert "purge -y ufw" in contents["setup.sh"]
    for script in ("up","down"):
        s=contents[f"setup/root/antizapret/{script}.sh"]
        assert "--dport 443" in s and "--dport 53" in s and " lo -j NOTRACK" in s
    unit=Path("deploy/dsh-search.service").read_text()
    installer=Path("deploy/installer.py").read_text()
    for word in ("iptables","nft ","ufw","resolv.conf","/etc/ssh","/root/","antizapret","wg-quick","sysctl","apt-get","reboot"):
        assert word not in unit+installer,word
    assert "DynamicUser=yes" in unit and "MemoryMax=" in unit and "CPUQuota=" in unit
    assert '127.0.0.1:18763' in Path("src/main.rs").read_text()
    print("AntiZapret static compatibility checks passed",PIN)


if __name__=="__main__":
    check()
