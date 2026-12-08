"""Build the program and pack exactly what a cafe needs: the exe and a short Arabic README.

    python shop_package.py                 build, test, and write CafeManager-Shop.zip
    python shop_package.py --skip-build    pack the dist\\CafeManager.exe that is already there
                                           (packaging check only: no build, no self-test)

What ends up in the shop zip, and nothing else:

    CafeManager.exe     the program
    README-AR.txt       how to open it, paste the code, where the backups live, what to do when
                        the licence runs out

Never in the zip: keygen, the code batches, the tests, license.py, .git, the private key.
The last two steps refuse to finish if that is not true.
"""
import hashlib, io, os, re, shutil, subprocess, sys, zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
# PyInstaller names the artifact after the spec: CafeManager.exe on Windows, a plain CafeManager
# everywhere else. Keeping these in step lets the whole pipeline be run off Windows as well.
EXE_NAME = "CafeManager.exe" if os.name == "nt" else "CafeManager"
EXE = os.path.join(HERE, "dist", EXE_NAME)
OUT = os.path.join(HERE, "CafeManager-Shop.zip")
README_NAME = "README-AR.txt"
EXPECTED = [EXE_NAME, README_NAME]
MIN_EXE = 3 * 1024 * 1024  # a real one-file build with the encryption library is far bigger
FORBIDDEN = ("keygen", "codes", "test", "license.py", ".git", ".key", ".db", ".py", ".bat",
             ".spec", "voucher", "recovery", "shop_package")
LOG_PATH = os.path.join(HERE, "shop-package-log.txt")
SELF_TEST = ""  # what the built exe printed for --selftest, e.g. "sqlcipher=True frozen=True public_key=yes"

README_TEXT = """برنامج إدارة الكافيه - دليل سريع
=====================================

1) التشغيل
   - حط البرنامج في فولدر ثابت، مثلاً  C:\\CafeManager  (كل الملفات اللي جنبه بتخصه).
   - اضغط على CafeManager.exe مرتين.
   - لو ويندوز طلّع تحذير أزرق (Windows protected your PC): اضغط More info ثم Run anyway.
   - شاشة الدخول: الكاشير بيدخل بالرقم السري (PIN)، والمدير باسم المستخدم وكلمة المرور.

2) تفعيل الترخيص (أول مرة)
   - أول تشغيل بيظهر صفحة "تفعيل البرنامج" وفيها كود الجهاز.
   - ابعت كود الجهاز لصاحب البرنامج، وهو يبعتلك كود ترخيص بيبدأ بـ CM1-XXXXX-...
   - الصق الكود في خانة "كود الترخيص" واضغط "تفعيل". البرنامج بيفتح، والمدة بتبدأ من اليوم ده.

3) لما الترخيص يخلص
   - البرنامج بيفتح صفحة التفعيل ويكتب "الترخيص خلص".
   - كلّم صاحب البرنامج وهو يبعتلك كود جديد، الصقه في نفس الخانة واضغط "تفعيل".
   - مبيعاتك وبياناتك مش بتتأثر: قاعدة البيانات بتفضل زي ما هي.

4) النسخ الاحتياطي (مهم)
   - البرنامج بيعمل نسخة تلقائية في مكان مخفي على الجهاز، مش جنب البرنامج:
       %LOCALAPPDATA%\\SysCache\\
   - المسار بالظبط موجود في: الإعدادات > النسخ الاحتياطي.
   - انسخ الفولدر ده على فلاشة كل يوم أو كل أسبوع. ده اللي هيفضل لو الجهاز باظ.
   - وفي كمان زرار "نسخة احتياطية" في الإعدادات بينزّل نسخة على طول.

5) شاشة الكاشير (الترابيزات)
   - شاشة الكاشير بقت أرضية فيها كل الترابيزات: الفاضية إطارها متقطع ومكتوب عليها "فاضية"،
     والمشغولة بتبان بلون تاني وفوقها الإجمالي وعدد الأصناف واسم اللي فتحها.
   - تضغط على ترابيزة فاضية يفتحلك أوردر جديد عليها. تضغط على ترابيزة مشغولة تدخل على أوردرها
     وتضيف عليه. كل شاشة بتفتح شيفت لوحدها لما حد يدخل عليها، فالأوردر بيتعدل من الشاشة اللي
     فتحته؛ الشاشة التانية بتشوف نفس الترابيزات والإجماليات بس مش بتعدل أوردر شيفت تاني
     (المدير بس هو اللي بيعدل أي أوردر).
   - فوق الشاشة: عدد الترابيزات المشغولة من الإجمالي، وزرار "تيك أواي" للأوردرات اللي مش على
     ترابيزة، وزرار "الانتظار" لكل الأوردرات المفتوحة.
   - جوه الأوردر: "دفع" (بيحسب الباقي)، "ورقة الويتر" (من غير أسعار)، "نقل" لترابيزة فاضية،
     "دمج" مع أوردر ترابيزة تانية (أصناف الأوردر ده بتتجمع معاها والأوردر ده بيتقفل كمدموج)،
     و"إلغاء".
   - المدير بس: زرار "تعديل الترابيزات" بيضيف ترابيزة أو يغيّر اسمها أو يحذفها. الترابيزة اللي
     عليها أوردر مفتوح مش بتتحذف. أول تشغيل بيعمل 12 ترابيزة من 1 لـ 12، وتقدر تسميهم زي
     ما تحب (مثلاً "الصالة 1" أو "الحديقة 3").
   - الترابيزات متخزنة في نفس قاعدة البيانات، فمفيش أي ملفات زيادة تنقلها.

6) حاجات متعملهاش
   - متمسحش فولدر data ولا ملف license.json: فيهم البيانات والترخيص.
   - متحركش الـ exe لوحده لفولدر تاني، لأن الترخيص والبيانات بيبقوا في نفس الفولدر.
     لو عايز تنقل البرنامج، انقل الفولدر كله.
   - ملف RECOVERY-CODE-cafe.txt بيتكتب مرة واحدة جنب البرنامج أول تشغيل.
     انقله على فلاشة أو على موبايلك واحتفظ بيه: من غيره مفيش طريقة تفتح البيانات لو
     الجهاز اتغير أو ويندوز اتعاد تثبيته. متبعتوش لحد.

7) لو حصلت مشكلة
   - صوّر الشاشة اللي ظهرت وابعتها لصاحب البرنامج، ومعاها آخر حاجة عملتها.
"""


class Stop(Exception):
    """A step that cannot continue. One short line: what is wrong and what to do."""

    def __init__(self, message):
        super().__init__(message)
        self.message = message


EXTRA_LOG = None  # setup.py points this at its own log so both files carry the same text


def say(text=""):
    print(text)
    log_text(text)


def banner(title, lines=()):
    w = 78
    print("")
    print("=" * w)
    print(" " + title)
    if lines:
        print("-" * w)
        for ln in lines:
            print(ln)
    print("=" * w)
    print("")


def log_text(text):
    try:
        import datetime
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write("\n==== %s ====\n%s\n" % (datetime.datetime.now().isoformat(timespec="seconds"), text))
    except OSError:
        pass
    if EXTRA_LOG:                     # setup.py's own log carries the same text, so its pointer is true
        try:
            EXTRA_LOG(text)
        except Exception:
            pass


def fail(title, lines):
    banner(title, lines)
    log_text(title + "\n" + "\n".join(lines))
    message = "%s %s" % (title.replace("STOPPED: ", ""), (lines[0] if lines else ""))
    raise Stop(message.strip())


def public_key():
    """The key that must be inside the build, straight from license.py."""
    try:
        src = io.open(os.path.join(HERE, "license.py"), encoding="utf-8").read()
    except OSError:
        return None
    m = re.search(r'^PUBLIC_KEY = "([0-9a-f]{64})"', src, re.M)
    return m.group(1) if m else None


def run(args, **kw):
    say("  $ " + " ".join(args))
    sys.stdout.flush()
    return subprocess.call(args, cwd=HERE, **kw)


def run_capture(args, heading=""):
    """Run something whose noise belongs in the log, not on the screen.

    stdout and stderr are merged into one stream so the traceback keeps its place, decoded as utf-8
    (a Windows console or locale codec is not utf-8 and would otherwise raise while reading), and the
    whole thing is written to the log unmodified under the test's name."""
    say("  $ " + " ".join(args))
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    p = subprocess.run(args, cwd=HERE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                       text=True, encoding="utf-8", errors="replace", env=env)
    out = p.stdout or ""
    log_text("%sexit %d\n%s" % ((heading + "\n") if heading else "", p.returncode, out))
    return p.returncode, out


NOISE = ("Traceback (most recent call last)", "During handling of the above exception",
         "The above exception was the direct cause", "File \"", "^")


def last_error(out):
    """The one line worth showing from a failed run: the exception line, never the word Traceback."""
    raw = [l.rstrip() for l in (out or "").splitlines() if l.strip()]
    quiet = [l for l in raw if not l.lstrip().startswith(NOISE)]
    for line in reversed(quiet):
        t = line.strip()
        if t.startswith("AssertionError: "):
            return t[len("AssertionError: "):]
        if re.match(r"^[A-Za-z_][\w\.]*(Error|Exception|Interrupt|Exit|Warning|Expired|Failed)\b", t) \
                or "Error:" in t or "Exception:" in t:
            return t
    for line in reversed(quiet):                 # an exception class we did not name: the last
        if line == line.lstrip():                # unindented line is the end of the traceback
            return line.strip()
    return raw[-1].strip() if raw else "no output"


# --------------------------------------------------------------------------- SQLCipher
CIPHER_PKGS = ("sqlcipher3-wheels", "sqlcipher3-binary")
CIPHER_HELP = ("Install Python 3.12 from python.org, tick \"Add python.exe to PATH\" "
               "in the installer, then run setup.bat again.")


def have_cipher():
    return subprocess.run([sys.executable, "-c", "import sqlcipher3.dbapi2"],
                          capture_output=True).returncode == 0


def ensure_cipher():
    """Try to get SQLCipher for this Python. It is no longer a hard requirement: without it the
    program runs on a plain SQLite database, and every summary line says so plainly."""
    if have_cipher():
        say("  SQLCipher: present (the database will be encrypted)")
        return True
    say("  SQLCipher: not installed here, trying to install it")
    log_text("sqlcipher3 missing for Python %s, trying: %s" % (sys.version.split()[0], ", ".join(CIPHER_PKGS)))
    for pkg in CIPHER_PKGS:
        say("  installing %s ..." % pkg)
        rc, out = run_capture([sys.executable, "-m", "pip", "install", "--upgrade", pkg])
        log_text("pip install %s -> exit %d" % (pkg, rc))
        if rc == 0 and have_cipher():
            say("  SQLCipher: installed from %s (the database will be encrypted)" % pkg)
            return True
        say("  %s did not work" % pkg)
    say("  SQLCipher: not available for Python %s" % sys.version.split()[0])
    say("  The build will continue WITHOUT encryption: the database will be a plain SQLite file.")
    say("  For an encrypted database, build on Python 3.10 to 3.14 (3.12 recommended).")
    log_text("building without SQLCipher on Python %s: plain SQLite database" % sys.version.split()[0])
    return False


def build():
    global SELF_TEST
    ensure_cipher()
    say("--- tests")
    for t in ("test_license.py", "test_license_db.py", "test_voucher.py", "test_api.py",
              "test_sync.py", "test_ui.py"):
        rc, out = run_capture([sys.executable, t], heading=t)
        if rc != 0:
            print("  --- last 15 lines of %s:" % t)
            for line in (out.strip().splitlines() or ["no output"])[-15:]:
                print("  | " + line)
            raise Stop("%s failed: %s (nothing was packaged; the whole output is in setup-log.txt)"
                       % (t, last_error(out)))
        say("  %s ok" % t)
    try:
        import PyInstaller  # noqa: F401
    except ImportError:
        say("--- PyInstaller is missing, installing it")
        rc, out = run_capture([sys.executable, "-m", "pip", "install", "pyinstaller"])
        if rc != 0:
            raise Stop("PyInstaller could not be installed: %s (a command prompt run of "
                       "'python -m pip install pyinstaller' shows why)" % last_error(out))
    for d in ("build", "dist"):
        p = os.path.join(HERE, d)
        if os.path.isdir(p):
            shutil.rmtree(p, ignore_errors=True)
    say("--- building the exe")
    if run([sys.executable, "-m", "PyInstaller", "cafe.spec", "--noconfirm"]) != 0:
        raise Stop("PyInstaller failed, so no exe was produced (its last lines are in setup-log.txt)")
    if not os.path.exists(EXE):
        fail("BUILD STOPPED: no %s" % os.path.join("dist", EXE_NAME),
             ["PyInstaller reported success but the exe is not there."])
    say("--- self-test of the built exe")
    rc, out = run_capture([EXE, "--selftest"], heading="selftest")
    SELF_TEST = next((l.strip() for l in out.splitlines() if l.strip().startswith("sqlcipher=")), "")
    DB_MODE = next((l.strip() for l in out.splitlines() if l.strip().startswith("database=")), "")
    if rc != 0 or "public_key=yes" not in SELF_TEST:
        print("  --- the exe's own self-test said:")
        for line in (out.strip().splitlines() or ["no output"])[-15:]:
            print("  | " + line)
        raise Stop("the built exe is not usable: its own self-test reported %r (exit %d), and it must "
                   "say public_key=yes. Nothing was packaged." % (SELF_TEST or "nothing", rc))
    if "sqlcipher=True" in SELF_TEST:
        say("  the built exe contains SQLCipher: %s" % SELF_TEST)
    else:
        say("  the built exe has NO SQLCipher: %s" % SELF_TEST)
        say("  its database will be plain SQLite, not encrypted. The exe says so in its own self-test.")


def check_exe():
    if not os.path.exists(EXE):
        fail("STOPPED: no %s" % os.path.join("dist", EXE_NAME),
             ["Run this file without --skip-build to build it first."])
    size = os.path.getsize(EXE)
    if size < MIN_EXE:
        fail("STOPPED: %s is only %.1f MB" % (os.path.join("dist", EXE_NAME), size / 1048576.0),
             ["That is too small for a real build (the encryption library is missing).",
              "Build again without --skip-build."])
    return size


def private_key_leak(exe_path):
    """Refuse to pack an exe that carries the owner's private key."""
    key = os.path.join(os.path.expanduser("~"), ".cafe", "license.key")
    if not os.path.exists(key):
        return None
    try:
        seed_hex = open(key, encoding="utf-8").read().strip()
        seed = bytes.fromhex(seed_hex)
    except (OSError, ValueError):
        return None
    data = open(exe_path, "rb").read()
    if seed_hex.lower().encode() in data.lower() or seed in data:
        return "the private key from %s is inside the exe" % key
    return None


def write_readme(folder):
    path = os.path.join(folder, README_NAME)
    text = README_TEXT
    if "sqlcipher=False" in SELF_TEST:
        text += (
            "\n6) ملاحظة عن التشفير\n"
            "   - النسخة دي اتبنت على بايثون من غير مكتبة التشفير، فالبيانات بتتخزن في ملف عادي\n"
            "     (cafe.db) مش مشفر. البرنامج شغال عادي، بس أي حد ياخد فولدر data يقدر يقراه.\n"
            "   - عشان تحصل على تشفير، لازم نسخة مبنية على بايثون 3.10 إلى 3.14.\n")
    with io.open(path, "w", encoding="utf-8-sig", newline="\r\n") as f:
        f.write(text)
    return path


def make_zip(exe_size):
    stage = os.path.join(HERE, "build", "shop-package")
    if os.path.isdir(stage):
        shutil.rmtree(stage, ignore_errors=True)
    os.makedirs(stage)
    shutil.copyfile(EXE, os.path.join(stage, EXE_NAME))
    write_readme(stage)
    if os.path.exists(OUT):
        os.remove(OUT)
    with zipfile.ZipFile(OUT, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for name in EXPECTED:
            z.write(os.path.join(stage, name), name)
    return stage


def verify_zip(exe_size):
    """Everything that must be true before this zip is handed to anyone."""
    problems = []
    if not os.path.exists(OUT):
        return ["no zip was written"], []
    with zipfile.ZipFile(OUT) as z:
        names = [n for n in z.namelist() if not n.endswith("/")]
        rows = [(n, z.getinfo(n).file_size, z.getinfo(n).CRC) for n in names]
        if sorted(names) != sorted(EXPECTED):
            problems.append("unexpected contents: %s" % ", ".join(sorted(names)))
        for n in names:
            low = n.lower()
            if any(bad in low for bad in FORBIDDEN):
                problems.append("a name that must never ship: %s" % n)
        if EXE_NAME in names:
            src = open(EXE, "rb").read()
            if z.read(EXE_NAME) != src:
                problems.append("the exe inside the zip is not the exe that was built")
        if README_NAME in names:
            text = z.read(README_NAME).decode("utf-8-sig")
            if "CM1-" not in text or "SysCache" not in text:
                problems.append("the README is missing the code or backup instructions")
            if len(text) < 400:
                problems.append("the README is too short to be the real one")
        if not any(n == EXE_NAME and s == exe_size for n, s, _ in rows):
            problems.append("the exe size inside the zip does not match the build")
        if z.testzip() is not None:
            problems.append("the zip is damaged")
    return problems, rows


def main():
    skip = "--skip-build" in sys.argv
    pub = public_key()
    if not pub:
        fail("STOPPED: license.py has no PUBLIC_KEY",
             ['A build without it could never accept a code or a license.',
              'Run keygen.bat -> 1 (or: python keygen.py --new), copy the PUBLIC_KEY line',
              'into license.py, and run this file again. Nothing was packaged.'])
    print("public key in license.py: %s..." % pub[:16])

    if skip:
        print("--- using the existing dist\\CafeManager.exe (no build, no self-test)")
        exe_size = check_exe()
    else:
        build()
        exe_size = check_exe()

    leak = private_key_leak(EXE)
    if leak:
        fail("STOPPED: the private key is in the build", [leak, "Nothing was packaged. Rebuild from a clean copy of the source."])

    print("--- writing the shop package")
    make_zip(exe_size)
    problems, rows = verify_zip(exe_size)

    if problems:
        try:
            os.remove(OUT)
        except OSError:
            pass
        fail("STOPPED: the shop package failed its checks",
             problems + ["The zip was deleted, so it cannot be sent by mistake."])

    data = open(OUT, "rb").read()
    banner("SHOP PACKAGE READY: %s" % os.path.basename(OUT),
           ["File: " + OUT,
            "Size: %.1f MB" % (len(data) / 1048576.0),
            "sha256: " + hashlib.sha256(data).hexdigest(),
            "",
            "Contents, checked:"] +
           ["  %-20s %8.1f MB" % (n, s / 1048576.0) for n, s, _ in sorted(rows)] +
           ["",
            "Send this zip to the cafe. It holds the program and the shop guide only:",
            "no keygen, no codes, no tests, no source, no private key."])


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(errors="replace")
    except (AttributeError, ValueError):
        pass
    try:
        main()
    except Stop as e:
        banner("STOPPED", [e.message])
        log_text(e.message)
        sys.exit(2)
    except SystemExit:
        raise
    except Exception:
        import traceback
        tb = traceback.format_exc()
        print("\nSomething went wrong:\n" + tb)
        log_text(tb)
        sys.exit(1)
