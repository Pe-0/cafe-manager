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
      names.get("Hot drinks") == 4 and names.get("Takeaway") == 1, names)
check("categories: an empty category can be added", post("category_save", {"name": "Desserts"})[0] == 200)
names = {c["name"]: c["products"] for c in post("categories")[1]}
check("categories: the new empty category is listed", names.get("Desserts") == 0, names)
check("categories: the same name is refused", post("category_save", {"name": "Desserts"})[1].get("error") == "exists")
check("categories: an empty category can be deleted", post("category_delete", {"name": "Desserts"})[0] == 200)
check("categories: it is gone", "Desserts" not in {c["name"] for c in post("categories")[1]})
st, j = post("category_save", {"old": "Hot drinks", "name": "Drinks"})
check("categories: rename works", st == 200, j)
names = {c["name"]: c["products"] for c in post("categories")[1]}
check("categories: the products moved with the rename", names.get("Drinks") == 4 and "Hot drinks" not in names, names)
check("categories: every renamed product carries the new category",
      all(p["category"] == "Drinks" for p in products().values() if p["name"] in ("Tea", "Coffee")))
check("categories: a category that has products cannot be deleted",
      post("category_delete", {"name": "Drinks"})[1].get("error") == "category_in_use")
post("category_save", {"old": "Drinks", "name": "Hot drinks"})

# ---------------- bulk price ----------------
post("price_bulk", {"category": "Hot drinks", "mode": "pct", "value": 10})
P = products()
check("bulk: +10% on a category raises its prices", abs(P["Tea"]["price"] - 16.5) < 0.01, P["Tea"]["price"])
check("bulk: products outside the category are untouched", abs(P["Takeaway tea"]["price"] - 18) < 0.01, P["Takeaway tea"]["price"])
post("price_bulk", {"category": "Takeaway", "mode": "amt", "value": -5})
P = products()
check("bulk: a fixed amount applies to the chosen category", abs(P["Takeaway tea"]["price"] - 13) < 0.01, P["Takeaway tea"]["price"])
post("price_bulk", {"category": "Hot drinks", "mode": "pct", "value": -100 / 1.1})
P = products()
check("bulk: prices never go below zero", min(p["price"] for p in P.values()) >= 0, min(p["price"] for p in P.values()))
check("bulk: a zero value is refused", post("price_bulk", {"category": "Hot drinks", "mode": "pct", "value": 0})[1].get("error") == "bad_input")
# put prices back for the rest of the run
for name, price in (("Tea", 15), ("Tea with mint", 20), ("Tea with milk", 22), ("Coffee", 25), ("Takeaway tea", 18)):
    post("product_save", {"id": P[name]["id"], "name": name, "category": P[name]["category"], "price": price})

# ---------------- products CSV ----------------
st, hdr, body = get("/api/products.csv")
txt = body.decode("utf-8-sig")
check("products csv: downloads with a header and the live products", st == 200 and txt.splitlines()[0] == "name,category,price,active"
      and len(txt.strip().splitlines()) == 6, txt.splitlines()[:2])
check("products csv: the file starts with a BOM so Excel reads Arabic",
      body.startswith(b"\xef\xbb\xbf"))
st, hdr, body = get("/api/products.csv?template=1")
check("products csv: the template is the header only", body.decode("utf-8-sig").strip() == "name,category,price,active",
      body.decode("utf-8-sig"))

good = """name,category,price,active
Flat white,Hot drinks,30,1
Tea,Hot drinks,17,1
Croissant,Bakery,12,1
Croissant,Bakery,13,1
,Hot drinks,10,1
Bad price,Hot drinks,abc,1
"""
before = products()
st, r = post("products_import", {"csv": good, "apply": False})
adds = [x["name"] for x in r["ok"] if x["action"] == "add"]
ups = [x["name"] for x in r["ok"] if x["action"] == "update"]
whys = sorted(x["why"] for x in r["bad"])
check("products import: the preview names the rows it would add", adds == ["Flat white", "Croissant"], adds)
check("products import: and the rows it would update", ups == ["Tea"], ups)
check("products import: a duplicate name in the file is rejected",
      whys.count("dup_in_file") == 1, whys)
check("products import: an empty name and a bad price are rejected with reasons",
      "no_name" in whys and "bad_price" in whys, whys)
check("products import: the preview changes nothing", products()["Tea"]["price"] == before["Tea"]["price"]
      and "Flat white" not in products())
st, r = post("products_import", {"csv": good, "apply": True})
check("products import: applying reports how many rows landed", r["applied"] == 3, r)
P = products()
check("products import: the new product exists with its category and price",
      abs(P["Flat white"]["price"] - 30) < 0.01 and P["Flat white"]["category"] == "Hot drinks")
check("products import: the existing product was updated, not duplicated",
      abs(P["Tea"]["price"] - 17) < 0.01 and sum(1 for n in P if n == "Tea") == 1, P["Tea"]["price"])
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
Sugar,g,99999,4000,0.05,1
Oat milk,ml,5000,1000,0.07,1
Oat milk,ml,1,1,1,1
Salt,kg,100,10,2,1
Milk,g,1,1,1,1
Pepper,g,abc,1,1,1
"""
st, r = post("ingredients_import", {"csv": ing_csv, "apply": False})
adds = [x["name"] for x in r["ok"] if x["action"] == "add"]
ups = [x["name"] for x in r["ok"] if x["action"] == "update"]
whys = sorted(x["why"] for x in r["bad"])
check("ingredients import: preview splits add and update", adds == ["Oat milk"] and ups == ["Sugar"], (adds, ups))
check("ingredients import: a wrong unit, a duplicate and a bad number are each rejected",
      "bad_unit" in whys and "dup_in_file" in whys and "bad_number" in whys, whys)
check("ingredients import: a unit that differs from the existing item is rejected",
      "unit_differs" in whys, whys)
st, r = post("ingredients_import", {"csv": ing_csv, "apply": True})
check("ingredients import: applying lands the good rows", r["applied"] == 2, r)
I = ings()
check("ingredients import: an existing item keeps its stock, the file only updates cost and minimum",
      abs(I["Sugar"]["stock"] - before["Sugar"]["stock"]) < 0.01 and abs(I["Sugar"]["cost"] - 0.05) < 0.0001
      and abs(I["Sugar"]["min_stock"] - 4000) < 0.01, (I["Sugar"]["stock"], I["Sugar"]["cost"], I["Sugar"]["min_stock"]))
check("ingredients import: a new item starts with the stock from the file",
      abs(I["Oat milk"]["stock"] - 5000) < 0.01 and I["Oat milk"]["unit"] == "ml", I["Oat milk"]["stock"])
check("ingredients import: the rejected rows did not land", "Salt" not in I and abs(I["Milk"]["stock"] - before["Milk"]["stock"]) < 0.01)

# ---------------- report exports ----------------
post("expense_add", {"category": "Rent", "amount": 500, "note": "export test"})
post("stock_in", {"ingredient_id": I["Sugar"]["id"], "qty": 1000, "cost_total": 50, "note": "export test"})
today = __import__("datetime").date.today().isoformat()
st, hdr_exp, body = get("/api/export?what=expenses&from=%s&to=%s" % (today, today))
e = body.decode("utf-8-sig")
check("export: expenses csv has its header and the row just added", e.splitlines()[0] == "id,time,category,amount,note,user"
      and "export test" in e, e.splitlines()[:2])
st, hdr, body = get("/api/export?what=stock&from=%s&to=%s" % (today, today))
s2 = body.decode("utf-8-sig")
check("export: stock csv lists the movement with its item and unit",
      s2.splitlines()[0] == "id,time,item,unit,qty,kind,cost,user,note" and "Sugar" in s2, s2.splitlines()[:2])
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

print()
print("SUMMARY: %d failed" % len(FAILS))
if FAILS:
    for f in FAILS:
        print("  FAILED:", f)
    sys.exit(1)
print("ALL FEATURE CHECKS PASSED")
