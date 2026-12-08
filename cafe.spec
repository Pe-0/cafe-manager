# -*- mode: python ; coding: utf-8 -*-
# Builds one file: dist/CafeManager.exe
# Run on Windows:  python -m PyInstaller cafe.spec --noconfirm
import io, os, re
from PyInstaller.utils.hooks import collect_all

# An exe built without the owner's public key can never accept a license, so refuse to build one.
_src = io.open("license.py", encoding="utf-8").read()
if not re.search(r'^PUBLIC_KEY = "[0-9a-f]{64}"', _src, re.M):
    raise SystemExit(
        "license.py has no PUBLIC_KEY, so the built program could never be activated.\n"
        "Run:  python keygen.py --new\n"
        "then paste the printed public key into license.py and build again.")

# SQLCipher has to travel inside the exe, otherwise the program refuses to start (it never falls
# back to an unencrypted database). On Windows PyInstaller's dependency scan does not reliably
# follow sqlcipher3's .pyd to the DLLs it links (sqlcipher3.dll, the OpenSSL libraries), so the
# package is collected whole and every native file in it is added explicitly - beside the package
# and again at the bundle root, which is where the one-file loader looks for a DLL by name.
try:
    import sqlcipher3 as _pkg
    _pkg_root = os.path.dirname(os.path.abspath(_pkg.__file__))
except Exception as _e:
    # No SQLCipher for this Python (3.15 has no wheel yet). The program still builds and runs: it
    # keeps its data in a plain SQLite file and says so in its own --selftest and in Settings.
    print("WARNING: sqlcipher3 is not installed for this Python (%s)." % _e)
    print("WARNING: the build will have NO encryption; the database will be plain SQLite.")
    _pkg_root = None

_native = []
if _pkg_root:
    for _dir, _subdirs, _files in os.walk(_pkg_root):
        for _f in _files:
            if _f.lower().endswith((".dll", ".pyd", ".so", ".dylib")):
                _native.append(os.path.join(_dir, _f))
    if not _native:
        print("WARNING: sqlcipher3 in %s has no native library; building without encryption." % _pkg_root)

if _pkg_root:
    _datas, _binaries, _hidden = collect_all("sqlcipher3")
else:
    _datas, _binaries, _hidden = [], [], []
hiddenimports = sorted(set(_hidden) | {"sqlcipher3", "sqlcipher3.dbapi2"})

_seen = set()
binaries = []
for _s, _d in _binaries:
    _k = (os.path.normcase(_s), _d)
    if _k not in _seen:
        _seen.add(_k)
        binaries.append((_s, _d))
for _p in _native:
    if _p.lower().endswith(".pyd"):
        continue                      # the extension module itself; collect_all already places it
    _dest = os.path.relpath(os.path.dirname(_p), os.path.dirname(_pkg_root))
    for _d in ("." if _dest == "." else _dest, "."):   # beside the package and at the bundle root
        _k = (os.path.normcase(_p), _d)
        if _k not in _seen:
            _seen.add(_k)
            binaries.append((_p, _d))

datas = list(_datas) + [("index.html", "."), ("activate.html", "."), ("assets/cafe.ico", "assets")]

a = Analysis(
    ["cafe_server.py"],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "unittest", "pydoc", "lib2to3", "pip", "setuptools", "wheel"],
    noarchive=False,
    optimize=2,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="CafeManager",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon="assets/cafe.ico",
    version="assets/version_info.txt",
)
