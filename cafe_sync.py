"""Automatic cloud sync to Supabase (free tier). The shop PC stays the source of truth.

Rules this file follows:
- Selling never waits on the network. Writes land in SQLite first, then `touch()` marks the
  database dirty and the background thread pushes what changed.
- Offline is normal. Nothing is marked as sent until the cloud accepted it, so the queue is
  simply everything that is still different, and it drains by itself.
- The thread probes the network every OFFLINE_PROBE seconds while it is offline, so the moment
  the connection returns the whole pending queue is flushed immediately.
- A database snapshot (a real copy of cafe.db) is written at shift close, after a reconnect,
  once a day and on demand, keeps the newest KEEP_SNAPSHOTS locally, and is uploaded to
  Supabase Storage next to a small `backups` row when the bucket exists.
"""
import base64, hashlib, json, os, random, sqlite3, threading, time, urllib.request, urllib.error
from datetime import datetime, timezone

DEFAULT_URL = "https://pzdicdxkrfpqsesdqwqw.supabase.co"
DEFAULT_KEY = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJzdXBhYmFzZSIsInJlZiI6InB6ZGljZHhrcmZwcXNlc2Rxd3F3Iiwicm9sZSI6ImFub24iLCJpYXQiOjE3OTYxNjA5OTcsImV4cCI6MjExMTczNjk5N30.DTk78phpfXonr-90zZRAo_q3aoVqmxDQlSJYSP_rJk8"  # public anon key; data is protected by login + row level security
DEFAULT_EMAIL = ""        # no built-in account: every shop has its own, entered once in Settings

SYNC_EVERY = 30          # normal cadence while online and idle
OFFLINE_PROBE = 15       # how often the connection is checked while offline
PROBE_TIMEOUT = 4        # a probe must answer quickly or it counts as offline
FULL_EVERY = 600         # a full pass catches old rows that were edited or deleted
TAIL = 500               # rows re-scanned behind the watermark on tables that get updated
BACKOFF = (2, 5, 10, 30, 60, 120, 300)
KEEP_SNAPSHOTS = 10
BUCKET = "backups"

# name -> (sql, id column or None, scan mode)
#   hash   small table: every row is hashed on every pass
#   append rows are never updated: scan past the watermark
#   tail   rows get updated (payment status, shift end): scan the watermark minus TAIL
TABLES = {
    "ingredients": ("SELECT id,name,unit,stock,cost,min_stock,spoon,active FROM ingredients", "id", "hash"),
    "products": ("SELECT id,name,category,price,active FROM products", "id", "hash"),
    "categories": ("SELECT id,name FROM categories", "id", "hash"),
    "recipe": ("SELECT product_id,ingredient_id,qty FROM recipe", None, "hash"),
    "users": ("SELECT id,username,name,role,active FROM users", "id", "hash"),
    "settings": ("SELECT rowid AS id,k,v FROM settings WHERE k IN ('cafe_name','currency','tax_pct')", "id", "hash"),
    "sales": ("SELECT * FROM sales", "id", "tail"),
    "sale_items": ("SELECT * FROM sale_items", "id", "append"),
    "drawer": ("SELECT * FROM drawer", "id", "append"),
    "stock_moves": ("SELECT * FROM stock_moves", "id", "append"),
    "expenses": ("SELECT * FROM expenses", "id", "append"),
    "shifts": ("SELECT * FROM shifts", "id", "tail"),
    "logs": ("SELECT * FROM logs", "id", "append"),
    "orders": ("SELECT * FROM orders", "id", "tail"),
    "order_items": ("SELECT * FROM order_items", "id", "append"),
}

STATUS = {
    "configured": False, "online": None, "last_ok": None, "last_error": None, "pending": 0,
    "last_backup": None, "auth_error": False, "dirty": 0,
    "snapshots": 0, "last_snapshot": None, "snapshot_remote": False, "snapshot_error": None,
}
_tok = {"t": None, "exp": 0}
_wake = threading.Event()
_SIG = {"v": 0}          # bumped by every database write
_SEEN = [0]              # the value the sync thread last pushed
_LAST_FULL = [0.0]
_CTX = {"connf": None, "lock": None, "version": "1", "dir": None, "bdir": None, "machine": ""}


# ---------- small helpers ----------
def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _iso():
    return datetime.now(timezone.utc).isoformat()


def _req(method, url, key, token=None, body=None, extra=None, raw=None):
    h = {"apikey": key}
    h["Authorization"] = "Bearer " + (token or key)
    if raw is not None:
        data = raw
    elif body is not None:
        data = json.dumps(body).encode()
        h["Content-Type"] = "application/json"
    else:
        data = None
    h.update(extra or {})
    r = urllib.request.Request(url, data, h, method=method)
    try:
        with urllib.request.urlopen(r, timeout=25) as f:
            out = f.read()
            return json.loads(out) if out else None
    except urllib.error.HTTPError as e:
        raise RuntimeError("HTTP %d %s" % (e.code, e.read().decode("utf8", "replace")[:200]))


def _cfg(c):
    g = lambda k, d="": (c.execute("SELECT v FROM settings WHERE k=?", (k,)).fetchone() or [d])[0]
    return {"url": (g("sync_url") or DEFAULT_URL).rstrip("/"), "key": g("sync_key") or DEFAULT_KEY,
            "email": g("sync_email", DEFAULT_EMAIL).strip(), "pw": g("sync_pw"),
            "cafe": g("cafe_name", "").strip(), "on": g("sync_on", "1") == "1"}


def _ready(cfg):
    """Sync runs only when this shop's own account is complete: its email, its password, and the
    switch on. A password alone must never start it, because there is no account to send to."""
    return bool(cfg) and bool(cfg.get("email")) and bool(cfg.get("pw")) and bool(cfg.get("on"))


def _device_name(cfg):
    """How this shop appears in the cloud: its cafe name and the machine code. Never the login
    email, which is private to the shop's account and the same field every shop would show."""
    cafe = (cfg.get("cafe") or "").strip() or "Cafe"
    mc = (_CTX.get("machine") or "").strip()
    return "%s (%s)" % (cafe, mc) if mc else cafe


def _read_cfg():
    if not _CTX["connf"]:
        return None
    with _CTX["lock"], _CTX["connf"]() as c:
        return _cfg(c)


def _setting(k, default=""):
    with _CTX["lock"], _CTX["connf"]() as c:
        r = c.execute("SELECT v FROM settings WHERE k=?", (k,)).fetchone()
        return r[0] if r else default


def _set_setting(k, v):
    with _CTX["lock"], _CTX["connf"]() as c:
        c.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", (k, str(v)))


def probe(cfg):
    """True when the network answered at all. A 401 still means we are online."""
    try:
        r = urllib.request.Request(cfg["url"] + "/rest/v1/", headers={"apikey": cfg["key"], "Authorization": "Bearer " + cfg["key"]})
        with urllib.request.urlopen(r, timeout=PROBE_TIMEOUT) as f:
            f.read(1)
        return True
    except urllib.error.HTTPError:
        return True
    except Exception:
        return False


def _ensure_role(cfg, tok, uid):
    """The dashboard reads who may write from user_roles. Deleting and re-creating an auth account
    drops that row, and the shop then cannot write at all. Put it back, once, quietly: a missing
    role row is not worth failing a sync over."""
    if not uid:
        return
    try:
        rows = _req("GET", cfg["url"] + "/rest/v1/user_roles?select=role&user_id=eq." + uid, cfg["key"], tok)
    except Exception:
        return
    if isinstance(rows, list) and not rows:
        try:
            _req("POST", cfg["url"] + "/rest/v1/user_roles", cfg["key"], tok,
                 [{"user_id": uid, "role": "device"}],
                 {"Prefer": "return=minimal,resolution=merge-duplicates"})
        except Exception:
            pass


def _jwt_sub(tok):
    try:
        part = tok.split(".")[1]
        part += "=" * (-len(part) % 4)
        return json.loads(base64.urlsafe_b64decode(part)).get("sub") or ""
    except Exception:
        return ""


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
    _ensure_role(cfg, _tok["t"], _jwt_sub(_tok["t"]))
    return _tok["t"]


# ---------- what to upload ----------
def _cloud_ids(base, key, tok, tbl):
    """Every id the cloud holds for one table, or None when it did not answer with a list. A listing
    that cannot be trusted must never be turned into deletions."""
    out, off = [], 0
    while True:
        try:
            page = _req("GET", base + "records?tbl=eq.%s&select=id&order=id&limit=1000&offset=%d" % (tbl, off),
                        key, tok)
        except Exception:
            return None
        if not isinstance(page, list):
            return None
        out += [int(r["id"]) for r in page if isinstance(r, dict) and "id" in r]
        if len(page) < 1000:
            return out
        off += 1000


def full_now():
    """Ask for a full pass now: used after a restore, so the cloud is made to mirror this database."""
    _LAST_FULL[0] = 0.0
    poke()


def _collect(c, full):
    """Rows that may need uploading, plus the highest id seen per table."""
    rows, top = {}, {}
    for tbl, (sql, idc, mode) in TABLES.items():
        wm = int(_setting_from(c, "sync_wm_" + tbl, "0") or 0)
        if mode == "hash" or full:
            rs = c.execute(sql).fetchall()
        elif mode == "append":
            rs = c.execute(sql + " WHERE id > ?", (wm,)).fetchall()
        else:
            rs = c.execute(sql + " WHERE id > ?", (max(0, wm - TAIL),)).fetchall()
        for r in rs:
            d = {k: r[k] for k in r.keys()}
            rid = int(d[idc]) if idc else int(d["product_id"]) * 1000000 + int(d["ingredient_id"])
            blob = json.dumps(d, sort_keys=True, ensure_ascii=False)
            rows[(tbl, rid)] = (d, hashlib.md5(blob.encode()).hexdigest())
            if idc:
                top[tbl] = max(top.get(tbl, 0), int(d[idc] or 0))
    return rows, top


def _setting_from(c, k, default=""):
    r = c.execute("SELECT v FROM settings WHERE k=?", (k,)).fetchone()
    return r[0] if r else default


def sync_once(connf, lock, version="1", full=False):
    """One push pass. Returns True when the cloud took everything."""
    global _LAST_FULL
    with lock, connf() as c:
        cfg = _cfg(c)
        STATUS["configured"] = _ready(cfg)
        if not STATUS["configured"]:
            STATUS["online"] = None
            STATUS["pending"] = 0
            return False
        c.execute("CREATE TABLE IF NOT EXISTS sync_state(tbl TEXT, id INTEGER, h TEXT, PRIMARY KEY(tbl,id))")
        snap, top = _collect(c, full)
        state = {(r[0], r[1]): r[2] for r in c.execute("SELECT tbl,id,h FROM sync_state")}
        last_b = _setting_from(c, "sync_last_backup", "")
    todo = [k for k, v in snap.items() if state.get(k) != v[1]]
    gone = [k for k in state if k not in snap] if full else []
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
        if full:      # the cloud must hold exactly what this database holds, sales and orders included
            seen = set(gone)
            for tbl in TABLES:
                ids = _cloud_ids(base, cfg["key"], tok, tbl)
                if ids is None:
                    continue                     # could not read the cloud: change nothing there
                for cid in ids:
                    k = (tbl, cid)
                    if k not in snap and k not in seen:
                        seen.add(k)
                        gone.append(k)
            STATUS["pending"] = len(todo) + len(gone)
        by_tbl = {}
        for t, n in gone:
            by_tbl.setdefault(t, []).append(n)
        for t, ids in by_tbl.items():
            for i in range(0, len(ids), 100):        # one request per hundred rows, not one per row
                part = ids[i:i + 100]
                _req("DELETE", base + "records?tbl=eq.%s&id=in.(%s)" % (t, ",".join(str(x) for x in part)),
                     cfg["key"], tok, extra={"Prefer": "return=minimal"})
                with lock, connf() as c:
                    c.executemany("DELETE FROM sync_state WHERE tbl=? AND id=?", [(t, n) for n in part])
                STATUS["pending"] -= len(part)
        patch = {"last_sync": _iso(), "app_version": version, "note": "ok"}  # only columns the existing table already has
        if full:
            patch["last_backup"] = patch["last_sync"]
        _req("PATCH", base + "sync_status?id=eq.1", cfg["key"], tok, patch, {"Prefer": "return=minimal"})
        with lock, connf() as c:
            for tbl, mx in top.items():
                c.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", ("sync_wm_" + tbl, str(mx)))
        STATUS.update(online=True, auth_error=False, last_ok=_now(), last_error=None, pending=0)
        if full:
            STATUS["last_backup"] = STATUS["last_ok"]
            _LAST_FULL[0] = time.time()
        return True
    except Exception as e:  # offline or rejected: keep the queue, retry later
        _tok["t"] = None
        STATUS.update(online=False, auth_error=str(e).startswith("AUTH "), last_error=str(e)[:200])
        return False


# ---------- database snapshots ----------
def _prune_local(bdir):
    files = sorted(f for f in os.listdir(bdir) if f.startswith("cafe-") and f.endswith(".db"))
    for f in files[:-KEEP_SNAPSHOTS]:
        try:
            os.remove(os.path.join(bdir, f))
        except OSError:
            pass
    return [f for f in sorted(os.listdir(bdir)) if f.startswith("cafe-") and f.endswith(".db")]


def _upload_snapshot(cfg, path, name):
    tok = _login(cfg)
    data = open(path, "rb").read()
    _req("POST", "%s/storage/v1/object/%s/%s" % (cfg["url"], BUCKET, name), cfg["key"], tok, raw=data,
         extra={"x-upsert": "true", "Content-Type": "application/octet-stream"})
    _req("POST", cfg["url"] + "/rest/v1/backups", cfg["key"], tok,
         [{"name": name, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(),
           "device": _device_name(cfg), "created_at": _iso()}],
         {"Prefer": "return=minimal,resolution=merge-duplicates"})
    # keep the newest KEEP_SNAPSHOTS in the cloud too
    try:
        old = _req("GET", cfg["url"] + "/rest/v1/backups?select=name&order=created_at.desc&offset=%d" % KEEP_SNAPSHOTS, cfg["key"], tok) or []
        for row in old:
            n = row.get("name")
            if not n:
                continue
            try:
                _req("DELETE", "%s/storage/v1/object/%s/%s" % (cfg["url"], BUCKET, n), cfg["key"], tok, extra={"Prefer": "return=minimal"})
            except RuntimeError:
                pass
            _req("DELETE", cfg["url"] + "/rest/v1/backups?name=eq." + n, cfg["key"], tok, extra={"Prefer": "return=minimal"})
    except RuntimeError:
        pass  # pruning is housekeeping, never a reason to call the snapshot failed


def _explain(e):
    s = str(e)
    if "HTTP 404" in s:
        return "no_bucket_or_table"
    if "HTTP 400" in s and "Bucket" in s:
        return "no_bucket_or_table"
    return s[:200]


def snapshot_now(reason="manual"):
    """Copy cafe.db in the background. Never blocks a sale, a receipt or a request."""
    if not _CTX["connf"]:
        return
    threading.Thread(target=_snapshot, args=(reason,), daemon=True).start()


def _snapshot(reason):
    d = _CTX["dir"]
    if not d:
        return
    bdir = _CTX.get("bdir") or os.path.join(d, "backups")  # the owner's hidden backup folder
    try:
        os.makedirs(bdir, exist_ok=True)
    except OSError:
        return
    name = "cafe-%s-%03d.db" % (datetime.now().strftime("%Y%m%d-%H%M%S"), int(time.time() * 1000) % 1000)
    path = os.path.join(bdir, name)
    try:
        with _CTX["lock"]:
            src = _CTX["connf"]()
            try:
                dst = _CTX["connf"](path + ".part")  # same driver and key as the live database
                src.backup(dst)
                dst.close()
            finally:
                src.close()
        os.replace(path + ".part", path)
    except Exception as e:
        STATUS["snapshot_error"] = str(e)[:200]
        return
    STATUS["snapshots"] = len(_prune_local(bdir))
    STATUS["last_snapshot"] = _now()
    STATUS["snapshot_error"] = None
    cfg = _read_cfg()
    if not cfg or not STATUS["configured"]:
        STATUS["snapshot_remote"] = False
        return
    try:
        _upload_snapshot(cfg, path, name)
        STATUS["snapshot_remote"] = True
        STATUS["last_backup"] = _now()
        _set_setting("sync_last_backup", str(time.time()))
    except Exception as e:
        STATUS["snapshot_remote"] = False
        STATUS["snapshot_error"] = _explain(e)


def _daily_snapshot_due():
    lb = STATUS.get("last_snapshot")
    if not lb:
        return True
    try:
        return (datetime.now() - datetime.strptime(lb, "%Y-%m-%d %H:%M:%S")).total_seconds() > 86400
    except ValueError:
        return True


# ---------- the background thread ----------
def touch():
    """Called after every database write. Marks the data dirty and wakes the thread."""
    _SIG["v"] += 1
    STATUS["dirty"] = _SIG["v"] - _SEEN[0]
    _wake.set()


def poke():
    """Force a pass now (settings changed, manual button)."""
    _tok["t"] = None
    touch()


def _loop():
    backoff_i = 0
    while True:
        wait = SYNC_EVERY
        try:
            cfg = _read_cfg()
            ready = _ready(cfg)
            STATUS["configured"] = ready
            if not ready:
                wait = 60
            else:
                offline = STATUS["online"] is False
                reconnect = offline and probe(cfg)
                full_due = time.time() - _LAST_FULL[0] > FULL_EVERY
                due = reconnect or full_due or _SIG["v"] != _SEEN[0] or STATUS["pending"] > 0 or STATUS["online"] is None
                if due:
                    ok = sync_once(_CTX["connf"], _CTX["lock"], _CTX["version"], full=(reconnect or full_due))
                    if ok:
                        backoff_i = 0
                        _SEEN[0] = _SIG["v"]
                        STATUS["dirty"] = 0
                        if reconnect:
                            snapshot_now("reconnect")
                        elif _daily_snapshot_due():
                            snapshot_now("daily")
                    else:
                        wait = BACKOFF[min(backoff_i, len(BACKOFF) - 1)] * (1 + random.random() * 0.25)
                        backoff_i += 1
                elif offline:
                    wait = OFFLINE_PROBE
        except Exception as e:
            STATUS["last_error"] = str(e)[:200]
            wait = BACKOFF[min(backoff_i, len(BACKOFF) - 1)]
            backoff_i += 1
        if _wake.wait(wait):
            time.sleep(2)  # a burst of writes becomes one push
        _wake.clear()


def start(connf, lock, version="1", data_dir=None, backup_dir=None, machine=""):
    _CTX.update(connf=connf, lock=lock, version=version, dir=data_dir, bdir=backup_dir,
                machine=machine or "")
    if _CTX.get("running"):        # a second call (a first-run activation, a renewal) must not add a loop
        return
    _CTX["running"] = True
    threading.Thread(target=_loop, daemon=True).start()
