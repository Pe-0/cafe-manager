"""Cloud sync to Supabase (free tier). The PC stays the source of truth.
Every SYNC_EVERY seconds the app compares each synced row with what the cloud last accepted
(table sync_state). Changed rows are pushed; if offline nothing is marked as sent, so the
queue simply grows and drains when the connection returns. A full re-upload runs once a day
(the "backup" the phone shows)."""
import hashlib, json, threading, time, urllib.request, urllib.error
from datetime import datetime, timezone

DEFAULT_URL = "https://pzdicdxkrfpqsesdqwqw.supabase.co"
DEFAULT_KEY = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJzdXBhYmFzZSIsInJlZiI6InB6ZGljZHhrcmZwcXNlc2Rxd3F3Iiwicm9sZSI6ImFub24iLCJpYXQiOjE3OTYxNjA5OTcsImV4cCI6MjExMTczNjk5N30.DTk78phpfXonr-90zZRAo_q3aoVqmxDQlSJYSP_rJk8"  # public anon key; data is protected by login + row level security
DEFAULT_EMAIL = "device@cafe.example.com"
SYNC_EVERY = 30
TABLES = {  # name -> (sql, id column or None)
    "ingredients": ("SELECT id,name,unit,stock,cost,min_stock,spoon,active FROM ingredients", "id"),
    "products": ("SELECT id,name,category,price,active FROM products", "id"),
    "recipe": ("SELECT product_id,ingredient_id,qty FROM recipe", None),
    "sales": ("SELECT * FROM sales", "id"),
    "sale_items": ("SELECT * FROM sale_items", "id"),
    "drawer": ("SELECT * FROM drawer", "id"),
    "stock_moves": ("SELECT * FROM stock_moves", "id"),
    "expenses": ("SELECT * FROM expenses", "id"),
    "shifts": ("SELECT * FROM shifts", "id"),
    "logs": ("SELECT * FROM logs", "id"),
    "users": ("SELECT id,username,name,role,active FROM users", "id"),
    "settings": ("SELECT rowid AS id,k,v FROM settings WHERE k IN ('cafe_name','currency','tax_pct')", "id"),
}
STATUS = {"configured": False, "online": None, "last_ok": None, "last_error": None, "pending": 0, "last_backup": None}
_tok = {"t": None, "exp": 0}
_wake = threading.Event()

def _req(method, url, key, token=None, body=None, extra=None):
    h = {"apikey": key, "Content-Type": "application/json"}
    h["Authorization"] = "Bearer " + (token or key)
    h.update(extra or {})
    r = urllib.request.Request(url, json.dumps(body).encode() if body is not None else None, h, method=method)
    try:
        with urllib.request.urlopen(r, timeout=25) as f:
            raw = f.read()
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as e:
        raise RuntimeError("HTTP %d %s" % (e.code, e.read().decode("utf8", "replace")[:200]))

def _cfg(c):
    g = lambda k, d="": (c.execute("SELECT v FROM settings WHERE k=?", (k,)).fetchone() or [d])[0]
    return {"url": g("sync_url", DEFAULT_URL).rstrip("/"), "key": g("sync_key", DEFAULT_KEY),
            "email": g("sync_email", DEFAULT_EMAIL), "pw": g("sync_pw"), "on": g("sync_on", "1") == "1"}

def _login(cfg):
    if _tok["t"] and time.time() < _tok["exp"] - 120:
        return _tok["t"]
    try:
        r = _req("POST", cfg["url"] + "/auth/v1/token?grant_type=password", cfg["key"], body={"email": cfg["email"], "password": cfg["pw"]})
    except RuntimeError as e:
        if "HTTP 400" in str(e) or "HTTP 401" in str(e):
            raise RuntimeError("AUTH " + str(e))
        raise
    _tok["t"], _tok["exp"] = r["access_token"], time.time() + int(r.get("expires_in", 3600))
    return _tok["t"]

def _iso():
    return datetime.now(timezone.utc).isoformat()

def _snapshot(c):
    rows = {}
    for tbl, (sql, idc) in TABLES.items():
        for i, r in enumerate(c.execute(sql).fetchall()):
            d = {k: r[k] for k in r.keys()}
            if idc: rid = d[idc]
            else: rid = d["product_id"] * 1000000 + d["ingredient_id"]
            blob = json.dumps(d, sort_keys=True, ensure_ascii=False)
            rows[(tbl, rid)] = (d, hashlib.md5(blob.encode()).hexdigest())
    return rows

def sync_once(connf, lock, version="1"):
    with lock, connf() as c:
        c.execute("CREATE TABLE IF NOT EXISTS sync_state(tbl TEXT, id INTEGER, h TEXT, PRIMARY KEY(tbl,id))")
        cfg = _cfg(c)
        STATUS["configured"] = bool(cfg["pw"]) and cfg["on"]
        if not STATUS["configured"]:
            return
        snap = _snapshot(c)
        state = {(r[0], r[1]): r[2] for r in c.execute("SELECT tbl,id,h FROM sync_state")}
        last_b = (c.execute("SELECT v FROM settings WHERE k='sync_last_backup'").fetchone() or [None])[0]
    full = (not last_b) or (time.time() - float(last_b) > 86400)
    todo = [k for k, v in snap.items() if full or state.get(k) != v[1]]
    gone = [k for k in state if k not in snap]
    STATUS["pending"] = len(todo) + len(gone)
    try:
        tok = _login(cfg)
        base = cfg["url"] + "/rest/v1/"
        for i in range(0, len(todo), 300):
            part = todo[i:i + 300]
            _req("POST", base + "records?on_conflict=tbl,id", cfg["key"], tok,
                 [{"tbl": t, "id": n, "data": snap[(t, n)][0], "updated_at": _iso()} for t, n in part],
                 {"Prefer": "resolution=merge-duplicates,return=minimal"})
            with lock, connf() as c:
                c.executemany("INSERT OR REPLACE INTO sync_state VALUES(?,?,?)", [(t, n, snap[(t, n)][1]) for t, n in part])
            STATUS["pending"] -= len(part)
        for t, n in gone:
            _req("DELETE", base + "records?tbl=eq.%s&id=eq.%d" % (t, n), cfg["key"], tok, extra={"Prefer": "return=minimal"})
            with lock, connf() as c:
                c.execute("DELETE FROM sync_state WHERE tbl=? AND id=?", (t, n))
        patch = {"last_sync": _iso(), "app_version": version, "note": "ok"}
        if full:
            patch["last_backup"] = patch["last_sync"]
        _req("PATCH", base + "sync_status?id=eq.1", cfg["key"], tok, patch, {"Prefer": "return=minimal"})
        with lock, connf() as c:
            if full:
                c.execute("INSERT OR REPLACE INTO settings VALUES('sync_last_backup',?)", (str(time.time()),))
        STATUS.update(online=True, auth_error=False, last_ok=datetime.now().strftime("%Y-%m-%d %H:%M:%S"), last_error=None, pending=0)
        if full:
            STATUS["last_backup"] = STATUS["last_ok"]
    except Exception as e:  # offline or rejected: keep the queue, retry later
        _tok["t"] = None
        bad = str(e).startswith("AUTH ")
        STATUS.update(online=False, auth_error=bad, last_error=str(e)[:200])

def start(connf, lock, version="1"):
    def loop():
        while True:
            try:
                sync_once(connf, lock, version)
            except Exception as e:
                STATUS["last_error"] = str(e)[:200]
            _wake.wait(SYNC_EVERY); _wake.clear()
    threading.Thread(target=loop, daemon=True).start()

def poke():
    _tok["t"] = None
    _wake.set()
