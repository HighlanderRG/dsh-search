#!/bin/bash
set -euo pipefail
[[ $(cat /sys/class/dmi/id/product_serial) == dsh-search-disposable ]] || exit 91
cd /root/lab
exec > /dev/ttyS0 2>&1
trap 'rc=$?; echo "LAB EXIT status=$rc line=$LINENO"; systemctl poweroff' EXIT
mgr() { python3 -I app.pyz "$@"; }
stamp() { sha256sum /etc/dsh-search/{config.json,token} | sha256sum | cut -d" " -f1; }
echo "LAB installing released 0.2.0"
python3 -I next.pyz install
stamp > before
python3 -c 'import socket,time; s=socket.socket();s.bind(("127.0.0.1",18764));s.listen();open("held","w").close();time.sleep(60)' &
pid=$!
until [[ -f held ]]; do sleep .2; done
if mgr https lab.example.org >/dev/null; then exit 50; fi
kill "$pid"
wait "$pid" || true
python3 -I next.pyz status
[[ ! -e /etc/dsh-search/https.json ]]
echo "LAB conflict left old release intact"
python3 -I - <<'PY'
import json,pathlib,subprocess
command='python3 -I app.pyz https lab.example.org'
raw=subprocess.check_output(['script','-qec',command,'/dev/null'])
assert b"HTTPS ready" in raw
code=next(x for x in raw.decode().splitlines() if x.startswith("DSH1:"))
cfg=json.loads(pathlib.Path('/etc/dsh-search/https.json').read_bytes())
assert code.split(':')[-1]==cfg["clients"]["pc1"]
print("LAB first pairing code in terminal OK")
PY
mgr status
[[ $(stamp) == $(cat before) ]]
echo "LAB upgrade kept settings and local token"
ss -H -ltn | grep -E '18763|18764'
mgr add pc2 >/dev/null
mgr add pc2 >/dev/null
mgr devices
cat > probe.py <<'PY'
import base64,http.client,json,pathlib,ssl,socket,subprocess,sys
cfg=json.loads(pathlib.Path('/etc/dsh-search/https.json').read_bytes())
host=cfg['hostname']
ctx=ssl.create_default_context(cadata=cfg['cert'])
def call(secret,expected,query=False):
    with socket.create_connection(('127.0.0.1',18764),timeout=15) as conn:
        with ctx.wrap_socket(conn,server_hostname=host) as stream:
            c=http.client.HTTPConnection(host,18764,timeout=15)
            c.sock=stream
            headers={'Authorization':'Bearer '+secret,'Content-Type':'application/json'}
            if query:
                c.request('POST','/v1/search',json.dumps({'query':'PostgreSQL EXPLAIN ANALYZE'}),headers)
            else:c.request('GET','/health',headers=headers)
            r=c.getresponse()
            assert r.status==expected,r.status
            if query: assert json.load(r)['sources']
def pair(device):
    raw=subprocess.check_output(['script','-qec','python3 -I app.pyz pair '+device,'/dev/null'])
    code=next(x for x in raw.decode().splitlines() if x.startswith("DSH1:"))
    prefix,dns,der,token=code.split(':')
    assert prefix=='DSH1' and host==dns and token==cfg['clients'][device]
    assert base64.b64decode(der)==ssl.PEM_cert_to_DER_cert(cfg['cert'])
    return token
call(pair("pc1"),200)
call(pathlib.Path("/etc/dsh-search/token").read_text().strip(),401)
if sys.argv[1]=="two":
    other=pair('pc2')
    call(other,200)
    subprocess.run(['python3','-I','app.pyz','revoke','pc2'],check=True)
    call(other,401)
    call(cfg['clients']['pc1'],200)
    print("LAB separate tokens, pin and revocation OK")
elif sys.argv[1]=="net":
    call(cfg['clients']['pc1'],200,True)
    print("LAB online search through HTTPS OK")
PY
python3 -I probe.py two
if [[ $(ls /sys/class/net) != lo ]]; then python3 -I probe.py net; fi
systemctl show dsh-search -p MemoryCurrent -p MemoryPeak
mgr rollback
python3 -I next.pyz status
if ss -H -ltn | grep -q ':18764 '; then exit 52; fi
mgr update
python3 -I probe.py one
mgr rotate pc1 >/dev/null
python3 -I probe.py one
mgr renew
python3 -I probe.py one
mgr local
if ss -H -ltn | grep -q ':18764 '; then exit 53; fi
mgr status
mgr uninstall
echo "LAB ALL PASSED"
