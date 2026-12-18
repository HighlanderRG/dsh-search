"""Exercise an isolated copy only. --online uses public documentation samples."""
import http.client
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import time

HOST, PORT = "127.0.0.1", 18763

def call(path, body=None, auth=None, origin=False, *, headers_out=None):
    conn = http.client.HTTPConnection(HOST, PORT, timeout=16)
    headers = {"Content-Type":"application/json"}
    if auth:
        headers["Authorization"]="Bearer "+auth
    if origin:
        headers["Origin"]="https://example.org"
    try:
        conn.request("GET" if body is None else "POST", path,
                     None if body is None else json.dumps(body,ensure_ascii=False).encode(), headers)
        res=conn.getresponse()
        if headers_out is not None:
            headers_out.update({k.lower(): v for k, v in res.getheaders()})
        data=res.read(8193)
        assert len(data) <= 8192
        return res.status, json.loads(data) if res.status == 200 else {}
    finally:
        conn.close()


def run():
    online = "--online" in sys.argv
    binary = Path(sys.argv[1]).resolve()
    with tempfile.TemporaryDirectory() as td:
        with socket.socket() as test:
            test.bind((HOST,PORT))
        cfg = json.loads(Path("deploy/config.json.example").read_text())
        if not online:
            cfg.update(mode="off")
        token = secrets.token_hex(32)
        Path(td,"token").write_text(token)
        Path(td,"https.json").write_text("null")
        Path(td,"config.json").write_text(json.dumps(cfg))
        env = dict(os.environ,CREDENTIALS_DIRECTORY=td)
        with subprocess.Popen([binary],env=env,stdout=subprocess.PIPE,stderr=subprocess.PIPE) as p:
            try:
                for _ in range(120):
                    if p.poll() is not None:
                        raise AssertionError("isolated server failed to start")
                    try:
                        if call("/health",auth=token)[0]==200:
                            break
                    except OSError:
                        time.sleep(.2)
                else:
                    raise AssertionError("health timeout")
                assert call("/health")[0]==401
                assert call("/health",auth=token,origin=True)[0]==401
                assert call("/v1/status")[0]==401
                assert call("/v1/status",auth=token,origin=True)[0]==401
                headers={}
                status, stats=call("/v1/status",auth=token,headers_out=headers)
                assert status==200 and headers.get("cache-control")=="no-store"
                assert set(stats["engines"])==set(cfg["web_engines"])
                assert stats["queue_busy"]==stats["request_timeouts"]==0
                assert all(engine["attempts"]==0 for engine in stats["engines"].values())
                assert token not in json.dumps(stats)
                path = "/v1/search"
                assert call(path,{"query":"a"})[0]==401
                assert call(path,{"query":"a"},secrets.token_hex(32))[0]==401
                assert call(path,{"query":"a","url":"https://example.org/"},token)[0]==400
                assert call(path,{"query":"a"*4096},token)[0]==400
                assert call("/fetch",{},token)[0]==404
                headers={}
                assert call(path,{"query":"local: sample"},token,headers_out=headers)[0]==400
                assert headers.get("x-dsh-error")=="invalid_query"
                assert "retry-after" not in headers and headers.get("cache-control")=="no-store"
                assert call("/v1/status",auth=token)[1]==stats
                print("Authenticated status, no external probes, safe error codes OK")
                print("HTTP, auth, limits and local-only rejection OK")
                if online:
                    for idx,q in enumerate(["1С ТаблицаЗначений.НайтиСтроки","Rust E0382","Python asyncio.gather","PostgreSQL EXPLAIN ANALYZE","SQL Server ROW_NUMBER","Rust tokio"]):
                        status, result=call(path,{"query":q,"maxResults":6},token)
                        assert status==200 and 0<len(result["sources"])<=6, (idx,status)
                        print("Public sample",idx+1,[s["url"].split("/")[2] for s in result["sources"]])
                        if idx==5:
                            assert any(s["url"]=="https://crates.io/crates/tokio" for s in result["sources"])
                        time.sleep(1.6)
                else:
                    assert call(path,{"query":"web: sample"},token)[0]==400
            finally:
                p.terminate()
                out,err=p.communicate(timeout=10)
                assert not out and not err, "service emitted unexpected output"


if __name__=="__main__":
    run()
