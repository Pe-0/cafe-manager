"""Test harness: a throwaway license authority so the tests can open the encrypted database.

The shipped license.py carries the owner's real public key and nothing else, so tests
build their own key pair, sign a license for the machine code they run under, and use that.
"""
import json, os, re, shutil, tempfile

import license as L

ROOT = os.path.dirname(os.path.abspath(__file__))
INSTALL_FILES = ("cafe_server.py", "cafe_sync.py", "license.py", "index.html", "activate.html")
FIXED_MACHINE = "cafe-test-machine"


def payload_for(code, cafe="Test Cafe", expires=None, edition="full", issued="2026-01-01"):
    return {"machine": code, "cafe": cafe, "issued": issued, "expires": expires, "edition": edition}


def authorize(cs, **kw):
    """Point an already imported cafe_server at a freshly signed license and open its database."""
    seed = os.urandom(32)
    pub = L.ed25519_public(seed).hex()
    cs.lic.PUBLIC_KEY = pub
    payload = payload_for(cs.MACHINE, **kw)
    L.save_license(cs.LICENSE_PATH, payload, L.sign_license(seed, payload))
    if not cs.activate():
        raise AssertionError("activation failed: %r" % (cs.LIC,))
    return seed, pub, payload


def make_install(**kw):
    """A copy of the program in a temp folder, with its own key pair and a valid license.json."""
    d = tempfile.mkdtemp(prefix="cafe-install-")
    for f in INSTALL_FILES:
        shutil.copyfile(os.path.join(ROOT, f), os.path.join(d, f))
    seed = os.urandom(32)
    pub = L.ed25519_public(seed).hex()
    src = open(os.path.join(d, "license.py"), encoding="utf-8").read()
    # the real license.py may already carry the owner's key (setup.bat puts it there), so the
    # test copy replaces whatever is on that line instead of insisting it is empty
    patched, n = re.subn(r'^PUBLIC_KEY = "[0-9a-f]*"', 'PUBLIC_KEY = "%s"' % pub, src, count=1, flags=re.M)
    if n != 1:
        raise AssertionError("license.py has no PUBLIC_KEY line for the tests to replace")
    open(os.path.join(d, "license.py"), "w", encoding="utf-8").write(patched)
    code = L.machine_code(L.machine_fingerprint(kw.pop("machine", FIXED_MACHINE)))
    payload = payload_for(code, **kw)
    L.save_license(os.path.join(d, "license.json"), payload, L.sign_license(seed, payload))
    return d, seed, pub, payload
