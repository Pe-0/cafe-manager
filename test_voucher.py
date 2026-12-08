"""Voucher codes: activation, binding, expiry, renewal keeps the database, refusals."""
import datetime, json, os, sqlite3, sys, tempfile

os.environ["CAFE_DATA"] = tempfile.mkdtemp()
os.environ["CAFE_MACHINE"] = "cafe-test-machine"
os.environ["CAFE_LICENSE"] = os.path.join(tempfile.mkdtemp(), "license.json")
os.environ["CAFE_RECOVERY"] = os.path.join(tempfile.mkdtemp(), "RECOVERY-CODE-cafe.txt")
os.environ["CAFE_VOUCHER_RECORD"] = os.path.join(tempfile.mkdtemp(), "voucher.json")
import cafe_server as cs
import license as L

HEAD = b"SQLite format 3\x00"
today = datetime.date.today()
seed = os.urandom(32)
cs.lic.PUBLIC_KEY = L.ed25519_public(seed).hex()


def days_from_now(n):
    return (today + datetime.timedelta(days=n)).isoformat()


# 1. a month code activates this computer and starts today
code = L.sign_voucher(seed, {"id": 11, "days": 30})
assert code.startswith("CM1-") and len(code) == 137, len(code)
ok, why = cs.license_install(code)
assert ok, why
st = cs.LIC
assert st["kind"] == "voucher" and st["ok"] and st["voucher_id"] == 11, st
assert st["started"] == today.isoformat() and st["expires"] == days_from_now(30), st
assert st["days_left"] == 30, st["days_left"]
assert os.path.exists(cs.DB_PATH), "the database must exist after activation"
if cs.HAVE_CIPHER:
    assert open(cs.DB_PATH, "rb").read(16) != HEAD, "database must be encrypted"
else:
    assert open(cs.DB_PATH, "rb").read(16) == HEAD, "without SQLCipher the database is plain SQLite"
print("1. month code activated:", st["started"], "->", st["expires"], "days left", st["days_left"])

# 2. the binding is recorded on the computer, outside the database
rec = json.load(open(cs.VOUCHER_RECORD))
assert rec["id"] == 11 and rec["started"] == today.isoformat() and rec["machine"] == cs.MACHINE, rec
print("2. binding recorded in", os.path.basename(cs.VOUCHER_RECORD), "for machine", rec["machine"])

# 3. the same code pasted again does not restart the period
rec["started"] = days_from_now(-10)
json.dump(rec, open(cs.VOUCHER_RECORD, "w"))
ok, why = cs.license_install(code)
assert ok, why
assert cs.LIC["started"] == days_from_now(-10) and cs.LIC["days_left"] == 20, cs.LIC
print("3. same code again: period not restarted, days left", cs.LIC["days_left"])

# 4. a different code renews and keeps the database and its data
c = cs.conn()
c.execute("INSERT OR REPLACE INTO settings(k,v) VALUES('marker','kept')")
c.commit()
c.close()
ok, why = cs.license_install(L.sign_voucher(seed, {"id": 12, "days": 365}))
assert ok, why
assert cs.LIC["days_left"] == 365 and cs.LIC["voucher_id"] == 12, cs.LIC
c = cs.conn()
assert c.execute("SELECT v FROM settings WHERE k='marker'").fetchone()[0] == "kept", "renewal lost the data"
c.close()
print("4. renewal with a year code: days left", cs.LIC["days_left"], "and the data survived")

# 5. an expired code blocks use with a clear reason, and a new code gets back in
rec = json.load(open(cs.VOUCHER_RECORD))
rec["started"] = days_from_now(-400)
json.dump(rec, open(cs.VOUCHER_RECORD, "w"))
st = cs.license_state()
assert not st["ok"] and st["reason"] == "expired", st
why_expired = st["reason"]
ok, why = cs.license_install(L.sign_voucher(seed, {"id": 13, "days": 1}))
assert ok and cs.LIC["days_left"] == 1, (ok, why, cs.LIC)
print("5. expired code refused:", why_expired, "-> new day code accepted, days left", cs.LIC["days_left"])

# 6. codes from another key, junk, and an edited license file
stranger = os.urandom(32)
foreign = L.sign_voucher(stranger, {"id": 14, "days": 365})
ok, why = cs.license_install(foreign)
assert not ok and why == "bad_signature", why
ok, why = cs.license_install("CM1-AAAAA-AAAAA")
assert not ok and why == "bad_code", why
doc = json.load(open(cs.LICENSE_PATH))
doc["machine"] = L.machine_code(L.machine_fingerprint("somebody-elses-pc"))
json.dump(doc, open(cs.LICENSE_PATH, "w"))
st = cs.license_state()
assert not st["ok"] and st["reason"] == "wrong_machine", st
print("6. foreign code:", why, "| moved license file:", st["reason"])

# 6b. a build with no public key at all names that, instead of blaming the code
good = L.sign_voucher(seed, {"id": 15, "days": 30})
cs.lic.PUBLIC_KEY = ""
ok, why = cs.license_install(good)
assert not ok and why == "no_public_key", why
cs.lic.PUBLIC_KEY = L.ed25519_public(seed).hex()
ok, why = cs.license_install(good)
assert ok and cs.LIC["voucher_id"] == 15, (ok, why, cs.LIC)
print("6b. build without a public key:", "no_public_key", "-> after the key is in place the same code works")

# 7. a code that says it is a license file is not accepted as one
ok, why = cs.license_install(json.dumps({"kind": "voucher", "voucher": code, "sig": "AA"}))
assert not ok, why
print("7. hand-made license file refused:", why)
print("voucher tests passed")
