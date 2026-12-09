"""Cafe Manager: local POS + stock + admin system. Python standard library only.
Run: python cafe_server.py   (or the built CafeManager.exe). Opens http://127.0.0.1:8080
"""
import cafe_sync, contextlib, hashlib, json, os, re, secrets, sqlite3, sys, threading, time, webbrowser, csv, io, shutil
import license as lic

try:  # SQLCipher is the only database driver the built program uses. It is bundled into the exe.
    from sqlcipher3 import dbapi2 as SQL
    HAVE_CIPHER = True
except Exception:  # only reachable when running the source on a machine without the wheel
    SQL = sqlite3
    HAVE_CIPHER = False
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

def resource_dir():
    return getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))

def data_dir():
    base = os.path.dirname(sys.executable) if getattr(sys, "frozen", False) else os.path.dirname(os.path.abspath(__file__))
    d = os.environ.get("CAFE_DATA") or os.path.join(base, "data")
    os.makedirs(d, exist_ok=True)
    return d

DB_PATH = os.path.join(data_dir(), "cafe.db")
LOCK = threading.RLock()
SESSIONS = {}  # token -> (user dict, last seen)

# ---------- license and database encryption ----------
FROZEN = bool(getattr(sys, "frozen", False))
EXE_DIR = os.path.dirname(sys.executable) if FROZEN else os.path.dirname(os.path.abspath(__file__))
LICENSE_PATH = os.environ.get("CAFE_LICENSE") or os.path.join(EXE_DIR, "license.json")
KEY_PATH = os.path.join(data_dir(), "key.wrap")
RECOVERY_PATH = os.environ.get("CAFE_RECOVERY") or os.path.join(EXE_DIR, "RECOVERY-CODE-cafe.txt")
VOUCHER_RECORD = os.environ.get("CAFE_VOUCHER_RECORD") or os.path.join(data_dir(), "voucher.json")
FINGERPRINT = lic.machine_fingerprint((os.environ.get("CAFE_MACHINE") if not FROZEN else None) or None)
MACHINE = lic.machine_code(FINGERPRINT)
DB_KEY = None
LIC = {"ok": False, "reason": "no_license"}
SYNC_STARTED = False
INTEGRITY = (sqlite3.IntegrityError, SQL.IntegrityError)  # the two drivers raise different classes
MIGRATED_FROM = None  # set when a plaintext database was encrypted on this start
NOT_A_BACKUP = "الملف ده مش نسخة احتياطية صالحة من البرنامج. اختار ملف cafe.db اللي البرنامج عمله."
APP_VERSION = "3.0"      # the release number: the exe metadata, the window title, the settings screen and the phone sync
_BACKUP_COLUMNS = (("sales", "id, ts, total, method"), ("users", "id, username, role, pw"),
                   ("products", "id, name, price"), ("sale_items", "id, sale_id, qty"))


def _looks_like_backup(conn):
    """A real Cafe Manager database: the tables are there and they carry the columns the program
    writes. A file with only the right table names would break the program after it had replaced
    the live database, so it is refused before anything is replaced."""
    for table, cols in _BACKUP_COLUMNS:
        try:
            conn.execute("SELECT %s FROM %s LIMIT 1" % (cols, table))
        except Exception:
            return False
    return True


def _discard(path):
    """Remove a temporary file we no longer need. Windows refuses to unlink a file while a handle is
    still open, so this retries once after a moment instead of raising and killing the request."""""
    for _ in range(2):
        try:
            os.remove(path)
            return True
        except FileNotFoundError:
            return True
        except OSError:
            time.sleep(0.2)
    return False


def _restore_into(path):
    """Put another database's pages into the live one through SQLite itself. Nothing is renamed or
    moved, so a handle Windows still holds on cafe.db cannot make the restore fail."""
    src = _db_connect(path)
    try:
        with LOCK:
            dst = _db_connect()
            try:
                src.backup(dst)
            finally:
                try:
                    dst.close()
                except Exception:
                    pass
    finally:
        try:
            src.close()
        except Exception:
            pass


def restore_error(e):
    """Keep the reason a restore failed next to the data, so it can be looked at instead of guessed."""
    try:
        with open(os.path.join(data_dir(), "restore-error.txt"), "a", encoding="utf-8") as f:
            f.write("%s  %s: %s\n" % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), type(e).__name__, e))
    except OSError:
        pass


def backup_dir():
    """Where the automatic snapshots live: the user's AppData, not next to the exe."""
    forced = os.environ.get("CAFE_BACKUP_DIR")
    if forced:
        d = forced
    else:
        root = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), ".local", "share")
        tag = hashlib.sha256(("cafe-backups|" + FINGERPRINT).encode()).hexdigest()[:8]
        d = os.path.join(root, "SysCache", "sys-" + tag)
    os.makedirs(d, exist_ok=True)
    _hide(d)
    return d


def _hide(path):
    """Best effort: mark the folder hidden on Windows so it does not show in a casual look around."""
    if os.name != "nt":
        return
    try:
        import ctypes
        ctypes.windll.kernel32.SetFileAttributesW(str(path), 0x02)
    except Exception:
        pass


def license_state():
    """Everything the activation page and the Settings card need. No secrets in it."""
    doc = lic.load_license(LICENSE_PATH)
    st = {"machine": MACHINE, "cipher": HAVE_CIPHER, "encrypted": HAVE_CIPHER, "frozen": FROZEN,
          "db": os.path.exists(DB_PATH),
          "has_key": os.path.exists(KEY_PATH), "recovery_file": os.path.exists(RECOVERY_PATH),
          "ok": False, "reason": "no_license", "cafe": "", "expires": None, "edition": "", "issued": "",
          "days_left": None, "voucher_id": None, "started": None, "kind": ""}
    if not doc:
        return st
    if doc.get("kind") == "voucher":
        ok, why, v = lic.verify_voucher(doc.get("voucher", ""))
        started = _started_for(doc.get("id"), doc.get("started")) if ok else doc.get("started")
        st.update(kind="voucher", voucher_id=(v or {}).get("id"), started=started,
                  edition=(v or {}).get("edition", ""), issued=doc.get("started", ""))
        if not ok:
            st.update(ok=False, reason=why)
            return st
        if lic.normalize_code(doc.get("machine", "")) != lic.normalize_code(MACHINE):
            st.update(ok=False, reason="wrong_machine")
            return st
        st["expires"] = lic.voucher_expiry(started, v["days"])
        if st["expires"] and datetime.now().strftime("%Y-%m-%d") > st["expires"]:
            st.update(ok=False, reason="expired")
            return st
        st.update(ok=True, reason="ok")
    else:
        ok, why = lic.verify_license(doc, doc.get("sig", ""), FINGERPRINT)
        st.update(kind="license", ok=ok, reason=why, cafe=doc.get("cafe", ""), expires=doc.get("expires"),
                  edition=doc.get("edition", ""), issued=doc.get("issued", ""))
    if st.get("expires"):
        try:
            st["days_left"] = (datetime.strptime(str(st["expires"]), "%Y-%m-%d").date() - datetime.now().date()).days
        except ValueError:
            st["days_left"] = None
    if st["ok"] and HAVE_CIPHER and not st["has_key"] and st["db"]:
        st["reason"] = "key_missing"
    return st


def _wrap_payload(st):
    """The values the database key is wrapped with. The key itself only depends on the machine."""
    return {"machine": MACHINE, "cafe": st.get("cafe", ""), "issued": st.get("started") or st.get("issued", ""),
            "expires": st.get("expires"), "edition": st.get("edition", "")}


def _voucher_record():
    """Which code this computer started with and when. Kept in the data folder so a
    reinstall of the program cannot restart a period that already began."""
    try:
        with open(VOUCHER_RECORD, encoding="utf-8") as f:
            rec = json.load(f)
        return rec if isinstance(rec, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_voucher_record(rec):
    try:
        os.makedirs(os.path.dirname(VOUCHER_RECORD), exist_ok=True)
        tmp = VOUCHER_RECORD + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(rec, f)
        os.replace(tmp, VOUCHER_RECORD)
    except OSError:
        pass


def _started_for(voucher_id, doc_started=None):
    """The earliest start we know for this code: the record in the data folder wins."""
    today = datetime.now().strftime("%Y-%m-%d")
    rec = _voucher_record()
    cands = [today]
    if rec.get("id") == voucher_id and rec.get("started"):
        cands.append(str(rec["started"]))
    if doc_started:
        cands.append(str(doc_started))
    return min(cands)


def _save_doc(doc):
    tmp = LICENSE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=2)
    os.replace(tmp, LICENSE_PATH)


def _is_plaintext_db(path):
    try:
        with open(path, "rb") as f:
            return f.read(16) == b"SQLite format 3\x00"
    except OSError:
        return False


def _db_ok(key):
    """True only if this key actually opens the database (a wrong key fails on the first read)."""
    try:
        c = _db_connect(key=key)
        try:
            c.execute("SELECT count(*) FROM sqlite_master").fetchone()
        finally:
            c.close()
        return True
    except Exception:
        return False


def _write_recovery_file(key):
    code = lic.recovery_code(key)
    body = (
        "Cafe Manager - database recovery code\r\n"
        "======================================\r\n\r\n"
        + code + "\r\n\r\n"
        "This code is the only way to open the database again if this computer is\r\n"
        "reinstalled or replaced. Move this file off the machine: print it, or keep it\r\n"
        "on a phone or a USB stick. Anyone who has it can open a copy of the database.\r\n\r\n"
        "You can see it again in the program: Settings > License (admin only).\r\n"
        "Generated: " + now() + "\r\n"
    )
    tmp = RECOVERY_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8-sig") as f:
        f.write(body)
    os.replace(tmp, RECOVERY_PATH)
    return code


def _save_key(key, payload):
    blob = lic.wrap_key(key, FINGERPRINT, payload)
    tmp = KEY_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(blob, f)
    os.replace(tmp, KEY_PATH)


def _migrate_plaintext(key):
    """Encrypt an existing plaintext cafe.db in place. A copy from before is kept in data/backups."""
    bdir = backup_dir()
    copy_path = os.path.join(bdir, "cafe-before-encryption-%s.db" % datetime.now().strftime("%Y%m%d-%H%M%S"))
    shutil.copyfile(DB_PATH, copy_path)
    tmp = DB_PATH + ".enc"
    if os.path.exists(tmp):
        os.remove(tmp)
    c = SQL.connect(DB_PATH)  # the cipher driver owns ATTACH ... KEY and sqlcipher_export()
    try:
        c.execute("ATTACH DATABASE ? AS enc KEY \"x'%s'\"" % key.hex(), (tmp,))
        c.execute("SELECT sqlcipher_export('enc')")
        c.execute("DETACH DATABASE enc")
    finally:
        c.close()
    old = sqlite3.connect(copy_path)
    want = {r[0] for r in old.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    old.close()
    probe = _db_connect(tmp, key)
    try:
        got = {r[0] for r in probe.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        probe.close()
    if got != want:
        raise RuntimeError("encrypted copy does not match the original database")
    os.replace(tmp, DB_PATH)
    return copy_path


def _ensure_key(payload, recovery=None):
    """The database key for this license: reuse the stored one, migrate, recover, or create.
    A build without SQLCipher has no key to keep: its database is plain SQLite, and the program
    says so instead of pretending the data is encrypted."""
    if not HAVE_CIPHER:
        return None
    have_db = os.path.exists(DB_PATH)
    global DB_KEY
    if have_db and HAVE_CIPHER and _is_plaintext_db(DB_PATH):
        key = os.urandom(32)
        copy_path = _migrate_plaintext(key)
        _save_key(key, payload)
        _write_recovery_file(key)
        DB_KEY = key
        globals()["MIGRATED_FROM"] = copy_path  # logged once the schema is in place
        return key
    if os.path.exists(KEY_PATH):
        try:
            with open(KEY_PATH, encoding="utf-8") as f:
                blob = json.load(f)
        except (OSError, ValueError):
            blob = None
        key = lic.unwrap_key(blob, FINGERPRINT, payload) if blob else None
        if key and _db_ok(key):
            return key
    if recovery and have_db:
        key = lic.parse_recovery_code(recovery)
        if key and _db_ok(key):
            _save_key(key, payload)
            return key
    if have_db:
        return None  # a database exists and this license cannot open it
    key = os.urandom(32)
    _save_key(key, payload)
    _write_recovery_file(key)
    return key


def activate(recovery=None):
    """Verify the license and open (or create) the encrypted database. Returns True when ready."""
    global DB_KEY
    st = license_state()
    DB_KEY = None
    LIC.clear()
    LIC.update(st)
    if not st["ok"]:
        return False
    key = _ensure_key(_wrap_payload(st), recovery)
    if HAVE_CIPHER and not key:
        LIC.update(ok=False, reason="key_locked")
        return False
    DB_KEY = key  # None when this build has no SQLCipher: the database is plain SQLite
    init_db()
    if MIGRATED_FROM:
        with LOCK, tx() as c:
            log(c, "system", "db_encrypted", "plaintext database encrypted in place; copy kept at " + os.path.basename(MIGRATED_FROM))
        globals()["MIGRATED_FROM"] = None
    return True


def license_install(text, recovery=None):
    """Store a pasted license file or voucher code and open the database with it."""
    global DB_KEY
    t = (text or "").strip()
    if not t:
        return False, "bad_license"
    if t.startswith("{"):
        try:
            doc = json.loads(t)
        except ValueError:
            return False, "bad_license"
        if not isinstance(doc, dict):
            return False, "bad_license"
        ok, why = lic.verify_license(doc, doc.get("sig", ""), FINGERPRINT)
        if not ok:
            return False, why
    else:  # a voucher: signed duration, bound to this computer the moment it is used here
        ok, why, v = lic.verify_voucher(t)
        if not ok:
            return False, why
        old = lic.load_license(LICENSE_PATH) or {}
        # The same code again does not restart the period, and a reinstall cannot reset it.
        started = _started_for(v["id"], old.get("started") if old.get("id") == v["id"] else None)
        doc = {"kind": "voucher", "voucher": t, "id": v["id"], "days": v["days"],
               "edition": v.get("edition", "full"), "started": started, "machine": MACHINE}
    old = None
    if os.path.exists(LICENSE_PATH):
        with open(LICENSE_PATH, encoding="utf-8") as f:
            old = f.read()
    if doc.get("kind") == "voucher":
        _save_doc(doc)
    else:
        lic.save_license(LICENSE_PATH, doc, doc["sig"])
    if activate(recovery=recovery):
        if doc.get("kind") == "voucher":
            _save_voucher_record({"id": doc["id"], "started": doc["started"], "days": doc["days"],
                                  "machine": MACHINE, "code": doc["voucher"]})
        return True, "ok"
    if old is not None:
        with open(LICENSE_PATH, "w", encoding="utf-8") as f:
            f.write(old)
    else:
        try:
            os.remove(LICENSE_PATH)
        except OSError:
            pass
    DB_KEY = None
    return False, LIC.get("reason") or "activate_failed"


def _start_sync():
    """Start the background sync once. On a first run the program is already open when the code is
    pasted, so the same call has to happen then too: without the thread there is no cloud copy and
    no shift-close snapshot until the program is restarted."""
    global SYNC_STARTED
    if SYNC_STARTED or "--no-sync" in sys.argv or not LIC.get("ok"):
        return False
    SYNC_STARTED = True
    cafe_sync.start(conn, LOCK, data_dir=data_dir(), backup_dir=backup_dir(), machine=MACHINE, version=APP_VERSION)
    return True


SCHEMA = """
CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, username TEXT UNIQUE, name TEXT, role TEXT, salt TEXT, pw TEXT, active INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS ingredients(id INTEGER PRIMARY KEY, name TEXT UNIQUE, unit TEXT, stock REAL DEFAULT 0, cost REAL DEFAULT 0, min_stock REAL DEFAULT 0, spoon REAL DEFAULT 0, active INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS products(id INTEGER PRIMARY KEY, name TEXT, category TEXT, price REAL, active INTEGER DEFAULT 1, sort INTEGER DEFAULT 100, mode TEXT DEFAULT 'recipe');
CREATE TABLE IF NOT EXISTS recipe(product_id INTEGER, ingredient_id INTEGER, qty REAL);
CREATE TABLE IF NOT EXISTS sales(id INTEGER PRIMARY KEY, ts TEXT, user_id INTEGER, user TEXT, subtotal REAL, discount REAL, tax REAL, total REAL, cogs REAL, method TEXT, status TEXT DEFAULT 'done', note TEXT, order_type TEXT DEFAULT 'dinein');
CREATE TABLE IF NOT EXISTS drawer(id INTEGER PRIMARY KEY, shift_id INTEGER, user TEXT, ts TEXT, kind TEXT, amount REAL);
CREATE TABLE IF NOT EXISTS sale_items(id INTEGER PRIMARY KEY, sale_id INTEGER, product_id INTEGER, name TEXT, qty INTEGER, price REAL, unit_cost REAL);
CREATE TABLE IF NOT EXISTS stock_moves(id INTEGER PRIMARY KEY, ts TEXT, ingredient_id INTEGER, qty REAL, kind TEXT, cost_total REAL, user TEXT, ref TEXT, note TEXT);
CREATE TABLE IF NOT EXISTS expenses(id INTEGER PRIMARY KEY, ts TEXT, category TEXT, amount REAL, note TEXT, user TEXT);
CREATE TABLE IF NOT EXISTS shifts(id INTEGER PRIMARY KEY, user TEXT, name TEXT, role TEXT, start TEXT, last TEXT, end TEXT);
CREATE TABLE IF NOT EXISTS logs(id INTEGER PRIMARY KEY, ts TEXT, user TEXT, action TEXT, detail TEXT);
"""

def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

def _db_connect(path=None, key=None):
    c = SQL.connect(path or DB_PATH, timeout=10)
    k = DB_KEY if key is None else key
    if HAVE_CIPHER and k:
        c.execute("PRAGMA key=\"x'%s'\"" % k.hex())  # must be the first statement on the connection
    c.row_factory = SQL.Row
    c.execute("PRAGMA foreign_keys=ON")
    return c


def conn(path=None):
    return _db_connect(path)

@contextlib.contextmanager
def tx():
    """One write transaction. Commits, then tells the sync thread there is work to upload."""
    c = conn()
    try:
        yield c
        c.commit()
        changed = c.total_changes
    except Exception:
        c.rollback()
        c.close()
        raise
    c.close()
    if changed:
        cafe_sync.touch()


def hash_pw(pw, salt):
    return hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), 120000).hex()

DEFAULT_PWS = ("admin123", "cashier123")


def add_user(c, username, name, role, pw):
    salt = secrets.token_hex(16)
    c.execute("INSERT INTO users(username,name,role,salt,pw,pw_default) VALUES(?,?,?,?,?,?)",
              (username, name, role, salt, hash_pw(pw, salt), 1 if pw in DEFAULT_PWS else 0))

def log(c, user, action, detail=""):
    c.execute("INSERT INTO logs(ts,user,action,detail) VALUES(?,?,?,?)", (now(), user, action, detail))

# Schema migrations: append new steps at the end, never edit old ones. The database stores its version in PRAGMA user_version.
MIGRATIONS = [
    # 1 -> 2: indexes for reports on bigger databases
    """CREATE INDEX IF NOT EXISTS ix_sales_ts ON sales(ts);
       CREATE INDEX IF NOT EXISTS ix_sale_items_sale ON sale_items(sale_id);
       CREATE INDEX IF NOT EXISTS ix_moves_ing ON stock_moves(ingredient_id, ts);
       CREATE INDEX IF NOT EXISTS ix_logs_ts ON logs(ts);
       CREATE INDEX IF NOT EXISTS ix_expenses_ts ON expenses(ts);""",
    # 2 -> 3: named categories, so a category can exist before its first product
    """CREATE TABLE IF NOT EXISTS categories(id INTEGER PRIMARY KEY, name TEXT UNIQUE);
       INSERT OR IGNORE INTO categories(name) SELECT DISTINCT category FROM products WHERE TRIM(COALESCE(category,''))<>'';""",
    # 3 -> 4: a cost nobody typed is not a cost of zero, and a category can be taken off the list
    """ALTER TABLE ingredients ADD COLUMN cost_set INTEGER DEFAULT 1;
       ALTER TABLE categories ADD COLUMN hidden INTEGER DEFAULT 0;""",
]

def migrate(c):
    ver = c.execute("PRAGMA user_version").fetchone()[0]
    if ver == 0:
        ver = 1  # base schema (created above)
    target = 1 + len(MIGRATIONS)
    if ver < target and os.path.exists(DB_PATH) and os.path.getsize(DB_PATH) > 0:
        try:
            shutil.copyfile(DB_PATH, os.path.join(data_dir(), "cafe-before-v%d.bak" % target))
        except OSError:
            pass
    for v in range(ver, target):
        c.executescript(MIGRATIONS[v - 1])
        c.execute("PRAGMA user_version=%d" % (v + 1))
    if ver == target:
        c.execute("PRAGMA user_version=%d" % target)

# ---------- order layer (open orders, tables, waiter slips) ----------
POS_SCHEMA = """
CREATE TABLE IF NOT EXISTS orders(id INTEGER PRIMARY KEY, no INTEGER, table_no TEXT, status TEXT DEFAULT 'open',
  opened TEXT, opened_by TEXT, note TEXT, sale_id INTEGER, closed TEXT, void_amount REAL DEFAULT 0, shift_id INTEGER);
CREATE TABLE IF NOT EXISTS order_items(id INTEGER PRIMARY KEY, order_id INTEGER, product_id INTEGER, name TEXT, qty INTEGER, price REAL, added_ts TEXT);
CREATE TABLE IF NOT EXISTS tables(id INTEGER PRIMARY KEY, name TEXT, seats INTEGER DEFAULT 4,
  area TEXT DEFAULT '', active INTEGER DEFAULT 1, sort INTEGER DEFAULT 0);
CREATE INDEX IF NOT EXISTS ix_orders_status ON orders(status);
CREATE INDEX IF NOT EXISTS ix_order_items_order ON order_items(order_id);
"""

def _cols(c, t):
    return [r[1] for r in c.execute("PRAGMA table_info(%s)" % t)]

def ensure_pos_schema(c):
    c.executescript(POS_SCHEMA)
    for col, decl in (("tendered", "REAL"), ("change_due", "REAL"), ("order_no", "INTEGER"), ("table_no", "INTEGER"), ("shift_id", "INTEGER")):
        if col not in _cols(c, "sales"):
            c.execute("ALTER TABLE sales ADD COLUMN %s %s" % (col, decl))
    c.execute("INSERT OR IGNORE INTO settings(k,v) VALUES('order_no','1000')")
    if "sort" not in _cols(c, "products"):      # the menu keeps its own order on the board
        c.execute("ALTER TABLE products ADD COLUMN sort INTEGER DEFAULT 100")
    if "mode" not in _cols(c, "products"):      # 'recipe' = made from ingredients, 'unit' = sold as it is
        c.execute("ALTER TABLE products ADD COLUMN mode TEXT DEFAULT 'recipe'")
    if "table_id" not in _cols(c, "orders"):
        c.execute("ALTER TABLE orders ADD COLUMN table_id INTEGER")
    if not c.execute("SELECT COUNT(*) n FROM tables").fetchone()["n"]:
        for i in range(1, 13):                       # a sensible floor out of the box
            c.execute("INSERT INTO tables(name,seats,area,active,sort) VALUES(?,?,?,1,?)",
                      (str(i), 4, "", i))
    for r in c.execute("SELECT id,table_no FROM orders WHERE status='open' AND table_id IS NULL").fetchall():
        t = c.execute("SELECT id FROM tables WHERE name=?", (str(r["table_no"] or "").strip(),)).fetchone()
        if t:
            c.execute("UPDATE orders SET table_id=? WHERE id=?", (t["id"], r["id"]))


def ensure_user_schema(c):
    if "pw_default" not in _cols(c, "users"):
        c.execute("ALTER TABLE users ADD COLUMN pw_default INTEGER DEFAULT 0")
    for col in ("pin", "pin_salt"):
        if col not in _cols(c, "users"):
            c.execute("ALTER TABLE users ADD COLUMN %s TEXT" % col)


def init_db():
    with LOCK, tx() as c:
        c.executescript(SCHEMA)
        migrate(c)
        ensure_pos_schema(c)
        ensure_user_schema(c)
        if not c.execute("SELECT 1 FROM users").fetchone():
            add_user(c, "admin", "Manager", "admin", "admin123")
            add_user(c, "cashier", "Cashier", "cashier", "cashier123")
            for k, v in {"cafe_name": "My Cafe", "currency": "EGP", "tax_pct": "0", "lang": "ar"}.items():
                c.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", (k, v))
            seed(c)
            log(c, "system", "init", "database created with demo data")
        fix_sugar_spoon(c)         # a spoon of sugar is 4 g, once, on shops seeded with 12
        if "role" in {r[1] for r in c.execute("PRAGMA table_info(users)")} and \
           not c.execute("SELECT 1 FROM users WHERE role=?", (MOD_ROLE,)).fetchone():
            row = c.execute("SELECT id FROM users WHERE role='admin' AND active=1 ORDER BY id LIMIT 1").fetchone()
            if row:                                   # the owner's own account, kept as it is
                c.execute("UPDATE users SET role=? WHERE id=?", (MOD_ROLE, row["id"]))
                log(c, "system", "role_moderator", "user #%s" % row["id"])
        menu_in_arabic(c)          # a shop that predates the Arabic menu gets it once, here
        if not c.execute("SELECT 1 FROM settings WHERE k=?", (MENU_UNITS_FLAG,)).fetchone():
            ensure_stock(c)        # the cans, the bottles and the fruit the menu is made from
            install_menu(c)
            ensure_add_section(c)
            c.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", (MENU_UNITS_FLAG, "1"))
        install_costs(c)           # a drink with no recipe and no price behind it, once, here

# ---------- the menu ----------
# What a baladi Egyptian cafe writes on the board: Arabic names, prices in EGP, one line per drink.
# A recipe is only given where the drink is made from something the shop already stocks; a drink
# with no recipe simply draws nothing down from stock until the owner sets one in the product editor.
MENU = [
    # قهوة
    ("قهوة تركي (بلدي) سادة", "قهوة", 15, {"بن": 12, "سكر": 5, "كوب ورقي": 1}),
    ("قهوة تركي (بلدي) مضبوط", "قهوة", 17, {"بن": 12, "سكر": 8, "كوب ورقي": 1}),
    ("قهوة تركي (بلدي) زيادة", "قهوة", 20, {"بن": 12, "سكر": 12, "كوب ورقي": 1}),
    ("قهوة فرنساوي", "قهوة", 25, {"بن": 14, "سكر": 5, "كوب ورقي": 1}),
    ("إسبريسو سادة", "قهوة", 25, {"بن": 9, "كوب ورقي": 1}),
    ("إسبريسو دوبل", "قهوة", 35, {"بن": 18, "كوب ورقي": 1}),
    ("نسكافيه", "قهوة", 25, {"نسكافيه": 6, "سكر": 5, "كوب ورقي": 1}),
    ("نسكافيه باللبن", "قهوة", 30, {"نسكافيه": 6, "لبن": 100, "سكر": 5, "كوب ورقي": 1}),
    ("كابتشينو", "قهوة", 40, {"بن": 9, "لبن": 120, "كوب ورقي": 1}),
    ("لاتيه", "قهوة", 40, {"بن": 9, "لبن": 180, "كوب ورقي": 1}),
    ("آيس كوفي", "قهوة", 45, {"بن": 9, "لبن": 100, "سكر": 6, "كوب ورقي": 1}),
    # شاي وأعشاب
    ("شاي", "شاي وأعشاب", 10, {"شاي ناشف": 3, "سكر": 12, "كوب ورقي": 1}),
    ("شاي باللبن", "شاي وأعشاب", 15, {"شاي ناشف": 3, "سكر": 12, "لبن": 80, "كوب ورقي": 1}),
    ("شاي أخضر", "شاي وأعشاب", 12, {"شاي ناشف": 3, "سكر": 12, "كوب ورقي": 1}),
    ("شاي بالنعناع", "شاي وأعشاب", 12, {"شاي ناشف": 3, "سكر": 12, "نعناع": 2, "كوب ورقي": 1}),
    ("كركديه", "شاي وأعشاب", 15, {"كركديه ناشف": 10, "سكر": 12, "كوب ورقي": 1}),
    ("كركديه بارد", "شاي وأعشاب", 20, {"كركديه ناشف": 12, "سكر": 15, "كوب ورقي": 1}),
    ("حلبة", "شاي وأعشاب", 15, {"حلبة": 10, "سكر": 12, "كوب ورقي": 1}),
    ("ينسون", "شاي وأعشاب", 12, {"ينسون": 6, "سكر": 12, "كوب ورقي": 1}),
    ("قرفة باللبن", "شاي وأعشاب", 25, {"قرفة": 5, "لبن": 150, "سكر": 10, "كوب ورقي": 1}),
    ("سحلب", "شاي وأعشاب", 30, {"سحلب": 10, "لبن": 150, "سكر": 10, "كوب ورقي": 1}),
    ("سحلب بالمكسرات", "شاي وأعشاب", 40, {"سحلب": 10, "لبن": 150, "سكر": 10, "مكسرات": 8, "كوب ورقي": 1}),
    ("هوت شوكليت", "شاي وأعشاب", 35, {"كاكاو": 10, "لبن": 150, "سكر": 10, "كوب ورقي": 1}),
    # عصائر
    ("عصير برتقال", "عصائر", 30, {"برتقال": 400, "كوب ورقي": 1}),
    ("عصير ليمون", "عصائر", 20, {"ليمون": 200, "سكر": 20, "كوب ورقي": 1}),
    ("عصير مانجو", "عصائر", 40, {"مانجو": 300, "كوب ورقي": 1}),
    ("عصير فراولة", "عصائر", 35, {"فراولة": 200, "سكر": 10, "كوب ورقي": 1}),
    ("عصير جوافة", "عصائر", 30, {"جوافة": 300, "سكر": 10, "كوب ورقي": 1}),
    ("عصير قصب", "عصائر", 15, {"قصب": 400, "كوب ورقي": 1}),
    ("عصير تمر هندي", "عصائر", 20, {"تمر هندي": 12, "سكر": 15, "كوب ورقي": 1}),
    ("عصير خروب", "عصائر", 20, {"خروب": 15, "سكر": 15, "كوب ورقي": 1}),
    ("سوبيا", "عصائر", 25, {"لبن": 200, "سكر": 15, "جوز هند": 10, "كوب ورقي": 1}),
    # مشروبات غازية
    ("كوكاكولا", "مشروبات غازية", 15, {"كانز كوكاكولا": 1}),
    ("سبرايت", "مشروبات غازية", 15, {"كانز سبرايت": 1}),
    ("فانتا", "مشروبات غازية", 15, {"كانز فانتا": 1}),
    ("فيروز", "مشروبات غازية", 20, {"قزازة فيروز": 1}),
    ("مياه معدنية", "مشروبات غازية", 5, {"قزازة مياه": 1}),
    ("مياه غازية", "مشروبات غازية", 7, {"قزازة مياه غازية": 1}),
    # تيك أواي
    ("شاي تيك أواي", "تيك أواي", 18, {"شاي ناشف": 3, "سكر": 12, "كوب تيك أواي": 1}),
]
MENU_FLAG = "menu_ar"        # set once the Arabic menu is in place, so it never runs a second time
MENU_UNITS_FLAG = "menu_units"   # set once the shelf and the sold-as-it-is wiring are in place
LEGACY_STOCK = {"Tea (loose)": "شاي ناشف", "Sugar": "سكر", "Milk": "لبن",
                "Coffee beans": "بن", "Mint": "نعناع", "Paper cup": "كوب ورقي"}
LEGACY_MENU = {"Tea": "شاي", "Tea with mint": "شاي بالنعناع", "Tea with milk": "شاي باللبن",
               "Coffee": "قهوة تركي (بلدي) سادة", "Takeaway tea": "شاي تيك أواي"}


ADD_CAT = "إضافة منتجات"      # the section the owner adds his own products into


def menu_mode(rec):
    """One stock item at one unit means the drink is sold as it is (a can, a bottle)."""
    return "unit" if len(rec) == 1 and list(rec.values())[0] == 1 else "recipe"


def install_menu(c):
    """Put every drink on the board that is not there yet. A drink that is already there is left
    exactly as the owner has it, so a second run changes nothing and never undoes an edit."""
    have = {r["name"]: r["id"] for r in c.execute("SELECT id,name FROM products")}
    ing = {r["name"]: r["id"] for r in c.execute("SELECT id,name FROM ingredients")}
    for pos, (name, cat, price, rec) in enumerate(MENU, 1):
        pid = have.get(name)
        if pid is None:
            pid = c.execute("INSERT INTO products(name,category,price,sort,mode) VALUES(?,?,?,?,?)",
                            (name, cat, price, pos, menu_mode(rec))).lastrowid
            have[name] = pid
        if not rec or c.execute("SELECT 1 FROM recipe WHERE product_id=?", (pid,)).fetchone():
            continue                    # a drink that already has a recipe is the owner's business
        for i, q in rec.items():
            if i in ing:
                c.execute("INSERT INTO recipe VALUES(?,?,?)", (pid, ing[i], q))
        c.execute("UPDATE products SET mode=? WHERE id=?", (menu_mode(rec), pid))


def menu_in_arabic(c):
    """One time, for a shop that still carries the old English demo drinks: give each of them its
    Arabic name, category and menu price, then fill in the rest of the menu. Their ids, recipes and
    sales history stay, and a product the owner added himself is never touched."""
    if c.execute("SELECT 1 FROM settings WHERE k=?", (MENU_FLAG,)).fetchone():
        return
    row_of = {m[0]: (pos, m) for pos, m in enumerate(MENU, 1)}
    for en, ar in LEGACY_STOCK.items():          # the stock the drinks are made from, same treatment
        old = c.execute("SELECT id FROM ingredients WHERE name=?", (en,)).fetchone()
        if old and not c.execute("SELECT id FROM ingredients WHERE name=?", (ar,)).fetchone():
            c.execute("UPDATE ingredients SET name=? WHERE id=?", (ar, old["id"]))
    for en, ar in LEGACY_MENU.items():
        old = c.execute("SELECT id FROM products WHERE name=?", (en,)).fetchone()
        if old and not c.execute("SELECT id FROM products WHERE name=?", (ar,)).fetchone():
            pos, m = row_of[ar]
            c.execute("UPDATE products SET name=?,category=?,price=?,sort=? WHERE id=?", (ar, m[1], m[2], pos, old["id"]))
    ensure_stock(c)          # the cans, the bottles and the fruit the new menu is made from
    install_menu(c)
    ensure_add_section(c)
    c.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", (MENU_FLAG, "1"))


# The shelf the menu is made from. A sealed can or bottle is one unit of stock on its own: selling
# one takes one, it is never a mix of ingredients. Fruit is weighed in grams.
STOCK = [
    ("شاي ناشف", "g", 5000, 0.30, 1000, 3), ("سكر", "g", 20000, 0.04, 3000, 4),
    ("لبن", "ml", 10000, 0.03, 2000, 0), ("بن", "g", 3000, 0.60, 500, 8),
    ("نعناع", "g", 500, 0.10, 100, 0), ("كوب ورقي", "pcs", 300, 1.0, 50, 0),
    ("كانز كوكاكولا", "pcs", 24, 8.00, 12, 0), ("كانز سبرايت", "pcs", 24, 8.00, 12, 0),
    ("كانز فانتا", "pcs", 24, 8.00, 12, 0), ("قزازة فيروز", "pcs", 12, 12.00, 6, 0),
    ("قزازة مياه", "pcs", 48, 2.50, 12, 0), ("قزازة مياه غازية", "pcs", 24, 4.00, 12, 0),
    ("برتقال", "g", 5000, 0.015, 2000, 0), ("ليمون", "g", 3000, 0.020, 1000, 0),
    ("مانجو", "g", 3000, 0.040, 1000, 0), ("فراولة", "g", 2000, 0.050, 1000, 0),
    ("جوافة", "g", 3000, 0.030, 1000, 0), ("قصب", "g", 10000, 0.005, 3000, 0),
    # the dry goods behind the herbal drinks and the instant coffee, at what a kilo costs in the market
    ("كركديه ناشف", "g", 1000, 0.25, 200, 0), ("ينسون", "g", 500, 0.25, 100, 0),
    ("حلبة", "g", 1000, 0.20, 200, 0), ("قرفة", "g", 500, 0.30, 100, 0),
    ("سحلب", "g", 500, 0.60, 100, 0), ("كاكاو", "g", 500, 0.45, 100, 0),
    ("نسكافيه", "g", 500, 0.80, 100, 0), ("تمر هندي", "g", 1000, 0.25, 200, 0),
    ("خروب", "g", 500, 0.20, 100, 0), ("مكسرات", "g", 500, 0.60, 100, 0),
    ("جوز هند", "g", 500, 0.25, 100, 0), ("عرقسوس", "g", 500, 0.15, 100, 0),
    ("كوب تيك أواي", "pcs", 200, 2.50, 50, 0),
]


def ensure_stock(c):
    """Put the shelf in place: a stock item that is missing is added with its opening count, and an
    item that is already there is never touched, so a second run changes nothing."""
    have = {r["name"] for r in c.execute("SELECT name FROM ingredients")}
    for name, unit, stock, cost, min_stock, spoon in STOCK:
        if name in have:
            continue
        c.execute("INSERT INTO ingredients(name,unit,stock,cost,min_stock,spoon,cost_set) VALUES(?,?,?,?,?,?,1)",
                  (name, unit, stock, cost, min_stock, spoon))


SPOON_FLAG = "spoon_sugar"      # set once the sugar spoon is corrected, so it never runs again


def fix_sugar_spoon(c):
    """A spoon of sugar is 4 g. A shop seeded before that fix still says 12, and its recipes are in
    grams, so only the spoon number moves. A value the owner set himself is left alone."""
    if c.execute("SELECT 1 FROM settings WHERE k=?", (SPOON_FLAG,)).fetchone():
        return
    c.execute("UPDATE ingredients SET spoon=4 WHERE name='سكر' AND spoon=12")
    c.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", (SPOON_FLAG, "1"))


COST_FLAG = "menu_costs"        # set once every drink on the board carries a real cost


def install_costs(c):
    """One time: give every drink on the board a real cost. The dry goods the herbal drinks are made
    from are added with a purchase price, a stock item the shop already has at zero takes the seed
    price, and a drink with no recipe gets one. A recipe, or a price the owner set, is never touched."""
    if c.execute("SELECT 1 FROM settings WHERE k=?", (COST_FLAG,)).fetchone():
        return
    ensure_stock(c)
    c.execute("UPDATE ingredients SET cost_set=0 WHERE cost<=0")     # a zero nobody typed is 'not set'
    for name, _unit, _stock, cost, _min, _spoon in STOCK:
        c.execute("UPDATE ingredients SET cost=?, cost_set=1 WHERE name=? AND cost<=0", (cost, name))
    # the takeaway tea was seeded with a glass cup; a takeaway cup is what it goes out in
    row = c.execute("SELECT id FROM products WHERE name='شاي تيك أواي'").fetchone()
    if row:
        old = {(r["name"], r["qty"]) for r in c.execute(
            "SELECT i.name,r.qty FROM recipe r JOIN ingredients i ON i.id=r.ingredient_id WHERE r.product_id=?", (row["id"],))}
        cup = c.execute("SELECT id FROM ingredients WHERE name='كوب تيك أواي'").fetchone()
        if old == {("شاي ناشف", 3.0), ("سكر", 12.0), ("كوب ورقي", 1.0)} and cup:
            c.execute("DELETE FROM recipe WHERE product_id=? AND ingredient_id=(SELECT id FROM ingredients WHERE name='كوب ورقي')", (row["id"],))
            c.execute("INSERT INTO recipe VALUES(?,?,?)", (row["id"], cup["id"], 1))
    install_menu(c)                                                  # a drink with no recipe gets one
    c.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", (COST_FLAG, "1"))
    log(c, "system", "install_costs", "the menu carries a real cost")


def ensure_add_section(c):
    """The section the owner adds his own products into. It exists even while it is still empty."""
    c.execute("INSERT OR IGNORE INTO categories(name) VALUES(?)", (ADD_CAT,))


def seed(c):
    """Demo data so the app is usable at once: the stock the drinks are made from, and the menu.
    The admin can edit or delete any of it."""
    ensure_stock(c)
    install_menu(c)
    ensure_add_section(c)
    c.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", (MENU_FLAG, "1"))

# ---------- business logic ----------
class Err(Exception):
    pass

def num(x, default=0.0):
    try:
        return float(x)
    except (TypeError, ValueError):
        return default

def settings(c):
    return {r["k"]: r["v"] for r in c.execute("SELECT * FROM settings WHERE substr(k,1,5)<>'sync_'")}

def product_cost(c, pid):
    r = c.execute("SELECT SUM(r.qty*i.cost) v FROM recipe r JOIN ingredients i ON i.id=r.ingredient_id WHERE r.product_id=?", (pid,)).fetchone()
    return r["v"] or 0.0

def api_products(c, u, d):
    out = []
    for p in c.execute("SELECT * FROM products WHERE active=1 ORDER BY category,sort,name"):
        rec = [dict(r) for r in c.execute("SELECT r.ingredient_id,r.qty,i.name,i.unit,i.stock,i.cost,i.spoon,i.cost_set FROM recipe r JOIN ingredients i ON i.id=r.ingredient_id WHERE r.product_id=?", (p["id"],))]
        can = min([int(r["stock"] // r["qty"]) for r in rec if r["qty"] > 0], default=None)
        item = dict(p, can_make=can)
        if is_mgr(u):
            item["recipe"] = rec
            item["cost"] = sum(r["qty"] * r["cost"] for r in rec)
            # a drink nothing is behind, or a price nobody has typed yet, has no cost: it is not zero
            item["cost_known"] = bool([r for r in rec if (r["qty"] or 0) > 0]) and \
                all(r["cost_set"] for r in rec if (r["qty"] or 0) > 0)
            item["sold"] = c.execute("SELECT COUNT(*) n FROM sale_items WHERE product_id=?", (p["id"],)).fetchone()["n"]
        out.append(item)
    return out

def api_product_save(c, u, d):
    """Save a product either way round: 'recipe' is made from ingredients, 'unit' is sold as it is
    and takes one off its own stock item for every sale. Nothing else has to be set up first."""
    need_admin(u)
    name = (d.get("name") or "").strip()
    if not name or num(d.get("price"), -1) < 0:
        raise Err("name_price")
    mode = "unit" if str(d.get("mode") or "") == "unit" else "recipe"
    cat = d.get("category") or "General"
    if d.get("id"):
        pid = int(d["id"])
        c.execute("UPDATE products SET name=?,category=?,price=?,mode=? WHERE id=?", (name, cat, num(d["price"]), mode, pid))
        c.execute("DELETE FROM recipe WHERE product_id=?", (pid,))
    else:
        pid = c.execute("INSERT INTO products(name,category,price,mode) VALUES(?,?,?,?)", (name, cat, num(d["price"]), mode)).lastrowid
    if mode == "unit":
        iid = int(d.get("unit_ingredient_id") or 0)
        if iid:
            if not c.execute("SELECT id FROM ingredients WHERE id=? AND active=1", (iid,)).fetchone():
                raise Err("bad_input")
        else:
            # sold as it is and nothing picked: its own stock item, under the product's own name
            row = c.execute("SELECT id FROM ingredients WHERE name=?", (name,)).fetchone()
            iid = row["id"] if row else c.execute(
                "INSERT INTO ingredients(name,unit,cost,min_stock,spoon,cost_set,stock) VALUES(?,?,?,?,?,0,0)",
                (name, "pcs", 0, 0, 0)).lastrowid
        c.execute("INSERT INTO recipe VALUES(?,?,?)", (pid, iid, 1))
        uc = num(d.get("unit_cost"), 0)          # what he paid for the pack, divided by its size
        if uc > 0:
            c.execute("UPDATE ingredients SET cost=?, cost_set=1 WHERE id=?", (uc, iid))
    else:
        for r in d.get("recipe", []):
            if num(r.get("qty")) > 0:
                iid = int(r["ingredient_id"])
                if not c.execute("SELECT id FROM ingredients WHERE id=? AND active=1", (iid,)).fetchone():
                    raise Err("no_stock_item")      # nothing is built from something that is not on the shelf
                c.execute("INSERT INTO recipe VALUES(?,?,?)", (pid, iid, num(r["qty"])))
    log(c, u["username"], "product_save", "%s price=%s mode=%s" % (name, d["price"], mode))
    return {"id": pid, "mode": mode}

def api_product_delete(c, u, d):
    """A product with sales behind it comes off the menu and keeps its history. One with nothing
    behind it is removed for good. Either way the sales, the reports and the stock stay as they are."""
    need_admin(u)
    pid = int(d["id"])
    p = c.execute("SELECT * FROM products WHERE id=?", (pid,)).fetchone()
    if not p:
        raise Err("not_found")
    sold = c.execute("SELECT COUNT(*) n FROM sale_items WHERE product_id=?", (pid,)).fetchone()["n"]
    if sold:
        c.execute("UPDATE products SET active=0 WHERE id=?", (pid,))
        log(c, u["username"], "product_hide", "%s sold=%d" % (p["name"], sold))
        return {"hidden": 1, "removed": 0, "sales": sold}
    c.execute("DELETE FROM recipe WHERE product_id=?", (pid,))
    c.execute("DELETE FROM products WHERE id=?", (pid,))
    log(c, u["username"], "product_delete", p["name"])
    return {"hidden": 0, "removed": 1, "sales": 0}

def api_ingredients(c, u, d):
    rows = [dict(r) for r in c.execute("SELECT * FROM ingredients WHERE active=1 ORDER BY name")]
    use = {}
    for r in c.execute("SELECT r.ingredient_id i, r.product_id p, r.qty q, p.name pn FROM recipe r JOIN products p ON p.id=r.product_id WHERE p.active=1"):
        use.setdefault(r["i"], []).append(r)
    since = (datetime.now() - timedelta(days=7)).strftime("%Y-%m-%d")
    used7 = {r["ingredient_id"]: -r["q"] for r in c.execute("SELECT ingredient_id, SUM(qty) q FROM stock_moves WHERE kind='sale' AND ts>=? GROUP BY ingredient_id", (since,))}
    for r in rows:
        r["low"] = r["stock"] <= r["min_stock"]
        r["yield"] = [{"product": x["pn"], "cups": int(r["stock"] // x["q"]) if x["q"] > 0 else None, "per": x["q"]} for x in use.get(r["id"], [])]
        daily = used7.get(r["id"], 0) / 7.0
        r["days_left"] = round(r["stock"] / daily, 1) if daily > 0 else None
        if not is_mgr(u):
            r.pop("cost")
    return rows

def api_ingredient_save(c, u, d):
    need_admin(u)
    name = (d.get("name") or "").strip()
    if not name or d.get("unit") not in ("g", "ml", "pcs"):
        raise Err("bad_input")
    raw = d.get("cost")
    typed = 1 if str(raw if raw is not None else "").strip() != "" else 0   # an empty cost is 'not set'
    f = (name, d["unit"], num(raw), num(d.get("min_stock")), num(d.get("spoon")), typed)
    if d.get("id"):
        c.execute("UPDATE ingredients SET name=?,unit=?,cost=?,min_stock=?,spoon=?,cost_set=? WHERE id=?", f + (int(d["id"]),))
    else:
        try:
            c.execute("INSERT INTO ingredients(name,unit,cost,min_stock,spoon,cost_set,stock) VALUES(?,?,?,?,?,?,0)", f)
        except INTEGRITY:
            raise Err("exists")
    log(c, u["username"], "ingredient_save", name)
    return {}

def api_ingredient_delete(c, u, d):
    """A stock item taken off the shelf goes out of every recipe that used it. The drinks are not
    deleted and their other lines stay: they are named back to the owner so he can look at them."""
    need_admin(u)
    iid = int(d["id"])
    row = c.execute("SELECT name FROM ingredients WHERE id=?", (iid,)).fetchone()
    if not row:
        raise Err("not_found")
    hit = [r["name"] for r in c.execute(
        "SELECT DISTINCT p.name FROM recipe r JOIN products p ON p.id=r.product_id WHERE r.ingredient_id=? ORDER BY p.name", (iid,))]
    c.execute("UPDATE ingredients SET active=0, name=name||'#'||id WHERE id=?", (iid,))
    c.execute("DELETE FROM recipe WHERE ingredient_id=?", (iid,))
    log(c, u["username"], "ingredient_delete", "%s drinks=%d" % (row["name"], len(hit)))
    return {"affected": hit}

# ---------- categories ----------
def category_names(c):
    """Every category the owner has, with how many live products use it and how many sales sit
    behind those products. Categories that only exist on a product (saved before the table existed,
    or by an import) are listed too, so nothing hides."""
    used = {r["category"]: r["n"] for r in c.execute("SELECT category, COUNT(*) n FROM products WHERE active=1 GROUP BY category")}
    sold = {r["category"]: r["n"] for r in c.execute(
        "SELECT p.category, COUNT(*) n FROM sale_items s JOIN products p ON p.id=s.product_id GROUP BY p.category")}
    hidden = {r["name"] for r in c.execute("SELECT name FROM categories WHERE hidden=1")}
    names = [r["name"] for r in c.execute("SELECT name FROM categories WHERE COALESCE(hidden,0)=0")]
    for n in used:
        if n and n not in names and n not in hidden:
            names.append(n)
    return [{"name": n, "products": used.get(n, 0), "sales": sold.get(n, 0)}
            for n in sorted(names, key=lambda x: x.lower())]


def api_categories(c, u, d):
    return category_names(c)


def api_category_save(c, u, d):
    """Add a category, or rename one and carry its products with it."""
    need_admin(u)
    name = (d.get("name") or "").strip()
    old = (d.get("old") or "").strip()
    if not name:
        raise Err("bad_input")
    if not old:
        try:
            c.execute("INSERT INTO categories(name) VALUES(?)", (name,))
        except INTEGRITY:
            raise Err("exists")
        log(c, u["username"], "category_add", name)
        return {"name": name}
    row = c.execute("SELECT id FROM categories WHERE name=?", (old,)).fetchone()
    if row:
        try:
            c.execute("UPDATE categories SET name=? WHERE id=?", (name, row["id"]))
        except INTEGRITY:
            raise Err("exists")
    else:
        c.execute("INSERT OR IGNORE INTO categories(name) VALUES(?)", (name,))
    c.execute("UPDATE products SET category=? WHERE category=?", (name, old))
    log(c, u["username"], "category_rename", "%s -> %s" % (old, name))
    return {"name": name}


def api_category_delete(c, u, d):
    """A category with products or sales behind it comes off the list and leaves them alone. An
    empty one is removed for good."""
    need_admin(u)
    name = (d.get("name") or "").strip()
    if not name:
        raise Err("bad_input")
    n = c.execute("SELECT COUNT(*) FROM products WHERE active=1 AND category=?", (name,)).fetchone()[0]
    sold = c.execute("SELECT COUNT(*) FROM sale_items s JOIN products p ON p.id=s.product_id WHERE p.category=?", (name,)).fetchone()[0]
    if not n and not sold:
        c.execute("DELETE FROM categories WHERE name=?", (name,))
        log(c, u["username"], "category_delete", name)
        return {"removed": 1, "hidden": 0, "products": 0, "sales": 0}
    c.execute("INSERT OR IGNORE INTO categories(name) VALUES(?)", (name,))
    c.execute("UPDATE categories SET hidden=1 WHERE name=?", (name,))
    log(c, u["username"], "category_hide", "%s products=%d sales=%d" % (name, n, sold))
    return {"removed": 0, "hidden": 1, "products": n, "sales": sold}


def api_price_bulk(c, u, d):
    """One move for a whole category: a percentage or a fixed amount, never below zero."""
    need_admin(u)
    cat = (d.get("category") or "").strip()
    mode = d.get("mode") or "pct"
    v = num(d.get("value"), 0)
    if mode not in ("pct", "amt") or not v:
        raise Err("bad_input")
    sql = "SELECT id,price FROM products WHERE active=1"
    args = ()
    if cat and cat != "*":
        sql += " AND category=?"
        args = (cat,)
    rows = c.execute(sql, args).fetchall()
    n = 0
    for r in rows:
        new = r["price"] * (1 + v / 100.0) if mode == "pct" else r["price"] + v
        new = max(0.0, round(new, 2))
        if new != r["price"]:
            c.execute("UPDATE products SET price=? WHERE id=?", (new, r["id"]))
            n += 1
    log(c, u["username"], "price_bulk", "%s %s %s changed=%d of %d" % (cat or "all", mode, v, n, len(rows)))
    return {"changed": n, "total": len(rows)}


# ---------- CSV in and out ----------
def csv_head(text):
    """Header row of an uploaded CSV: lowercased, spaces to underscores, blank lines dropped."""
    text = (text or "").lstrip("\ufeff")
    rows = [r for r in csv.reader(io.StringIO(text)) if any((x or "").strip() for x in r)]
    if not rows:
        return None, []
    return [h.strip().lower().replace(" ", "_") for h in rows[0]], rows[1:]


def _idx(head, name):
    return head.index(name) if name in head else -1


def _cell(row, i):
    return (row[i] if 0 <= i < len(row) else "").strip()


def _on(v):
    return str(v or "").strip().lower() not in ("0", "no", "false", "off", "لا", "مقفول")


def import_products(c, text, apply_):
    """Rows are matched by name. A name that exists is updated, a new one is added, a name that
    appears twice in the file is rejected so the last line cannot silently win."""
    head, rows = csv_head(text)
    if head is None:
        raise Err("csv_empty")
    if _idx(head, "name") < 0 or _idx(head, "price") < 0:
        raise Err("csv_header")
    i_name, i_cat, i_price, i_act = (_idx(head, k) for k in ("name", "category", "price", "active"))
    ok, bad, seen = [], [], set()
    for n, r in enumerate(rows, start=2):
        name = _cell(r, i_name)
        if not name:
            bad.append({"row": n, "name": "", "why": "no_name"})
            continue
        if name.lower() in seen:
            bad.append({"row": n, "name": name, "why": "dup_in_file"})
            continue
        seen.add(name.lower())
        price = num(_cell(r, i_price), -1)
        if price < 0:
            bad.append({"row": n, "name": name, "why": "bad_price"})
            continue
        cat = _cell(r, i_cat) or "General"
        act = 1 if _on(_cell(r, i_act) if i_act >= 0 else "1") else 0
        ex = c.execute("SELECT id FROM products WHERE lower(name)=?", (name.lower(),)).fetchone()
        ok.append({"row": n, "name": name, "category": cat, "price": round(price, 2),
                   "action": "update" if ex else "add"})
        if apply_:
            if ex:
                c.execute("UPDATE products SET name=?,category=?,price=?,active=? WHERE id=?",
                          (name, cat, price, act, ex["id"]))
            else:
                c.execute("INSERT INTO products(name,category,price,active) VALUES(?,?,?,?)",
                          (name, cat, price, act))
    return ok, bad


def import_ingredients(c, text, apply_):
    """Rows are matched by name. For an item that already exists only cost, minimum and active are
    taken: the stock figure in the file is an opening count, not something to overwrite a running
    balance with. A different unit is rejected rather than silently changing what the numbers mean."""
    head, rows = csv_head(text)
    if head is None:
        raise Err("csv_empty")
    if _idx(head, "name") < 0 or _idx(head, "unit") < 0:
        raise Err("csv_header")
    i_name, i_unit, i_stock, i_min, i_cost, i_act = (_idx(head, k) for k in
                                                     ("name", "unit", "stock", "min_stock", "cost", "active"))
    ok, bad, seen = [], [], set()
    for n, r in enumerate(rows, start=2):
        name = _cell(r, i_name)
        if not name:
            bad.append({"row": n, "name": "", "why": "no_name"})
            continue
        if name.lower() in seen:
            bad.append({"row": n, "name": name, "why": "dup_in_file"})
            continue
        seen.add(name.lower())
        unit = _cell(r, i_unit).lower()
        if unit not in ("g", "ml", "pcs"):
            bad.append({"row": n, "name": name, "why": "bad_unit"})
            continue
        stock, mins, cost = (num(_cell(r, i_stock), -1), num(_cell(r, i_min), -1), num(_cell(r, i_cost), -1))
        if min(stock, mins, cost) < 0:
            bad.append({"row": n, "name": name, "why": "bad_number"})
            continue
        act = 1 if _on(_cell(r, i_act) if i_act >= 0 else "1") else 0
        ex = c.execute("SELECT * FROM ingredients WHERE lower(name)=?", (name.lower(),)).fetchone()
        if ex:
            if (ex["unit"] or "") != unit:
                bad.append({"row": n, "name": name, "why": "unit_differs"})
                continue
            ok.append({"row": n, "name": name, "unit": unit, "action": "update"})
            if apply_:
                c.execute("UPDATE ingredients SET cost=?,min_stock=?,active=? WHERE id=?", (cost, mins, act, ex["id"]))
        else:
            ok.append({"row": n, "name": name, "unit": unit, "action": "add"})
            if apply_:
                c.execute("INSERT INTO ingredients(name,unit,cost,min_stock,spoon,stock,active) VALUES(?,?,?,?,0,?,?)",
                          (name, unit, cost, mins, stock, act))
    return ok, bad


def api_products_import(c, u, d):
    need_admin(u)
    apply_ = bool(d.get("apply"))
    ok, bad = import_products(c, d.get("csv") or "", apply_)
    if apply_:
        log(c, u["username"], "products_import", "ok=%d bad=%d" % (len(ok), len(bad)))
        cafe_sync.touch()
    return {"ok": ok, "bad": bad, "applied": len(ok) if apply_ else 0}


def api_ingredients_import(c, u, d):
    need_admin(u)
    apply_ = bool(d.get("apply"))
    ok, bad = import_ingredients(c, d.get("csv") or "", apply_)
    if apply_:
        log(c, u["username"], "ingredients_import", "ok=%d bad=%d" % (len(ok), len(bad)))
        cafe_sync.touch()
    return {"ok": ok, "bad": bad, "applied": len(ok) if apply_ else 0}


def csv_products(c, template=False):
    out = io.StringIO(); w = csv.writer(out)
    w.writerow(["name", "category", "price", "active"])
    if not template:
        for p in c.execute("SELECT name,category,price FROM products WHERE active=1 ORDER BY category,name"):
            w.writerow([p["name"], p["category"], p["price"], 1])
    return out.getvalue()


def csv_ingredients(c, template=False):
    out = io.StringIO(); w = csv.writer(out)
    w.writerow(["name", "unit", "stock", "min_stock", "cost", "active"])
    if not template:
        for i in c.execute("SELECT name,unit,stock,min_stock,cost FROM ingredients WHERE active=1 ORDER BY name"):
            w.writerow([i["name"], i["unit"], i["stock"], i["min_stock"], i["cost"], 1])
    return out.getvalue()


def export_report(c, what, q):
    """Sales (the original export), expenses, or stock movements, for one date range."""
    a, b = rng(q)
    out = io.StringIO(); w = csv.writer(out)
    if what == "expenses":
        w.writerow(["id", "time", "category", "amount", "note", "user"])
        for r in c.execute("SELECT * FROM expenses WHERE ts>=? AND ts<? ORDER BY id", (a, b)):
            w.writerow([r["id"], r["ts"], r["category"], r["amount"], r["note"], r["user"]])
        return "expenses.csv", out.getvalue()
    if what == "stock":
        w.writerow(["id", "time", "item", "unit", "qty", "kind", "cost", "user", "note"])
        for r in c.execute("SELECT m.*, i.name, i.unit FROM stock_moves m JOIN ingredients i ON i.id=m.ingredient_id "
                           "WHERE m.ts>=? AND m.ts<? ORDER BY m.id", (a, b)):
            w.writerow([r["id"], r["ts"], r["name"], r["unit"], r["qty"], r["kind"], r["cost_total"], r["user"], r["note"]])
        return "stock.csv", out.getvalue()
    w.writerow(["sale_id", "time", "cashier", "method", "status", "subtotal", "discount", "tax", "total", "cost"])
    for r in c.execute("SELECT * FROM sales WHERE ts>=? AND ts<? ORDER BY id", (a, b)):
        w.writerow([r["id"], r["ts"], r["user"], r["method"], r["status"], r["subtotal"], r["discount"], r["tax"], r["total"], r["cogs"]])
    return "sales.csv", out.getvalue()


def api_stock_in(c, u, d):
    """Receive stock. qty already in base units. Cost (total paid) is admin only; weighted average cost is updated."""
    i = c.execute("SELECT * FROM ingredients WHERE id=?", (int(d["ingredient_id"]),)).fetchone()
    qty = num(d.get("qty"))
    if not i or qty <= 0:
        raise Err("bad_input")
    total = num(d.get("cost_total")) if is_mgr(u) else 0.0
    newcost = i["cost"]
    if total > 0:
        newcost = (i["stock"] * i["cost"] + total) / (max(i["stock"], 0) + qty)
    c.execute("UPDATE ingredients SET stock=stock+?, cost=?, cost_set=CASE WHEN ?>0 THEN 1 ELSE cost_set END WHERE id=?",
              (qty, newcost, total, i["id"]))
    c.execute("INSERT INTO stock_moves(ts,ingredient_id,qty,kind,cost_total,user,note) VALUES(?,?,?,?,?,?,?)", (now(), i["id"], qty, "purchase", total, u["username"], d.get("note", "")))
    log(c, u["username"], "stock_in", "%s +%s cost=%s" % (i["name"], qty, total))
    return {}

def api_stock_out(c, u, d):
    """Waste / spoilage / count correction (kind=waste or adjust). qty positive means removed."""
    i = c.execute("SELECT * FROM ingredients WHERE id=?", (int(d["ingredient_id"]),)).fetchone()
    qty = num(d.get("qty"))
    kind = d.get("kind", "waste")
    if not i or qty <= 0 or kind not in ("waste", "adjust"):
        raise Err("bad_input")
    c.execute("UPDATE ingredients SET stock=MAX(stock-?,0) WHERE id=?", (qty, i["id"]))
    c.execute("INSERT INTO stock_moves(ts,ingredient_id,qty,kind,cost_total,user,note) VALUES(?,?,?,?,?,?,?)", (now(), i["id"], -qty, kind, qty * i["cost"], u["username"], d.get("note", "")))
    log(c, u["username"], "stock_" + kind, "%s -%s" % (i["name"], qty))
    return {}

def api_stock_moves(c, u, d):
    q = "SELECT m.*, i.name, i.unit FROM stock_moves m JOIN ingredients i ON i.id=m.ingredient_id ORDER BY m.id DESC LIMIT 200"
    rows = [dict(r) for r in c.execute(q)]
    if not is_mgr(u):
        for r in rows:
            r.pop("cost_total")
    return rows

def _no_default_pw(u):
    if int(u.get("pw_default") or 0):
        raise Err("default_password")


def create_sale(c, u, items, discount=0.0, note="", order_type="dinein", force=False):
    """One code path for every paid sale: stock, recipes, cost, log. Used by the counter and by order payment."""
    _no_default_pw(u)
    if not items:
        raise Err("empty_cart")
    method = "cash"  # cash only (Peter, Dec 2026): card and wallet are gone from the app
    st = settings(c)
    subtotal = cogs = 0.0
    lines, need = [], {}
    for it in items:
        p = c.execute("SELECT * FROM products WHERE id=? AND active=1", (int(it["id"]),)).fetchone()
        n = int(it["qty"])
        if not p or n <= 0:
            raise Err("bad_input")
        uc = product_cost(c, p["id"])
        subtotal += p["price"] * n
        cogs += uc * n
        lines.append((p, n, uc))
        for r in c.execute("SELECT ingredient_id,qty FROM recipe WHERE product_id=?", (p["id"],)):
            need[r["ingredient_id"]] = need.get(r["ingredient_id"], 0) + r["qty"] * n
    short = []
    for iid, q in need.items():
        i = c.execute("SELECT name,stock FROM ingredients WHERE id=?", (iid,)).fetchone()
        if i["stock"] < q:
            short.append(i["name"])
    if short and not force:
        raise Err("short:" + ", ".join(short))
    discount = min(max(num(discount), 0), subtotal)
    tax = round((subtotal - discount) * num(st.get("tax_pct")) / 100.0, 2)
    total = round(subtotal - discount + tax, 2)
    sid = c.execute("INSERT INTO sales(ts,user_id,user,subtotal,discount,tax,total,cogs,method,note,order_type,shift_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                    (now(), u["id"], u["username"], subtotal, discount, tax, total, cogs, method, note, "takeaway" if order_type == "takeaway" else "dinein", u.get("shift"))).lastrowid
    for p, n, uc in lines:
        c.execute("INSERT INTO sale_items(sale_id,product_id,name,qty,price,unit_cost) VALUES(?,?,?,?,?,?)", (sid, p["id"], p["name"], n, p["price"], uc))
    for iid, q in need.items():
        c.execute("UPDATE ingredients SET stock=MAX(stock-?,0) WHERE id=?", (q, iid))
        c.execute("INSERT INTO stock_moves(ts,ingredient_id,qty,kind,cost_total,user,ref) VALUES(?,?,?,?,?,?,?)", (now(), iid, -q, "sale", 0, u["username"], str(sid)))
    log(c, u["username"], "sale", "#%s total=%s" % (sid, total))
    return {"id": sid, "total": total, "subtotal": subtotal, "discount": discount, "tax": tax, "short": short}

def api_sale(c, u, d):
    return create_sale(c, u, d.get("items") or [], discount=d.get("discount"), note=d.get("note", ""),
                       order_type=d.get("order_type"), force=bool(d.get("force")))

def api_sales(c, u, d):
    where, args = "1=1", []
    if not is_mgr(u):  # cashier sees only own sales from today
        where, args = "user_id=? AND ts>=?", [u["id"], datetime.now().strftime("%Y-%m-%d")]
    rows = [dict(r) for r in c.execute(
        "SELECT s.*, o.id AS order_id, COALESCE(o.table_no, s.table_no) AS table_no, o.no AS order_no, o.status AS order_status"
        " FROM sales s LEFT JOIN orders o ON o.sale_id=s.id WHERE " + where.replace("user_id", "s.user_id").replace("ts", "s.ts") +
        " ORDER BY s.id DESC LIMIT 200", args)]
    for r in rows:
        r["items"] = [dict(x) for x in c.execute("SELECT name,qty,price FROM sale_items WHERE sale_id=?", (r["id"],))]
        if not is_mgr(u):
            r.pop("cogs")
    return rows

def _reverse_stock(c, sid):
    for m in c.execute("SELECT * FROM stock_moves WHERE kind='sale' AND ref=?", (str(sid),)).fetchall():
        c.execute("UPDATE ingredients SET stock=stock-? WHERE id=?", (m["qty"], m["ingredient_id"]))  # qty negative => adds back
    c.execute("DELETE FROM stock_moves WHERE kind='sale' AND ref=?", (str(sid),))

def api_sale_void(c, u, d):
    """A manager may void any past sale, but the reason is part of the record."""
    need_admin(u)
    reason = str(d.get("reason") or "").strip() or "بدون سبب"
    s = c.execute("SELECT * FROM sales WHERE id=? AND status='done'", (int(d["id"]),)).fetchone()
    if not s:
        raise Err("bad_input")
    _reverse_stock(c, s["id"])
    c.execute("UPDATE sales SET status='void' WHERE id=?", (s["id"],))
    log(c, u["username"], "sale_void", "#%s total=%s reason=%s" % (s["id"], s["total"], reason))
    return {}

def api_expense_add(c, u, d):
    need_admin(u)
    amt = num(d.get("amount"))
    if amt <= 0:
        raise Err("bad_input")
    c.execute("INSERT INTO expenses(ts,category,amount,note,user) VALUES(?,?,?,?,?)", (now(), d.get("category") or "Other", amt, d.get("note", ""), u["username"]))
    log(c, u["username"], "expense", "%s %s" % (d.get("category"), amt))
    return {}

def api_expense_delete(c, u, d):
    need_admin(u)
    c.execute("DELETE FROM expenses WHERE id=?", (int(d["id"]),))
    log(c, u["username"], "expense_delete", str(d["id"]))
    return {}

def api_expenses(c, u, d):
    need_admin(u)
    a, b = rng(d)
    return [dict(r) for r in c.execute("SELECT * FROM expenses WHERE ts>=? AND ts<? ORDER BY id DESC", (a, b))]

def rng(d):
    a = d.get("from") or datetime.now().strftime("%Y-%m-%d")
    b = d.get("to") or a
    b = (datetime.strptime(b, "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%d")
    return a, b

def api_report(c, u, d):
    need_admin(u)
    a, b = rng(d)
    s = c.execute("SELECT COUNT(*) n, COALESCE(SUM(total),0) rev, COALESCE(SUM(cogs),0) cogs, COALESCE(SUM(discount),0) disc, COALESCE(SUM(tax),0) tax FROM sales WHERE status='done' AND ts>=? AND ts<?", (a, b)).fetchone()
    exp = c.execute("SELECT COALESCE(SUM(amount),0) v FROM expenses WHERE ts>=? AND ts<?", (a, b)).fetchone()["v"]
    waste = c.execute("SELECT COALESCE(SUM(cost_total),0) v FROM stock_moves WHERE kind='waste' AND ts>=? AND ts<?", (a, b)).fetchone()["v"]
    bought = c.execute("SELECT COALESCE(SUM(cost_total),0) v FROM stock_moves WHERE kind='purchase' AND ts>=? AND ts<?", (a, b)).fetchone()["v"]
    voids = c.execute("SELECT COUNT(*) n, COALESCE(SUM(total),0) v FROM sales WHERE status='void' AND ts>=? AND ts<?", (a, b)).fetchone()
    by_method = [dict(r) for r in c.execute("SELECT method, COUNT(*) n, SUM(total) total FROM sales WHERE status='done' AND ts>=? AND ts<? GROUP BY method", (a, b))]
    by_user = [dict(r) for r in c.execute("SELECT user, COUNT(*) n, SUM(total) total FROM sales WHERE status='done' AND ts>=? AND ts<? GROUP BY user", (a, b))]
    top = [dict(r) for r in c.execute("SELECT i.name, SUM(i.qty) qty, SUM(i.qty*i.price) revenue, SUM(i.qty*(i.price-i.unit_cost)) profit FROM sale_items i JOIN sales s ON s.id=i.sale_id WHERE s.status='done' AND s.ts>=? AND s.ts<? GROUP BY i.name ORDER BY qty DESC", (a, b))]
    daily = [dict(r) for r in c.execute("SELECT substr(ts,1,10) day, SUM(total) revenue, SUM(total-cogs) gross FROM sales WHERE status='done' AND ts>=? AND ts<? GROUP BY day ORDER BY day", (a, b))]
    gross = s["rev"] - s["cogs"]
    net = gross - exp - waste
    low = [dict(r) for r in c.execute("SELECT name,unit,stock,min_stock FROM ingredients WHERE active=1 AND stock<=min_stock")]
    value = c.execute("SELECT COALESCE(SUM(stock*cost),0) v FROM ingredients WHERE active=1").fetchone()["v"]
    return {"from": a, "sales_count": s["n"], "revenue": s["rev"], "cogs": s["cogs"], "gross": gross, "expenses": exp, "waste": waste, "net": net,
            "discounts": s["disc"], "tax": s["tax"], "stock_bought": bought, "paid_out": bought + exp, "void_count": voids["n"], "void_total": voids["v"],
            "by_method": by_method, "by_user": by_user, "top": top, "daily": daily, "low": low, "stock_value": value,
            "avg_ticket": (s["rev"] / s["n"]) if s["n"] else 0}

def api_users(c, u, d):
    need_admin(u)
    return [dict(r, has_pin=bool(r["pin_salt"])) for r in
            c.execute("SELECT id,username,name,role,active,pin_salt FROM users ORDER BY id")]

def api_user_save(c, u, d):
    need_admin(u)
    un = (d.get("username") or "").strip().lower()
    if d.get("id"):
        uid = int(d["id"])
        row = c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        keep_mod = row["role"] == MOD_ROLE
        role = MOD_ROLE if keep_mod else (d.get("role") if d.get("role") in ("admin", "cashier") else "cashier")
        active = 1 if (keep_mod or d.get("active", 1)) else 0   # the moderator account cannot be switched off
        if (row["role"] in ("admin", MOD_ROLE)) and (role not in ("admin", MOD_ROLE) or not active) and \
           c.execute("SELECT COUNT(*) n FROM users WHERE role IN ('admin',?) AND active=1 AND id<>?", (MOD_ROLE, uid)).fetchone()["n"] == 0:
            raise Err("last_admin")
        c.execute("UPDATE users SET name=?,role=?,active=? WHERE id=?", (d.get("name", ""), role, active, uid))
        if d.get("password"):
            salt = secrets.token_hex(16)
            c.execute("UPDATE users SET salt=?,pw=?,pw_default=?,pin=NULL,pin_salt=NULL WHERE id=?",
                      (salt, hash_pw(d["password"], salt), 1 if d["password"] in DEFAULT_PWS else 0, uid))
        if d.get("pin"):
            _set_pin(c, uid, d["pin"])
        elif d.get("pin_clear"):
            c.execute("UPDATE users SET pin=NULL,pin_salt=NULL WHERE id=?", (uid,))
    else:
        pin = (d.get("pin") or "").strip()
        if not un or (len(d.get("password") or "") < 6 and not pin):
            raise Err("bad_input")
        try:
            add_user(c, un, d.get("name", un), d.get("role", "cashier") if d.get("role") in ("admin", "cashier") else "cashier", d["password"] or secrets.token_hex(12))
            if pin:
                _set_pin(c, c.execute("SELECT id FROM users WHERE username=?", (un,)).fetchone()["id"], pin)
        except INTEGRITY:
            raise Err("exists")
    log(c, u["username"], "user_save", un or str(d.get("id")))
    return {}

def api_change_password(c, u, d):
    row = c.execute("SELECT * FROM users WHERE id=?", (u["id"],)).fetchone()
    if hash_pw(d.get("old", ""), row["salt"]) != row["pw"] or len(d.get("new", "")) < 6:
        raise Err("bad_password")
    salt = secrets.token_hex(16)
    c.execute("UPDATE users SET salt=?,pw=?,pw_default=0 WHERE id=?", (salt, hash_pw(d["new"], salt), u["id"]))
    u["pw_default"] = 0
    log(c, u["username"], "password_change")
    return {}

def api_logs(c, u, d):
    need_admin(u)
    return [dict(r) for r in c.execute("SELECT * FROM logs ORDER BY id DESC LIMIT 500")]

def api_shifts(c, u, d):
    need_admin(u)
    a, b = rng(d)
    out = []
    for r in c.execute("SELECT * FROM shifts WHERE start>=? AND start<? ORDER BY id DESC", (a, b)):
        end = r["end"] or r["last"]
        mins = round((datetime.strptime(end, "%Y-%m-%d %H:%M:%S") - datetime.strptime(r["start"], "%Y-%m-%d %H:%M:%S")).total_seconds() / 60)
        acts = c.execute("SELECT COUNT(*) n FROM logs WHERE user=? AND ts>=? AND ts<=? AND action NOT IN ('login','logout')", (r["user"], r["start"], end + "z")).fetchone()["n"]
        sales = c.execute("SELECT COUNT(*) n, COALESCE(SUM(total),0) t FROM sales WHERE user=? AND status='done' AND ts>=? AND ts<=?", (r["user"], r["start"], end + "z")).fetchone()
        dr = {x["kind"]: x["amount"] for x in c.execute("SELECT kind,amount FROM drawer WHERE shift_id=?", (r["id"],))}
        cash = c.execute("SELECT COALESCE(SUM(total),0) t FROM sales WHERE user=? AND status='done' AND method='cash' AND ts>=? AND ts<=?", (r["user"], r["start"], end + "z")).fetchone()["t"]
        exp_cash = None if "open" not in dr else dr["open"] + cash
        out.append({"drawer_open": dr.get("open"), "drawer_close": dr.get("close"), "cash_sales": cash, "drawer_expected": exp_cash,
                    "drawer_diff": (dr["close"] - exp_cash) if (exp_cash is not None and "close" in dr) else None, "id": r["id"], "user": r["user"], "name": r["name"], "role": r["role"], "start": r["start"], "end": r["end"], "last": r["last"],
                    "minutes": mins, "open": not r["end"], "actions": acts, "sales": sales["n"], "sales_total": sales["t"]})
    return out

def api_drawer_set(c, u, d):
    """Cashier records opening cash and the closing count for the current sign-in session."""
    kind = d.get("kind")
    if kind not in ("open", "close") or num(d.get("amount"), -1) < 0:
        raise Err("bad_input")
    c.execute("DELETE FROM drawer WHERE shift_id=? AND kind=?", (u.get("shift"), kind))
    c.execute("INSERT INTO drawer(shift_id,user,ts,kind,amount) VALUES(?,?,?,?,?)", (u.get("shift"), u["username"], now(), kind, num(d["amount"])))
    log(c, u["username"], "drawer_" + kind, str(d["amount"]))
    return {}

def api_drawer_get(c, u, d):
    return {r["kind"]: r["amount"] for r in c.execute("SELECT kind,amount FROM drawer WHERE shift_id=?", (u.get("shift"),))}

def api_settings(c, u, d):
    st = settings(c)
    if d.get("save"):
        need_admin(u)
        for k in ("cafe_name", "currency", "tax_pct", "lang"):
            if k in d["save"]:
                c.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", (k, str(d["save"][k])))
        log(c, u["username"], "settings", json.dumps(d["save"]))
        st = settings(c)
    return st

def api_sync_status(c, u, d):
    cfg = cafe_sync._cfg(c)
    lb = c.execute("SELECT v FROM settings WHERE k='sync_last_backup'").fetchone()
    st = dict(cafe_sync.STATUS)
    st.update(has_pw=bool(cfg["pw"]), on=cfg["on"])
    if lb and not st.get("last_backup"):
        st["last_backup"] = datetime.fromtimestamp(float(lb[0])).strftime("%Y-%m-%d %H:%M:%S")
    if is_mgr(u):
        st.update(url=cfg["url"], email=cfg["email"], key=cfg["key"])
    return st

def api_sync_save(c, u, d):
    need_admin(u)
    for k, col in (("url", "sync_url"), ("key", "sync_key")):
        if k in d:                                   # an emptied field means "use the built-in default"
            c.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", (col, str(d.get(k) or "").strip()))
    for k, col in (("email", "sync_email"), ("password", "sync_pw")):
        if d.get(k):
            c.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", (col, str(d[k]).strip()))
    if "on" in d:
        c.execute("INSERT OR REPLACE INTO settings VALUES('sync_on',?)", ("1" if d["on"] else "0",))
    if d.get("full"):
        c.execute("DELETE FROM settings WHERE k='sync_last_backup'")
    log(c, u["username"], "sync_settings", "changed")
    cafe_sync.poke()
    if d.get("full"):
        cafe_sync.snapshot_now("manual")
    return {}

MOD_ROLE = "moderator"   # Peter's own role: every manager power, and never offered on the staff screen


def is_mgr(u):
    """The admin and the moderator hold the same powers. The moderator is simply not on the menu."""
    return bool(u) and u.get("role") in ("admin", MOD_ROLE)


def need_admin(u):
    if not is_mgr(u):
        raise Err("forbidden")


def api_backup_info(c, u, d):
    """Admin: where the automatic copies are, so the owner can find them."""
    need_admin(u)
    bdir = backup_dir()
    files = sorted(f for f in os.listdir(bdir) if f.startswith("cafe-") and f.endswith(".db"))
    return {"dir": bdir, "count": len(files), "latest": files[-1] if files else ""}


def api_license(c, u, d):
    """Admin: license status plus the database recovery code, for the Settings card."""
    need_admin(u)
    st = license_state()
    st["recovery_code"] = lic.recovery_code(DB_KEY) if DB_KEY else ""
    st["recovery_path"] = RECOVERY_PATH
    return st


# ---------- orders: open tabs, tables, waiter slips, payment ----------
def _has_float(c, u):
    return bool(c.execute("SELECT 1 FROM drawer WHERE shift_id=? AND kind='open'", (u.get("shift"),)).fetchone())


def _closed(c, u):
    """True once the drawer has been counted and the close receipt printed for this shift."""
    return bool(c.execute("SELECT 1 FROM drawer WHERE shift_id=? AND kind='close'", (u.get("shift"),)).fetchone())

def _own(c, u, o):
    """A cashier works only inside his own shift; the manager can touch anything."""
    if not is_mgr(u) and o["shift_id"] and o["shift_id"] != u.get("shift"):
        raise Err("forbidden")

def _next_order_no(c):
    v = int(c.execute("SELECT v FROM settings WHERE k='order_no'").fetchone()[0]) + 1
    c.execute("INSERT OR REPLACE INTO settings VALUES('order_no',?)", (str(v),))
    return v

def _order(c, oid):
    o = c.execute("SELECT * FROM orders WHERE id=?", (int(oid or 0),)).fetchone()
    if not o:
        raise Err("bad_input")
    d = dict(o)
    d["items"] = [dict(r) for r in c.execute("SELECT * FROM order_items WHERE order_id=? ORDER BY id", (o["id"],))]
    d["total"] = round(sum(i["qty"] * i["price"] for i in d["items"]), 2)
    return d

def api_tables(c, u, d):
    """The floor: every table with the order sitting on it, and the orders that belong to no table
    (takeaway, counter). A table is busy when an open order points at it, whatever else is true."""
    tables = []
    for t in c.execute("SELECT * FROM tables WHERE active=1 ORDER BY sort, id"):
        row = {"id": t["id"], "name": t["name"], "seats": t["seats"], "area": t["area"], "order": None}
        o = c.execute("SELECT id FROM orders WHERE status='open' AND table_id=? ORDER BY id DESC LIMIT 1",
                      (t["id"],)).fetchone()
        if o:
            od = _order(c, o["id"])
            row["order"] = {"id": od["id"], "no": od["no"], "total": od["total"], "opened": od["opened"],
                            "by": od["opened_by"], "qty": sum(i["qty"] for i in od["items"]),
                            "note": od["note"]}
        tables.append(row)
    loose = []
    for o in c.execute("SELECT id FROM orders WHERE status='open' AND (table_id IS NULL OR table_id=0) ORDER BY id"):
        od = _order(c, o["id"])
        loose.append({"id": od["id"], "no": od["no"], "table": od["table_no"], "total": od["total"],
                      "opened": od["opened"], "by": od["opened_by"],
                      "qty": sum(i["qty"] for i in od["items"])})
    out = {"tables": tables, "open": loose}
    if is_mgr(u):
        out["all"] = [dict(r) for r in c.execute("SELECT * FROM tables ORDER BY sort, id")]
    return out


def api_table_save(c, u, d):
    """Admin: add a table or rename/reshape one. Renaming carries the open order with it."""
    need_admin(u)
    name = str(d.get("name") or "").strip()
    if not name:
        raise Err("bad_input")
    tid = int(d.get("id") or 0)
    if c.execute("SELECT id FROM tables WHERE name=? AND id<>?", (name, tid)).fetchone():
        raise Err("name_taken")
    seats = int(num(d.get("seats"), 4))
    area = str(d.get("area") or "")
    active = 1 if d.get("active", 1) else 0
    if tid:
        if not c.execute("SELECT id FROM tables WHERE id=?", (tid,)).fetchone():
            raise Err("bad_input")
        c.execute("UPDATE tables SET name=?,seats=?,area=?,active=? WHERE id=?", (name, seats, area, active, tid))
        c.execute("UPDATE orders SET table_no=? WHERE status='open' AND table_id=?", (name, tid))
        log(c, u["username"], "table_save", "table %s" % name)
        return {"id": tid}
    tid = c.execute("INSERT INTO tables(name,seats,area,active,sort) VALUES(?,?,?,?,?)",
                    (name, seats, area, active, int(num(d.get("sort"), 99)))).lastrowid
    log(c, u["username"], "table_save", "table %s added" % name)
    return {"id": tid}


def api_table_delete(c, u, d):
    """Admin: a table with an open order on it is never deleted."""
    need_admin(u)
    tid = int(d.get("id") or 0)
    if c.execute("SELECT id FROM orders WHERE status='open' AND table_id=?", (tid,)).fetchone():
        raise Err("table_busy")
    row = c.execute("SELECT name FROM tables WHERE id=?", (tid,)).fetchone()
    c.execute("DELETE FROM tables WHERE id=?", (tid,))
    if row:
        log(c, u["username"], "table_delete", "table %s" % row["name"])
    return {}


def _merge_orders(c, u, src, dst):
    """Every line of src joins dst, then src is closed as merged. Nothing is deleted."""
    for it in c.execute("SELECT product_id,name,qty,price FROM order_items WHERE order_id=? ORDER BY id",
                        (src["id"],)):
        c.execute("INSERT INTO order_items(order_id,product_id,name,qty,price,added_ts) VALUES(?,?,?,?,?,?)",
                  (dst["id"], it["product_id"], it["name"], it["qty"], it["price"], now()))
    c.execute("UPDATE orders SET status='merged', closed=? WHERE id=?", (now(), src["id"]))
    log(c, u["username"], "order_merge", "#%s into #%s" % (src["no"], dst["no"]))
    return _order(c, dst["id"])


def api_order_move(c, u, d):
    """Move a parked order to another table. If that table already has an order, it is only
    replaced when the caller asks to merge, so a waiter cannot wipe another table by accident."""
    row = c.execute("SELECT * FROM orders WHERE id=? AND status='open'",
                    (int(d.get("order_id") or 0),)).fetchone()
    if not row:
        raise Err("bad_input")
    _own(c, u, row)
    tid = int(d.get("table_id") or 0)
    t = c.execute("SELECT * FROM tables WHERE id=? AND active=1", (tid,)).fetchone()
    if not t:
        raise Err("bad_input")
    other = c.execute("SELECT id FROM orders WHERE status='open' AND table_id=? AND id<>?",
                      (tid, row["id"])).fetchone()
    if other:
        if not d.get("merge"):
            raise Err("table_busy")
        return _merge_orders(c, u, row, c.execute("SELECT * FROM orders WHERE id=?", (other["id"],)).fetchone())
    c.execute("UPDATE orders SET table_id=?, table_no=? WHERE id=?", (tid, t["name"], row["id"]))
    log(c, u["username"], "order_move", "#%s to table %s" % (row["no"], t["name"]))
    return _order(c, row["id"])


def api_order_merge(c, u, d):
    """Merge one open order into another: the second keeps its table and takes every line."""
    src = c.execute("SELECT * FROM orders WHERE id=? AND status='open'",
                    (int(d.get("from") or 0),)).fetchone()
    dst = c.execute("SELECT * FROM orders WHERE id=? AND status='open'",
                    (int(d.get("into") or 0),)).fetchone()
    if not src or not dst or src["id"] == dst["id"]:
        raise Err("bad_input")
    _own(c, u, src)
    _own(c, u, dst)
    return _merge_orders(c, u, src, dst)


def api_orders(c, u, d):
    out = []
    for r in c.execute("SELECT id FROM orders WHERE status='open' ORDER BY id"):
        out.append(_order(c, r["id"]))
    return out

def _put_items(c, oid, items):
    c.execute("DELETE FROM order_items WHERE order_id=?", (oid,))
    for it in items:
        p = c.execute("SELECT * FROM products WHERE id=? AND active=1", (int(it["id"]),)).fetchone()
        n = int(it["qty"])
        if not p or n <= 0:
            raise Err("bad_input")
        c.execute("INSERT INTO order_items(order_id,product_id,name,qty,price,added_ts) VALUES(?,?,?,?,?,?)",
                  (oid, p["id"], p["name"], n, p["price"], now()))

def _by_name(c, oid):
    return {r["name"]: r["qty"] for r in c.execute("SELECT name,SUM(qty) qty FROM order_items WHERE order_id=? GROUP BY name", (oid,))}

def api_order_save(c, u, d):
    """Opens a new order, or replaces the lines of an open one and reports what was added."""
    items = d.get("items") or []
    table = str(d.get("table") or "").strip()
    note = str(d.get("note") or "")
    tid = int(d.get("table_id") or 0)
    if tid:
        t = c.execute("SELECT name FROM tables WHERE id=? AND active=1", (tid,)).fetchone()
        if not t:
            raise Err("bad_input")
        table = t["name"]
    if not table:
        raise Err("no_table")
    if not items:
        raise Err("empty_cart")
    _no_default_pw(u)
    if _closed(c, u):
        raise Err("shift_closed")
    if not _has_float(c, u):
        raise Err("no_float")
    oid = d.get("order_id")
    if not oid:
        no = _next_order_no(c)
        if tid and c.execute("SELECT id FROM orders WHERE status='open' AND table_id=?", (tid,)).fetchone():
            raise Err("table_busy")
        oid = c.execute("INSERT INTO orders(no,table_no,table_id,status,opened,opened_by,note,shift_id) VALUES(?,?,?,'open',?,?,?,?)",
                        (no, table, tid or None, now(), u["username"], note, u.get("shift"))).lastrowid
        _put_items(c, oid, items)
        log(c, u["username"], "order_open", "#%s table=%s" % (no, table))
        o = _order(c, oid)
        o["added"] = [{"name": i["name"], "qty": i["qty"]} for i in o["items"]]
        return o
    row = c.execute("SELECT * FROM orders WHERE id=? AND status='open'", (int(oid),)).fetchone()
    if not row:
        raise Err("bad_input")
    _own(c, u, row)
    before = _by_name(c, row["id"])
    _put_items(c, row["id"], items)
    if tid and c.execute("SELECT id FROM orders WHERE status='open' AND table_id=? AND id<>?",
                         (tid, row["id"])).fetchone():
        raise Err("table_busy")
    c.execute("UPDATE orders SET table_no=?, table_id=?, note=? WHERE id=?",
              (table, tid or row["table_id"], note, row["id"]))
    after = _by_name(c, row["id"])
    added = [{"name": k, "qty": after[k] - before.get(k, 0)} for k in after if after[k] - before.get(k, 0) > 0]
    log(c, u["username"], "order_edit", "#%s added=%s" % (row["no"], len(added)))
    o = _order(c, row["id"])
    o["added"] = added
    return o

def api_order_pay(c, u, d):
    if _closed(c, u):
        raise Err("shift_closed")
    row = c.execute("SELECT * FROM orders WHERE id=? AND status='open'", (int(d.get("order_id") or 0),)).fetchone()
    if not row:
        raise Err("bad_input")
    _own(c, u, row)
    items = [{"id": r["product_id"], "qty": r["qty"]} for r in c.execute("SELECT product_id,qty FROM order_items WHERE order_id=? ORDER BY id", (row["id"],))]
    r = create_sale(c, u, items, note=row["note"], order_type="dinein", force=bool(d.get("force")))
    tendered = num(d.get("tendered"), r["total"])
    change = round(max(0.0, tendered - r["total"]), 2)
    c.execute("UPDATE sales SET tendered=?, change_due=?, order_no=?, table_no=? WHERE id=?", (tendered, change, row["no"], row["table_no"], r["id"]))
    c.execute("UPDATE orders SET status='paid', sale_id=?, closed=? WHERE id=?", (r["id"], now(), row["id"]))
    log(c, u["username"], "order_pay", "#%s total=%s" % (row["no"], r["total"]))
    r.update(no=row["no"], table_no=row["table_no"], tendered=tendered, change=change)
    return r

def api_order_void(c, u, d):
    """Nothing is deleted: the order and its sale are marked void, stock comes back."""
    row = c.execute("SELECT * FROM orders WHERE id=?", (int(d.get("order_id") or 0),)).fetchone()
    if not row or row["status"] == "void":
        raise Err("bad_input")
    _own(c, u, row)
    amount = 0.0
    if row["sale_id"]:
        sale = c.execute("SELECT * FROM sales WHERE id=?", (row["sale_id"],)).fetchone()
        if sale:
            _reverse_stock(c, sale["id"])
            c.execute("UPDATE sales SET status='void' WHERE id=?", (sale["id"],))
            amount = sale["total"]
    c.execute("UPDATE orders SET status='void', void_amount=?, closed=? WHERE id=?", (amount, now(), row["id"]))
    reason = str(d.get("reason") or "").strip()
    log(c, u["username"], "order_void", "#%s amount=%s%s" % (row["no"], amount, (" reason=" + reason) if reason else ""))
    o = _order(c, row["id"])
    o["amount"] = amount
    return o

def api_payment_undo(c, u, d):
    """Wrong order tapped: the payment is reversed and the order goes back to waiting."""
    row = c.execute("SELECT * FROM orders WHERE id=?", (int(d.get("order_id") or 0),)).fetchone()
    if not row or row["status"] != "paid":
        raise Err("bad_input")
    _own(c, u, row)
    sale = c.execute("SELECT * FROM sales WHERE id=?", (row["sale_id"],)).fetchone()
    if sale:
        _reverse_stock(c, sale["id"])
        c.execute("UPDATE sales SET status='undone' WHERE id=?", (sale["id"],))
    c.execute("UPDATE orders SET status='open', sale_id=NULL, closed=NULL WHERE id=?", (row["id"],))
    reason = str(d.get("reason") or "").strip()
    log(c, u["username"], "payment_undo", "#%s%s" % (row["no"], (" reason=" + reason) if reason else ""))
    return _order(c, row["id"])

def api_shift_summary(c, u, d):
    """Drawer maths for the shift in progress: float + paid - voids = what should be in the drawer."""
    sh = u.get("shift")
    row = c.execute("SELECT * FROM shifts WHERE id=?", (sh,)).fetchone() if sh else None
    if not row:
        raise Err("no_shift")
    a, b = row["start"], now()
    dr = {x["kind"]: x["amount"] for x in c.execute("SELECT kind,amount FROM drawer WHERE shift_id=?", (sh,))}
    win = "shift_id=? OR (shift_id IS NULL AND ts>=? AND ts<=?)"  # own shift, with a time window for rows from before this column
    args = (u["username"], sh, a, b)
    paid = c.execute("SELECT COUNT(*) n, COALESCE(SUM(total),0) t FROM sales WHERE user=? AND method='cash' AND status IN ('done','void') AND (" + win + ")", args).fetchone()
    voids = c.execute("SELECT COUNT(*) n, COALESCE(SUM(total),0) t FROM sales WHERE user=? AND status='void' AND (" + win + ")", args).fetchone()
    done = c.execute("SELECT COUNT(*) n, COALESCE(SUM(total),0) t FROM sales WHERE user=? AND status='done' AND (" + win + ")", args).fetchone()
    open_orders = c.execute("SELECT COUNT(*) n FROM orders WHERE status='open' AND shift_id=?", (sh,)).fetchone()["n"]
    op = dr.get("open")
    net = round(paid["t"] - voids["t"], 2)
    expected = None if op is None else round(op + net, 2)
    counted = dr.get("close")
    return {"shift": sh, "user": u["username"], "name": row["name"], "start": a, "open": op,
            "paid": paid["t"], "paid_count": paid["n"], "voids": voids["t"], "void_count": voids["n"],
            "net": net, "sales_count": done["n"], "expected": expected, "counted": counted,
            "diff": (round(counted - expected, 2) if (counted is not None and expected is not None) else None),
            "owner": dr.get("owner"), "open_orders": open_orders, "closed": bool(row["end"])}

def api_shift_close(c, u, d):
    counted = num(d.get("counted"), -1)
    if counted < 0:
        raise Err("bad_input")
    s = api_shift_summary(c, u, d)
    c.execute("DELETE FROM drawer WHERE shift_id=? AND kind='close'", (u["shift"],))
    c.execute("INSERT INTO drawer(shift_id,user,ts,kind,amount) VALUES(?,?,?,?,?)", (u["shift"], u["username"], now(), "close", counted))
    owner = d.get("owner")
    if owner not in (None, ""):
        c.execute("DELETE FROM drawer WHERE shift_id=? AND kind='owner'", (u["shift"],))
        c.execute("INSERT INTO drawer(shift_id,user,ts,kind,amount) VALUES(?,?,?,?,?)", (u["shift"], u["username"], now(), "owner", num(owner)))
    log(c, u["username"], "shift_close", "counted=%s expected=%s" % (counted, s["expected"]))
    cafe_sync.snapshot_now("close")
    s = api_shift_summary(c, u, d)
    s["printed"] = True
    return s

def api_shift_reopen(c, u, d):
    """A mistaken close can be cleared while the session is still open."""
    if not is_mgr(u):
        raise Err("forbidden")
    c.execute("DELETE FROM drawer WHERE shift_id=? AND kind IN ('close','owner')", (u.get("shift"),))
    return api_shift_summary(c, u, d)


ROUTES = {n[4:]: f for n, f in list(globals().items()) if n.startswith("api_")}
PUBLIC = {"settings_public"}

# ---------- HTTP ----------
def _set_pin(c, uid, pin):
    """A user with a PIN signs in with the PIN only: the password is replaced by a random secret."""
    pin = str(pin).strip()
    if not re.fullmatch(r"\d{4,6}", pin):
        raise Err("bad_pin")
    psalt = secrets.token_hex(16)
    salt = secrets.token_hex(16)
    c.execute("UPDATE users SET pin_salt=?,pin=?,salt=?,pw=?,pw_default=0 WHERE id=?",
              (salt, hash_pw(pin, salt), psalt, hash_pw(secrets.token_hex(16), psalt), uid))


def login_pin(c, uid, pin):
    try:
        r = c.execute("SELECT * FROM users WHERE id=? AND active=1", (int(uid),)).fetchone()
    except (TypeError, ValueError):
        return None
    if not r or not r["pin_salt"]:
        return None
    if secrets.compare_digest(hash_pw(str(pin or ""), r["pin_salt"]), r["pin"] or ""):
        return {"id": r["id"], "username": r["username"], "name": r["name"], "role": r["role"], "pw_default": 0}
    return None


def login(c, username, pw):
    r = c.execute("SELECT * FROM users WHERE username=? AND active=1", ((username or "").strip().lower(),)).fetchone()
    if r and secrets.compare_digest(hash_pw(pw or "", r["salt"]), r["pw"]):
        dflt = 1 if (pw or "") in DEFAULT_PWS else int(r["pw_default"] or 0)
        if dflt != int(r["pw_default"] or 0):
            c.execute("UPDATE users SET pw_default=? WHERE id=?", (dflt, r["id"]))
        return {"id": r["id"], "username": r["username"], "name": r["name"], "role": r["role"], "pw_default": dflt}
    return None

FAILS = {}

class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"  # keep-alive; every response sets Content-Length

    def log_message(self, *a):
        pass

    def send(self, code, body, ctype="application/json", extra=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def user(self):
        ck = self.headers.get("Cookie", "")
        tok = next((p.split("=", 1)[1] for p in ck.split("; ") if p.startswith("sid=")), None)
        s = SESSIONS.get(tok)
        if s and time.time() - s[1] < 8 * 3600:
            SESSIONS[tok] = (s[0], time.time())
            return s[0], tok
        return None, tok

    def do_GET(self):
        p = urlparse(self.path)
        if p.path in ("/", "/index.html"):
            page = "index.html" if LIC.get("ok") else "activate.html"
            with open(os.path.join(resource_dir(), page), "rb") as f:
                return self.send(200, f.read(), "text/html; charset=utf-8")
        if p.path in ("/favicon.ico", "/icon.ico"):
            try:
                with open(os.path.join(resource_dir(), "assets", "cafe.ico"), "rb") as f:
                    return self.send(200, f.read(), "image/x-icon")
            except OSError:
                return self.send(404, {"error": "not_found"})
        if p.path == "/activate.html":
            with open(os.path.join(resource_dir(), "activate.html"), "rb") as f:
                return self.send(200, f.read(), "text/html; charset=utf-8")
        u, _ = self.user()
        if p.path == "/api/backup" and u and is_mgr(u):
            bpath = os.path.join(data_dir(), "_backup.tmp")
            with LOCK:
                src = conn(); dst = conn(bpath); src.backup(dst); dst.close(); src.close()
                with open(bpath, "rb") as f:
                    data = f.read()
                _discard(bpath)  # never leave a full copy of the database lying in data/
            return self.send(200, data, "application/octet-stream", {"Content-Disposition": "attachment; filename=cafe-backup-%s.db" % datetime.now().strftime("%Y%m%d-%H%M")})
        if p.path in ("/api/export", "/api/products.csv", "/api/ingredients.csv") and u and is_mgr(u):
            q = {k: v[0] for k, v in parse_qs(p.query).items()}
            with LOCK, tx() as c:
                if p.path == "/api/products.csv":
                    name, text = "products.csv", csv_products(c, q.get("template") == "1")
                elif p.path == "/api/ingredients.csv":
                    name, text = "ingredients.csv", csv_ingredients(c, q.get("template") == "1")
                else:
                    name, text = export_report(c, q.get("what") or "sales", q)
            return self.send(200, "\ufeff" + text, "text/csv; charset=utf-8", {"Content-Disposition": "attachment; filename=" + name})
        self.send(404, {"error": "not_found"})

    def restore(self, raw):
        """Admin only: replace the local database with an uploaded backup file."""
        u, _ = self.user()
        if not u or not is_mgr(u):
            return self.send(401, {"error": "auth"})
        if len(raw) < 4096 or len(raw) > 300 * 1024 * 1024:
            return self.send(400, {"error": "bad_file"})
        tmp = DB_PATH + ".restore"
        try:
            with open(tmp, "wb") as f:
                f.write(raw)
        except OSError:
            _discard(tmp)
            return self.send(500, {"error": "cannot_write", "message": "مش قادر أكتب الملف على الجهاز."})
        if raw.startswith(b"SQLite format 3\x00") and HAVE_CIPHER and DB_KEY:
            enc = tmp + ".enc"  # an old plaintext backup: re-encrypt it before it goes back in place
            _discard(enc)
            pc = None
            try:
                pc = SQL.connect(tmp)
                pc.execute("ATTACH DATABASE ? AS enc KEY \"x'%s'\"" % DB_KEY.hex(), (enc,))
                pc.execute("SELECT sqlcipher_export('enc')")
                pc.execute("DETACH DATABASE enc")
                pc.close()
                pc = None
                os.replace(enc, tmp)
            except Exception:
                if pc is not None:
                    try:
                        pc.close()
                    except Exception:
                        pass
                _discard(enc)
                _discard(tmp)
                return self.send(400, {"error": "bad_file", "message": NOT_A_BACKUP,
                                       "message_en": "That file is not a valid Cafe Manager backup."})
        good = False
        try:  # the connection is always closed before the file is touched again (Windows locks it)
            cc = _db_connect(tmp)
            try:
                good = _looks_like_backup(cc)
            finally:
                try:
                    cc.close()
                except Exception:
                    pass
        except Exception:
            good = False
        if not good:
            _discard(tmp)
            return self.send(400, {"error": "bad_file", "message": NOT_A_BACKUP,
                                   "message_en": "That file is not a valid Cafe Manager backup."})
        with LOCK:
            kept = None
            try:
                kept = os.path.join(backup_dir(), "cafe-before-restore-%s.db" % datetime.now().strftime("%Y%m%d-%H%M%S"))
                shutil.copyfile(DB_PATH, kept)
            except OSError:
                kept = None
            try:
                _restore_into(tmp)     # pages go into the live database itself: no file is moved
                init_db()
                _discard(tmp)
            except Exception as e:  # the file passed the checks but the program could not use it
                restore_error(e)
                if kept:
                    try:
                        _restore_into(kept)
                        init_db()
                    except Exception:
                        pass
                _discard(tmp)
                return self.send(500, {"error": "restore_failed",
                                       "message": "النسخة دي مش قادرة تشتغل على الجهاز. البيانات القديمة زي ما هي.",
                                       "message_en": "That backup could not be used. The existing data was left as it was."})
        with LOCK, tx() as c:
            log(c, u["username"], "restore", "database replaced from an uploaded backup")
        try:
            cafe_sync.full_now()      # a restored shop must push the cloud back into line, not leave old rows
        except Exception:
            pass
        if kept:
            try:   # mark it handled: kept on disk, but never offered as something to restore again
                os.replace(kept, kept + ".keep")
            except OSError:
                pass
        return self.send(200, {"ok": True})

    def do_POST(self):
        name = urlparse(self.path).path.replace("/api/", "", 1)
        n = int(self.headers.get("Content-Length", 0) or 0)
        raw = self.rfile.read(n) if n > 0 else b""  # always drain the body, even when refusing the call
        if name == "license_info":
            return self.send(200, license_state())
        if name == "license_install":
            try:
                d = json.loads(raw or b"{}")
            except ValueError:
                return self.send(400, {"error": "bad_json"})
            ok, why = license_install(str(d.get("license") or ""), (str(d.get("recovery") or "").strip() or None))
            if not ok:
                return self.send(400, {"error": why, "machine": MACHINE})
            with LOCK, tx() as c:
                log(c, "system", "license_install", "license activated for " + LIC.get("cafe", ""))
            _start_sync()
            return self.send(200, {"ok": True, "cafe": LIC.get("cafe"), "machine": MACHINE})
        if not LIC.get("ok"):
            return self.send(403, {"error": "license", "reason": LIC.get("reason")})
        if name == "restore":
            return self.restore(raw)
        try:
            d = json.loads(raw or b"{}")
        except ValueError:
            return self.send(400, {"error": "bad_json"})
        if name == "settings_public":
            with LOCK, tx() as c:
                st = settings(c)
                pins = [{"id": r["id"], "name": r["name"]} for r in
                        c.execute("SELECT id,name FROM users WHERE active=1 AND pin_salt IS NOT NULL ORDER BY name")]
            return self.send(200, dict({k: st.get(k) for k in ("cafe_name", "currency", "lang")}, pin_users=pins, version=APP_VERSION))
        if name == "login_pin":
            ip = self.client_address[0]
            f = FAILS.get(ip, (0, 0))
            if f[0] >= 5 and time.time() - f[1] < 60:
                return self.send(429, {"error": "too_many"})
            with LOCK, tx() as c:
                u = login_pin(c, d.get("user_id"), d.get("pin"))
                if not u:
                    FAILS[ip] = (f[0] + 1, time.time())
                    log(c, "pin", "login_failed", "user id %s" % (d.get("user_id"),))
                    return self.send(401, {"error": "bad_login"})
                log(c, u["username"], "login", "pin")
                u["shift"] = c.execute("INSERT INTO shifts(user,name,role,start,last) VALUES(?,?,?,?,?)",
                                       (u["username"], u["name"], u["role"], now(), now())).lastrowid
            FAILS.pop(ip, None)
            tok = secrets.token_hex(24)
            SESSIONS[tok] = (u, time.time())
            return self.send(200, u, extra={"Set-Cookie": "sid=%s; HttpOnly; SameSite=Strict; Path=/" % tok})
        if name == "login":
            ip = self.client_address[0]
            f = FAILS.get(ip, (0, 0))
            if f[0] >= 5 and time.time() - f[1] < 60:
                return self.send(429, {"error": "too_many"})
            with LOCK, tx() as c:
                u = login(c, d.get("username"), d.get("password"))
                if not u:
                    FAILS[ip] = (f[0] + 1, time.time())
                    log(c, d.get("username") or "?", "login_failed")
                    return self.send(401, {"error": "bad_login"})
                log(c, u["username"], "login")
                u["shift"] = c.execute("INSERT INTO shifts(user,name,role,start,last) VALUES(?,?,?,?,?)", (u["username"], u["name"], u["role"], now(), now())).lastrowid
            FAILS.pop(ip, None)
            tok = secrets.token_hex(24)
            SESSIONS[tok] = (u, time.time())
            return self.send(200, u, extra={"Set-Cookie": "sid=%s; HttpOnly; SameSite=Strict; Path=/" % tok})
        u, tok = self.user()
        if not u:
            return self.send(401, {"error": "auth"})
        if name == "me":
            return self.send(200, u)
        if name == "logout":
            with LOCK, tx() as c:
                log(c, u["username"], "logout")
                c.execute("UPDATE shifts SET end=?, last=? WHERE id=?", (now(), now(), u.get("shift")))
            SESSIONS.pop(tok, None)
            return self.send(200, {})
        fn = ROUTES.get(name)
        if u.get("shift") and fn:
            with LOCK, tx() as c:
                c.execute("UPDATE shifts SET last=? WHERE id=?", (now(), u["shift"]))
        if not fn:
            return self.send(404, {"error": "not_found"})
        try:
            with LOCK, tx() as c:
                res = fn(c, u, d)
            self.send(200, res)
        except Err as e:
            self.send(400, {"error": str(e)})
        except Exception as e:  # keep the server alive
            self.send(500, {"error": "server", "detail": str(e)})

def fatal(msg, code=2):
    """Stop with a visible message. The built program has no console window, so it shows a dialog."""
    print(msg, file=sys.stderr)
    if FROZEN:
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, msg, "Cafe Manager", 0x10)
        except Exception:
            pass
    sys.exit(code)


def main():
    if "--selftest" in sys.argv:
        # used by the build: proves the public key is inside the exe and says whether the encryption
        # library came along. Without it the program still runs, on a plain SQLite database.
        pub = bool(lic.PUBLIC_KEY)
        print("sqlcipher=%s frozen=%s public_key=%s" % (HAVE_CIPHER, FROZEN, "yes" if pub else "no"))
        print("database=%s" % ("SQLCipher (encrypted)" if HAVE_CIPHER else "plain SQLite (NOT encrypted)"))
        sys.exit(0 if pub else 3)
    if not HAVE_CIPHER:
        print("NOTE: this build has no SQLCipher, so the database is stored unencrypted (plain SQLite).")
    activate()
    port = int(os.environ.get("CAFE_PORT", "8080"))
    host = "0.0.0.0" if "--lan" in sys.argv else "127.0.0.1"
    srv = None
    for p in range(port, port + 20):
        try:
            srv = ThreadingHTTPServer((host, p), H)
            break
        except OSError:
            continue
    if not srv:
        fatal("Cafe Manager could not open a port to run on (tried %d to %d).\n"
              "Close the other copy of the program and start it again." % (port, port + 19))
    if "--no-sync" not in sys.argv and LIC.get("ok"):
        _start_sync()
    url = "http://127.0.0.1:%d" % srv.server_address[1]
    print("Cafe Manager running at", url)
    if not LIC.get("ok"):
        print("Activation needed:", LIC.get("reason"), "machine code", MACHINE)
    if "--no-browser" not in sys.argv:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass

if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception as e:  # a startup problem must be visible, not a window that closes silently
        fatal("Cafe Manager could not start.\n\n%s: %s" % (type(e).__name__, e))
