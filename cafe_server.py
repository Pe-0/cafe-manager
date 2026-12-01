"""Cafe Manager: local POS + stock + admin system. Python standard library only.
Run: python cafe_server.py   (or the built CafeManager.exe). Opens http://127.0.0.1:8080
"""
import cafe_sync, hashlib, json, os, secrets, sqlite3, sys, threading, time, webbrowser, csv, io, shutil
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

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, username TEXT UNIQUE, name TEXT, role TEXT, salt TEXT, pw TEXT, active INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS ingredients(id INTEGER PRIMARY KEY, name TEXT UNIQUE, unit TEXT, stock REAL DEFAULT 0, cost REAL DEFAULT 0, min_stock REAL DEFAULT 0, spoon REAL DEFAULT 0, active INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS products(id INTEGER PRIMARY KEY, name TEXT, category TEXT, price REAL, active INTEGER DEFAULT 1);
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

def conn():
    c = sqlite3.connect(DB_PATH, timeout=10)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    return c

def hash_pw(pw, salt):
    return hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), 120000).hex()

def add_user(c, username, name, role, pw):
    salt = secrets.token_hex(16)
    c.execute("INSERT INTO users(username,name,role,salt,pw) VALUES(?,?,?,?,?)", (username, name, role, salt, hash_pw(pw, salt)))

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

def init_db():
    with LOCK, conn() as c:
        c.executescript(SCHEMA)
        migrate(c)
        if not c.execute("SELECT 1 FROM users").fetchone():
            add_user(c, "admin", "Manager", "admin", "admin123")
            add_user(c, "cashier", "Cashier", "cashier", "cashier123")
            for k, v in {"cafe_name": "My Cafe", "currency": "EGP", "tax_pct": "0", "lang": "ar"}.items():
                c.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", (k, v))
            seed(c)
            log(c, "system", "init", "database created with demo data")

def seed(c):
    """Demo data so the app is usable at once. The admin can edit or delete it."""
    ing = [("Tea (loose)", "g", 5000, 0.30, 1000, 3), ("Sugar", "g", 20000, 0.04, 3000, 12), ("Milk", "ml", 10000, 0.03, 2000, 0),
           ("Coffee beans", "g", 3000, 0.60, 500, 8), ("Mint", "g", 500, 0.10, 100, 0), ("Paper cup", "pcs", 300, 1.0, 50, 0)]
    ids = {}
    for n, u, s, cost, m, sp in ing:
        ids[n] = c.execute("INSERT INTO ingredients(name,unit,stock,cost,min_stock,spoon) VALUES(?,?,?,?,?,?)", (n, u, s, cost, m, sp)).lastrowid
    prods = [("Tea", "Hot drinks", 15, {"Tea (loose)": 3, "Sugar": 12}), ("Tea with mint", "Hot drinks", 20, {"Tea (loose)": 3, "Sugar": 12, "Mint": 2}),
             ("Tea with milk", "Hot drinks", 22, {"Tea (loose)": 3, "Sugar": 12, "Milk": 80}), ("Coffee", "Hot drinks", 25, {"Coffee beans": 8, "Sugar": 6}),
             ("Takeaway tea", "Takeaway", 18, {"Tea (loose)": 3, "Sugar": 12, "Paper cup": 1})]
    for n, cat, price, rec in prods:
        pid = c.execute("INSERT INTO products(name,category,price) VALUES(?,?,?)", (n, cat, price)).lastrowid
        for i, q in rec.items():
            c.execute("INSERT INTO recipe VALUES(?,?,?)", (pid, ids[i], q))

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
    for p in c.execute("SELECT * FROM products WHERE active=1 ORDER BY category,name"):
        rec = [dict(r) for r in c.execute("SELECT r.ingredient_id,r.qty,i.name,i.unit,i.stock,i.cost,i.spoon FROM recipe r JOIN ingredients i ON i.id=r.ingredient_id WHERE r.product_id=?", (p["id"],))]
        can = min([int(r["stock"] // r["qty"]) for r in rec if r["qty"] > 0], default=None)
        item = dict(p, can_make=can)
        if u["role"] == "admin":
            item["recipe"] = rec
            item["cost"] = sum(r["qty"] * r["cost"] for r in rec)
        out.append(item)
    return out

def api_product_save(c, u, d):
    need_admin(u)
    name = (d.get("name") or "").strip()
    if not name or num(d.get("price"), -1) < 0:
        raise Err("name_price")
    if d.get("id"):
        pid = int(d["id"])
        c.execute("UPDATE products SET name=?,category=?,price=? WHERE id=?", (name, d.get("category") or "General", num(d["price"]), pid))
        c.execute("DELETE FROM recipe WHERE product_id=?", (pid,))
    else:
        pid = c.execute("INSERT INTO products(name,category,price) VALUES(?,?,?)", (name, d.get("category") or "General", num(d["price"]))).lastrowid
    for r in d.get("recipe", []):
        if num(r.get("qty")) > 0:
            c.execute("INSERT INTO recipe VALUES(?,?,?)", (pid, int(r["ingredient_id"]), num(r["qty"])))
    log(c, u["username"], "product_save", "%s price=%s" % (name, d["price"]))
    return {"id": pid}

def api_product_delete(c, u, d):
    need_admin(u)
    c.execute("UPDATE products SET active=0 WHERE id=?", (int(d["id"]),))
    log(c, u["username"], "product_delete", str(d["id"]))
    return {}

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
        if u["role"] != "admin":
            r.pop("cost")
    return rows

def api_ingredient_save(c, u, d):
    need_admin(u)
    name = (d.get("name") or "").strip()
    if not name or d.get("unit") not in ("g", "ml", "pcs"):
        raise Err("bad_input")
    f = (name, d["unit"], num(d.get("cost")), num(d.get("min_stock")), num(d.get("spoon")))
    if d.get("id"):
        c.execute("UPDATE ingredients SET name=?,unit=?,cost=?,min_stock=?,spoon=? WHERE id=?", f + (int(d["id"]),))
    else:
        try:
            c.execute("INSERT INTO ingredients(name,unit,cost,min_stock,spoon,stock) VALUES(?,?,?,?,?,0)", f)
        except sqlite3.IntegrityError:
            raise Err("exists")
    log(c, u["username"], "ingredient_save", name)
    return {}

def api_ingredient_delete(c, u, d):
    need_admin(u)
    c.execute("UPDATE ingredients SET active=0, name=name||'#'||id WHERE id=?", (int(d["id"]),))
    c.execute("DELETE FROM recipe WHERE ingredient_id=?", (int(d["id"]),))
    log(c, u["username"], "ingredient_delete", str(d["id"]))
    return {}

def api_stock_in(c, u, d):
    """Receive stock. qty already in base units. Cost (total paid) is admin only; weighted average cost is updated."""
    i = c.execute("SELECT * FROM ingredients WHERE id=?", (int(d["ingredient_id"]),)).fetchone()
    qty = num(d.get("qty"))
    if not i or qty <= 0:
        raise Err("bad_input")
    total = num(d.get("cost_total")) if u["role"] == "admin" else 0.0
    newcost = i["cost"]
    if total > 0:
        newcost = (i["stock"] * i["cost"] + total) / (max(i["stock"], 0) + qty)
    c.execute("UPDATE ingredients SET stock=stock+?, cost=? WHERE id=?", (qty, newcost, i["id"]))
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
    if u["role"] != "admin":
        for r in rows:
            r.pop("cost_total")
    return rows

def api_sale(c, u, d):
    items = d.get("items") or []
    if not items:
        raise Err("empty_cart")
    method = d.get("method") if d.get("method") in ("cash", "card", "wallet") else "cash"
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
    if short and not d.get("force"):
        raise Err("short:" + ", ".join(short))
    discount = min(max(num(d.get("discount")), 0), subtotal)
    tax = round((subtotal - discount) * num(st.get("tax_pct")) / 100.0, 2)
    total = round(subtotal - discount + tax, 2)
    sid = c.execute("INSERT INTO sales(ts,user_id,user,subtotal,discount,tax,total,cogs,method,note,order_type) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (now(), u["id"], u["username"], subtotal, discount, tax, total, cogs, method, d.get("note", ""), "takeaway" if d.get("order_type") == "takeaway" else "dinein")).lastrowid
    for p, n, uc in lines:
        c.execute("INSERT INTO sale_items(sale_id,product_id,name,qty,price,unit_cost) VALUES(?,?,?,?,?,?)", (sid, p["id"], p["name"], n, p["price"], uc))
    for iid, q in need.items():
        c.execute("UPDATE ingredients SET stock=MAX(stock-?,0) WHERE id=?", (q, iid))
        c.execute("INSERT INTO stock_moves(ts,ingredient_id,qty,kind,cost_total,user,ref) VALUES(?,?,?,?,?,?,?)", (now(), iid, -q, "sale", 0, u["username"], str(sid)))
    log(c, u["username"], "sale", "#%s total=%s" % (sid, total))
    return {"id": sid, "total": total, "subtotal": subtotal, "discount": discount, "tax": tax}

def api_sales(c, u, d):
    where, args = "1=1", []
    if u["role"] != "admin":  # cashier sees only own sales from today
        where, args = "user_id=? AND ts>=?", [u["id"], datetime.now().strftime("%Y-%m-%d")]
    rows = [dict(r) for r in c.execute("SELECT * FROM sales WHERE %s ORDER BY id DESC LIMIT 200" % where, args)]
    for r in rows:
        r["items"] = [dict(x) for x in c.execute("SELECT name,qty,price FROM sale_items WHERE sale_id=?", (r["id"],))]
        if u["role"] != "admin":
            r.pop("cogs")
    return rows

def api_sale_void(c, u, d):
    need_admin(u)
    s = c.execute("SELECT * FROM sales WHERE id=? AND status='done'", (int(d["id"]),)).fetchone()
    if not s:
        raise Err("bad_input")
    for m in c.execute("SELECT * FROM stock_moves WHERE kind='sale' AND ref=?", (str(s["id"]),)).fetchall():
        c.execute("UPDATE ingredients SET stock=stock-? WHERE id=?", (m["qty"], m["ingredient_id"]))  # qty negative => adds back
    c.execute("DELETE FROM stock_moves WHERE kind='sale' AND ref=?", (str(s["id"]),))
    c.execute("UPDATE sales SET status='void' WHERE id=?", (s["id"],))
    log(c, u["username"], "sale_void", "#%s total=%s" % (s["id"], s["total"]))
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
    return [dict(r) for r in c.execute("SELECT id,username,name,role,active FROM users ORDER BY id")]

def api_user_save(c, u, d):
    need_admin(u)
    un = (d.get("username") or "").strip().lower()
    if d.get("id"):
        uid = int(d["id"])
        row = c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        if row["role"] == "admin" and (d.get("role") != "admin" or not d.get("active", 1)) and \
           c.execute("SELECT COUNT(*) n FROM users WHERE role='admin' AND active=1 AND id<>?", (uid,)).fetchone()["n"] == 0:
            raise Err("last_admin")
        c.execute("UPDATE users SET name=?,role=?,active=? WHERE id=?", (d.get("name", ""), d.get("role", "cashier"), 1 if d.get("active", 1) else 0, uid))
        if d.get("password"):
            salt = secrets.token_hex(16)
            c.execute("UPDATE users SET salt=?,pw=? WHERE id=?", (salt, hash_pw(d["password"], salt), uid))
    else:
        if not un or len(d.get("password") or "") < 6:
            raise Err("bad_input")
        try:
            add_user(c, un, d.get("name", un), d.get("role", "cashier") if d.get("role") in ("admin", "cashier") else "cashier", d["password"])
        except sqlite3.IntegrityError:
            raise Err("exists")
    log(c, u["username"], "user_save", un or str(d.get("id")))
    return {}

def api_change_password(c, u, d):
    row = c.execute("SELECT * FROM users WHERE id=?", (u["id"],)).fetchone()
    if hash_pw(d.get("old", ""), row["salt"]) != row["pw"] or len(d.get("new", "")) < 6:
        raise Err("bad_password")
    salt = secrets.token_hex(16)
    c.execute("UPDATE users SET salt=?,pw=? WHERE id=?", (salt, hash_pw(d["new"], salt), u["id"]))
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
    need_admin(u)
    cfg = cafe_sync._cfg(c)
    lb = c.execute("SELECT v FROM settings WHERE k='sync_last_backup'").fetchone()
    st = dict(cafe_sync.STATUS)
    st.update(url=cfg["url"], email=cfg["email"], has_pw=bool(cfg["pw"]), on=cfg["on"])
    if lb: st["last_backup"] = datetime.fromtimestamp(float(lb[0])).strftime("%Y-%m-%d %H:%M:%S")
    return st

def api_sync_save(c, u, d):
    need_admin(u)
    for k, col in (("url", "sync_url"), ("key", "sync_key"), ("email", "sync_email"), ("password", "sync_pw")):
        if d.get(k):
            c.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", (col, str(d[k]).strip()))
    if "on" in d:
        c.execute("INSERT OR REPLACE INTO settings VALUES('sync_on',?)", ("1" if d["on"] else "0",))
    if d.get("full"):
        c.execute("DELETE FROM settings WHERE k='sync_last_backup'")
    log(c, u["username"], "sync_settings", "changed")
    cafe_sync.poke()
    return {}

def need_admin(u):
    if u["role"] != "admin":
        raise Err("forbidden")

ROUTES = {n[4:]: f for n, f in list(globals().items()) if n.startswith("api_")}
PUBLIC = {"settings_public"}

# ---------- HTTP ----------
def login(c, username, pw):
    r = c.execute("SELECT * FROM users WHERE username=? AND active=1", ((username or "").strip().lower(),)).fetchone()
    if r and secrets.compare_digest(hash_pw(pw or "", r["salt"]), r["pw"]):
        return {"id": r["id"], "username": r["username"], "name": r["name"], "role": r["role"]}
    return None

FAILS = {}

class H(BaseHTTPRequestHandler):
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
            with open(os.path.join(resource_dir(), "index.html"), "rb") as f:
                return self.send(200, f.read(), "text/html; charset=utf-8")
        u, _ = self.user()
        if p.path == "/api/backup" and u and u["role"] == "admin":
            with LOCK:
                buf = io.BytesIO()
                src = conn(); dst = sqlite3.connect(os.path.join(data_dir(), "_backup.tmp")); src.backup(dst); dst.close(); src.close()
                data = open(os.path.join(data_dir(), "_backup.tmp"), "rb").read()
            return self.send(200, data, "application/octet-stream", {"Content-Disposition": "attachment; filename=cafe-backup-%s.db" % datetime.now().strftime("%Y%m%d-%H%M")})
        if p.path == "/api/export" and u and u["role"] == "admin":
            q = {k: v[0] for k, v in parse_qs(p.query).items()}
            with LOCK, conn() as c:
                a, b = rng(q)
                out = io.StringIO(); w = csv.writer(out)
                w.writerow(["sale_id", "time", "cashier", "method", "status", "subtotal", "discount", "tax", "total", "cost"])
                for r in c.execute("SELECT * FROM sales WHERE ts>=? AND ts<? ORDER BY id", (a, b)):
                    w.writerow([r["id"], r["ts"], r["user"], r["method"], r["status"], r["subtotal"], r["discount"], r["tax"], r["total"], r["cogs"]])
            return self.send(200, "\ufeff" + out.getvalue(), "text/csv; charset=utf-8", {"Content-Disposition": "attachment; filename=sales.csv"})
        self.send(404, {"error": "not_found"})

    def do_POST(self):
        name = urlparse(self.path).path.replace("/api/", "", 1)
        try:
            d = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0)) or 0) or b"{}")
        except ValueError:
            return self.send(400, {"error": "bad_json"})
        if name == "settings_public":
            with LOCK, conn() as c:
                st = settings(c)
            return self.send(200, {k: st.get(k) for k in ("cafe_name", "currency", "lang")})
        if name == "login":
            ip = self.client_address[0]
            f = FAILS.get(ip, (0, 0))
            if f[0] >= 5 and time.time() - f[1] < 60:
                return self.send(429, {"error": "too_many"})
            with LOCK, conn() as c:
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
            with LOCK, conn() as c:
                log(c, u["username"], "logout")
                c.execute("UPDATE shifts SET end=?, last=? WHERE id=?", (now(), now(), u.get("shift")))
            SESSIONS.pop(tok, None)
            return self.send(200, {})
        fn = ROUTES.get(name)
        if u.get("shift") and fn:
            with LOCK, conn() as c:
                c.execute("UPDATE shifts SET last=? WHERE id=?", (now(), u["shift"]))
        if not fn:
            return self.send(404, {"error": "not_found"})
        try:
            with LOCK, conn() as c:
                res = fn(c, u, d)
            self.send(200, res)
        except Err as e:
            self.send(400, {"error": str(e)})
        except Exception as e:  # keep the server alive
            self.send(500, {"error": "server", "detail": str(e)})

def main():
    init_db()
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
        print("No free port"); return
    if "--no-sync" not in sys.argv:
        cafe_sync.start(conn, LOCK)
    url = "http://127.0.0.1:%d" % srv.server_address[1]
    print("Cafe Manager running at", url, "(close this window to stop)")
    if "--no-browser" not in sys.argv:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass

if __name__ == "__main__":
    main()
