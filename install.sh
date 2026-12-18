#!/usr/bin/env bash
# Bootstrap for the public DSH Search release. No packages or global settings are changed.
set -euo pipefail

dsh_install() {
    if (( $# == 0 )); then set -- install; fi
    local action=${1:-install}
    local url='https://github.com/HighlanderRG/dsh-search/releases/download/v0.3.1/dsh-search-0.3.1-ubuntu24.04-amd64.pyz'
    local digest='d33009cbcf71e119ce2fa82542890a2ded08252f25714dc22c54cdb826abd685'
    local -a elevate=()
    case "$action" in
        pair) if (( $# > 2 )); then echo "Use pair [NAME]" >&2; return 2; fi ;;
        add|rotate|revoke) if (( $# != 2 )); then echo "Expected a device label" >&2; return 2; fi ;;
        https) if (( $# != 2 )); then echo 'Use https HOST' >&2; return 2; fi ;;
        check|install|status|update|rollback|uninstall|local|devices|renew)
            if (( $# > 1 )); then echo 'Unexpected arguments.' >&2; return 2; fi ;;
        *) echo "Use https HOST, pair, add, devices, revoke, local, renew, rotate, check, install, status, update, rollback or uninstall." >&2; return 2 ;;
    esac
    if [[ ! -x /usr/bin/python3.12 || ! -d /run/systemd/system || $(uname -m) != x86_64 ]] ||
       ! grep -qx 'ID=ubuntu' /etc/os-release ||
       ! grep -Eq '^VERSION_ID="?24\.04"?$' /etc/os-release; then
        echo 'Requires Ubuntu 24.04 amd64 with systemd and Python 3.12.' >&2
        return 1
    fi
    if (( EUID != 0 )); then
        sudo -v
        elevate=(sudo --)
    fi
    # Download as the invoking user. Only run bytes verified inside a private root directory.
    curl -q --proto '=https' --proto-redir '=https' --fail --silent --show-error --location \
        --connect-timeout 15 --max-time 600 --max-filesize 8388608 "$url" |
        "${elevate[@]}" /usr/bin/python3.12 -I -c '
import hashlib, os, pathlib, shutil, subprocess, sys, tempfile
os.umask(0o077)
with tempfile.TemporaryDirectory(prefix="dsh-search-", dir="/tmp") as temp:
    path = pathlib.Path(temp) / "dsh-search.pyz"
    with path.open("xb") as out:
        shutil.copyfileobj(sys.stdin.buffer, out)
    with path.open("rb") as src:
        if hashlib.file_digest(src, "sha256").hexdigest() != sys.argv[1]:
            sys.exit("dsh-search: SHA-256 mismatch or incomplete download")
    print("DSH Search 0.3.1 SHA-256 OK", flush=True)
    sys.exit(subprocess.call([sys.executable, "-I", str(path), *sys.argv[2:]]))
' "$digest" "$@"
}

dsh_install "$@"
