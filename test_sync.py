import json, os, sys, tempfile, threading, time
from http.server import BaseHTTPRequestHandler, HTTPServer
os.environ["CAFE_DATA"]=tempfile.mkdtemp()
import cafe_server as cs, cafe_sync as sy
REC={}; STAT={}; ONLINE=[True]
class M(BaseHTTPRequestHandler):
    def log_message(self,*a): pass
    def _b(self):
        n=int(self.headers.get("Content-Length",0)); return json.loads(self.rfile.read(n)) if n else None
    def _r(self,code,obj=None):
        self.send_response(code); self.end_headers()
        if obj is not None: self.wfile.write(json.dumps(obj).encode())
    def do_POST(self):
        if not ONLINE[0]: return self._r(503,{})
        b=self._b()
        if "/auth/v1/token" in self.path:
            return self._r(200,{"access_token":"T","expires_in":3600}) if b["password"]=="pw" else self._r(400,{"e":1})
        assert self.headers["Authorization"]=="Bearer T"
        for r in b: REC[(r["tbl"],r["id"])]=r["data"]
        self._r(201)
    def do_PATCH(self): STAT.update(self._b()); self._r(204)
    def do_DELETE(self):
        import re; m=re.search(r"tbl=eq\.(\w+)&id=eq\.(\d+)",self.path); REC.pop((m[1],int(m[2])),None); self._r(204)
srv=HTTPServer(("127.0.0.1",8222),M); threading.Thread(target=srv.serve_forever,daemon=True).start()
cs.init_db()
L=cs.LOCK
def setk(k,v):
    with cs.conn() as c: c.execute("INSERT OR REPLACE INTO settings VALUES(?,?)",(k,v))
setk("sync_url","http://127.0.0.1:8222"); setk("sync_pw","pw")
sy.sync_once(cs.conn,L); print(sy.STATUS)
assert sy.STATUS["online"] and len(REC)>20 and STAT["note"]=="ok" and "last_backup" in STAT
n=len(REC)
ONLINE[0]=False
with cs.conn() as c:
    c.execute("INSERT INTO expenses(ts,category,amount,note,user) VALUES('2026-01-01 10:00:00','Rent',50,'','admin')")
    c.execute("DELETE FROM expenses WHERE id=-1")
sy.sync_once(cs.conn,L); print("offline",sy.STATUS); assert sy.STATUS["online"] is False and sy.STATUS["pending"]>=1
ONLINE[0]=True
sy.sync_once(cs.conn,L); print("back",sy.STATUS); assert sy.STATUS["online"] and sy.STATUS["pending"]==0
assert len(REC)==n+1
with cs.conn() as c: c.execute("DELETE FROM expenses")
sy.sync_once(cs.conn,L); assert len(REC)==n-0 or len(REC)<n+1; print("deleted ok",len(REC))
assert not any(t=="users" and "pw" in d for (t,_),d in REC.items())
setk("sync_pw","bad"); sy._tok["t"]=None
with cs.conn() as c: c.execute("INSERT INTO expenses(ts,category,amount,note,user) VALUES('x','a',1,'','a')")
sy.sync_once(cs.conn,L); assert sy.STATUS["online"] is False and sy.STATUS["auth_error"] is True; print("bad pw ok")
with cs.conn() as c: assert "sync_pw" not in cs.settings(c)
print("SYNC TEST OK")
