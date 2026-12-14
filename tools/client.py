"""Build the portable Windows client from an explicit list of public files."""
import hashlib
import json
from pathlib import Path
import tomllib
import zipfile

src = Path("client")
version = tomllib.loads(Path("Cargo.toml").read_text("utf-8"))["package"]["version"]
assert version == json.loads((src / "package.json").read_bytes())["version"]
names = (
    "Check.cmd", "Connect.cmd", "Search.cmd", "README-Windows.txt",
    "pair.mjs", "https.mjs", "windows-profile.mjs", "search.mjs", "check.mjs",
    "provider.mjs", "adapter.example.mjs", "selection.example.yml", "package.json",
)
target = Path("dist") / f"dsh-search-{version}-windows.zip"
target.parent.mkdir(exist_ok=True)
with zipfile.ZipFile(target, "w") as archive:
    for name in names:
        b = (src / name).read_bytes().replace(b"\r\n", b"\n")
        if name.endswith((".cmd", ".txt")):
            b = b.replace(b"\n", b"\r\n")
        archive.writestr(zipfile.ZipInfo(name), b, compress_type=zipfile.ZIP_DEFLATED)
with zipfile.ZipFile(target) as archive:
    assert archive.testzip() is None and tuple(archive.namelist()) == names
digest = hashlib.sha256(target.read_bytes()).hexdigest()
Path(str(target) + ".sha256").write_text(f"{digest}  {target.name}\n", encoding="ascii", newline="\n")
print(digest, target.name)
