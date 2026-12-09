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
# every digit he reads is 0-9: no Arabic-Indic digit may hide in a page, and no number may be
# formatted by the machine's own locale, which is how they come back
import re as _re
for _f in ("index.html", "activate.html", "docs/index.html"):
    _p = os.path.join(HERE, _f)
    _src = open(_p, encoding="utf-8").read()
    _bad = _re.findall(r"[\u0660-\u0669\u06F0-\u06F9]", _src)
    assert not _bad, "%s shows Arabic-Indic digits: %r" % (_f, _bad[:10])
    assert 'toLocaleString("ar' not in _src and "toLocaleString(lang" not in _src, \
        "%s formats numbers by the machine locale" % _f
assert "NUMLAT" in whole and "MutationObserver" in whole, "the digit guard is gone from index.html"
assert "NUMLAT" in open(os.path.join(HERE, "docs", "index.html"), encoding="utf-8").read(), \
    "the phone page lost its digit guard"
print("digits: every page is pinned to 0-9, no locale-formatted numbers")

# the two nav entries he asked for read in English, the rest of the nav stays Arabic
assert 'pos:"Cashier"' in whole and 'dash:"Manager"' in whole, "the nav lost its two English names"
assert 'products:"المنتجات والوصفات"' in whole and 'stock:"المخزن"' in whole, "the rest of the nav must stay Arabic"
# a helper that calls itself is a stack overflow the moment it is used
for _name in ("isMgr",):
    _m = re.search(r"const %s=\(\)=>([^;]*);" % _name, whole)
    assert _m, "%s is gone" % _name
    assert "%s()" % _name not in _m.group(1), "%s calls itself" % _name
# the release number is on the screen, not only in the metadata
assert 'document.title=(S.cfg.cafe_name||"Cafe")+" "+(S.cfg.version||"3.0")' in whole, "the window title lost the version"
assert '${t("version")}: ${E(S.cfg.version||"3.0")}' in whole, "the settings screen does not show the version"
# the pack maths sits in every place he sets or receives stock, not just the simple items
assert whole.count("packHTML()") == 3, "the pack block is not in all three stock forms"
assert whole.count("bindPack(") == 4, "the pack block is not wired in all three forms"
print("pack maths: in the stock item editor, the receive form and the sold-as-is editor")
print("version: 3.0 in the window title and on the settings screen")
print("helpers: isMgr does not call itself")
print("nav: Cashier and Manager in English, the rest Arabic")

# the product editor asks the owner the one question he can answer, in his own words
assert 'id="pu"' in whole and 'id="pr"' in whole, "the product editor lost its two-way choice"
assert "sold_as_is" in whole and "made_from" in whole, "the two answers lost their plain names"
assert re.search(r'const ADD_CAT="[^"]*"', whole), "the section he adds products into has no name"
print("product editor: the two-way choice and the add-products section are there")
print("close-shift receipt: own function, own call, customer receipt untouched")
print("UI CHECKS PASSED")
