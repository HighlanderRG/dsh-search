"""Check the exact packaged bytes against the digest and source tree."""
from pathlib import Path
import hashlib
import io
import json
import sys
import tarfile
import zipfile


def sha(data):
    return hashlib.sha256(data).hexdigest()


def inspect(raw):
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        assert not z.testzip()
        assert z.read("__main__.py")==Path("deploy/installer.py").read_bytes()
        assert z.read("defaults.json")==Path("deploy/config.json.example").read_bytes()
        meta=json.loads(z.read("release.json"))
        contents=z.read("payload.tar.gz")
        assert sha(contents)==meta["sha256"]
    files={}
    with tarfile.open(fileobj=io.BytesIO(contents)) as payload:
        for record in payload:
            assert record.isfile() and record.name not in files
            assert not record.name.startswith("/") and ".." not in record.name.split("/")
            assert not record.name.endswith((".token", ".log", ".pyc"))
            data=payload.extractfile(record).read()
            if record.name=="dsh-search":
                assert b":\\users\\" not in data.lower() and b":/users/" not in data.lower(), "remap Rust build paths"
            if record.name=="manifest.json":
                manifest=json.loads(data)
            else:
                files[record.name]=sha(data)
    assert files==manifest
    assert set(files)=={"dsh-search","dsh-search.service","VERSION","RUST-NOTICES.txt"}
    assert files["dsh-search.service"]==sha(Path("deploy/dsh-search.service").read_bytes())
    assert files["VERSION"]==sha(meta["version"].encode())
    binary=Path("target/x86_64-unknown-linux-musl/release/dsh-search")
    if binary.exists():
        assert files["dsh-search"]==sha(binary.read_bytes())
    print(len(files),"verified files",meta["version"]+"-"+meta["sha256"][:16])


if __name__=="__main__":
    path=Path(sys.argv[1])
    raw=path.read_bytes()
    assert path.with_suffix(".pyz.sha256").read_text().split()==[sha(raw),path.name]
    inspect(raw)
    edited=bytearray(raw)
    edited[len(raw)//2]^=1
    try:
        inspect(edited)
    except (AssertionError,zipfile.BadZipFile):
        print("corruption rejected")
    else:
        raise AssertionError("corruption not detected")
