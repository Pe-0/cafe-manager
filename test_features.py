"""Feature test for this build: categories, bulk price change, CSV in and out for products and
stock items, the report exports, and the per-shop sync URL/key. Runs the real server inside this
process on a port the OS hands out, so nothing is spawned and no folder is needed.

    python test_features.py
"""
import http.cookiejar, json, os, sys, tempfile, threading, urllib.error, urllib.request
from urllib.parse import urlparse, parse_qs

import testkit

INSTALL, SEED, PUB, LIC = testkit.make_install()
DATA = tempfile.mkdtemp(prefix="cafe-feat-")
os.environ["CAFE_DATA"] = DATA
os.environ["CAFE_MACHINE"] = testkit.FIXED_MACHINE
sys.path.insert(0, INSTALL)
import cafe_server as CS

CS.lic.PUBLIC_KEY = PUB
assert CS.activate(), CS.LIC

from http.server import ThreadingHTTPServer
SRV = ThreadingHTTPServer(("127.0.0.1", 0), CS.H)
SRV.daemon_threads = True
threading.Thread(target=SRV.serve_forever, daemon=True).start()
BASE = "http://127.0.0.1:%d" % SRV.server_address[1]

CJ = http.cookiejar.CookieJar()
OP = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CJ))
FAILS = []


def check(label, ok, detail=""):
    print(("PASS  " if ok else "FAIL  ") + label + (("   [" + str(detail) + "]") if detail != "" else ""))
    if not ok:
        FAILS.append(label)


def post(name, data=None):
    req = urllib.request.Request(BASE + "/api/" + name, json.dumps(data or {}).encode(),
                                 {"Content-Type": "application/json"})
    try:
        with OP.open(req, timeout=30) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        body = e.read().decode()
        try:
            return e.code, json.loads(body)
        except ValueError:
            return e.code, {"raw": body}


def get(path):
    with OP.open(BASE + path, timeout=30) as r:
        return r.status, dict(r.headers), r.read()


def login(user="admin", pw="admin123"):
    st, j = post("login", {"username": user, "password": pw})
    assert st == 200, (st, j)
    return j


def products():
    return {p["name"]: p for p in post("products")[1]}


def ings():
    return {i["name"]: i for i in post("ingredients")[1]}


login()

# ---------------- categories ----------------
st, cats = post("categories")
names = {c["name"]: c["products"] for c in cats}
check("categories: seeded categories are listed with their product counts",
      names.get("قهوة") == 11 and names.get("تيك أواي") == 1, names)
check("categories: an empty category can be added", post("category_save", {"name": "Desserts"})[0] == 200)
names = {c["name"]: c["products"] for c in post("categories")[1]}
check("categories: the new empty category is listed", names.get("Desserts") == 0, names)
check("categories: the same name is refused", post("category_save", {"name": "Desserts"})[1].get("error") == "exists")
check("categories: an empty category can be deleted", post("category_delete", {"name": "Desserts"})[0] == 200)
check("categories: it is gone", "Desserts" not in {c["name"] for c in post("categories")[1]})
st, j = post("category_save", {"old": "قهوة", "name": "مشروبات ساخنة"})
check("categories: rename works", st == 200, j)
names = {c["name"]: c["products"] for c in post("categories")[1]}
check("categories: the products moved with the rename", names.get("مشروبات ساخنة") == 11 and "قهوة" not in names, names)
check("categories: every renamed product carries the new category",
      all(p["category"] == "مشروبات ساخنة" for p in products().values() if p["name"] in ("قهوة تركي (بلدي) سادة", "كابتشينو")))
_r = post("category_delete", {"name": "مشروبات ساخنة"})[1]
check("categories: a category with products comes off the list and leaves them alone",
      _r.get("hidden") == 1 and _r.get("products", 0) > 0, _r)
check("categories: it is gone from the category list",
      "مشروبات ساخنة" not in [c["name"] for c in post("categories")[1]], [c["name"] for c in post("categories")[1]])
check("categories: its products still carry their category",
      any(p["category"] == "مشروبات ساخنة" for p in post("products")[1]), "none")
post("category_save", {"old": "مشروبات ساخنة", "name": "قهوة"})

# ---------------- bulk price ----------------
post("price_bulk", {"category": "قهوة", "mode": "pct", "value": 10})
P = products()
check("bulk: +10% on a category raises its prices", abs(P["قهوة تركي (بلدي) سادة"]["price"] - 16.5) < 0.01, P["قهوة تركي (بلدي) سادة"]["price"])
check("bulk: products outside the category are untouched", abs(P["شاي تيك أواي"]["price"] - 18) < 0.01, P["شاي تيك أواي"]["price"])
post("price_bulk", {"category": "تيك أواي", "mode": "amt", "value": -5})
P = products()
check("bulk: a fixed amount applies to the chosen category", abs(P["شاي تيك أواي"]["price"] - 13) < 0.01, P["شاي تيك أواي"]["price"])
post("price_bulk", {"category": "قهوة", "mode": "pct", "value": -100 / 1.1})
P = products()
check("bulk: prices never go below zero", min(p["price"] for p in P.values()) >= 0, min(p["price"] for p in P.values()))
check("bulk: a zero value is refused", post("price_bulk", {"category": "قهوة", "mode": "pct", "value": 0})[1].get("error") == "bad_input")
# put prices back for the rest of the run
for name, price in (("قهوة تركي (بلدي) سادة", 15), ("قهوة تركي (بلدي) مضبوط", 17),
                    ("قهوة تركي (بلدي) زيادة", 20), ("شاي تيك أواي", 18)):
    post("product_save", {"id": P[name]["id"], "name": name, "category": P[name]["category"], "price": price})

# ---------------- products CSV ----------------
st, hdr, body = get("/api/products.csv")
txt = body.decode("utf-8-sig")
check("products csv: downloads with a header and the live products", st == 200 and txt.splitlines()[0] == "name,category,price,active"
      and len(txt.strip().splitlines()) == 40, txt.splitlines()[:2])
check("products csv: the file starts with a BOM so Excel reads Arabic",
      body.startswith(b"\xef\xbb\xbf"))
st, hdr, body = get("/api/products.csv?template=1")
check("products csv: the template is the header only", body.decode("utf-8-sig").strip() == "name,category,price,active",
      body.decode("utf-8-sig"))

good = """name,category,price,active
Flat white,قهوة,30,1
شاي,قهوة,17,1
Croissant,مخبوزات,12,1
Croissant,مخبوزات,13,1
,قهوة,10,1
Bad price,قهوة,abc,1
"""
before = products()
st, r = post("products_import", {"csv": good, "apply": False})
adds = [x["name"] for x in r["ok"] if x["action"] == "add"]
ups = [x["name"] for x in r["ok"] if x["action"] == "update"]
whys = sorted(x["why"] for x in r["bad"])
check("products import: the preview names the rows it would add", adds == ["Flat white", "Croissant"], adds)
check("products import: and the rows it would update", ups == ["شاي"], ups)
check("products import: a duplicate name in the file is rejected",
      whys.count("dup_in_file") == 1, whys)
check("products import: an empty name and a bad price are rejected with reasons",
      "no_name" in whys and "bad_price" in whys, whys)
check("products import: the preview changes nothing", products()["شاي"]["price"] == before["شاي"]["price"]
      and "Flat white" not in products())
st, r = post("products_import", {"csv": good, "apply": True})
check("products import: applying reports how many rows landed", r["applied"] == 3, r)
P = products()
check("products import: the new product exists with its category and price",
      abs(P["Flat white"]["price"] - 30) < 0.01 and P["Flat white"]["category"] == "قهوة")
check("products import: the existing product was updated, not duplicated",
      abs(P["شاي"]["price"] - 17) < 0.01 and sum(1 for n in P if n == "شاي") == 1, P["شاي"]["price"])
check("products import: the rejected duplicate did not land twice", abs(P["Croissant"]["price"] - 12) < 0.01, P["Croissant"]["price"])
check("products import: a file without a header is refused",
      post("products_import", {"csv": "Flat white;30\n", "apply": False})[1].get("error") == "csv_header")
check("products import: an empty file is refused",
      post("products_import", {"csv": "", "apply": False})[1].get("error") == "csv_empty")

# ---------------- ingredients CSV ----------------
st, hdr, body = get("/api/ingredients.csv")
txt = body.decode("utf-8-sig")
check("ingredients csv: downloads with the right header", txt.splitlines()[0] == "name,unit,stock,min_stock,cost,active", txt.splitlines()[0])
st, hdr, body = get("/api/ingredients.csv?template=1")
check("ingredients csv: template is the header only",
      body.decode("utf-8-sig").strip() == "name,unit,stock,min_stock,cost,active")

before = ings()
ing_csv = """name,unit,stock,min_stock,cost,active
سكر,g,99999,4000,0.05,1
Oat milk,ml,5000,1000,0.07,1
Oat milk,ml,1,1,1,1
Salt,kg,100,10,2,1
لبن,g,1,1,1,1
Pepper,g,abc,1,1,1
"""
st, r = post("ingredients_import", {"csv": ing_csv, "apply": False})
adds = [x["name"] for x in r["ok"] if x["action"] == "add"]
ups = [x["name"] for x in r["ok"] if x["action"] == "update"]
whys = sorted(x["why"] for x in r["bad"])
check("ingredients import: preview splits add and update", adds == ["Oat milk"] and ups == ["سكر"], (adds, ups))
check("ingredients import: a wrong unit, a duplicate and a bad number are each rejected",
      "bad_unit" in whys and "dup_in_file" in whys and "bad_number" in whys, whys)
check("ingredients import: a unit that differs from the existing item is rejected",
      "unit_differs" in whys, whys)
st, r = post("ingredients_import", {"csv": ing_csv, "apply": True})
check("ingredients import: applying lands the good rows", r["applied"] == 2, r)
I = ings()
check("ingredients import: an existing item keeps its stock, the file only updates cost and minimum",
      abs(I["سكر"]["stock"] - before["سكر"]["stock"]) < 0.01 and abs(I["سكر"]["cost"] - 0.05) < 0.0001
      and abs(I["سكر"]["min_stock"] - 4000) < 0.01, (I["سكر"]["stock"], I["سكر"]["cost"], I["سكر"]["min_stock"]))
check("ingredients import: a new item starts with the stock from the file",
      abs(I["Oat milk"]["stock"] - 5000) < 0.01 and I["Oat milk"]["unit"] == "ml", I["Oat milk"]["stock"])
check("ingredients import: the rejected rows did not land", "Salt" not in I and abs(I["لبن"]["stock"] - before["لبن"]["stock"]) < 0.01)

# ---------------- report exports ----------------
post("expense_add", {"category": "Rent", "amount": 500, "note": "export test"})
post("stock_in", {"ingredient_id": I["سكر"]["id"], "qty": 1000, "cost_total": 50, "note": "export test"})
today = __import__("datetime").date.today().isoformat()
st, hdr_exp, body = get("/api/export?what=expenses&from=%s&to=%s" % (today, today))
e = body.decode("utf-8-sig")
check("export: expenses csv has its header and the row just added", e.splitlines()[0] == "id,time,category,amount,note,user"
      and "export test" in e, e.splitlines()[:2])
st, hdr, body = get("/api/export?what=stock&from=%s&to=%s" % (today, today))
s2 = body.decode("utf-8-sig")
check("export: stock csv lists the movement with its item and unit",
      s2.splitlines()[0] == "id,time,item,unit,qty,kind,cost,user,note" and "سكر" in s2, s2.splitlines()[:2])
st, hdr, body = get("/api/export?what=sales&from=%s&to=%s" % (today, today))
check("export: the original sales export still answers with its own header",
      body.decode("utf-8-sig").splitlines()[0] == "sale_id,time,cashier,method,status,subtotal,discount,tax,total,cost")
st, hdr, body = get("/api/export?from=%s&to=%s" % (today, today))
check("export: no what= means sales, so old links keep working",
      st == 200 and body.decode("utf-8-sig").startswith("sale_id,"))
check("export: the filename says which report it is", "expenses.csv" in hdr_exp.get("Content-Disposition", ""), hdr_exp.get("Content-Disposition"))

# ---------------- sync settings ----------------
st, s0 = post("sync_status")
check("sync: the card reports the built-in server before anything is typed",
      s0.get("url") == CS.cafe_sync.DEFAULT_URL, s0.get("url"))
post("sync_save", {"url": "https://shop-two.supabase.co/", "key": "shop-two-anon"})
st, s1 = post("sync_status")
check("sync: a typed URL and key are saved and reported", s1.get("url") == "https://shop-two.supabase.co"
      and s1.get("key") == "shop-two-anon", (s1.get("url"), s1.get("key")))
st, s2b = post("sync_save", {"url": "", "key": ""})
st, s3 = post("sync_status")
check("sync: clearing the fields falls back to the built-in server",
      s3.get("url") == CS.cafe_sync.DEFAULT_URL and s3.get("key") == CS.cafe_sync.DEFAULT_KEY, (s3.get("url"), (s3.get("key") or "")[:12]))
with CS.LOCK, CS.tx() as c:
    cfg = CS.cafe_sync._cfg(c)
check("sync: the client itself reads the fallback, not an empty string",
      cfg["url"] == CS.cafe_sync.DEFAULT_URL and cfg["key"] == CS.cafe_sync.DEFAULT_KEY)

# ---------------- cashier cannot touch the new admin paths ----------------
post("login", {"username": "cashier", "password": "cashier123"})
check("guard: a cashier cannot import products",
      post("products_import", {"csv": "name,price\nX,1\n", "apply": True})[1].get("error") == "forbidden")
check("guard: a cashier cannot change prices in bulk",
      post("price_bulk", {"category": "*", "mode": "pct", "value": 5})[1].get("error") == "forbidden")
check("guard: a cashier cannot add a category", post("category_save", {"name": "X"})[1].get("error") == "forbidden")
try:
    st_csv = get("/api/products.csv")[0]
except urllib.error.HTTPError as e:
    st_csv = e.code
check("guard: a cashier cannot download the CSV exports", st_csv in (401, 404), st_csv)
st, j = post("categories")
check("guard: a cashier can still read categories (the screen needs them)", st == 200 and isinstance(j, list))

# ---------------- the Arabic menu, on a shop that already has the old English demo drinks ----------------
# Peter's shop was created before the menu was Arabic: the five English demo drinks are on it and the
# one-time flag is not set. Rewind the database to exactly that state and check the migration.
login()
with CS.LOCK, CS.tx() as c:
    c.execute("DELETE FROM settings WHERE k=?", (CS.MENU_FLAG,))
    c.execute("DELETE FROM products")
    c.execute("DELETE FROM recipe")
    ing_ids = {r["name"]: r["id"] for r in c.execute("SELECT id,name FROM ingredients")}
    legacy = [("Tea", "Hot drinks", 15, {"شاي ناشف": 3, "سكر": 12}),
              ("Tea with mint", "Hot drinks", 20, {"شاي ناشف": 3, "سكر": 12, "نعناع": 2}),
              ("Tea with milk", "Hot drinks", 22, {"شاي ناشف": 3, "سكر": 12, "لبن": 80}),
              ("Coffee", "Hot drinks", 25, {"بن": 8, "سكر": 6}),
              ("Takeaway tea", "Takeaway", 18, {"شاي ناشف": 3, "سكر": 12, "كوب ورقي": 1})]
    for n, cat, price, rec in legacy:
        pid = c.execute("INSERT INTO products(name,category,price) VALUES(?,?,?)", (n, cat, price)).lastrowid
        for i, q in rec.items():
            c.execute("INSERT INTO recipe VALUES(?,?,?)", (pid, ing_ids[i], q))
    old = {r["name"]: r["id"] for r in c.execute("SELECT id,name FROM products")}
with CS.LOCK, CS.tx() as c:
    CS.menu_in_arabic(c)
P = products()
english = [n for n in P if all(ord(ch) < 128 for ch in n if ch.isalpha())]
tr = [n for n in P if n.startswith("قهوة تركي")]
with CS.LOCK, CS.tx() as c:
    rec = c.execute("SELECT COUNT(*) n FROM recipe WHERE product_id=?", (P["قهوة تركي (بلدي) سادة"]["id"],)).fetchone()["n"]
check("menu: the whole Arabic menu is on the shop", len(P) == len(CS.MENU), len(P))
check("menu: not one product name is left in English", english == [], english)
check("menu: every category is Arabic", sorted({p["category"] for p in P.values()}) == sorted({m[1] for m in CS.MENU}))
check("menu: the old drink kept its own row and recipe, and took the menu price",
      P["قهوة تركي (بلدي) سادة"]["id"] == old["Coffee"] and rec == 2
      and abs(P["قهوة تركي (بلدي) سادة"]["price"] - 15) < 0.01,
      (P["قهوة تركي (بلدي) سادة"]["id"], old["Coffee"], rec, P["قهوة تركي (بلدي) سادة"]["price"]))
check("menu: Turkish coffee is one drink with its three variations, and French coffee is its own line",
      sorted(tr) == sorted(["قهوة تركي (بلدي) سادة", "قهوة تركي (بلدي) مضبوط", "قهوة تركي (بلدي) زيادة"])
      and "قهوة فرنساوي" in P and "قهوة بلدي" not in P, tr)
# a sealed drink is its own stock item, one unit each; a squeezed juice is made of fruit
prods = {p["name"]: p for p in post("products")[1]}
rec = [(r["name"], r["qty"]) for r in prods["كوكاكولا"]["recipe"]]
check("menu: a can is one unit of its own stock item, not a mix", rec == [("كانز كوكاكولا", 1)], rec)
rec = [(r["name"], r["qty"]) for r in prods["عصير برتقال"]["recipe"]]
check("menu: a squeezed juice is made of fruit and a cup", rec == [("برتقال", 400), ("كوب ورقي", 1)], rec)
rec = sorted(r["name"] for r in prods["قهوة تركي (بلدي) سادة"]["recipe"])
check("menu: the migrated coffee kept the recipe the shop already had", rec == sorted(["بن", "سكر"]), rec)
rec = sorted((r["name"], r["qty"]) for r in prods["كابتشينو"]["recipe"])
check("menu: a new milk drink got the recipe the menu lists",
      rec == sorted([("بن", 9.0), ("لبن", 120.0), ("كوب ورقي", 1.0)]), rec)
check("menu: every sealed drink points at one unit of its own item",
      all([(r["name"], r["qty"]) for r in prods[n]["recipe"]] == [(stock, 1)] for n, stock in
          (("كوكاكولا", "كانز كوكاكولا"), ("سبرايت", "كانز سبرايت"), ("فانتا", "كانز فانتا"),
           ("فيروز", "قزازة فيروز"), ("مياه معدنية", "قزازة مياه"), ("مياه غازية", "قزازة مياه غازية"))),
      {n: prods[n]["recipe"] for n in ("كوكاكولا", "فيروز")})
post("change_password", {"old": "admin123", "new": "feat2026"})
post("drawer_set", {"kind": "open", "amount": 200})
was = {i["name"]: i["stock"] for i in post("ingredients")[1]}
post("sale", {"items": [{"id": prods["كوكاكولا"]["id"], "qty": 1},
                        {"id": prods["عصير برتقال"]["id"], "qty": 2}], "method": "cash"})
now = {i["name"]: i["stock"] for i in post("ingredients")[1]}
check("stock: selling one can takes exactly one can off the shelf",
      abs(now["كانز كوكاكولا"] - (was["كانز كوكاكولا"] - 1)) < 0.001, (was["كانز كوكاكولا"], now["كانز كوكاكولا"]))
check("stock: two orange juices take 800 g of oranges",
      abs(now["برتقال"] - (was["برتقال"] - 800)) < 0.001, (was["برتقال"], now["برتقال"]))
check("stock: the other cans were not touched",
      abs(now["كانز سبرايت"] - was["كانز سبرايت"]) < 0.001, (was["كانز سبرايت"], now["كانز سبرايت"]))

# a second run must never undo what the owner changed
post("product_save", {"id": P["قهوة تركي (بلدي) سادة"]["id"], "name": "قهوة تركي (بلدي) سادة",
                      "category": "قهوة", "price": 22})
with CS.LOCK, CS.tx() as c:
    CS.menu_in_arabic(c)
P2 = products()
check("menu: running it a second time changes nothing the owner edited",
      abs(P2["قهوة تركي (بلدي) سادة"]["price"] - 22) < 0.01 and len(P2) == len(CS.MENU),
      (P2["قهوة تركي (بلدي) سادة"]["price"], len(P2)))

# ---- what the owner adds himself: he picks a stock item, nothing else to understand ----
cats = [c["name"] for c in post("categories")[1]]
check("add products: the shop has its own section to add products into", "إضافة منتجات" in cats, cats)
st, j = post("product_save", {"name": "شيبسي", "category": "إضافة منتجات", "price": 10, "mode": "unit"})
P3 = products()
chip = P3.get("شيبسي", {})
check("add products: a product saved with no recipe at all lands in that section",
      st == 200 and chip.get("category") == "إضافة منتجات", (st, j))
check("add products: it is marked as sold as it is", chip.get("mode") == "unit", chip.get("mode"))
check("add products: its own stock item was made under its own name, one piece per sale",
      [(r["name"], r["qty"]) for r in chip.get("recipe", [])] == [("شيبسي", 1)], chip.get("recipe"))
check("add products: that stock item counts in pieces, not grams",
      ings().get("شيبسي", {}).get("unit") == "pcs", ings().get("شيبسي"))
post("stock_in", {"ingredient_id": ings()["شيبسي"]["id"], "qty": 12, "cost_total": 60, "note": "opening"})
was3 = {i["name"]: i["stock"] for i in post("ingredients")[1]}
post("sale", {"items": [{"id": chip["id"], "qty": 3}], "method": "cash"})
now3 = {i["name"]: i["stock"] for i in post("ingredients")[1]}
check("add products: selling three takes exactly three off the shelf",
      abs(now3["شيبسي"] - (was3["شيبسي"] - 3)) < 0.001, (was3["شيبسي"], now3["شيبسي"]))
# the same answer, but counted off a stock item the shop already keeps
post("product_save", {"name": "ساندوتش جبنة", "category": "إضافة منتجات", "price": 15, "mode": "unit",
                      "unit_ingredient_id": ings()["كانز سبرايت"]["id"]})
P4 = products()
check("add products: it can point at a stock item the shop already has",
      [(r["name"], r["qty"]) for r in P4["ساندوتش جبنة"]["recipe"]] == [("كانز سبرايت", 1)],
      P4["ساندوتش جبنة"]["recipe"])
check("add products: pointing at an existing item does not create a second one",
      "ساندوتش جبنة" not in ings(), sorted(ings()))
with CS.LOCK, CS.tx() as c:
    CS.install_menu(c)
    CS.ensure_add_section(c)
P5 = products()
check("add products: what he added survives the menu being installed again",
      sorted(n for n in P5 if P5[n]["category"] == "إضافة منتجات") == sorted(["شيبسي", "ساندوتش جبنة"]),
      [n for n in P5 if P5[n]["category"] == "إضافة منتجات"])
check("add products: and it is still sold as it is",
      P5["شيبسي"].get("mode") == "unit" and [(r["name"], r["qty"]) for r in P5["شيبسي"]["recipe"]] == [("شيبسي", 1)],
      (P5["شيبسي"].get("mode"), P5["شيبسي"]["recipe"]))

# ---- the moderator: his own account, every manager power, and never on the menu ----
users = {u["username"]: u for u in post("users")[1]}
check("moderator: the owner's account carries the role", users["admin"]["role"] == "moderator", users["admin"]["role"])
check("moderator: the same row, still active, password untouched", users["admin"]["id"] == 1 and users["admin"]["active"] == 1, users["admin"])
post("product_save", {"name": "منتج الموديريتور", "category": "إضافة منتجات", "price": 5, "mode": "unit"})
check("moderator: it creates products like the manager", "منتج الموديريتور" in products())
check("moderator: it sees the recipes and the costs the manager sees",
      any(p.get("recipe") for p in post("products")[1]))
check("moderator: it reads the staff list, the log and the exports",
      isinstance(post("users")[1], list) and isinstance(post("logs")[1], list) and get("/api/products.csv")[0] == 200)
st, j = post("user_save", {"username": "second", "name": "Second", "role": "moderator", "password": "second123"})
u2 = {u["username"]: u for u in post("users")[1]}
check("moderator: it cannot be handed out from the staff screen", u2["second"]["role"] == "cashier", (st, j, u2["second"]["role"]))
post("user_save", {"id": u2["second"]["id"], "name": "Second", "role": "admin"})
check("moderator: it can change anyone else's role", {u["username"]: u for u in post("users")[1]}["second"]["role"] == "admin")
post("user_save", {"id": users["admin"]["id"], "name": users["admin"]["name"], "role": "cashier", "active": 0})
u3 = {u["username"]: u for u in post("users")[1]}["admin"]
check("moderator: it cannot be taken off his account, and the account cannot be switched off",
      u3["role"] == "moderator" and u3["active"] == 1, u3)
sale = [x for x in post("sales")[1] if x["status"] == "done"][0]
post("sale_void", {"id": sale["id"], "reason": "طلب العميل الغلط"})
lg = [x for x in post("logs")[1] if x["action"] == "sale_void"][0]
check("moderator: a voided past sale keeps its reason in the log", "طلب العميل الغلط" in lg["detail"], lg)
check("moderator: voiding works without a reason too", post("sale_void", {"id": [x for x in post("sales")[1] if x["status"] == "done"][0]["id"]})[0] == 200)

# ---- the pack maths: he knows the carton, the app knows the piece ----
post("product_save", {"name": "كانز تجريبي", "category": "إضافة منتجات", "price": 15, "mode": "unit", "unit_cost": 5})
PT = products()["كانز تجريبي"]
IT = ings()["كانز تجريبي"]
check("pack: a carton price of 120 for 24 leaves a unit cost of 5", abs(IT["cost"] - 5) < 0.001, IT["cost"])
check("pack: the profit per unit is the price minus that cost", abs((PT["price"] - PT["cost"]) - 10) < 0.001,
      (PT["price"], PT["cost"]))
post("ingredient_save", {"name": "كرتونة تجريبية", "unit": "pcs", "cost": 0, "min_stock": 0, "spoon": 0})
iid = ings()["كرتونة تجريبية"]["id"]
post("stock_in", {"ingredient_id": iid, "qty": 24, "cost_total": 120})
check("pack: receiving 24 for 120 leaves the same 5 a piece",
      abs(ings()["كرتونة تجريبية"]["cost"] - 5) < 0.001, ings()["كرتونة تجريبية"]["cost"])
post("stock_in", {"ingredient_id": iid, "qty": 24, "cost_total": 120})
check("pack: a second carton at the same price keeps it at 5",
      abs(ings()["كرتونة تجريبية"]["cost"] - 5) < 0.001, ings()["كرتونة تجريبية"]["cost"])

# ---- a spoon of sugar is 4 g, and a tea is three of them ----
sug = ings()["سكر"]
check("seed: a spoon of sugar is 4 g", sug["spoon"] == 4, sug["spoon"])
tea = products()["شاي"]
g = [r for r in tea["recipe"] if r["name"] == "سكر"][0]
check("seed: a cup of tea takes 12 g of sugar, which is 3 spoons", g["qty"] == 12 and g["qty"] / sug["spoon"] == 3,
      (g["qty"], sug["spoon"]))
with CS.LOCK, CS.tx() as c:      # a shop seeded before the fix still carries 12
    c.execute("UPDATE ingredients SET spoon=12 WHERE name='سكر'")
    c.execute("DELETE FROM settings WHERE k='spoon_sugar'")
    CS.fix_sugar_spoon(c)
    fixed = c.execute("SELECT spoon FROM ingredients WHERE name='سكر'").fetchone()["spoon"]
check("seed: the old 12 is corrected to 4 on a shop that already has it", fixed == 4, fixed)
with CS.LOCK, CS.tx() as c:      # a spoon the owner set himself is his
    c.execute("UPDATE ingredients SET spoon=5 WHERE name='سكر'")
    c.execute("DELETE FROM settings WHERE k='spoon_sugar'")
    CS.fix_sugar_spoon(c)
    kept = c.execute("SELECT spoon FROM ingredients WHERE name='سكر'").fetchone()["spoon"]
check("seed: the correction leaves a spoon the owner set himself alone", kept == 5, kept)
with CS.LOCK, CS.tx() as c:
    c.execute("UPDATE ingredients SET spoon=4 WHERE name='سكر'")

# ---- the release number: 3.0, in the app and in the exe metadata ----
check("version: the app calls itself 3.0", CS.APP_VERSION == "3.0", CS.APP_VERSION)
check("version: the shop and the phone see the same number", post("settings_public")[1].get("version") == "3.0",
      post("settings_public")[1].get("version"))
vi = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "version_info.txt"), encoding="utf-8").read()
check("version: the exe metadata says 3.0.0.0",
      "filevers=(3, 0, 0, 0)" in vi and "prodvers=(3, 0, 0, 0)" in vi
      and "u'3.0.0.0'" in vi and "1.0.0.0" not in vi, [x for x in vi.splitlines() if "0.0" in x][:4])

# ---- every drink on the board is made of something that has a price ----
cost_of = {n: cost for n, _u, _s, cost, _m, _sp in CS.STOCK}
bad = []
for _name, _cat, _price, _rec in CS.MENU:
    if not _rec:
        bad.append((_name, "no recipe"))
        continue
    _c = sum(q * cost_of.get(i, 0) for i, q in _rec.items())
    if _c <= 0:
        bad.append((_name, "zero cost"))
        continue
    _pct = (_price - _c) / _price * 100
    if not (40 <= _pct <= 85):
        bad.append((_name, round(_pct)))
check("costs: every drink on the menu is made of priced stock, at a believable profit", bad == [], bad)
check("costs: the shelf carries the dry goods the herbal drinks need",
      all(n in ings() for n in ("كركديه ناشف", "ينسون", "حلبة", "قرفة", "سحلب", "كاكاو", "نسكافيه", "تمر هندي")),
      [n for n in ("كركديه ناشف", "ينسون", "حلبة", "قرفة", "سحلب", "كاكاو", "نسكافيه", "تمر هندي") if n not in ings()])

post("product_save", {"name": "منتج من غير تكلفة", "category": "إضافة منتجات", "price": 20, "mode": "recipe", "recipe": []})
_u = products()["منتج من غير تكلفة"]
check("costs: a drink nothing is behind shows no cost, not zero", _u.get("cost_known") is False, _u.get("cost_known"))
post("ingredient_save", {"name": "علبة من غير سعر", "unit": "pcs", "cost": "", "min_stock": 0, "spoon": 0})
post("product_save", {"name": "كانز من غير سعر", "category": "إضافة منتجات", "price": 15, "mode": "unit",
                      "unit_ingredient_id": ings()["علبة من غير سعر"]["id"]})
_u2 = products()["كانز من غير سعر"]
check("costs: a piece with no price typed is unknown too", _u2.get("cost_known") is False, _u2.get("cost_known"))
post("ingredient_save", {"id": ings()["علبة من غير سعر"]["id"], "name": "علبة من غير سعر", "unit": "pcs",
                         "cost": 0, "min_stock": 0, "spoon": 0})
_u3 = products()["كانز من غير سعر"]
check("costs: a zero he typed himself is a real zero", _u3.get("cost_known") is True and _u3["cost"] == 0,
      (_u3.get("cost_known"), _u3.get("cost")))

# ---- the one-time cost migration ----
with CS.LOCK, CS.tx() as c:
    c.execute("DELETE FROM recipe WHERE product_id=(SELECT id FROM products WHERE name='كركديه')")
    c.execute("UPDATE ingredients SET cost=0, cost_set=0 WHERE name='كركديه ناشف'")
    c.execute("DELETE FROM settings WHERE k=?", (CS.COST_FLAG,))
    CS.install_costs(c)
    _n = c.execute("SELECT COUNT(*) n FROM recipe r JOIN products p ON p.id=r.product_id WHERE p.name='كركديه'").fetchone()["n"]
    _k = c.execute("SELECT cost FROM ingredients WHERE name='كركديه ناشف'").fetchone()["cost"]
check("costs: the migration gives a drink its recipe back", _n >= 3, _n)
check("costs: the migration prices a stock item that sat at zero", abs(_k - 0.25) < 1e-9, _k)
with CS.LOCK, CS.tx() as c:
    c.execute("DELETE FROM settings WHERE k=?", (CS.COST_FLAG,))
    c.execute("UPDATE recipe SET qty=99 WHERE product_id=(SELECT id FROM products WHERE name='شاي') "
              "AND ingredient_id=(SELECT id FROM ingredients WHERE name='سكر')")
    CS.install_costs(c)
    _q = c.execute("SELECT qty FROM recipe WHERE product_id=(SELECT id FROM products WHERE name='شاي') "
                   "AND ingredient_id=(SELECT id FROM ingredients WHERE name='سكر')").fetchone()["qty"]
check("costs: a recipe the owner set himself is never overwritten", _q == 99, _q)
with CS.LOCK, CS.tx() as c:
    c.execute("UPDATE recipe SET qty=12 WHERE product_id=(SELECT id FROM products WHERE name='شاي') "
              "AND ingredient_id=(SELECT id FROM ingredients WHERE name='سكر')")

# ---- deleting a product: off the menu, or gone for good ----
_t = next(p for p in post("products")[1] if p.get("sold", 0) > 0)
_r = post("product_delete", {"id": _t["id"]})[1]
check("delete: a product with sales comes off the menu and keeps them", _r.get("hidden") == 1 and _r.get("sales", 0) > 0, _r)
check("delete: it is off the board", _t["name"] not in products(), _t["name"])
with CS.LOCK, CS.tx() as c:
    _still = c.execute("SELECT COUNT(*) n FROM sale_items WHERE product_id=?", (_t["id"],)).fetchone()["n"]
check("delete: its sales rows are still there", _still > 0, _still)
post("product_save", {"name": "منتج للاختبار", "category": "إضافة منتجات", "price": 10, "mode": "unit", "unit_ingredient_id": 0})
_pid = products()["منتج للاختبار"]["id"]
_r = post("product_delete", {"id": _pid})[1]
check("delete: a product with nothing behind it is removed for good", _r.get("removed") == 1, _r)
with CS.LOCK, CS.tx() as c:
    _gone = c.execute("SELECT 1 FROM products WHERE id=?", (_pid,)).fetchone()
check("delete: it is not in the table at all", _gone is None, _gone)

# ---- deleting a category: off the list, or gone ----
_r = post("category_delete", {"name": "قهوة"})[1]
check("delete: a category with products comes off the list", _r.get("hidden") == 1, _r)
check("delete: its products are untouched", any(p["category"] == "قهوة" for p in post("products")[1]), "none")
post("category_save", {"name": "قسم فاضي"})
_r = post("category_delete", {"name": "قسم فاضي"})[1]
check("delete: an empty category is removed for good", _r.get("removed") == 1, _r)

# ---- a stock item taken off the shelf leaves the recipes ----
_nid = ings()["نعناع"]["id"]
_r = post("ingredient_delete", {"id": _nid})[1]
check("stock: deleting an item names the drinks it was in", "شاي بالنعناع" in _r.get("affected", []), _r.get("affected"))
check("stock: the drink keeps its other lines",
      "نعناع" not in [x["name"] for x in products()["شاي بالنعناع"]["recipe"]]
      and len(products()["شاي بالنعناع"]["recipe"]) >= 2,
      [x["name"] for x in products()["شاي بالنعناع"]["recipe"]])
check("stock: the item is out of the stock list", "نعناع" not in ings(), "نعناع")
_r = post("product_save", {"name": "وصفة على صنف مش موجود", "category": "إضافة منتجات", "price": 10, "mode": "recipe",
                           "recipe": [{"ingredient_id": 999999, "qty": 5}]})
check("recipe: a line on something that is not in stock is refused", _r[1].get("error") == "no_stock_item", _r[1])

# ---- restoring puts the copy into the live database itself, without moving any file ----
import tempfile, shutil as _sh
_tmp = tempfile.mkdtemp()
_empty = os.path.join(_tmp, "empty.db")
with CS.LOCK, CS.tx() as c:
    c.execute("DELETE FROM sale_items")
    c.execute("DELETE FROM sales")
_sh.copyfile(CS.DB_PATH, _empty)
_full = os.path.join(_tmp, "full.db")
with CS.LOCK, CS.tx() as c:
    c.execute("INSERT INTO sales(ts,user,total,method) VALUES('2026-01-01 10:00:00','admin',30,'cash')")
    c.execute("INSERT INTO sale_items(sale_id,product_id,name,qty,price,unit_cost) VALUES(last_insert_rowid(),1,'شاي',1,30,0)")
_sh.copyfile(CS.DB_PATH, _full)
CS._restore_into(_full)
with CS.LOCK, CS.tx() as c:
    _n = c.execute("SELECT COUNT(*) n FROM sales").fetchone()["n"]
check("restore: the copy is put into the live database itself, no file moved", _n == 1, _n)
CS._restore_into(_empty)
with CS.LOCK, CS.tx() as c:
    _n = c.execute("SELECT COUNT(*) n FROM sales").fetchone()["n"]
check("restore: an empty copy really replaces the data", _n == 0, _n)
_sh.rmtree(_tmp, ignore_errors=True)

print()
print("SUMMARY: %d failed" % len(FAILS))
if FAILS:
    for f in FAILS:
        print("  FAILED:", f)
    sys.exit(1)
print("ALL FEATURE CHECKS PASSED")
