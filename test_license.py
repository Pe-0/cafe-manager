"""License tests: signatures, machine binding, expiry, key wrapping, recovery codes, keygen CLI."""
import json, os, re, subprocess, sys, tempfile

import license as L

FP = L.machine_fingerprint("unit-test-machine")
CODE = L.machine_code(FP)
SEED = bytes(range(32))
PUB = L.ed25519_public(SEED).hex()
TODAY = "2026-12-08"


def payload(**kw):
    p = {"machine": CODE, "cafe": "My Cafe", "issued": TODAY, "expires": None, "edition": "full"}
    p.update(kw)
    return p


def signed(p, seed=SEED):
    return L.sign_license(seed, p)


# 1. crypto cross-check against a reference implementation when it is installed (test only)
try:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    sk = Ed25519PrivateKey.from_private_bytes(SEED)
    ref_pub = sk.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    assert ref_pub == L.ed25519_public(SEED), "public key differs from the reference"
    msg = b"hello cafe"
    assert sk.sign(msg) == L.ed25519_sign(SEED, msg), "signature differs from the reference"
    assert L.ed25519_verify(ref_pub, msg, sk.sign(msg))
    print("ed25519 matches the reference implementation")
except ImportError:
    print("ed25519 reference not installed here, self-tests only")

# 2. a good license
ok, why = L.verify_license(payload(), signed(payload()), FP, today=TODAY, public_key=PUB)
assert ok and why == "ok", why
print("valid license:", ok, why)

# 3. the same license on another machine
other = L.machine_fingerprint("someone-else")
ok, why = L.verify_license(payload(), signed(payload()), other, today=TODAY, public_key=PUB)
assert not ok and why == "wrong_machine", why
print("other machine:", why)

# 4. edited payload (cafe name changed after signing)
p = payload()
sig = signed(p)
p["cafe"] = "Someone Else"
ok, why = L.verify_license(p, sig, FP, today=TODAY, public_key=PUB)
assert not ok and why == "bad_signature", why
print("tampered payload:", why)

# 5. signature from a different key
ok, why = L.verify_license(payload(), signed(payload(), os.urandom(32)), FP, today=TODAY, public_key=PUB)
assert not ok and why == "bad_signature", why
print("foreign signature:", why)

# 6. expiry
exp = payload(expires="2026-12-01")
ok, why = L.verify_license(exp, signed(exp), FP, today="2026-12-08", public_key=PUB)
assert not ok and why == "expired", why
ok, why = L.verify_license(exp, signed(exp), FP, today="2026-11-30", public_key=PUB)
assert ok, why
print("expiry works both ways")

# 7. no public key baked in yet
ok, why = L.verify_license(payload(), signed(payload()), FP, today=TODAY, public_key="")
assert not ok and why == "no_public_key", why
print("no public key:", why)

# 8. machine codes are stable and readable
assert CODE == L.machine_code(FP) and "-" in CODE and len(L.normalize_code(CODE)) == 26
assert L.machine_fingerprint("unit-test-machine") == FP
print("machine code:", CODE)

# 9. database key wrapping: only this machine can unwrap it, whatever license is in place
#    (a renewal, a voucher, or a new expiry must never lose the shop's data)
db_key = os.urandom(32)
blob = L.wrap_key(db_key, FP, payload())
assert L.unwrap_key(blob, FP, payload()) == db_key
assert L.unwrap_key(blob, other, payload()) is None, "another machine must not unwrap the key"
assert L.unwrap_key(blob, FP, payload(cafe="Other")) == db_key, "a renewal must still open the database"
assert L.unwrap_key(blob, FP, payload(expires="2031-01-01")) == db_key, "a new expiry must still open the database"
bad = dict(blob, tag="00" * 16)
assert L.unwrap_key(bad, FP, payload()) is None
print("key wrapping bound to the machine, survives renewal")

# 10. recovery code survives typing, rejects a wrong one
code = L.recovery_code(db_key)
assert L.parse_recovery_code(code) == db_key
assert L.parse_recovery_code(code.replace("-", " ").lower()) == db_key
assert L.parse_recovery_code(code[:-1] + ("A" if code[-1] != "A" else "B")) is None
print("recovery code:", code)

# 11. keygen CLI end to end, in a throwaway HOME
home = tempfile.mkdtemp()
out = os.path.join(home, "license.json")
env = dict(os.environ, HOME=home, USERPROFILE=home)
r = subprocess.run([sys.executable, "keygen.py", "--new"], env=env, capture_output=True, text=True)
assert r.returncode == 0, r.stderr
assert PUB not in r.stdout  # a fresh key, not the test key
assert "KEY CREATED" in r.stdout and "PUBLIC KEY" in r.stdout, r.stdout
m = re.search(r'PUBLIC_KEY = "([0-9a-f]{64})"', r.stdout)
if m:
    gen_pub = m.group(1)
else:
    pub_line = [l for l in r.stdout.splitlines() if len(l.strip()) == 64]
    assert pub_line, r.stdout
    gen_pub = pub_line[0].strip()
r2 = subprocess.run([sys.executable, "keygen.py", "--pub"], env=env, capture_output=True, text=True)
assert r2.returncode == 0 and gen_pub in r2.stdout, r2.stdout
r = subprocess.run([sys.executable, "keygen.py", CODE, "Cafe Test", "-o", out], env=env, capture_output=True, text=True)
assert r.returncode == 0, r.stderr
doc = json.load(open(out))
ok, why = L.verify_license(doc, doc["sig"], FP, today=TODAY, public_key=gen_pub)
assert ok and why == "ok", why
ok, why = L.verify_license(doc, doc["sig"], other, today=TODAY, public_key=gen_pub)
assert not ok and why == "wrong_machine", why
print("keygen CLI: license for %s validates only on that machine" % CODE)
# 12. durations: presets, calendar months, and the command line
import datetime as dt
import keygen as K


class A:
    def __init__(self, **kw):
        self.preset = kw.get("preset")
        self.days = kw.get("days", 0)
        self.months = kw.get("months", 0)
        self.years = kw.get("years", 0)


assert K.expiry_from(A(preset="day"), dt.date(2026, 1, 31))[0] == "2026-02-01"
assert K.expiry_from(A(preset="month"), dt.date(2026, 1, 31))[0] == "2026-02-28"
assert K.expiry_from(A(preset="month"), dt.date(2024, 1, 31))[0] == "2024-02-29"
assert K.expiry_from(A(preset="year"), dt.date(2026, 3, 1))[0] == "2027-03-01"
assert K.expiry_from(A(preset="3y"), dt.date(2026, 12, 8))[0] == "2029-12-08"
assert K.expiry_from(A(preset="5y"), dt.date(2026, 12, 8))[0] == "2031-12-08"
assert K.expiry_from(A(days=30), dt.date(2026, 12, 8))[0] == "2027-01-07"
assert K.expiry_from(A(months=2), dt.date(2026, 12, 8))[0] == "2027-02-08"
assert K.expiry_from(A(), dt.date(2026, 12, 8)) == (None, "never expires")
for bad in (A(preset="month", days=5), A(days=1, years=1)):
    try:
        K.expiry_from(bad, dt.date(2026, 12, 8))
        raise AssertionError("two durations at once must be refused")
    except SystemExit:
        pass
print("duration maths: calendar months, leap year, presets")

for preset in ("day", "month", "year", "3y", "5y"):
    out2 = os.path.join(home, "lic-%s.json" % preset)
    r = subprocess.run([sys.executable, "keygen.py", CODE, "Cafe Test", "--preset", preset, "-o", out2],
                       env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    doc2 = json.load(open(out2))
    exp = doc2["expires"]
    assert exp and exp > TODAY, (preset, exp)
    ok, why = L.verify_license(doc2, doc2["sig"], FP, today=TODAY, public_key=gen_pub)
    assert ok, (preset, why)
    after = str(int(exp[:4]) + 1) + exp[4:]
    ok, why = L.verify_license(doc2, doc2["sig"], FP, today=after, public_key=gen_pub)
    assert not ok and why == "expired", (preset, why)
    print("preset %-5s expires %s, refused from %s" % (preset, exp, after))

print("ALL LICENSE TESTS PASSED")
