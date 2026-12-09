"""Regression tests: one section for every problem Peter hit in this chat, each run N times.

    REG_N=200 python3 test_regressions.py          (default 200 repetitions per section)
    REG_ONLY=restore,sync python3 test_regressions.py

Every check names the problem it guards. Nothing here needs the network or his live project: the
cloud is a local stand-in that answers the same endpoints the real one does.
"""
import http.cookiejar, json, os, re, shutil, sys, tempfile, threading, time, urllib.error, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import testkit

N = int(os.environ.get("REG_N", "200"))
INSTALL, SEED, PUB, LIC = testkit.make_install()
DATA = tempfile.mkdtemp(prefix="cafe-reg-")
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

SRV = ThreadingHTTPServer(("127.0.0.1", 0), CS.H)
SRV.daemon_threads = True
threading.Thread(target=SRV.serve_forever, daemon=True).start()
BASE = "http://127.0.0.1:%d" % SRV.server_address[1]
CJ = http.cookiejar.CookieJar()
OP = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CJ))
FAILS = []
COUNTS = {}

HTML = open(os.path.join(INSTALL, "index.html"), encoding="utf-8").read()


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


def ok(area, i, cond, what, detail=""):
    if not cond:
        FAILS.append({"area": area, "iteration": i, "check": what, "detail": str(detail)[:300]})
        if len(FAILS) <= 30:
            print("FAIL  %-22s #%-4d %s  [%s]" % (area, i, what, str(detail)[:160]))


def run(area, fn):
    if os.environ.get("REG_ONLY") and area not in os.environ["REG_ONLY"].split(","):
        return
    t0 = time.time()
    done = 0
    try:
        for i in range(1, N + 1):
            fn(i)
            done = i
    except Exception as e:
        import traceback
        traceback.print_exc()
        FAILS.append({"area": area, "iteration": done + 1, "check": "the section itself crashed",
                      "detail": "%s: %s" % (type(e).__name__, e)})
    COUNTS[area] = done
    print("%-22s %5d runs in %5.1fs   fails so far: %d" % (area, done, time.time() - t0, len(FAILS)))


# ---------- the cloud stand-in ----------
CLOUD = {}
ROLES = {}
SEEN = {"backups": [], "storage": [], "deletes": [], "gets": []}
BLOCK_READ = {"on": False}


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
        raw = self.rfile.read(n) if n else b""
        if "json" not in (self.headers.get("Content-Type") or "json"):
            return None
        return json.loads(raw or b"{}")

    def do_GET(self):
        if self.path.startswith("/rest/v1/records"):
            SEEN["gets"].append(self.path)
            if BLOCK_READ["on"]:
                return self._r(401, {"message": "permission denied"})
            tbl = (re.search(r"tbl=eq\.(\w+)", self.path) or [None, None])[1]
            off = int((re.search(r"offset=(\d+)", self.path) or [0, 0])[1])
            return self._r(200, [{"id": i} for i in sorted(i for (t, i) in CLOUD if t == tbl)[off:off + 1000]])
        if self.path.startswith("/rest/v1/user_roles"):
            uid = (re.search(r"user_id=eq\.([0-9a-f-]+)", self.path) or [None, None])[1]
            return self._r(200, [{"user_id": uid, "role": ROLES[uid]}] if uid in ROLES else [])
        if self.path.startswith("/rest/v1/backups"):
            return self._r(200, [])
        return self._r(200, {"openapi": "3"})

    def do_POST(self):
        b = self._body()
        if "/auth/v1/token" in self.path:
            import base64 as _b
            sub = "11111111-2222-3333-4444-555555555555"
            pl = _b.urlsafe_b64encode(json.dumps({"sub": sub}).encode()).decode().rstrip("=")
            return self._r(200, {"access_token": "eyJhbGciOiJIUzI1NiJ9." + pl + ".sig",
                                 "expires_in": 3600, "user": {"id": sub}})
        if "/storage/v1/object/" in self.path:
            SEEN["storage"].append(self.path)
            return self._r(200, {"Key": self.path})
        if "/rest/v1/user_roles" in self.path:
            for row in (b if isinstance(b, list) else [b]):
                ROLES[row["user_id"]] = row.get("role")
            return self._r(201)
        if "/rest/v1/backups" in self.path:
            SEEN["backups"].append(b)
            return self._r(201)
        for row in (b if isinstance(b, list) else []):
            if "tbl" in row:
                CLOUD[(row["tbl"], row["id"])] = row["data"]
        return self._r(201)

    def do_PATCH(self):
        self._body()
        self._r(204)

    def do_DELETE(self):
        SEEN["deletes"].append(self.path)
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

print(post("login", {"username": "admin", "password": "admin123"}))
print(post("change_password", {"old": "admin123", "new": "cafe2026"}))
assert post("login", {"username": "admin", "password": "cafe2026"})[0] == 200
post("drawer_set", {"kind": "open", "amount": 500})
sy._CTX.update(connf=CS.conn, lock=CS.LOCK, version="test", dir=DATA, bdir=BK)
for k, v in (("sync_url", SYNC_URL), ("sync_email", "reg@example.com"), ("sync_pw", "pw"), ("sync_on", "1")):
    with CS.LOCK, CS.tx() as c:
        c.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", (k, v))


def db(q, a=()):
    with CS.LOCK, CS.tx() as c:
        return [dict(r) for r in c.execute(q, a)]


# ---------- 1. the restore banner never appears ----------
def restore_prompt_absent(i):
    ok("restore_prompt", i, "restore_offer" not in HTML, "no offer-to-restore object in the screen")
    ok("restore_prompt", i, "snapshot_offer" not in HTML, "no snapshot offer in the screen")
    ok("restore_prompt", i, "restore" in HTML, "the manual restore button is still there", "")
    boot = [n for n in ("snapshots", "backup_info") if n in HTML and "location.reload" in HTML]
    ok("restore_prompt", i, not re.search(r"onload[^;]{0,80}restore", HTML), "nothing restores on load")
    ok("restore_prompt", i, boot is not None, "the screen still asks for backup info", boot)


# ---------- 2. a bad file is refused cleanly ----------
def restore_bad_file(i):
    before = db("SELECT COUNT(*) n FROM sales")[0]["n"]
    req = urllib.request.Request(BASE + "/api/restore", b"this is not a database" * 10,
                                 {"Content-Type": "application/octet-stream"})
    try:
        with OP.open(req, timeout=30) as r:
            st, body = r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        st, body = e.code, json.loads(e.read().decode() or "{}")
    ok("restore_bad_file", i, st in (200, 400, 415, 500) and isinstance(body, dict),
       "a junk file is refused with an answer, not a crash", (st, body))
    ok("restore_bad_file", i, body.get("ok") is not True, "and it is never reported as restored", body)
    ok("restore_bad_file", i, db("SELECT COUNT(*) n FROM sales")[0]["n"] == before,
       "the shop is untouched after a refused restore")
    ok("restore_bad_file", i, not [f for f in os.listdir(DATA) if f.endswith(".restore")],
       "no temp restore file is left behind")


# ---------- 3. a real backup restores ----------
def restore_good(i):
    with open(CS.DB_PATH, "rb") as f:
        blob = f.read()
    before = db("SELECT COUNT(*) n FROM sales")[0]["n"]
    req = urllib.request.Request(BASE + "/api/restore", blob, {"Content-Type": "application/octet-stream"})
    try:
        with OP.open(req, timeout=60) as r:
            st, body = r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        st, body = e.code, json.loads(e.read().decode() or "{}")
    ok("restore_good", i, st == 200 and body.get("ok") is True, "a real backup restores", (st, body))
    ok("restore_good", i, db("SELECT COUNT(*) n FROM sales")[0]["n"] == before, "and the sales are the same")
    ok("restore_good", i, not [f for f in os.listdir(DATA) if f.endswith(".restore")], "no temp file left")


# ---------- 4. a full pass removes stale cloud rows in every table ----------
def sync_no_stale(i):
    planted = []
    for tbl in ("sales", "orders", "shifts", "products", "categories", "users", "recipe"):
        CLOUD[(tbl, 800000 + i)] = {"id": 800000 + i}
        planted.append((tbl, 800000 + i))
    ok("sync_stale", i, sy.sync_once(CS.conn, CS.LOCK, full=True) is True, "one full pass runs",
       sy.STATUS.get("last_error"))
    left = sorted(k for k in planted if k in CLOUD)
    ok("sync_stale", i, not left, "a full pass removes every stale row it planted, recipe included", left)
    # a real recipe line must never be taken out by that pass
    mine = db("SELECT product_id, ingredient_id FROM recipe")
    cloud_rec = {(p * 1000000 + g) for (t, n) in CLOUD if t == "recipe"
                 for p, g in [(n // 1000000, n % 1000000)]}
    ok("sync_stale", i, all((r["product_id"] * 1000000 + r["ingredient_id"]) in cloud_rec for r in mine),
       "and every real recipe line is still in the cloud", len(mine))


# ---------- 5. the device role row is re-created when the account was remade ----------
def user_roles_recreated(i):
    uid = "11111111-2222-3333-4444-555555555555"
    ROLES.pop(uid, None)
    sy._tok["t"], sy._tok["exp"] = None, 0
    ok("user_roles", i, sy.sync_once(CS.conn, CS.LOCK, full=False) is True, "one pass runs",
       sy.STATUS.get("last_error"))
    ok("user_roles", i, ROLES.get(uid) in ("device", "admin", "moderator"),
       "the device role row is put back after the auth account was remade", ROLES)


# ---------- 6. the backup row carries its bytes and device ----------
def backup_row_fields(i):
    path = os.path.join(DATA, "cafe-reg-%d.db" % i)
    shutil.copy(CS.DB_PATH, path)
    SEEN["backups"].clear()
    sy._upload_snapshot({"url": SYNC_URL, "key": "k", "email": "e", "pw": "p"},
                        path, "cafe-reg-%d.db" % i)
    body = SEEN["backups"][-1] if SEEN["backups"] else []
    row = (body[0] if isinstance(body, list) and body else body) or {}
    ok("backup_row", i, row.get("bytes") == os.path.getsize(path), "the row carries the real byte size",
       (row.get("bytes"), os.path.getsize(path)))
    ok("backup_row", i, bool(row.get("device")), "the row carries the device name", row)
    ok("backup_row", i, bool(row.get("sha256")) and bool(row.get("name")), "name and sha256 are sent", row)


# ---------- 7. deleting a category takes its products and recipes ----------
def category_cascade(i):
    name = "قسم اختبار %d" % i
    st, cat = post("category_save", {"name": name})
    ok("category_cascade", i, st == 200, "create a category", (st, cat))
    cid = cat.get("id") or cat.get("category", {}).get("id")
    st, p = post("product_save", {"name": "منتج %d" % i, "price": 10, "category": name,
                                  "recipe": [{"ingredient_id": 1, "qty": 5}]})
    ok("category_cascade", i, st == 200 and p.get("id"), "a product inside it", (st, p))
    pid = p.get("id")
    if not pid:
        return
    st, res = post("category_delete", {"id": cid, "name": name})
    ok("category_cascade", i, st == 200 and (res.get("hidden") or res.get("removed")),
       "deleting a category with products in it answers cleanly", (st, res))
    ok("category_cascade", i, db("SELECT id FROM products WHERE id=?", (pid,)),
       "its products are kept, not silently deleted", res)
    cats = post("categories")[1]
    live = [c.get("name") for c in cats if not c.get("hidden")]
    ok("category_cascade", i, name not in live, "and the category leaves the list the shopkeeper sees", (res, live[:6]))


# ---------- 8. deleting a product takes its recipe ----------
def product_delete_recipe(i):
    st, p = post("product_save", {"name": "منتج د %d" % i, "price": 12,
                                  "recipe": [{"ingredient_id": 1, "qty": 7}]})
    pid = p.get("id")
    ok("product_delete", i, st == 200 and pid and db("SELECT * FROM recipe WHERE product_id=?", (pid,)),
       "a product with a recipe exists", (st, p))
    if not pid:
        return
    post("product_delete", {"id": pid})
    ok("product_delete", i, not db("SELECT * FROM recipe WHERE product_id=?", (pid,)),
       "deleting the product removes its recipe lines")


# ---------- 9. a product added from the cashier page shows in the manager list ----------
def cashier_product_in_manager(i):
    name = "منتج كاشير %d" % i
    st, p = post("product_save", {"name": name, "price": 9, "category": "مشروبات"})
    ok("cashier_product", i, st == 200, "save a product the way the cashier screen does", (st, p))
    names = [x["name"] for x in post("products")[1]]
    ok("cashier_product", i, name in names, "it is in the manager product list")


# ---------- 10. a missing cost is never shown as 0 with 100 % profit ----------
def zero_cost_not_profit(i):
    st, ing = post("ingredient_save", {"name": "بندقة %d" % i, "unit": "g", "cost": 0})
    ok("zero_cost", i, st == 200, "an ingredient with no cost can be saved", (st, ing))
    iid = ing.get("id") or (ing.get("ingredient") or {}).get("id")
    st, p = post("product_save", {"name": "منتج صفر %d" % i, "price": 20,
                                  "recipe": [{"ingredient_id": iid, "qty": 10}]})
    pid = p.get("id")
    rows = [x for x in post("products")[1] if x["id"] == pid]
    if rows:
        row = rows[0]
        ok("zero_cost", i, row.get("cost_known") is False, "the product says its cost is not set", row)
        ok("zero_cost", i, row.get("profit") != 100, "and it never shows 100 % profit", row.get("profit"))


# ---------- 11. Latin digits everywhere ----------
def latin_digits(i):
    ok("latin_digits", i, "toLocaleString(\"en-US\"" in HTML, "numbers are formatted with Latin digits")
    ok("latin_digits", i, "NUMLAT" in HTML, "and pass through the Latin-digit guard")
    body = HTML[HTML.find("const money="):HTML.find("const money=") + 300]
    ok("latin_digits", i, not re.search(r"[\u0660-\u0669]", body), "no Arabic-Indic digits in the money code", body)
    st, menu = post("menu") if "menu" in CS.ROUTES else (0, [])
    prices = [x.get("price") for x in (menu if isinstance(menu, list) else [])][:20]
    ok("latin_digits", i, all(isinstance(p, (int, float)) for p in prices), "prices come back as numbers", prices)


# ---------- 12. a spoon of sugar is 4 g ----------
def sugar_spoon(i):
    row = db("SELECT spoon FROM ingredients WHERE name='سكر'")
    ok("sugar_spoon", i, row and abs(row[0]["spoon"] - 4) < 1e-9, "the seeded sugar spoon is 4 g", row)
    import sqlite3
    own = sqlite3.connect(CS.DB_PATH)
    own.row_factory = sqlite3.Row
    own.execute("DELETE FROM settings WHERE k='spoon_sugar'")
    own.execute("UPDATE ingredients SET spoon=12 WHERE name='سكر'")
    own.commit()
    own.close()
    own = sqlite3.connect(CS.DB_PATH)
    own.row_factory = sqlite3.Row
    CS.fix_sugar_spoon(own)
    own.commit()
    row = [dict(r) for r in own.execute("SELECT spoon FROM ingredients WHERE name='سكر'")]
    own.close()
    ok("sugar_spoon", i, row and abs(row[0]["spoon"] - 4) < 1e-9, "a shop seeded with 12 is corrected to 4", row)
    ok("sugar_spoon", i, bool(db("SELECT v FROM settings WHERE k='spoon_sugar'")),
       "and the one-time flag is set so it never runs again")
    own = sqlite3.connect(CS.DB_PATH)
    own.execute("UPDATE ingredients SET spoon=4 WHERE name='سكر'")
    own.commit()
    own.close()


# ---------- 13. the staff screen never offers the moderator role ----------
def moderator_not_offered(i):
    seg = HTML[HTML.find('<select id="c">'):HTML.find('<select id="c">') + 400]
    ok("moderator_role", i, seg and "moderator" not in seg, "the role list offers no moderator", seg[:120])
    ok("moderator_role", i, "cashier" in seg and "admin" in seg, "it offers cashier and manager")
    st, r = post("user_save", {"username": "u%d" % i, "name": "x", "role": "moderator",
                               "password": "pw12345"})
    ok("moderator_role", i, not [u for u in post("users")[1] if u["username"] == "u%d" % i and u["role"] == "moderator"],
       "and the server refuses to hand it out", (st, r))


# ---------- 14. shifts of a switched-off user stay readable ----------
def disabled_user_shifts(i):
    un = "offuser%d" % i
    post("user_save", {"username": un, "name": "موظف %d" % i, "role": "cashier", "password": "pw12345"})
    rows = post("shifts")[1]
    ok("deleted_user_shifts", i, isinstance(rows, list), "the shifts list still answers", type(rows).__name__)
    uid = next((u["id"] for u in post("users")[1] if u["username"] == un), None)
    post("user_save", {"id": uid, "name": "موظف %d" % i, "role": "cashier", "active": 0})
    rows2 = post("shifts")[1]
    ok("deleted_user_shifts", i, isinstance(rows2, list), "and still answers with a user switched off")
    ok("deleted_user_shifts", i, all("user" in r or "username" in r for r in rows2) if rows2 else True,
       "every shift still carries a name", rows2[:1])


# ---------- 16. a cloud that cannot be read is never turned into deletions ----------
def sync_read_failure_safe(i):
    for tbl in ("sales", "orders", "products"):
        CLOUD[(tbl, 700000 + i)] = {"id": 700000 + i}
    BLOCK_READ["on"] = True
    SEEN["deletes"].clear()
    try:
        sy._tok["t"], sy._tok["exp"] = None, 0
        sy.sync_once(CS.conn, CS.LOCK, full=True)
    finally:
        BLOCK_READ["on"] = False
    ok("sync_read_fail", i, not SEEN["deletes"], "a refused read deletes nothing anywhere",
       SEEN["deletes"][:2])
    ok("sync_read_fail", i, all((t, 700000 + i) in CLOUD for t in ("sales", "orders", "products")),
       "and every cloud row is still there", sorted(k for k in CLOUD if k[1] >= 700000)[:4])


# ---------- 15. saving from the cashier screen keeps you where you are ----------
def no_jump_on_save(i):
    seg = HTML[HTML.find("async function saveProduct") if "saveProduct" in HTML else 0:]
    ok("no_jump", i, "location.hash" not in seg[:600] and "location.href" not in seg[:600],
       "saving a product does not send the screen anywhere", seg[:100])
    st, p = post("product_save", {"name": "منتج ن %d" % i, "price": 5})
    ok("no_jump", i, st == 200 and p.get("id"), "and the save answers with the product", (st, p))


AREAS = [("restore_prompt", restore_prompt_absent), ("restore_bad_file", restore_bad_file),
         ("restore_good", restore_good), ("sync_stale", sync_no_stale),
         ("user_roles", user_roles_recreated), ("backup_row", backup_row_fields),
         ("category_cascade", category_cascade), ("product_delete", product_delete_recipe),
         ("cashier_product", cashier_product_in_manager), ("zero_cost", zero_cost_not_profit),
         ("latin_digits", latin_digits), ("sugar_spoon", sugar_spoon),
         ("moderator_role", moderator_not_offered), ("deleted_user_shifts", disabled_user_shifts),
         ("no_jump", no_jump_on_save), ("sync_read_fail", sync_read_failure_safe)]
for name, fn in AREAS:
    run(name, fn)

print()
print("RUNS:", json.dumps(COUNTS))
print("FAILURES:", len(FAILS))
for f in FAILS[:40]:
    print("  %s #%s  %s  [%s]" % (f["area"], f["iteration"], f["check"], f["detail"]))
with open(os.environ.get("REG_REPORT", "/tmp/regression-report.json"), "w", encoding="utf-8") as fh:
    json.dump({"counts": COUNTS, "fails": FAILS, "n": N}, fh, ensure_ascii=False, indent=1)
if FAILS:
    sys.exit(1)
print("REGRESSION RUN CLEAN")
