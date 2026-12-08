"""One run of the whole first-time setup. Started by setup.bat (double-click).

    python setup.py                 do everything
    python setup.py --skip-build    skip the build and reuse dist\\CafeManager.exe
                                    (packaging check only)

The steps, in order, and nothing else:

    1  Key            create %USERPROFILE%\\.cafe\\license.key when there is none
    2  license.py     put that key's PUBLIC_KEY line into license.py, and check it took
    3  Build          tests, PyInstaller, then the exe's own --selftest
    4  Codes          100 codes, 20 for each duration (an existing batch is kept)
    5  Shop package   CafeManager-Shop.zip: the exe plus the shop's Arabic guide

Safe to run twice: the key is kept, an existing code batch is kept, and only the build and the
package are made again. Anything that fails stops the run, says which step and what to do, and is
written to setup-log.txt. The console is English only.
"""
import os, sys


def _probe_state():
    """What this interpreter can do, as one short answer for --probe. Nothing from this program is
    imported here, so --probe works even on a Python that could not run the rest of it.

    sqlcipher    this Python can open an encrypted database (exit 0)
    no-sqlcipher 3.10-3.14 without the wheel: installing it may fix this (exit 4)
    no-wheel     3.15 or newer: no wheel exists yet, so it can only build an unencrypted one (exit 6)
    too-old      older than 3.10 (exit 3)
    """
    v = "%d.%d.%d" % sys.version_info[:3]
    if sys.version_info[0] != 3:
        return "not-python3", v
    if sys.version_info[:2] < (3, 10):
        return "too-old", v
    try:
        import sqlcipher3.dbapi2  # noqa: F401
    except Exception:
        return ("no-wheel" if sys.version_info[:2] > (3, 14) else "no-sqlcipher"), v
    return "sqlcipher", v


if __name__ == "__main__" and "--probe" in sys.argv[1:]:
    _state, _ver = _probe_state()
    print("%s %s" % (_ver, _state))
    print(os.path.abspath(sys.executable))
    sys.exit({"sqlcipher": 0, "too-old": 3, "no-sqlcipher": 4, "not-python3": 5,
              "no-wheel": 6}.get(_state, 4))


import datetime, io, os, re, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import keygen as K
import license as L
import shop_package as SP

LOG_PATH = os.path.join(HERE, "setup-log.txt")
LICENSE_PY = os.path.join(HERE, "license.py")
CODES = os.path.join(HERE, "codes-all.txt")
CODES_PASTE = os.path.join(HERE, "codes-all-paste.txt")
TOTAL = 5


class StepError(Exception):
    """A step that cannot continue. The message is shown as the one line to act on."""


def log_only(text):
    """Append a line to setup-log.txt. Never raises: logging must not break the run."""
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(text + "\n")
    except OSError:
        pass


def say(text=""):
    print(text)
    log_only(text)


# everything shop_package prints during the build also lands in setup-log.txt
SP.EXTRA_LOG = log_only


def head(text):
    say("")
    say("=" * 72)
    say(" " + text)
    say("=" * 72)


def step(n, title, fn):
    head("STEP %d/%d  %s" % (n, TOTAL, title))
    try:
        return fn()
    except StepError as e:
        stop(n, title, str(e))
    except SP.Stop as e:
        stop(n, title, e.message)
    except SystemExit as e:
        # shop_package prints its own banner before it exits; add the one line to act on
        msg = e.code if isinstance(e.code, str) else "it stopped with code %s" % (e.code,)
        stop(n, title, msg)
    except Exception:
        import traceback
        tb = traceback.format_exc()
        say(tb)
        stop(n, title, "unexpected error, the details are above and in setup-log.txt")


def stop(n, title, msg):
    say("")
    say("SETUP STOPPED at step %d/%d (%s)." % (n, TOTAL, title))
    say("  What to do: " + str(msg))
    say("  Full text: %s" % LOG_PATH)
    say("")
    sys.exit(2)


# --------------------------------------------------------------------------- 0. which Python
REEXEC_ENV = "CAFE_SETUP_PYTHON_OK"


def python_candidates():
    """Every way a Python 3 may be reachable on this machine, best first. Besides the py launcher
    and PATH, both install layouts are covered: the classic python.org one
    (%LOCALAPPDATA%\\Programs\\Python\\Python314\\python.exe) and the newer Python install manager
    one (%LOCALAPPDATA%\\Python\\pythoncore-3.14-64\\python.exe)."""
    out = [["py", "-3.14"], ["py", "-3.13"], ["py", "-3.12"], ["py", "-3.11"], ["py", "-3.10"]]
    local = os.environ.get("LOCALAPPDATA")
    if local:
        for v in ("3.14", "3.13", "3.12", "3.11", "3.10"):
            out.append([os.path.join(local, "Programs", "Python", "Python" + v.replace(".", ""),
                                     "python.exe")])
        for v in ("3.14", "3.13", "3.12", "3.11", "3.10"):
            for bits in ("64", "32"):
                out.append([os.path.join(local, "Python", "pythoncore-%s-%s" % (v, bits),
                                         "python.exe")])
    out += [["python"], ["python3"], ["py", "-3"]]
    return out


def _run(cmd, timeout=180):
    """Run a probe command. A missing program is an answer (127), never a crash."""
    try:
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout)
        return p.returncode, p.stdout or ""
    except (OSError, subprocess.SubprocessError) as e:
        return 127, str(e)


def _install_sqlcipher(cmd):
    return _run(cmd + ["-m", "pip", "install", "--disable-pip-version-check", "--upgrade",
                       "sqlcipher3-wheels"], timeout=900)


def probe_with(cmd, run=_run):
    """Ask that interpreter what it can do by running this same file with --probe: a script path
    quotes cleanly where an inline -c does not, and the answer is an exit code.
    Returns (exit code, first line, the interpreter's own path)."""
    rc, out = run(cmd + [os.path.abspath(__file__), "--probe"], timeout=120)
    lines = [l.strip() for l in out.splitlines() if l.strip()]
    return rc, (lines[0] if lines else ""), (lines[1] if len(lines) > 1 else "")


def choose_python(candidates=None, run=_run, install=_install_sqlcipher):
    """Pick a Python that can import SQLCipher. One line per candidate says the exact command, its
    exit code and what it answered, so a failure is never silent.
    Returns (command, interpreter path, lines); command is None when nothing works."""
    lines = []

    def note(text):
        lines.append(text)
        say(text)

    fallback = None
    for cmd in (candidates if candidates is not None else python_candidates()):
        label = " ".join('"%s"' % c if " " in c else c for c in cmd)
        rc, first, exe = probe_with(cmd, run=run)
        if rc == 0:
            note("  %-58s exit 0    %s" % (label, first))
            return cmd, exe, lines
        if rc == 4:          # right version, SQLCipher missing: install it, then ask again
            note("  %-58s exit 4    %s - installing sqlcipher3-wheels" % (label, first))
            irc, _ = install(cmd)
            rc, first, exe = probe_with(cmd, run=run)
            if rc == 0:
                note("  %-58s exit 0    %s" % (label, first))
                return cmd, exe, lines
            note("  %-58s exit %-3d  %s - still not usable after the install (pip exit %d)"
                 % (label, rc, first or "no output", irc))
            continue
        note("  %-58s exit %-3d  %s" % (label, rc, first or "no output"))
        if rc == 6 and fallback is None:      # a Python too new for a wheel: usable, unencrypted
            fallback = (cmd, exe, first)
    if fallback:
        note("")
        ver = (fallback[2].split() or ["unknown"])[0]
        note("  No Python here can encrypt the database. Falling back to %s (Python %s)."
             % (" ".join(fallback[0]), ver))
        note("  The program will run, and its data will be a plain SQLite file, not an encrypted one.")
        return fallback
    return None, "", lines


def self_can_run_sqlcipher():
    """True when the interpreter running this file is a supported Python that already imports
    SQLCipher, so there is nothing to probe and nothing to restart."""
    return _probe_state()[0] == "sqlcipher"


def use_the_right_python():
    """Carry the run on under a Python that can open the encrypted database. When the interpreter
    that started this file cannot, setup.py checks every candidate, says what each one answered,
    and restarts itself in the one that works."""
    if os.environ.get(REEXEC_ENV):
        say("  Restarted in: %s (%s)" % (os.path.abspath(sys.executable), sys.version.split()[0]))
        return True
    head("PYTHON")
    if self_can_run_sqlcipher():
        say("  Using this Python: %s (%s) - SQLCipher is already here"
            % (os.path.abspath(sys.executable), sys.version.split()[0]))
        return True
    say("  This Python is %s (%s) and it cannot open the encrypted database, so every candidate"
        % (sys.version.split()[0], os.path.abspath(sys.executable)))
    say("  is checked now. One line each: the command, its exit code and what it answered.")
    say("  (exit 0 = usable, 3 = wrong Python version, 4 = SQLCipher missing, 127 = not there)")
    cmd, exe, _ = choose_python()
    if cmd is None:
        say("")
        say("  No usable Python was found, so nothing was built.")
        say("  To use a specific Python, open a command prompt in this folder and run this,")
        say("  with the full path of the python.exe you want:")
        say("")
        say('    "C:\\Users\\<you>\\AppData\\Local\\Python\\pythoncore-3.14-64\\python.exe" "%s"'
            % os.path.abspath(__file__))
        say("")
        say("  Test one first, without building anything (exit 0 means it can do it):")
        say('    "C:\\Users\\<you>\\AppData\\Local\\Python\\pythoncore-3.14-64\\python.exe" "%s" --probe'
            % os.path.abspath(__file__))
        return False
    target = exe or (cmd[0] if len(cmd) == 1 else "")
    here = os.path.abspath(sys.executable)
    if target and os.path.normcase(os.path.abspath(target)) != os.path.normcase(here):
        say("  Restarting setup with %s" % target)
        env = dict(os.environ)
        env[REEXEC_ENV] = "1"
        try:                      # never let the child's output land on top of ours in the same file
            sys.stdout.flush()
            sys.stderr.flush()
        except Exception:
            pass
        sys.exit(subprocess.call([target, "-u", os.path.abspath(__file__)] + sys.argv[1:], env=env))
    say("  Running under %s (%s)" % (here, sys.version.split()[0]))
    return True


# --------------------------------------------------------------------------- 1. key
def do_key():
    path = K.key_path()
    if os.path.exists(path):
        seed = K.load_seed()
        if seed is None:
            raise StepError("the key file exists but cannot be read: %s. Restore it from your backup, "
                            "or delete it only if you mean to invalidate every license." % path)
        say("  Key already here, kept: %s" % path)
        return seed, L.ed25519_public(seed).hex(), False
    seed = K.new_key()
    pub = L.ed25519_public(seed).hex()
    say("  Key created: %s" % path)
    say("  Copy that file to a USB stick or your phone now: it is the only thing that can")
    say("  make codes and licenses for this program. Never send it to anyone.")
    return seed, pub, True


# --------------------------------------------------------------------------- 2. license.py
def do_patch(pub):
    try:
        src = io.open(LICENSE_PY, encoding="utf-8").read()
    except OSError as e:
        raise StepError("cannot read license.py (%s). Keep it next to setup.bat." % e)
    current = SP.public_key()
    if current == pub:
        say("  license.py already has this public key. Nothing to change.")
        return
    line = 'PUBLIC_KEY = "%s"' % pub
    new = re.sub(r'^PUBLIC_KEY = "[^"]*"', line, src, count=1, flags=re.M)
    if new == src:
        raise StepError('license.py has no PUBLIC_KEY = "..." line to replace. '
                        "Restore license.py from the zip and run setup.bat again.")
    backup = LICENSE_PY + ".bak"
    if not os.path.exists(backup):
        io.open(backup, "w", encoding="utf-8").write(src)
        say("  Previous license.py saved as %s" % backup)
    tmp = LICENSE_PY + ".tmp"
    io.open(tmp, "w", encoding="utf-8").write(new)
    os.replace(tmp, LICENSE_PY)
    # the patch has to be readable back, or the build would be made with the wrong key
    got = SP.public_key()
    if got != pub:
        raise StepError("the change to license.py did not take (it reads %s). "
                        "Close any editor that has license.py open and run setup.bat again."
                        % (got or "no PUBLIC_KEY"))
    say("  license.py now carries the public key: %s..." % pub[:16])
    say("  (%s)" % LICENSE_PY)


# --------------------------------------------------------------------------- 3. build
def do_build(skip):
    if skip:
        size = SP.check_exe()
        say("  --skip-build: using the existing exe (%.1f MB), no build, no self-test." % (size / 1048576.0))
        return size
    SP.build()
    size = SP.check_exe()
    say("  Built and self-tested: %s (%.1f MB)" % (SP.EXE, size / 1048576.0))
    if "sqlcipher=True" in SP.SELF_TEST:
        say("  Encryption inside the exe: yes - SQLCipher, the database will be encrypted")
    elif "sqlcipher=False" in SP.SELF_TEST:
        say("  Encryption inside the exe: NO - this Python has no SQLCipher wheel, so the")
        say("  database will be a plain SQLite file. Build on Python 3.10-3.14 for encryption.")
    else:
        say("  Encryption inside the exe: not checked (--skip-build)")
    return size


# --------------------------------------------------------------------------- 4. codes
def batch_is_ours(path, pub):
    """True when every code in the file was signed by this key, so the batch is still usable."""
    try:
        text = io.open(path, encoding="utf-8").read()
    except OSError:
        return False
    codes = [ln.split()[-1] for ln in text.splitlines() if "CM1-" in ln]
    if len(codes) < 2:
        return False
    for c in codes:
        ok, why, _v = L.verify_voucher(c, public_key=pub)
        if not ok:
            return False
    return True


def do_codes(seed, pub):
    if os.path.exists(CODES) and batch_is_ours(CODES, pub):
        n = len([ln for ln in io.open(CODES, encoding="utf-8") if "CM1-" in ln])
        say("  A batch is already here and matches this key, kept: %s (%d codes)" % (CODES, n))
        say("  Paste from: %s" % CODES_PASTE)
        return CODES, n
    if os.path.exists(CODES):
        stale = os.path.join(HERE, "codes-all-old-%s.txt" % datetime.date.today().strftime("%Y%m%d"))
        os.replace(CODES, stale)
        if os.path.exists(CODES_PASTE):
            os.replace(CODES_PASTE, os.path.splitext(stale)[0] + "-paste.txt")
        say("  The batch that was here was made with another key, so it cannot work with this build.")
        say("  Moved it to %s - do not hand those codes out." % stale)
    K.do_batch_all(seed, 20, CODES)
    n = len([ln for ln in io.open(CODES, encoding="utf-8") if "CM1-" in ln])
    say("  %d codes written: %s" % (n, CODES))
    say("  Paste-ready copy: %s" % CODES_PASTE)
    return CODES, n


# --------------------------------------------------------------------------- 5. shop package
def do_package(exe_size):
    leak = SP.private_key_leak(SP.EXE)
    if leak:
        raise StepError("%s. Nothing was packaged; rebuild from a clean copy of the source." % leak)
    SP.make_zip(exe_size)
    problems, rows = SP.verify_zip(exe_size)
    if problems:
        try:
            os.remove(SP.OUT)
        except OSError:
            pass
        raise StepError("the shop package failed its checks (%s). The zip was deleted." % "; ".join(problems))
    say("  %s" % SP.OUT)
    say("  Contents: " + ", ".join("%s (%.1f MB)" % (n, s / 1048576.0) for n, s, _ in sorted(rows)))
    return SP.OUT


def other_builds():
    """Other CafeManager exes on this computer that could be mistaken for the one just built: in the
    folders next to this one and on the Desktop/Downloads. Read only - nothing is deleted here."""
    found = []
    roots = [os.path.dirname(HERE)]
    for name in ("Desktop", "Downloads"):
        p = os.path.join(os.path.expanduser("~"), name)
        if os.path.isdir(p):
            roots.append(p)
    for root in roots:
        try:
            entries = sorted(os.listdir(root))
        except OSError:
            continue
        for name in entries:
            d = os.path.join(root, name)
            if not os.path.isdir(d) or os.path.normcase(d) == os.path.normcase(HERE):
                continue
            for cand in (os.path.join(d, "dist", SP.EXE_NAME), os.path.join(d, SP.EXE_NAME)):
                if os.path.isfile(cand) and os.path.normcase(cand) != os.path.normcase(SP.EXE):
                    found.append(cand)
                    break
    return sorted(set(found))


# --------------------------------------------------------------------------- run
def main():
    skip = "--skip-build" in sys.argv
    try:
        if os.path.exists(LOG_PATH) and not os.environ.get(REEXEC_ENV):
            os.remove(LOG_PATH)
    except OSError:
        pass
    head("CAFE MANAGER SETUP  %s" % datetime.datetime.now().strftime("%Y-%m-%d %H:%M"))
    say("  Folder: %s" % HERE)
    say("  Python: %s   (%s)" % (sys.version.split()[0], os.path.abspath(sys.executable)))
    say("  Log:    %s" % LOG_PATH)

    if not use_the_right_python():
        sys.exit(1)

    seed, pub, created = step(1, "Key", do_key)
    step(2, "license.py", lambda: do_patch(pub))
    exe_size = step(3, "Build", lambda: do_build(skip))
    codes, n_codes = step(4, "Codes", lambda: do_codes(seed, pub))
    shop = step(5, "Shop package", lambda: do_package(exe_size))

    head("SETUP FINISHED")
    say("  1  Key            %s   %s" % (K.key_path(), "created now" if created else "kept"))
    say("  2  license.py     %s   public key set" % LICENSE_PY)
    enc = ("SQLCipher - database encrypted" if "sqlcipher=True" in SP.SELF_TEST
           else ("NO encryption - plain SQLite file" if "sqlcipher=False" in SP.SELF_TEST
                 else "not checked (--skip-build)"))
    say("  3  Program        %s" % SP.EXE)
    say("                    %.1f MB   %s" % (exe_size / 1048576.0, enc))
    say("  4  Codes          %s   %d codes" % (codes, n_codes))
    say("                    %s   paste these into messages" % CODES_PASTE)
    say("  5  Shop package   %s" % shop)
    say("")
    say("  Use only this file: %s" % SP.EXE)
    old = other_builds()
    if old:
        say("  Other copies of the program are on this computer. They are not this build: an older one,")
        say("  built before the encryption library was installed, only shows \"the database encryption")
        say("  library is missing from this build\". Delete them so nobody starts the wrong one:")
        for p in old:
            try:
                say("    %s   %.1f MB" % (p, os.path.getsize(p) / 1048576.0))
            except OSError:
                say("    %s" % p)
    else:
        say("  Any other CafeManager.exe on this computer (an old folder, an old copy on the Desktop)")
        say("  will not work: it was built without the encryption library. Delete any you find.")
    say("")
    if "sqlcipher=False" in SP.SELF_TEST:
        say("")
        say("  NOTE: this build has no SQLCipher, so the shop's data is stored UNENCRYPTED.")
        say("  Everything works, but anyone who copies the data folder can read it. To get an")
        say("  encrypted database, build on Python 3.10 to 3.14 (3.12 is the safe choice).")
    say("  Give a cafe: CafeManager-Shop.zip and one code from the paste file.")
    say("  Keep to yourself: the key file, codes-all.txt, and this folder's source.")
    say("")
    say("  Log: %s" % LOG_PATH)
    say("")


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(errors="replace")
    except (AttributeError, ValueError):
        pass
    try:
        main()
    except SystemExit:
        raise
    except Exception:
        import traceback
        tb = traceback.format_exc()
        print(tb)
        say(tb)
        sys.exit(1)
