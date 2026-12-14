#!/bin/bash
set -euo pipefail
[[ $(cat /sys/class/dmi/id/product_serial) == dsh-search-disposable ]] || exit 91
cd /root/lab
exec > /dev/ttyS0 2>&1
trap 'rc=$?; echo "LAB EXIT status=$rc"; systemctl poweroff' EXIT
echo "LAB online VM with user-mode NAT"
python3 -I app.pyz install
python3 -I app.pyz status
python3 - <<'PY'
import http.client,json,pathlib,time
token=pathlib.Path("/etc/dsh-search/token").read_text().strip()
def request(q, expected, limit):
    t=time.monotonic()
    c=http.client.HTTPConnection("127.0.0.1",18763,timeout=18)
    c.request("POST","/v1/search",json.dumps({"query":q,"maxResults":limit}),headers={"Authorization":"Bearer "+token,"Content-Type":"application/json"})
    r=c.getresponse()
    print("LAB external result",expected,r.status,round(time.monotonic()-t,3),flush=True)
    if r.status!=200: return False
    return any(expected in x["url"] for x in json.load(r)["sources"])
checks = [("1С ТаблицаЗначений.НайтиСтроки",""),("Rust E0382",""),("Python asyncio.gather",""),("PostgreSQL EXPLAIN ANALYZE","postgresql.org")]
for q, expected in checks:
    assert request(q,expected,6)
    time.sleep(1.5)
PY
systemctl show dsh-search -p MemoryCurrent -p MemoryPeak -p TasksCurrent
echo "LAB ALL PASSED"
