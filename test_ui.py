"""The UI file is one big script: two top-level names with the same name silently shadow each
other, and the last one wins. That cost a real bug (a close-shift receipt rendered with the
customer template), so it is checked here."""
import os, re

HERE = os.path.dirname(os.path.abspath(__file__))


def script_of(path):
    src = open(path, encoding="utf-8").read()
    i = src.index("<script>")
    return src[i:], src


names = {}
html, whole = script_of(os.path.join(HERE, "index.html"))
for m in re.finditer(r'^(?:async\s+)?function\s+([A-Za-z_$][\w$]*)\s*\(', html, re.M):
    names.setdefault(m.group(1), []).append("function")
for m in re.finditer(r'^(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=', html, re.M):
    names.setdefault(m.group(1), []).append("variable")
dups = {k: v for k, v in names.items() if len(v) > 1}
assert not dups, "two top-level names in index.html: %r" % dups
print("index.html: %d top-level names, no duplicates" % len(names))

# every function called from an inline handler has to exist
called = set(re.findall(r'on(?:click|input|change)="([A-Za-z_$][\w$]*)\s*\(', whole))
missing = sorted(n for n in called if n not in names and n not in ("this", "event"))
assert not missing, "inline handlers call functions that are not defined: %s" % missing
print("inline handlers: %d distinct calls, all defined" % len(called))

# duplicate element ids break document.querySelector the same quiet way. Only the static
# markup is checked: the modals are template strings and only one of them exists at a time,
# so the same id inside two different modals is the app's normal style.
ids = re.findall(r'\sid="([^"]+)"', whole[:whole.index("<script>")])
seen, dup_ids = set(), set()
for i in ids:
    if i in seen:
        dup_ids.add(i)
    seen.add(i)
assert not dup_ids, "duplicate element ids in index.html: %s" % sorted(dup_ids)
print("index.html: %d static element ids, no duplicates" % len(seen))

# the close-shift receipt keeps its own name and its own caller
assert "function showCloseReceipt(" in whole, "the close receipt lost its own function"
assert re.search(r"showCloseReceipt\(r\)", whole), "closing a shift no longer calls showCloseReceipt"
assert len(re.findall(r'^function showReceipt\(', html, re.M)) == 1, "showReceipt is defined twice again"
print("close-shift receipt: own function, own call, customer receipt untouched")
print("UI CHECKS PASSED")
