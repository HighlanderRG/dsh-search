"""Build offline Ubuntu 24.04 amd64 installer. Run from repository root with Python >= 3.12."""
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import tomllib
import zipfile

LAB = Path(".lab")
DIST = Path("dist")
VER = tomllib.loads(Path("Cargo.toml").read_text("utf8"))["package"]["version"]
BINARY = Path("target/x86_64-unknown-linux-musl/release/dsh-search")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def notices():
    packages = json.loads(subprocess.check_output([
        "cargo", "metadata", "--locked", "--offline", "--format-version", "1",
        "--filter-platform", "x86_64-unknown-linux-musl"
    ]))["packages"]
    texts = {}
    for package in packages:
        if not package["source"]:
            continue
        root = Path(package["manifest_path"]).parent
        label = f'{package["name"]} {package["version"]} ({package["license"]})'
        included = False
        for item in sorted(root.iterdir()):
            if item.is_file() and item.name.lower().startswith(("license", "copying", "copyright", "notice", "unlicense")):
                texts.setdefault(item.read_text("utf8").strip(), []).append(label + " / " + item.name)
                included = True
        if not included:
            raise ValueError("review missing license for " + label)
    return "\n\n".join("\n".join(names) + "\n\n" + text for text, names in texts.items()).encode()


def payload():
    out = LAB/"payload.tar.gz"
    files = {}
    with tarfile.open(out, "w:gz", compresslevel=4) as bundle:
        def add(name, data):
            if name in files or ".." in Path(name).parts or name.startswith("/"):
                raise ValueError(name)
            files[name] = digest(data)
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o755 if name == "dsh-search" else 0o644
            bundle.addfile(info, io.BytesIO(data))

        binary = BINARY.read_bytes()
        if binary[:5] != b"\x7fELF\x02" or binary[18:20] != b"\x3e\x00":
            raise ValueError("expected Linux x86_64")
        add("dsh-search", binary)
        add("RUST-NOTICES.txt", notices())
        add("dsh-search.service",Path("deploy/dsh-search.service").read_bytes())
        add("VERSION",VER.encode())
        add("manifest.json",json.dumps(files,sort_keys=True).encode())
    return out


def pack():
    DIST.mkdir(exist_ok=True)
    archive = LAB/"payload.tar.gz"
    out = DIST/f"dsh-search-{VER}-ubuntu24.04-amd64.pyz"
    with zipfile.ZipFile(out,"w") as z:
        def add(name,data):
            z.writestr(zipfile.ZipInfo(name),data)
        add("__main__.py",Path("deploy/installer.py").read_bytes())
        add("defaults.json",Path("deploy/config.json.example").read_bytes())
        data = archive.read_bytes()
        add("payload.tar.gz",data)
        add("release.json",json.dumps({"version":VER,"sha256":digest(data)}).encode())
    checksum = f"{digest(out.read_bytes())}  {out.name}\n"
    out.with_suffix(".pyz.sha256").write_text(checksum,encoding="ascii",newline="\n")
    print(checksum,end="")


if __name__ == "__main__":
    if "--repack" not in sys.argv:
        LAB.mkdir(exist_ok=True)
        payload()
    if "--payload" not in sys.argv:
        pack()
