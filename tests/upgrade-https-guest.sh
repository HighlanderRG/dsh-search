#!/bin/bash
set -euo pipefail
# Only for the disposable snapshot. Network is opt-in for the public bootstrap.
[[ $(cat /sys/class/dmi/id/product_serial) == dsh-search-disposable ]] || exit 91
published=0
[[ $published == 1 || $(ls /sys/class/net) == lo ]] || exit 92
cd /root/lab
exec > /dev/ttyS0 2>&1
trap 'rc=$?; echo "LAB EXIT status=$rc line=$LINENO"; systemctl poweroff' EXIT
stamp() { sha256sum /etc/dsh-search/{config.json,token,https.json} | sha256sum | cut -d" " -f1; }
echo "LAB installing released HTTPS 0.3.0"
python3 -I next.pyz https lab.example.org >/dev/null
python3 -I next.pyz add pc2 >/dev/null
stamp >before
readlink /opt/dsh-search/current >previous
python3 -I app.pyz status
python3 -I app.pyz update
[[ $(stamp) == $(cat before) && $(readlink /opt/dsh-search/current) != $(cat previous) ]]
[[ $(readlink /opt/dsh-search/current) == */0.3.1-* ]]
python3 -I app.pyz status | grep '^freeserp attempts=0 '
python3 -I - <<'PY'
import http.client,json,pathlib,socket,ssl
cfg=json.loads(pathlib.Path('/etc/dsh-search/https.json').read_bytes())
ctx=ssl.create_default_context(cadata=cfg['cert'])
for device in ('pc1','pc2'):
    with socket.create_connection(('127.0.0.1',18764),timeout=10) as raw:
        with ctx.wrap_socket(raw,server_hostname=cfg['hostname']) as stream:
            c=http.client.HTTPConnection(cfg['hostname'],18764,timeout=10)
            c.sock=stream
            c.request('GET','/v1/status',headers={'Authorization':'Bearer '+cfg['clients'][device]})
            r=c.getresponse()
            assert r.status==200 and json.load(r)['engines']['freeserp']['attempts']==0
PY
echo "LAB HTTPS upgrade kept certificate, configuration and both device grants"
python3 -I app.pyz rollback
[[ $(stamp) == $(cat before) && $(readlink /opt/dsh-search/current) == $(cat previous) ]]
python3 -I next.pyz status
python3 -I app.pyz uninstall
echo "LAB ALL PASSED"
