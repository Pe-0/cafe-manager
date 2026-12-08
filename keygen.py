"""Owner-only license keygen. Not part of the program the shop runs, and the private key it
makes never leaves the owner's PC.

On Windows, double-click keygen.bat: it opens the menu below and keeps the window open.
From a command prompt the same things are one line each:

    python keygen.py --new                      create a key pair, print the public key
    python keygen.py --pub                      print the public key again
    python keygen.py MACHINE-CODE "Cafe name"   write license.json for that machine
    python keygen.py --batch-all                100 voucher codes, 20 per duration, in one file
    python keygen.py --batch 20 --preset month -o monthly.txt
    python keygen.py MACHINE-CODE "Cafe name" --preset month     day | month | year | 3y | 5y
    python keygen.py MACHINE-CODE "Cafe name" --days 30          or --months 1 / --years 1
    python keygen.py MACHINE-CODE "Cafe name" -o D:\\licenses\\license.json
    python keygen.py --menu                     the interactive menu (what keygen.bat runs)

The private key lives in %USERPROFILE%\\.cafe\\license.key (or $HOME/.cafe/license.key).
Back that file up somewhere safe: losing it means you cannot issue a new license without
publishing a new public key and rebuilding the exe.

Anything that goes wrong is printed and also appended to keygen-log.txt next to this file,
so the owner can send one file instead of a screenshot.
"""
import argparse, calendar, datetime, json, os, sys, traceback

import license as L

HERE = os.path.dirname(os.path.abspath(__file__))
LOG_PATH = os.path.join(HERE, "keygen-log.txt")

# Durations for the voucher batches. A voucher starts on the day it is activated, so a month
# is a flat 30 days and a year 365: the shop always gets exactly what it paid for.
BATCH_DAYS = {"day": 1, "month": 30, "year": 365, "3y": 365 * 3, "5y": 365 * 5}
BATCH_LABEL = {"day": "daily (1 day)", "month": "monthly (30 days)", "year": "yearly (365 days)",
               "3y": "3 years (1095 days)", "5y": "5 years (1825 days)"}

# Ready durations the owner sells. month and year are calendar steps, not 30/365 days.
PRESETS = {"day": ("days", 1), "month": ("months", 1), "year": ("years", 1), "3y": ("years", 3), "5y": ("years", 5)}

DURATION_MENU = [("1", "day", "one day"), ("2", "month", "one month"), ("3", "year", "one year"),
                 ("4", "3y", "three years"), ("5", "5y", "five years")]


# --------------------------------------------------------------------------- output helpers
def log_text(text):
    """Append a note to keygen-log.txt. Never raises: logging must not break the tool."""
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write("\n==== %s ====\n%s\n" % (datetime.datetime.now().isoformat(timespec="seconds"), text))
    except OSError:
        pass


def banner(title, lines=()):
    """A block that is easy to spot in a console window and easy to copy from."""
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


def ask(prompt, default=""):
    """input() that survives a closed stdin instead of crashing."""
    try:
        v = input(prompt).strip()
    except EOFError:
        return default
    return v or default


# --------------------------------------------------------------------------- durations
def add_months(d, n):
    y, m = divmod(d.month - 1 + n, 12)
    y, m = d.year + y, m + 1
    return datetime.date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def expiry_from(a, today):
    """(expires, human) for the duration flags. expires is None when the license never ends."""
    unit, n = None, 0
    if a.preset:
        if a.preset not in PRESETS:
            sys.exit("--preset must be one of: " + ", ".join(PRESETS))
        unit, n = PRESETS[a.preset]
    for name in ("days", "months", "years"):
        v = getattr(a, name) or 0
        if v:
            if unit:
                sys.exit("Give one duration only: --preset, --days, --months or --years")
            if v < 1:
                sys.exit("A duration must be at least 1")
            unit, n = name, v
    if not unit:
        return None, "never expires"
    if unit == "days":
        end = today + datetime.timedelta(days=n)
        label = "%d day%s" % (n, "" if n == 1 else "s")
    elif unit == "months":
        end = add_months(today, n)
        label = "%d month%s" % (n, "" if n == 1 else "s")
    else:
        end = add_months(today, 12 * n)
        label = "%d year%s" % (n, "" if n == 1 else "s")
    return end.isoformat(), "%s (%d days)" % (label, (end - today).days)


# --------------------------------------------------------------------------- keys
def key_path():
    return os.path.join(os.path.expanduser("~"), ".cafe", "license.key")


def load_seed():
    try:
        with open(key_path()) as f:
            return bytes.fromhex(f.read().strip())
    except OSError:
        return None


def new_key():
    path = key_path()
    if os.path.exists(path):
        sys.exit("A key already exists at %s. Delete it only if you mean to invalidate every license." % path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    seed = os.urandom(32)
    with open(path, "w") as f:
        f.write(seed.hex())
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return seed


def need_seed():
    seed = load_seed()
    if seed is None:
        sys.exit("No key at %s. Create one first: keygen.bat -> 1 (or: python keygen.py --new)" % key_path())
    return seed


# --------------------------------------------------------------------------- the work
def do_new():
    seed = new_key()
    pub = L.ed25519_public(seed).hex()
    banner("KEY CREATED - do this once, then keep the private key safe",
           ["Private key (never send this to anyone, never put it in the zip):",
            "  " + key_path(),
            "",
            "Copy that file somewhere safe now: a USB stick or your phone.",
            "Losing it means no new codes or licenses for the program you already sold."])
    banner("PUBLIC KEY - copy this one line into license.py",
           ['PUBLIC_KEY = "%s"' % pub,
            "",
            "Open license.py in any text editor, replace the line",
            '    PUBLIC_KEY = ""',
            "with the line above, save, then build the exe with build.bat.",
            "The public key is safe to share; it cannot make codes."])
    return seed, pub


def do_pub():
    seed = need_seed()
    pub = L.ed25519_public(seed).hex()
    banner("PUBLIC KEY - copy this one line into license.py",
           ['PUBLIC_KEY = "%s"' % pub,
            "",
            "The public key is safe to share; it cannot make codes.",
            "Private key: " + key_path()])
    return seed, pub


def do_license(seed, machine, cafe, preset=None, days=0, months=0, years=0, out=None, edition="full"):
    a = argparse.Namespace(preset=preset, days=days, months=months, years=years)
    today = datetime.date.today()
    expires, label = expiry_from(a, today)
    code = "-".join([L.normalize_code(machine)[i:i + 5] for i in range(0, len(L.normalize_code(machine)), 5)])
    out = out or "license-%s.json" % code
    payload = {"machine": code, "cafe": cafe, "issued": today.isoformat(), "expires": expires, "edition": edition}
    doc = L.save_license(out, payload, L.sign_license(seed, payload))
    banner("LICENSE FILE WRITTEN for %s" % code,
           ["File: " + os.path.abspath(out),
            "Cafe: %s" % cafe,
            "Period: %s" % label,
            "",
            "Send the shop that file, or the text inside it.",
            "A license file only works on the computer whose code is on it."])
    print(json.dumps(doc, ensure_ascii=False, indent=2))
    return doc


def do_batch(seed, preset, count, out=None):
    start = next_ids(count)
    items = make_batch(seed, preset, count, start)
    out = out or "codes-%s.txt" % preset
    paste = write_batch(out, seed, [(preset, items)], datetime.date.today())
    banner("DONE: %d codes (numbers %d to %d)" % (count, start, start + count - 1),
           ["Keep this file, it is your record of who got which code:",
            "  " + os.path.abspath(out),
            "",
            "Paste the codes from this file into your messages:",
            "  " + os.path.abspath(paste),
            "",
            "Do not put either file on a shop computer."])
    return out, paste


def do_batch_all(seed, count=20, out=None):
    start = next_ids(count * len(BATCH_DAYS))
    groups = []
    for preset in ("day", "month", "year", "3y", "5y"):
        groups.append((preset, make_batch(seed, preset, count, start)))
        start += count
    out = out or "codes-all.txt"
    paste = write_batch(out, seed, groups, datetime.date.today())
    total = count * len(groups)
    first = start - total
    banner("DONE: %d codes (numbers %d to %d)" % (total, first, start - 1),
           ["Keep this file, it is your record of who got which code:",
            "  " + os.path.abspath(out),
            "",
            "Paste the codes from this file into your messages:",
            "  " + os.path.abspath(paste),
            "",
            "Do not put either file on a shop computer."])
    return out, paste


def do_where():
    path = key_path()
    exists = os.path.exists(path)
    banner("YOUR PRIVATE KEY", [path, "",
                                "Found on this computer." if exists else "NOT found yet. Choose 1 to create it.",
                                "",
                                "Copy that file somewhere safe: a USB stick or your phone.",
                                "Anyone who has it can make codes and licenses for your program.",
                                "Never send it to anyone, and never put it in the zip you give a shop."])
    return path


# --------------------------------------------------------------------------- voucher batches
def seq_path():
    return os.path.join(os.path.dirname(key_path()), "voucher-seq")


def next_ids(n):
    """Voucher ids never repeat across batches, so every code can be tracked."""
    try:
        with open(seq_path()) as f:
            start = int(f.read().strip() or "1")
    except (OSError, ValueError):
        start = 1
    if start + n > 65534:
        sys.exit("No voucher ids left in this series. Make a new key pair for a new series.")
    os.makedirs(os.path.dirname(seq_path()), exist_ok=True)
    with open(seq_path(), "w") as f:
        f.write(str(start + n))
    return start


def make_batch(seed, preset, count, start):
    days = BATCH_DAYS[preset]
    return [(start + i, L.sign_voucher(seed, {"id": start + i, "days": days, "edition": "full"})) for i in range(count)]


def write_batch(path, seed, groups, today):
    """groups: [(preset, [(id, code), ...]), ...] -> the file the owner keeps, plus a paste file."""
    lines = ["Cafe Manager - voucher codes", "generated %s by keygen.py" % today.isoformat(), "",
             "Each code starts on the day it is activated and lasts the period shown.",
             "One code is for one shop computer: the program binds it to that computer the first time it is used.",
             "Keep this file private. Do not put it on a shop computer.", ""]
    paste = []
    for preset, items in groups:
        lines.append("== %s ==  (%d codes)" % (BATCH_LABEL[preset], len(items)))
        paste.append("== %s ==" % BATCH_LABEL[preset])
        for vid, code in items:
            lines.append("#%-4d %s" % (vid, code))
            paste.append(code)
        lines.append("")
        paste.append("")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    paste_path = os.path.splitext(path)[0] + "-paste.txt"
    with open(paste_path, "w", encoding="utf-8") as f:
        f.write("\n".join(paste))
    return paste_path


# --------------------------------------------------------------------------- the menu
def ask_duration():
    """('day'|'month'|'year'|'3y'|'5y'|None, human). None means never expires."""
    print("  Duration:")
    for key, _preset, label in DURATION_MENU:
        print("    %s  %s" % (key, label))
    print("    0  never expires")
    c = ask("  Duration: ")
    for key, preset, label in DURATION_MENU:
        if c == key:
            return preset, label
    if c == "0":
        return None, "never expires"
    print("  Please type 0 to 5.")
    return ask_duration()


def menu():
    while True:
        print("")
        print("=" * 62)
        print("  Cafe Manager - license tools")
        print("=" * 62)
        if not os.path.exists(key_path()):
            print("  No key on this computer yet. Start with 1.")
        print("")
        print("  1  Create the key pair")
        print("  2  Show the public key")
        print("  3  License file for one computer")
        print("  4  100 codes (20 of each duration)")
        print("  5  Codes for one duration")
        print("  6  Where is my private key?")
        print("  0  Exit")
        print("")
        c = ask("  Choose: ")
        if c in ("0", "q", "exit"):
            return
        try:
            if c == "1":
                do_new()
            elif c == "2":
                do_pub()
            elif c == "3":
                machine = ask("  Machine code from the activation page: ")
                if not machine:
                    print("  Nothing typed, nothing written.")
                    continue
                cafe = ask("  Cafe name (Enter for Cafe): ", "Cafe")
                preset, label = ask_duration()
                print("")
                do_license(need_seed(), machine, cafe, preset=preset)
            elif c == "4":
                print("")
                do_batch_all(need_seed(), 20)
            elif c == "5":
                preset, label = ask_duration()
                count = ask("  How many codes (Enter for 20): ", "20")
                try:
                    count = int(count)
                except ValueError:
                    print("  That is not a number.")
                    continue
                if count < 1 or count > 500:
                    print("  Give a number from 1 to 500.")
                    continue
                print("")
                do_batch(need_seed(), preset, count)
            elif c == "6":
                do_where()
            else:
                print("  Not one of the numbers.")
                continue
        except SystemExit as e:
            msg = e.code if isinstance(e.code, str) else ""
            if msg:
                print("\n  " + msg)
                log_text(msg)
        except Exception:
            tb = traceback.format_exc()
            print("\n  Something went wrong. The text is below and also in keygen-log.txt:")
            print(tb)
            log_text(tb)
        ask("\n  Press Enter for the menu again: ")


# --------------------------------------------------------------------------- command line
def main():
    ap = argparse.ArgumentParser(description="Cafe Manager license keygen")
    ap.add_argument("machine", nargs="?", help="machine code shown by the app")
    ap.add_argument("cafe", nargs="?", default="Cafe", help="cafe name to print on the license")
    ap.add_argument("--new", action="store_true", help="create a key pair")
    ap.add_argument("--pub", action="store_true", help="print the public key")
    ap.add_argument("--menu", action="store_true", help="the interactive menu")
    ap.add_argument("--preset", choices=sorted(PRESETS), help="day / month / year / 3y / 5y")
    ap.add_argument("--batch", type=int, default=0, metavar="N", help="write N voucher codes for one duration")
    ap.add_argument("--batch-all", action="store_true", help="write 20 codes for each of the five durations")
    ap.add_argument("--count", type=int, default=20, help="codes per duration with --batch-all (default 20)")
    ap.add_argument("--days", type=int, default=0, help="expire after N days (default: never)")
    ap.add_argument("--months", type=int, default=0, help="expire after N calendar months")
    ap.add_argument("--years", type=int, default=0, help="expire after N calendar years")
    ap.add_argument("--edition", default="full")
    ap.add_argument("-o", "--out", default="license.json")
    a = ap.parse_args()

    if a.menu:
        menu()
        return

    if a.batch or a.batch_all:
        if a.batch and a.batch_all:
            sys.exit("Use --batch or --batch-all, not both")
        if a.batch and not a.preset:
            sys.exit("--batch needs --preset day|month|year|3y|5y")
        seed = need_seed()
        if a.batch_all:
            do_batch_all(seed, a.count, a.out if a.out != "license.json" else None)
        else:
            do_batch(seed, a.preset, a.batch, a.out if a.out != "license.json" else None)
        return

    seed = do_new()[0] if a.new else None
    if seed is None:
        seed = need_seed()
    if a.new or a.pub:
        if not a.new:
            do_pub()
        if not a.machine:
            return
    if not a.machine:
        ap.print_help()
        return
    do_license(seed, a.machine, a.cafe, preset=a.preset, days=a.days, months=a.months,
               years=a.years, out=a.out, edition=a.edition)


def run():
    """Run the tool and make sure nothing disappears before it is read."""
    try:
        sys.stdout.reconfigure(errors="replace")
    except (AttributeError, ValueError):
        pass
    try:
        main()
    except SystemExit as e:
        msg = e.code if isinstance(e.code, str) else ""
        if msg:
            print("\n" + msg)
            log_text(msg)
        if len(sys.argv) == 1 and sys.stdin is not None and sys.stdin.isatty():
            input("\nPress Enter to close this window...")
        raise
    except Exception:
        tb = traceback.format_exc()
        print("\nSomething went wrong. The text is below and also saved in keygen-log.txt:")
        print(tb)
        log_text(tb)
        if sys.stdin is not None and sys.stdin.isatty():
            input("\nPress Enter to close this window...")
        sys.exit(1)


if __name__ == "__main__":
    run()
