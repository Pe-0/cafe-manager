"""Tests for the automatic cloud sync: queue, reconnect flush, snapshots, honest status."""
import json, os, socket, sys, tempfile, threading, time
from http.server import BaseHTTPRequestHandler, HTTPServer

os.environ["CAFE_DATA"] = tempfile.mkdtemp()
os.environ["CAFE_MACHINE"] = "cafe-test-machine"
os.environ["CAFE_LICENSE"] = os.path.join(tempfile.mkdtemp(), "license.json")
os.environ["CAFE_RECOVERY"] = os.path.join(tempfile.mkdtemp(), "RECOVERY-CODE-cafe.txt")
DATA = os.environ["CAFE_DATA"]
BK = os.path.join(DATA, "hidden-backups")
os.environ["CAFE_BACKUP_DIR"] = BK
for _f in (sys.stdout, sys.stderr):
    try:
        _f.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
import cafe_server as cs, cafe_sync as sy
import testkit

REC = {}
STAT = {}
BACKUPS = []
OBJ = {}
ONLINE = [True]


class M(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _body(self):
        n = int(self.headers.get("Content-Length", 0) or 0)
        raw = self.rfile.read(n) if n else b""
        try:
            return json.loads(raw) if raw else None
        except ValueError:
            return raw

    def _r(self, code, obj=None):
        self.send_response(code)
        self.end_headers()
        if obj is not None:
            self.wfile.write(json.dumps(obj).encode())

    def do_GET(self):
        if not ONLINE[0]:
            return self._r(503, {})
        if self.path.startswith("/rest/v1/records"):
            import re as _re
            m = _re.search(r"tbl=eq\.(\w+)", self.path)
            tbl = m[1] if m else None
            m2 = _re.search(r"offset=(\d+)", self.path)
            off = int(m2[1]) if m2 else 0
            ids = sorted(i for (t, i) in REC if t == tbl)[off:off + 1000]
            return self._r(200, [{"id": i} for i in ids])
        if self.path.startswith("/rest/v1/backups"):
            return self._r(200, [{"name": n} for n in BACKUPS[:-sy.KEEP_SNAPSHOTS]])
        return self._r(200, {"openapi": "3"})

    def do_POST(self):
        if not ONLINE[0]:
            return self._r(503, {})
        b = self._body()
        if "/auth/v1/token" in self.path:
            return self._r(200, {"access_token": "T", "expires_in": 3600}) if b["password"] == "pw" else self._r(400, {"e": 1})
        if "/storage/v1/object/" in self.path:
            OBJ[self.path.rsplit("/", 1)[-1]] = len(b or b"")
            return self._r(200, {"Key": self.path})
        assert self.headers["Authorization"] == "Bearer T"
        if self.path.startswith("/rest/v1/backups"):
            for row in b:
                BACKUPS.append(row["name"])
            return self._r(201)
        for r in b:
            REC[(r["tbl"], r["id"])] = r["data"]
        return self._r(201)

    def do_PATCH(self):
        STAT.update(self._body())
        self._r(204)

    def do_DELETE(self):
        import re
        if "/storage/v1/object/" in self.path:
            OBJ.pop(self.path.rsplit("/", 1)[-1], None)
            return self._r(204)
        m = re.search(r"tbl=eq\.(\w+)&id=eq\.(\d+)", self.path)
        if m:
            REC.pop((m[1], int(m[2])), None)
        m3 = re.search(r"tbl=eq\.(\w+)&id=in\.\(([\d,]+)\)", self.path)
        if m3:
            for one in m3[2].split(","):
                REC.pop((m3[1], int(one)), None)
        m2 = re.search(r"backups\?name=eq\.(.+)$", self.path)
        if m2 and m2[1] in BACKUPS:
            BACKUPS.remove(m2[1])
        self._r(204)


srv = HTTPServer(("127.0.0.1", 0), M)          # port 0: the OS picks a free one
SYNC = "http://127.0.0.1:%d" % srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()
testkit.authorize(cs)  # a signed test license, so the database opens encrypted
cs.init_db()
if cs.HAVE_CIPHER:
    assert not open(cs.DB_PATH, "rb").read(16).startswith(b"SQLite format 3"), "database must be encrypted"
else:
    assert open(cs.DB_PATH, "rb").read(16).startswith(b"SQLite format 3"), "without SQLCipher it is plain"
sy._CTX.update(connf=cs.conn, lock=cs.LOCK, version="test", dir=DATA, bdir=BK)


def setk(k, v):
    with cs.conn() as c:
        c.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", (k, v))


def pending():
    return sy.STATUS["pending"]


# 1. not configured yet: nothing leaves the machine
sy.sync_once(cs.conn, cs.LOCK)
print("not configured:", sy.STATUS["configured"], sy.STATUS["online"])
assert sy.STATUS["configured"] is False and not REC and sy.STATUS["online"] is None

# 1b. a password alone is not enough: every shop has its own account, so the email is required too
setk("sync_url", SYNC)
setk("sync_pw", "pw")
sy.sync_once(cs.conn, cs.LOCK)
print("password without email:", sy.STATUS["configured"], "rows sent:", len(REC))
assert sy.STATUS["configured"] is False and not REC, "sync must not start on a password alone"

# 1c. the readiness rule itself: both fields, or nothing runs
assert sy._ready({"email": "", "pw": "x", "on": True}) is False
assert sy._ready({"email": "a@b.c", "pw": "", "on": True}) is False
assert sy._ready({"email": "a@b.c", "pw": "x", "on": False}) is False
assert sy._ready({"email": "a@b.c", "pw": "x", "on": True}) is True

# 1d. the cloud sees the shop as its cafe name plus the machine code, never the login email
sy._CTX["machine"] = "ABC23-DEF45-GHI67-JKL89-MNOPQ-R"
setk("cafe_name", "Cafe Test")
label = sy._device_name(sy._cfg(cs.conn()))
print("device label:", label)
assert label == "Cafe Test (ABC23-DEF45-GHI67-JKL89-MNOPQ-R)", label

# 2. first pass uploads everything
setk("sync_email", "shop@example.com")
sy._tok["t"] = None
assert sy.sync_once(cs.conn, cs.LOCK, full=True) is True
print("first pass:", len(REC), "rows, status note", STAT.get("note"), "last_backup", "last_backup" in STAT)
assert len(REC) > 20 and STAT["note"] == "ok" and "last_backup" in STAT
assert sy.STATUS["online"] is True and pending() == 0
assert not any(t == "users" and "pw" in d for (t, _), d in REC.items())
assert ("orders", 1) not in REC and not any(t == "order_items" for t, _ in REC)

# 3. a write marks the data dirty and only the change is pushed
n = len(REC)
with cs.conn() as c:
    c.execute("INSERT INTO expenses(ts,category,amount,note,user) VALUES('2026-01-01 10:00:00','Rent',50,'','admin')")
sy.touch()
assert sy.STATUS["dirty"] >= 1
sy.sync_once(cs.conn, cs.LOCK)
print("incremental push:", len(REC) - n, "new rows, pending", pending())
assert len(REC) == n + 1 and pending() == 0

# 4. offline: nothing is marked sent, the queue keeps its rows
ONLINE[0] = False
with cs.conn() as c:
    c.execute("INSERT INTO expenses(ts,category,amount,note,user) VALUES('2026-01-02 10:00:00','Gas',20,'','admin')")
assert sy.sync_once(cs.conn, cs.LOCK) is False
print("offline:", sy.STATUS["online"], "pending", pending(), "error", (sy.STATUS["last_error"] or "")[:40])
assert sy.STATUS["online"] is False and pending() >= 1

# 5. the connection comes back: one pass drains the whole queue
ONLINE[0] = True
assert sy.probe(sy._read_cfg()) is True
assert sy.sync_once(cs.conn, cs.LOCK, full=True) is True
print("back online: pending", pending(), "rows", len(REC))
assert pending() == 0 and len(REC) == n + 2

# 6. deletions are caught by a full pass
with cs.conn() as c:
    c.execute("DELETE FROM expenses WHERE note=''")
before = len(REC)
sy.sync_once(cs.conn, cs.LOCK, full=True)
print("after delete:", before, "->", len(REC))
assert len(REC) < before

# 7. probe tells offline from online
_s = socket.socket(socket.AF_INET, socket.SOCK_STREAM); _s.bind(("127.0.0.1", 0))
DEAD = "http://127.0.0.1:%d" % _s.getsockname()[1]; _s.close()
assert sy.probe({"url": DEAD, "key": "k"}) is False

# 8. snapshots: local copy, cloud copy, retention
for i in range(12):
    sy._snapshot("test")
files = sorted(os.listdir(BK))
print("snapshots kept:", len(files), "status:", sy.STATUS["snapshots"], "remote:", sy.STATUS["snapshot_remote"])
assert len(files) == sy.KEEP_SNAPSHOTS and sy.STATUS["snapshots"] == sy.KEEP_SNAPSHOTS
assert sy.STATUS["snapshot_remote"] is True and len(OBJ) == sy.KEEP_SNAPSHOTS
assert len(BACKUPS) == sy.KEEP_SNAPSHOTS

# 9. a missing bucket is reported honestly, the local copy still exists
ONLINE[0] = False
sy._snapshot("test")
print("offline snapshot:", sy.STATUS["snapshot_remote"], (sy.STATUS["snapshot_error"] or "")[:40])
assert sy.STATUS["snapshot_remote"] is False and sy.STATUS["snapshot_error"]
assert len(os.listdir(BK)) == sy.KEEP_SNAPSHOTS
for f in os.listdir(BK):
    with open(os.path.join(BK, f), "rb") as fh:
        plain = fh.read(16).startswith(b"SQLite format 3")
    if cs.HAVE_CIPHER:
        assert not plain, "snapshot %s is plaintext" % f
    else:
        assert plain, "snapshot %s should be a plain copy without SQLCipher" % f
print("all snapshots are encrypted" if cs.HAVE_CIPHER else "snapshots are plain copies (no SQLCipher)")
# 10. a fresh database mirrors the cloud: everything the laptop does not have goes, sales and orders
#     included, even though a fresh database has never pushed anything and remembers no queue at all
ONLINE[0] = True
for tbl, rid in (("sales", 900), ("orders", 901), ("order_items", 902), ("products", 903),
                 ("sale_items", 904), ("stock_moves", 905), ("logs", 906)):
    REC[(tbl, rid)] = {"id": rid, "stale": True}
with cs.conn() as c:
    c.execute("DELETE FROM sync_state")          # exactly what a brand new database looks like
    c.execute("DELETE FROM settings WHERE k LIKE 'sync_wm_%'")
assert sy.sync_once(cs.conn, cs.LOCK, full=True) is True
_stale = {("sales", 900), ("orders", 901), ("order_items", 902), ("products", 903),
          ("sale_items", 904), ("stock_moves", 905), ("logs", 906)}
left = sorted(k for k in REC if k in _stale)
print("stale cloud rows after a full pass:", left)
assert left == [], ("a fresh database must leave no stale rows in the cloud", left)
assert not any(t == "sales" and i >= 900 for (t, i) in REC), "the two old sales must be gone"

# 10b. and the same pass keeps the shop's own rows: a sale made here lands in the cloud and stays
with cs.conn() as c:
    c.execute("INSERT INTO sales(ts,user,total,method) VALUES('2026-01-01 12:00:00','admin',45,'cash')")
    sid = c.execute("SELECT MAX(id) FROM sales").fetchone()[0]
assert sy.sync_once(cs.conn, cs.LOCK, full=True) is True
with cs.conn() as c:
    n_local = c.execute("SELECT COUNT(*) n FROM sales").fetchone()["n"]
n_cloud = len([k for k in REC if k[0] == "sales"])
print("sales local", n_local, "cloud", n_cloud)
assert n_local == n_cloud == 1, ("the cloud must hold exactly the laptop's sales", n_local, n_cloud)
assert ("sales", sid) in REC, "the sale just made must be in the cloud"

# 10c. an unreadable listing never turns into deletions
_real = sy._cloud_ids
sy._cloud_ids = lambda *a, **k: None
REC[("sales", 950)] = {"id": 950}
assert sy.sync_once(cs.conn, cs.LOCK, full=True) is True
assert ("sales", 950) in REC, "a listing that could not be read must not delete anything"
sy._cloud_ids = _real
assert sy.sync_once(cs.conn, cs.LOCK, full=True) is True
assert ("sales", 950) not in REC, "the next readable pass clears it"
print("ALL SYNC TESTS PASSED")
