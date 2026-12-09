"""Stress run: every feature through thousands of randomised repetitions, in one process, against
the local stand-in for the cloud. Nothing here touches the owner's live Supabase project.

    STRESS_N=5500 python test_stress.py

Writes /tmp/stress-report.json with the counts actually run and every failure with its steps.
"""
import http.cookiejar, json, os, random, re, sys, tempfile, threading, time, urllib.error, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import testkit

N = int(os.environ.get("STRESS_N", "5500"))
CAP = float(os.environ.get("STRESS_CAP", "240"))          # seconds per area before it stops early
INSTALL, SEED, PUB, LIC = testkit.make_install()
DATA = tempfile.mkdtemp(prefix="cafe-stress-")
BK = os.path.join(DATA, "backups")
os.makedirs(BK, exist_ok=True)
os.environ["CAFE_DATA"] = DATA
os.environ["CAFE_BACKUP_DIR"] = BK
os.environ["CAFE_MACHINE"] = testkit.FIXED_MACHINE
sys.path.insert(0, INSTALL)
import cafe_server as CS
import cafe_sync as sy

CS.lic.PUBLIC_KEY = PUB
assert CS.activate(), CS.LIC

from http.server import ThreadingHTTPServer
SRV = ThreadingHTTPServer(("127.0.0.1", 0), CS.H)
SRV.daemon_threads = True
threading.Thread(target=SRV.serve_forever, daemon=True).start()
BASE = "http://127.0.0.1:%d" % SRV.server_address[1]
CJ = http.cookiejar.CookieJar()
OP = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CJ))
rnd = random.Random(20261209)
FAILS = []
COUNTS = {}


def post(name, data=None):
    req = urllib.request.Request(BASE + "/api/" + name, json.dumps(data or {}).encode(),
                                 {"Content-Type": "application/json"})
    try:
        with OP.open(req, timeout=30) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode() or "{}")
        except Exception:
            return e.code, {}


def ok(area, i, cond, steps, detail=""):
    if not cond:
        FAILS.append({"area": area, "iteration": i, "steps": steps, "detail": str(detail)[:400]})
        if len(FAILS) <= 40:
            print("FAIL  %-16s #%-5d %s   [%s]" % (area, i, steps, str(detail)[:200]))


def run(area, fn):
    t0 = time.time()
    done = 0
    start = int(os.environ.get("STRESS_START", "1"))
    try:
        for i in range(start, N + 1):
            if time.time() - t0 > CAP:
                print("  %s: stopped at %d of %d (time cap)" % (area, i - 1, N))
                break
            fn(i)
            done = i
    except Exception as e:
        import traceback
        traceback.print_exc()
        FAILS.append({"area": area, "iteration": done + 1, "steps": "the loop itself crashed",
                      "detail": "%s: %s" % (type(e).__name__, e)})
    COUNTS[area] = done
    print("%-18s %5d runs in %5.1fs   fails so far: %d" % (area, done, time.time() - t0, len(FAILS)))


# ---------- log in ----------
print(post("login", {"username": "admin", "password": "admin123"}))
print(post("change_password", {"old": "admin123", "new": "cafe2026"}))
assert post("login", {"username": "admin", "password": "cafe2026"})[0] == 200
post("drawer_set", {"kind": "open", "amount": 500})
PRODS = post("products")[1]
INGS = post("ingredients")[1]
TABLES = post("tables")[1]["tables"]
print("seeded: %d products, %d stock items, %d tables" % (len(PRODS), len(INGS), len(TABLES)))


def topup():
    for it in post("ingredients")[1]:
        post("stock_in", {"ingredient_id": it["id"], "qty": 5000000, "cost_total": 0})


def free_table():
    for t in post("tables")[1]["tables"]:
        if not t.get("order"):
            return t
    return None


# ---------- 1. cashier: order, pay, void ----------
_CACHE = {"prods": None, "n": 0}
FIRST = int(os.environ.get("STRESS_START", "1"))


def cached_products():
    _CACHE["n"] += 1
    if _CACHE["prods"] is None or _CACHE["n"] % 500 == 0:
        _CACHE["prods"] = post("products")[1]
    return _CACHE["prods"]


def sale_cycle(i):
    if i == FIRST or i % 250 == 0:
        topup()
    p = cached_products()
    t = free_table()
    if not t:
        ok("sale", i, False, "no free table left", "all tables busy")
        return
    pick = rnd.sample(p, min(3, len(p)))
    items = [{"id": x["id"], "qty": rnd.randint(1, 3)} for x in pick]
    st, o = post("order_save", {"table_id": t["id"], "items": items})
    ok("sale", i, st == 200 and o.get("id"), "order_save table %s with %d lines" % (t["name"], len(items)), (st, o))
    if st != 200:
        return
    want = sum(next(x["price"] for x in p if x["id"] == it["id"]) * it["qty"] for it in items)
    ok("sale", i, abs(o["total"] - want) < 0.011, "the order total is the sum of its lines", (o["total"], want))
    tendered = o["total"] + rnd.choice([0, 5, 10, 50])
    st, paid = post("order_pay", {"order_id": o["id"], "tendered": tendered})
    ok("sale", i, st == 200 and abs(paid.get("change", -1) - (tendered - o["total"])) < 0.011,
       "order_pay tendered %.2f on a %.2f order" % (tendered, o["total"]), (st, paid))
    if st == 200:
        ok("sale", i, free_table() is not None, "the table is free again after paying")
    if st == 200 and i % 25 == 0:
        rows = [s for s in post("sales")[1] if s.get("order_no") == o["no"]]
        ok("sale", i, len(rows) == 1 and abs(rows[0]["total"] - o["total"]) < 0.011,
           "the paid order is one sale with the same total", rows[:1])
        if rows and i % 75 == 0:
            st, v = post("sale_void", {"id": rows[0]["id"], "reason": "اختبار"})
            ok("sale", i, st == 200, "sale_void with a reason", (st, v))


# ---------- 2. products: add, edit, delete ----------
def product_crud(i):
    name = "منتج اختبار %d" % i
    st, r = post("product_save", {"name": name, "category": "إضافة منتجات", "price": 10 + (i % 7),
                                  "mode": "unit", "unit_ingredient_id": 0})
    ok("product", i, st == 200 and r.get("id"), "create a sold-as-is product with its own stock item", (st, r))
    if st != 200:
        return
    pid = r["id"]
    listed = {p["name"]: p for p in post("products")[1]}
    ok("product", i, name in listed, "it is on the products screen", name)
    st, r2 = post("product_save", {"id": pid, "name": name, "category": "إضافة منتجات",
                                   "price": 20 + (i % 5), "mode": "unit", "unit_ingredient_id": 0})
    ok("product", i, st == 200, "edit its price", (st, r2))
    listed = {p["name"]: p for p in post("products")[1]}
    ok("product", i, listed.get(name, {}).get("price") == 20 + (i % 5), "the new price is saved",
       listed.get(name, {}).get("price"))
    st, d = post("product_delete", {"id": pid})
    ok("product", i, st == 200 and d.get("removed") == 1, "delete it for good (no sales behind it)", (st, d))
    ok("product", i, name not in {p["name"] for p in post("products")[1]}, "it is gone from the list")


# ---------- 3. pack maths ----------
def pack_maths(i):
    size = rnd.choice([6, 12, 24, 30, 48])
    price = rnd.randint(20, 600)
    name = "كانز اختبار %d" % i
    st, r = post("product_save", {"name": name, "category": "إضافة منتجات", "price": price / size * 2.5,
                                  "mode": "unit", "unit_ingredient_id": 0,
                                  "unit_cost": round(price / size, 4)})
    ok("pack", i, st == 200, "save a product with a carton of %d for %d" % (size, price), (st, r))
    if st != 200:
        return
    ing = {x["name"]: x for x in post("ingredients")[1]}.get(name)
    want = round(price / size, 4)
    ok("pack", i, ing and abs(ing["cost"] - want) < 1e-6, "the unit cost is the carton divided by its size",
       (ing and ing["cost"], want))
    if ing:
        prod = {p["name"]: p for p in post("products")[1]}.get(name, {})
        ok("pack", i, prod.get("cost_known") is True and abs(prod.get("cost", -1) - want) < 1e-6,
           "the product carries that cost, not zero", prod.get("cost"))
        ok("pack", i, prod.get("price", 0) > prod.get("cost", 1e9), "the selling price is above the cost",
           (prod.get("price"), prod.get("cost")))
    post("product_delete", {"id": r["id"]})


# ---------- 4. stock rules ----------
def stock_rules(i):
    it = rnd.choice(post("ingredients")[1])
    before = it["stock"]
    q = rnd.randint(1, 5000)
    st, r = post("stock_in", {"ingredient_id": it["id"], "qty": q, "cost_total": rnd.choice([0, 50, 120])})
    ok("stock", i, st == 200, "receive %d of %s" % (q, it["name"]), (st, r))
    now = {x["id"]: x for x in post("ingredients")[1]}[it["id"]]
    ok("stock", i, abs(now["stock"] - (before + q)) < 0.001, "the count went up by exactly what came in",
       (before, now["stock"], q))
    ok("stock", i, now["cost"] >= 0, "the cost never goes negative", now["cost"])
    out = min(q, rnd.randint(1, q))
    st, r2 = post("stock_out", {"ingredient_id": it["id"], "qty": out,
                                "kind": rnd.choice(["waste", "adjust"]), "note": "اختبار"})
    ok("stock", i, st == 200, "take %d back out as waste/adjust" % out, (st, r2))
    now2 = {x["id"]: x for x in post("ingredients")[1]}[it["id"]]
    ok("stock", i, now2["stock"] >= 0, "the shelf never goes below zero", now2["stock"])
    ok("stock", i, abs(now2["stock"] - (now["stock"] - out)) < 0.001, "the count went down by what went out",
       (now["stock"], now2["stock"], out))


# ---------- 5. categories ----------
def categories(i):
    name = "قسم اختبار %d" % i
    st, r = post("category_save", {"name": name})
    ok("category", i, st == 200, "add a category", (st, r))
    names = [c["name"] for c in post("categories")[1]]
    ok("category", i, name in names, "it is in the list", names[-3:])
    st, r = post("category_delete", {"name": name})
    ok("category", i, st == 200 and r.get("removed") == 1, "an empty category is removed for good", (st, r))
    ok("category", i, name not in [c["name"] for c in post("categories")[1]], "it is gone from the list")
    # one with a product behind it comes off the list and leaves the product alone
    pname = "منتج القسم %d" % i
    st, pr = post("product_save", {"name": pname, "category": name, "price": 12, "mode": "unit",
                                   "unit_ingredient_id": 0})
    st, r = post("category_delete", {"name": name})
    ok("category", i, st == 200 and r.get("hidden") == 1, "a category with a product is hidden, not deleted", (st, r))
    ok("category", i, pname in {p["name"] for p in post("products")[1]}, "its product is still there")
    post("product_delete", {"id": pr["id"]})


# ---------- 6. staff and the moderator role ----------
def staff(i):
    mod = [u for u in post("users")[1] if u["role"] == "moderator"]
    ok("staff", i, len(mod) == 1, "there is exactly one moderator", mod[:1])
    mid = mod[0]["id"]
    st, r = post("user_save", {"id": mid, "name": mod[0]["name"], "role": "cashier", "active": 1})
    ok("staff", i, st == 200 and [u for u in post("users")[1] if u["id"] == mid][0]["role"] == "moderator",
       "the moderator cannot be demoted from the screen", (st, r))
    st, r = post("user_save", {"id": mid, "name": mod[0]["name"], "role": "moderator", "active": 0})
    ok("staff", i, st == 200 and [u for u in post("users")[1] if u["id"] == mid][0]["active"] == 1,
       "the moderator cannot be switched off", (st, r))
    uname = "cashstress"
    uid = next((u["id"] for u in post("users")[1] if u["username"] == uname), None)
    if not uid:
        st, r = post("user_save", {"username": uname, "name": "كاشير اختبار", "role": "cashier",
                                   "password": "stresspw1"})
        ok("staff", i, st == 200, "create a cashier", (st, r))
        uid = next((u["id"] for u in post("users")[1] if u["username"] == uname), None)
    if uid:
        st, r = post("user_save", {"id": uid, "name": "كاشير اختبار", "role": "moderator", "active": 1})
        after = [u for u in post("users")[1] if u["id"] == uid][0]
        ok("staff", i, after["role"] != "moderator", "the moderator role cannot be handed to anyone", after["role"])
        st, r = post("user_save", {"id": uid, "name": "كاشير اختبار", "role": "cashier", "active": 0})
        ok("staff", i, st == 200, "a cashier can be switched off", (st, r))
        if i % 50 == 0:
            st, r = post("user_save", {"id": uid, "name": "كاشير اختبار", "role": "cashier", "active": 1,
                                       "password": "stresspw2"})
            ok("staff", i, st == 200, "and switched back on with a new password", (st, r))
        else:
            st, r = post("user_save", {"id": uid, "name": "كاشير اختبار", "role": "cashier", "active": 1})
            ok("staff", i, st == 200, "and switched back on", (st, r))


# ---------- 7. settings ----------
def settings(i):
    name = "كافيه %d" % i
    st, r = post("settings", {"save": {"cafe_name": name, "currency": "EGP", "tax_pct": str(i % 20)}})
    ok("settings", i, st == 200 and r.get("cafe_name") == name, "save the shop settings", (st, r))
    pub = post("settings_public")[1]
    ok("settings", i, pub.get("cafe_name") == name, "the name comes back", pub.get("cafe_name"))
    ok("settings", i, pub.get("version") == "3.0", "the version is still 3.0", pub.get("version"))
    ok("settings", i, post("settings")[1].get("cafe_name") == name, "the manager sees the same name")


# ---------- 8. sync mirroring against the local stand-in ----------
CLOUD = {}
CSTAT = {}


class Fake(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _r(self, code, obj=None):
        self.send_response(code)
        self.end_headers()
        if obj is not None:
            self.wfile.write(json.dumps(obj).encode())

    def _body(self):
        n = int(self.headers.get("Content-Length", 0) or 0)
        return json.loads(self.rfile.read(n) or b"{}") if n else None

    def do_GET(self):
        if self.path.startswith("/rest/v1/records"):
            m = re.search(r"tbl=eq\.(\w+)", self.path)
            tbl = m[1] if m else None
            off = int((re.search(r"offset=(\d+)", self.path) or [0, 0])[1])
            return self._r(200, [{"id": i} for i in sorted(i for (t, i) in CLOUD if t == tbl)[off:off + 1000]])
        return self._r(200, {"openapi": "3"})

    def do_POST(self):
        b = self._body()
        if "/auth/v1/token" in self.path:
            return self._r(200, {"access_token": "T", "expires_in": 3600})
        if "/storage/v1/object/" in self.path:
            return self._r(200, {"Key": self.path})
        for row in b:
            CLOUD[(row["tbl"], row["id"])] = row["data"]
        return self._r(201)

    def do_PATCH(self):
        CSTAT.update(self._body())
        self._r(204)

    def do_DELETE(self):
        m = re.search(r"tbl=eq\.(\w+)&id=in\.\(([\d,]+)\)", self.path)
        if m:
            for one in m[2].split(","):
                CLOUD.pop((m[1], int(one)), None)
        m2 = re.search(r"tbl=eq\.(\w+)&id=eq\.(\d+)", self.path)
        if m2:
            CLOUD.pop((m2[1], int(m2[2])), None)
        self._r(204)


FSRV = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
FSRV.daemon_threads = True
threading.Thread(target=FSRV.serve_forever, daemon=True).start()
SYNC_URL = "http://127.0.0.1:%d" % FSRV.server_address[1]
sy._CTX.update(connf=CS.conn, lock=CS.LOCK, version="test", dir=DATA, bdir=BK)
for k, v in (("sync_url", SYNC_URL), ("sync_email", "stress@example.com"), ("sync_pw", "pw"), ("sync_on", "1")):
    with CS.LOCK, CS.tx() as c:
        c.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", (k, v))


def sync_mirror(i):
    with CS.LOCK, CS.tx() as c:
        c.execute("INSERT INTO expenses(ts,category,amount,note,user) VALUES(?,?,?,'', 'admin')",
                  ("2026-02-01 10:00:%02d" % (i % 60), "اختبار", 1 + (i % 9)))
    full = (i % 50 == 0)
    if full:                                   # plant a row the laptop does not have, every 50th run
        CLOUD[("sales", 900000 + i)] = {"id": 900000 + i, "total": 55}
        CLOUD[("orders", 900000 + i)] = {"id": 900000 + i}
    ok("sync", i, sy.sync_once(CS.conn, CS.LOCK, full=full) is True, "one sync pass (full=%s)" % full,
       sy.STATUS.get("last_error"))
    if full:
        ok("sync", i, ("sales", 900000 + i) not in CLOUD, "a full pass removes a cloud sale the laptop lacks",
           sorted(k for k in CLOUD if k[1] >= 900000)[:3])
        ok("sync", i, ("orders", 900000 + i) not in CLOUD, "and the matching order row too", "")
    with CS.LOCK, CS.tx() as c:
        n_local = c.execute("SELECT COUNT(*) n FROM expenses").fetchone()["n"]
    n_cloud = len([k for k in CLOUD if k[0] == "expenses"])
    ok("sync", i, n_cloud == n_local, "the cloud holds exactly the laptop's expense rows", (n_cloud, n_local))


# ---------- 9. restore from a file ----------
def restore_file(i):
    if i % 20 == 0:
        for f in os.listdir(BK):
            try:
                os.remove(os.path.join(BK, f))
            except OSError:
                pass
    with CS.LOCK, CS.tx() as c:
        before = c.execute("SELECT COUNT(*) n FROM sales").fetchone()["n"]
    with open(CS.DB_PATH, "rb") as f:
        blob = f.read()
    req = urllib.request.Request(BASE + "/api/restore", blob, {"Content-Type": "application/octet-stream"})
    try:
        with OP.open(req, timeout=60) as r:
            st, body = r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        st, body = e.code, {"error": "http"}
    ok("restore", i, st == 200 and body.get("ok") is True, "restore the shop from a file", (st, body))
    with CS.LOCK, CS.tx() as c:
        after = c.execute("SELECT COUNT(*) n FROM sales").fetchone()["n"]
    ok("restore", i, after == before, "the sales are exactly what they were", (before, after))
    ok("restore", i, not [f for f in os.listdir(DATA) if f.endswith(".restore")], "no temp file is left behind")


# ---------- 10. license ----------
def license(i):
    ok("license", i, CS.LIC.get("ok") is True, "the signed licence is accepted", CS.LIC)
    ok("license", i, bool(CS.MACHINE) and len(CS.MACHINE.split("-")) == 6, "the machine code is a real one",
       CS.MACHINE)


AREAS = [("sale", sale_cycle), ("product", product_crud), ("pack", pack_maths), ("stock", stock_rules),
         ("category", categories), ("staff", staff), ("settings", settings), ("sync", sync_mirror),
         ("restore", restore_file), ("license", license)]
only = os.environ.get("STRESS_ONLY", "")
for name, fn in AREAS:
    if only and name not in only.split(","):
        continue
    run(name, fn)

print()
print("RUNS:", json.dumps(COUNTS))
print("FAILURES:", len(FAILS))
for f in FAILS[:60]:
    print("  %s #%s  %s   [%s]" % (f["area"], f["iteration"], f["steps"], f["detail"]))
REPORT = os.environ.get("STRESS_REPORT", "/tmp/stress-report.json")
with open(REPORT, "w", encoding="utf-8") as fh:
    json.dump({"counts": COUNTS, "fails": FAILS, "n": N}, fh, ensure_ascii=False, indent=1)
print("report: " + REPORT)
if FAILS:
    sys.exit(1)
print("STRESS RUN CLEAN")
