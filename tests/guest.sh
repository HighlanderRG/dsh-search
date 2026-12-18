#!/bin/bash
set -euo pipefail
# Destructive fixture only for the disposable, networkless QEMU test image.
[[ $(cat /sys/class/dmi/id/product_serial) == dsh-search-disposable ]] || exit 91
[[ $(ls /sys/class/net) == lo ]] || exit 92
cd /root/lab
exec > /dev/ttyS0 2>&1
trap 'rc=$?; echo "LAB EXIT status=$rc line=$LINENO"; if (( rc )); then systemctl status dsh-search --no-pager || true; fi; systemctl poweroff' EXIT
mgr() { python3 -I "$@"; }
fail_expected() { if "$@"; then echo "LAB unexpected success"; exit 1; fi; }
state() { readlink /opt/dsh-search/current; }
stamp() { sha256sum /etc/dsh-search/{config.json,token} | sha256sum | cut -d" " -f1; }
marker() { sha256sum /root/antizapret/fixture /etc/systemd/system/antizapret.service /etc/resolv.conf /etc/hosts /etc/ssh/sshd_config /proc/net/route | sha256sum | cut -d" " -f1; }
echo "LAB $(lsb_release -ds || head -n1 /etc/os-release)"
if [[ -f phase2 ]]; then
    echo "LAB second boot"
    for i in {1..18}; do mgr app.pyz status && break; sleep 2; done
    mgr app.pyz status
    [[ $(stamp) == $(cat before) ]]
    echo "LAB reboot OK"
    touch /etc/dsh-search/foreign
    fail_expected mgr app.pyz uninstall
    test -f /etc/dsh-search/foreign
    rm /etc/dsh-search/foreign
    mgr app.pyz uninstall
    [[ ! -e /opt/dsh-search && ! -e /etc/dsh-search && ! -e /etc/systemd/system/dsh-search.service ]]
    [[ -f /root/antizapret/fixture && -f /etc/systemd/system/antizapret.service ]]
    echo "LAB ALL PASSED"
    exit 0
fi
echo "LAB preflight"
mkdir -p /root/antizapret
echo fixture > /root/antizapret/fixture
printf '[Unit]\nDescription=Inactive fixture\n[Service]\nExecStart=/bin/true\n' >/etc/systemd/system/antizapret.service
marker > markers
mgr app.pyz check
mkdir /etc/dsh-search
fail_expected mgr app.pyz install
rmdir /etc/dsh-search
python3 -c 'import socket,time; s=socket.socket(); s.bind(("127.0.0.1",18763)); s.listen(); open("held","w").close(); time.sleep(120)' &
pid=$!
until [[ -f held ]]; do sleep .2; done
fail_expected mgr app.pyz install
kill "$pid"
wait "$pid" || true
echo "LAB conflict checks OK"
mgr app.pyz install
mgr app.pyz status
mgr app.pyz status | grep -q '^freeserp attempts=0 '
systemd-analyze verify /etc/systemd/system/dsh-search.service
ss -H -ltn | grep 18763
systemctl show dsh-search -p MemoryCurrent -p MemoryPeak -p CPUQuotaPerSecUSec -p TasksCurrent -p DynamicUser -p MainPID
state > original
stamp > before
if [[ ! -s next.pyz ]]; then
    touch phase2
    trap - EXIT
    echo "LAB rebooting"
    systemctl reboot
    exit 0
fi
mgr app.pyz install
[[ $(stamp) == $(cat before) && $(state) == $(cat original) ]]
echo "LAB idempotent install OK"
python3 - <<'PY'
import http.client,json,pathlib
c=http.client.HTTPConnection("127.0.0.1",18763,timeout=18)
t=pathlib.Path("/etc/dsh-search/token").read_text().strip()
c.request("POST","/v1/search",json.dumps({"query":"local: sample"}),headers={"Authorization":"Bearer "+t,"Content-Type":"application/json"})
r=c.getresponse()
assert r.status==400
assert r.getheader("X-DSH-Error")=="invalid_query"
PY
echo "LAB isolated API OK"
sed -i 's/"max_results": 6/"max_results": 4/' /etc/dsh-search/config.json
stamp >before
mgr next.pyz update
[[ $(state) != $(cat original) && $(stamp) == $(cat before) ]]
mgr next.pyz rollback
[[ $(state) == $(cat original) && $(stamp) == $(cat before) ]]
echo "LAB upgrade/rollback OK"
fail_expected mgr bad.pyz update
mgr app.pyz status
[[ $(state) == $(cat original) && $(stamp) == $(cat before) ]]
echo "LAB failed upgrade restored"
[[ $(marker) == $(cat markers) ]]
echo "LAB fixtures unchanged"
touch phase2
trap - EXIT
echo "LAB rebooting"
systemctl reboot
