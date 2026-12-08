"""Licensing and the database: refusal paths, activation, migration, recovery.

The database checks follow the build. With SQLCipher the file must be encrypted and unreadable with
the standard library; without it (a build on a Python that has no wheel yet, e.g. 3.15) the program
must run on a plain SQLite file instead, and must say so. Both paths have to pass, and the first
line printed says which one ran.
"""
import json, os, sqlite3, subprocess, sys, tempfile, textwrap

os.environ["CAFE_DATA"] = tempfile.mkdtemp()
os.environ["CAFE_MACHINE"] = "cafe-test-machine"
os.environ["CAFE_LICENSE"] = os.path.join(tempfile.mkdtemp(), "license.json")
os.environ["CAFE_RECOVERY"] = os.path.join(tempfile.mkdtemp(), "RECOVERY-CODE-cafe.txt")
import cafe_server as cs
import license as L
import testkit

CIPHER = bool(getattr(cs, "HAVE_CIPHER", False))
HEAD = b"SQLite format 3\x00"
print("database mode:", "SQLCipher (encrypted)" if CIPHER
      else "plain SQLite (this Python has no SQLCipher)")


def header(path):
    with open(path, "rb") as f:
        return f.read(16)


def doc_for(code, seed, **kw):
    p = testkit.payload_for(code, **kw)
    return json.dumps({"sig": L.sign_license(seed, p), **p})


# 1. nothing installed: the program refuses to open a database
assert cs.activate() is False and cs.LIC["reason"] == "no_license", cs.LIC
assert not os.path.exists(cs.DB_PATH), "no database may be created before activation"
print("1. no license:", cs.LIC["reason"], "machine code", cs.MACHINE)

# 2. a license signed for another computer
seed = os.urandom(32)
cs.lic.PUBLIC_KEY = L.ed25519_public(seed).hex()
other = L.machine_code(L.machine_fingerprint("somebody-elses-pc"))
ok, why = cs.license_install(doc_for(other, seed))
assert not ok and why == "wrong_machine", why
assert not os.path.exists(cs.DB_PATH) and not os.path.exists(cs.LICENSE_PATH)
print("2. other computer's license refused:", why)

# 3. junk in the box
ok, why = cs.license_install("not json at all")
assert not ok and why in ("bad_license", "bad_code"), why
ok, why = cs.license_install(json.dumps({"machine": cs.MACHINE, "cafe": "X", "sig": "AAAA"}))
assert not ok and why == "bad_signature", why
print("3. junk and forged signatures refused:", why)

# 4. a real license: the database is created, encrypted when the build can encrypt
ok, why = cs.license_install(doc_for(cs.MACHINE, seed, cafe="Cafe Test", expires="2030-01-01"))
assert ok, why
assert os.path.exists(cs.DB_PATH), "the database must exist after activation"
if CIPHER:
    assert header(cs.DB_PATH) != HEAD, "database must be encrypted"
    try:
        sqlite3.connect(cs.DB_PATH).execute("SELECT count(*) FROM users").fetchone()
        raise AssertionError("plain sqlite3 must not be able to read the database")
    except sqlite3.DatabaseError as e:
        print("4. activated; plain sqlite3 refused:", str(e)[:38])
    assert cs.license_state()["encrypted"] is True
else:
    assert header(cs.DB_PATH) == HEAD, "without SQLCipher the database is a plain SQLite file"
    plain = sqlite3.connect(cs.DB_PATH)
    assert plain.execute("SELECT count(*) FROM users").fetchone()[0] == 2
    plain.close()
    assert cs.license_state()["encrypted"] is False
    print("4. activated; database is plain SQLite, readable with the standard library (as designed)")
c = cs.conn()
assert c.execute("SELECT count(*) FROM users").fetchone()[0] == 2
c.execute("INSERT OR REPLACE INTO settings(k,v) VALUES('marker','kept')")
c.commit()
c.close()
print("   license:", cs.LIC["cafe"], "expires", cs.LIC["expires"], "reason", cs.LIC["reason"])
st = cs.license_state()
assert st["days_left"] > 1000, st  # 2030-01-01 is a long way off
assert cs.license_state()["reason"] == "ok"
print("   days left:", st["days_left"])

# 5. a restart reopens the same database
assert cs.activate() is True
c = cs.conn()
assert c.execute("SELECT v FROM settings WHERE k='marker'").fetchone()[0] == "kept"
c.close()
print("5. restart reopened the database, data intact")

# 6. a tampered license is refused and the working one is kept
bad = json.loads(doc_for(cs.MACHINE, seed, cafe="Cafe Test", expires="2030-01-01"))
bad["cafe"] = "Someone Else"
ok, why = cs.license_install(json.dumps(bad))
assert not ok and why == "bad_signature", why
assert cs.activate() is True, "the previous license must still work"
print("6. tampered license refused, previous license still active")

if CIPHER:
    # 7. the wrapped key is gone: locked until the recovery code is entered
    code = L.recovery_code(cs.DB_KEY)
    os.remove(cs.KEY_PATH)
    assert cs.activate() is False and cs.LIC["reason"] == "key_locked", cs.LIC
    assert not os.path.exists(cs.KEY_PATH), \
        "activation must not silently make a new key over a locked database"
    ok, why = cs.license_install(
        doc_for(cs.MACHINE, seed, cafe="Cafe Test", expires="2030-01-01"), recovery=code)
    assert ok, why
    c = cs.conn()
    assert c.execute("SELECT v FROM settings WHERE k='marker'").fetchone()[0] == "kept"
    c.close()
    print("7. recovery code reopened the database; key re-wrapped for this license")

    # 8. a damaged key file locks the data instead of overwriting it
    good = open(cs.KEY_PATH, "rb").read()
    with open(cs.KEY_PATH, "w") as f:
        json.dump({"v": 1, "nonce": "00" * 16, "ct": "00" * 32, "tag": "00" * 16}, f)
    before = open(cs.DB_PATH, "rb").read()
    assert cs.activate() is False and cs.LIC["reason"] == "key_locked"
    assert open(cs.DB_PATH, "rb").read() == before, "the database file must be left untouched"
    open(cs.KEY_PATH, "wb").write(good)
    assert cs.activate() is True
    print("8. damaged key file: database untouched, refused")
else:
    print("7. skipped: no key and no recovery code without SQLCipher (nothing is encrypted)")
    print("8. skipped: same reason")


# ---------- cases that need their own folder ----------
def child(install, code, data, **env):
    path = os.path.join(install, "_child.py")
    with open(path, "w", encoding="utf-8") as f:
        f.write(textwrap.dedent(code))
    e = dict(os.environ, CAFE_DATA=data, CAFE_MACHINE=testkit.FIXED_MACHINE, PYTHONPATH=install,
             CAFE_BACKUP_DIR=os.path.join(data, "hidden-backups"))
    e.pop("CAFE_LICENSE", None)  # each install folder carries its own license.json
    e.update({k: str(v) for k, v in env.items()})
    return subprocess.run([sys.executable, "_child.py"], cwd=install, capture_output=True,
                          text=True, env=e)


# runs in a child whose import of sqlcipher3 fails, which is what a 3.15 build really looks like
NO_CIPHER = '''
    import sys
    class Block:
        def find_spec(self, name, path=None, target=None):
            if name.split(".")[0] == "sqlcipher3":
                raise ImportError("blocked for this test: this build has no SQLCipher")
            return None
    sys.meta_path.insert(0, Block())
'''

if CIPHER:
    # 9. an existing plaintext database is encrypted in place, with a copy kept from before
    install, cseed, cpub, cpayload = testkit.make_install()
    data = tempfile.mkdtemp()
    r = child(install, '''
        import glob, json, os, sqlite3
        import cafe_server as cs
        c = sqlite3.connect(cs.DB_PATH)
        c.execute("CREATE TABLE users(id INTEGER PRIMARY KEY, username TEXT)")
        c.execute("INSERT INTO users(username) VALUES('old-cashier')")
        c.commit(); c.close()
        assert open(cs.DB_PATH, "rb").read(16) == b"SQLite format 3\\x00"
        assert cs.activate(), cs.LIC
        assert open(cs.DB_PATH, "rb").read(16) != b"SQLite format 3\\x00", "database still plaintext"
        c = cs.conn()
        print("rows", [r[0] for r in c.execute("SELECT username FROM users")])
        print("logged", [r[0] for r in c.execute("SELECT action FROM logs WHERE action='db_encrypted'")])
        c.close()
        print("copies", [os.path.basename(p) for p in glob.glob(os.path.join(cs.backup_dir(), "cafe-before-encryption-*.db"))])
        print("recovery", os.path.exists(cs.RECOVERY_PATH), open(cs.RECOVERY_PATH, encoding="utf-8-sig").read().count("-"))
    ''', data)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "rows ['old-cashier']" in r.stdout, r.stdout
    assert "logged ['db_encrypted']" in r.stdout, r.stdout
    assert "cafe-before-encryption-" in r.stdout, r.stdout
    assert "recovery True" in r.stdout, r.stdout
    print("9. plaintext database encrypted in place, old data readable, copy and log kept")
else:
    # 9. an existing plaintext database is used as it is, never half-migrated
    install, cseed, cpub, cpayload = testkit.make_install()
    data = tempfile.mkdtemp()
    r = child(install, NO_CIPHER + '''
    import glob, os, sqlite3
    import cafe_server as cs
    assert cs.HAVE_CIPHER is False, "the test did not hide sqlcipher3"
    c = sqlite3.connect(cs.DB_PATH)
    c.execute("CREATE TABLE users(id INTEGER PRIMARY KEY, username TEXT)")
    c.execute("INSERT INTO users(username) VALUES('old-cashier')")
    c.commit(); c.close()
    assert cs.activate(), cs.LIC
    c = cs.conn()
    print("rows", [r[0] for r in c.execute("SELECT username FROM users")])
    print("logged", [r[0] for r in c.execute("SELECT action FROM logs WHERE action='db_encrypted'")])
    c.close()
    print("plain", open(cs.DB_PATH, "rb").read(16) == b"SQLite format 3\\x00")
    print("copies", [os.path.basename(p) for p in glob.glob(os.path.join(cs.backup_dir(), "cafe-before-encryption-*.db"))])
''', data)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "rows ['old-cashier']" in r.stdout, r.stdout
    assert "logged []" in r.stdout, r.stdout
    assert "plain True" in r.stdout, r.stdout
    assert "copies []" in r.stdout, r.stdout
    print("9. without SQLCipher the existing plain database is used as it is, nothing half-done")

# 10. a build without SQLCipher still starts, says so, and keeps working on plain SQLite
install2, _, _, _ = testkit.make_install()
r = child(install2, NO_CIPHER + '''
    import sys
    import cafe_server as cs
    assert cs.HAVE_CIPHER is False, "the test did not hide sqlcipher3"
    sys.argv = ["cafe_server.py", "--selftest"]
    try:
        cs.main()
    except SystemExit as e:
        print("exit", e.code)
''', tempfile.mkdtemp())
assert r.returncode == 0, (r.returncode, r.stdout, r.stderr)
assert "sqlcipher=False" in r.stdout, r.stdout
assert "plain SQLite (NOT encrypted)" in r.stdout, r.stdout
assert "exit 0" in r.stdout, r.stdout
r = child(install2, NO_CIPHER + '''
    import sqlite3
    import cafe_server as cs
    print("activated", cs.activate(), cs.LIC["reason"])
    print("plain", open(cs.DB_PATH, "rb").read(16) == b"SQLite format 3\\x00")
    print("encrypted", cs.license_state()["encrypted"])
    c = cs.conn()
    print("users", c.execute("SELECT count(*) FROM users").fetchone()[0])
    c.execute("INSERT OR REPLACE INTO settings(k,v) VALUES('m','1')")
    c.commit(); c.close()
    print("reopen", cs.activate(), sqlite3.connect(cs.DB_PATH).execute(
        "SELECT v FROM settings WHERE k='m'").fetchone()[0])
''', tempfile.mkdtemp())
assert r.returncode == 0, (r.returncode, r.stdout, r.stderr)
assert "activated True ok" in r.stdout, r.stdout
assert "plain True" in r.stdout, r.stdout
assert "encrypted False" in r.stdout, r.stdout
assert "users 2" in r.stdout, r.stdout
assert "reopen True 1" in r.stdout, r.stdout
print("10. without SQLCipher: selftest passes, activation works, data lives in a plain SQLite file")

# 11. an expired license is refused at activation
install3, seed3, pub3, _ = testkit.make_install(expires="2020-01-01")
r = child(install3, '''
    import cafe_server as cs
    print("ok", cs.activate(), cs.LIC["reason"])
''', tempfile.mkdtemp())
assert r.returncode == 0 and "ok False expired" in r.stdout, r.stdout + r.stderr
print("11. expired license refused:", r.stdout.strip())

print("ALL LICENSE AND DATABASE TESTS PASSED (%s)"
      % ("SQLCipher" if CIPHER else "plain SQLite, no SQLCipher"))
