"""Offline licensing for Cafe Manager: machine fingerprint, Ed25519 license check, key wrapping.

Standard library only, because the exe ships with nothing else. The private key never lives here:
this module carries only PUBLIC_KEY (hex), which the owner pastes in once from `keygen.py --new`.

Nothing in here talks to a server. Verification is local, and it runs on every request, not only
at start-up, so patching the start-up check alone leaves the app refusing work.
"""
import base64, datetime, hashlib, hmac, json, os, platform, struct

# --------------------------------------------------------------------------- Ed25519 (RFC 8032)
P = 2 ** 255 - 19
L = 2 ** 252 + 27742317777372353535851937790883648493
D = -121665 * pow(121666, P - 2, P) % P
D2 = 2 * D % P
I = pow(2, (P - 1) // 4, P)


def _sha512(*parts):
    h = hashlib.sha512()
    for p in parts:
        h.update(p)
    return h.digest()


def _inv(x):
    return pow(x, P - 2, P)


def _add(p1, p2):
    x1, y1, z1, t1 = p1
    x2, y2, z2, t2 = p2
    a = (y1 - x1) * (y2 - x2) % P
    b = (y1 + x1) * (y2 + x2) % P
    c = t1 * D2 * t2 % P
    d = z1 * 2 * z2 % P
    e, f, g, h = b - a, d - c, d + c, b + a
    return (e * f % P, g * h % P, f * g % P, e * h % P)


def _double(p1):
    x1, y1, z1, _ = p1
    a = x1 * x1 % P
    b = y1 * y1 % P
    c = 2 * z1 * z1 % P
    d = -a
    e = (x1 + y1) ** 2 - a - b
    g = d + b
    f = g - c
    h = d - b
    return (e * f % P, g * h % P, f * g % P, e * h % P)


def _mul(s, p1):
    q = (0, 1, 1, 0)
    while s > 0:
        if s & 1:
            q = _add(q, p1)
        p1 = _double(p1)
        s >>= 1
    return q


def _equal(p1, p2):
    x1, y1, z1, _ = p1
    x2, y2, z2, _ = p2
    return (x1 * z2 - x2 * z1) % P == 0 and (y1 * z2 - y2 * z1) % P == 0


def _compress(p1):
    x, y, z, _ = p1
    zi = _inv(z)
    x, y = x * zi % P, y * zi % P
    return int.to_bytes(y | ((x & 1) << 255), 32, "little")


def _decompress(b):
    if len(b) != 32:
        return None
    y = int.from_bytes(b, "little")
    sign = y >> 255
    y &= (1 << 255) - 1
    if y >= P:
        return None
    x2 = (y * y - 1) * _inv(D * y * y + 1) % P
    if x2 == 0:
        return None if sign else (0, y, 1, 0)
    x = pow(x2, (P + 3) // 8, P)
    if (x * x - x2) % P:
        x = x * I % P
    if (x * x - x2) % P:
        return None
    if (x & 1) != sign:
        x = P - x
    return (x, y, 1, x * y % P)


def _base_point():
    y = 4 * _inv(5) % P
    x2 = (y * y - 1) * _inv(D * y * y + 1) % P
    x = pow(x2, (P + 3) // 8, P)
    if (x * x - x2) % P:
        x = x * I % P
    if x & 1:
        x = P - x
    return (x, y, 1, x * y % P)


B = _base_point()


def ed25519_public(seed):
    h = _sha512(seed)
    a = int.from_bytes(h[:32], "little")
    a &= (1 << 254) - 8
    a |= 1 << 254
    return _compress(_mul(a, B))


def ed25519_sign(seed, msg):
    h = _sha512(seed)
    a = int.from_bytes(h[:32], "little")
    a &= (1 << 254) - 8
    a |= 1 << 254
    pub = _compress(_mul(a, B))
    r = int.from_bytes(_sha512(h[32:], msg), "little") % L
    R = _compress(_mul(r, B))
    k = int.from_bytes(_sha512(R, pub, msg), "little") % L
    s = (r + k * a) % L
    return R + int.to_bytes(s, 32, "little")


def ed25519_verify(pub, msg, sig):
    if len(pub) != 32 or len(sig) != 64:
        return False
    A = _decompress(pub)
    R = _decompress(sig[:32])
    if A is None or R is None:
        return False
    s = int.from_bytes(sig[32:], "little")
    if s >= L:
        return False
    k = int.from_bytes(_sha512(sig[:32], pub, msg), "little") % L
    return _equal(_mul(s, B), _add(R, _mul(k, A)))


# --------------------------------------------------------------------------- machine fingerprint
def _win_values():
    vals = []
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography", 0, winreg.KEY_READ | getattr(winreg, "KEY_WOW64_64KEY", 0)) as k:
            vals.append(str(winreg.QueryValueEx(k, "MachineGuid")[0]))
    except Exception:
        vals.append("")
    try:
        import ctypes
        vol = ctypes.c_ulong(0)
        root = os.environ.get("SystemDrive", "C:") + "\\"
        ok = ctypes.windll.kernel32.GetVolumeInformationW(ctypes.c_wchar_p(root), None, 0, ctypes.byref(vol), None, None, None, 0)
        vals.append(str(vol.value) if ok else "")
    except Exception:
        vals.append("")
    return vals


def _nix_values():
    vals = []
    for path in ("/etc/machine-id", "/var/lib/dbus/machine-id"):
        try:
            with open(path) as f:
                vals.append(f.read().strip())
                break
        except OSError:
            continue
    try:
        st = os.stat("/")
        vals.append("%d" % st.st_dev)
    except OSError:
        vals.append("")
    return vals


def machine_fingerprint(override=None):
    """Stable machine hash. Only values that survive a normal reinstall of the app."""
    if override is not None:
        return hashlib.sha256(("override:" + str(override)).encode()).hexdigest()
    vals = _win_values() if platform.system() == "Windows" else _nix_values()
    return hashlib.sha256(("cafe-manager|" + "|".join(vals)).encode()).hexdigest()


def machine_code(fingerprint):
    """Short human code the owner sends for a license: groups of five base32 characters."""
    raw = base64.b32encode(bytes.fromhex(fingerprint)[:16]).decode().rstrip("=")
    return "-".join(raw[i:i + 5] for i in range(0, len(raw), 5))


def normalize_code(code):
    return "".join(c for c in (code or "").upper() if c.isalnum())


# --------------------------------------------------------------------------- license file
PUBLIC_KEY = ""  # hex, pasted once from keygen.py --new; empty means no license can validate
PAYLOAD_FIELDS = ("machine", "cafe", "issued", "expires", "edition")


def canonical(payload):
    return json.dumps({k: payload.get(k) for k in PAYLOAD_FIELDS}, sort_keys=True, separators=(",", ":")).encode()


def sign_license(seed, payload):
    return base64.b64encode(ed25519_sign(seed, canonical(payload))).decode()


def verify_license(payload, signature_b64, fingerprint, today=None, public_key=None):
    """Return (ok, reason). Reasons are stable strings the UI can translate."""
    pub_hex = (public_key if public_key is not None else PUBLIC_KEY) or ""
    if not pub_hex:
        return False, "no_public_key"
    if normalize_code(payload.get("machine", "")) != normalize_code(machine_code(fingerprint)):
        return False, "wrong_machine"
    try:
        sig = base64.b64decode(signature_b64 or "")
    except Exception:
        return False, "bad_signature"
    try:
        pub = bytes.fromhex(pub_hex)
    except ValueError:
        return False, "no_public_key"
    if not ed25519_verify(pub, canonical(payload), sig):
        return False, "bad_signature"
    exp = payload.get("expires")
    if exp:
        today = today or __import__("datetime").date.today().isoformat()
        if str(today) > str(exp):
            return False, "expired"
    return True, "ok"


def load_license(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def save_license(path, payload, signature_b64):
    doc = {k: payload.get(k) for k in PAYLOAD_FIELDS}
    doc["sig"] = signature_b64
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)
    return doc


# --------------------------------------------------------------------------- voucher codes
# A voucher is a signed duration, not a machine: 5 bytes of payload plus the 64 byte signature,
# written as one base32 line. The program binds it to the computer it is first activated on.
VOUCHER_TAG = "CM1"
VOUCHER_PAYLOAD = struct.Struct(">HHB")  # id, days (0 = never), edition


def _group(text, n=5):
    return "-".join(text[i:i + n] for i in range(0, len(text), n))


def voucher_bytes(voucher):
    ed = {"full": 0}.get(voucher.get("edition") or "full")
    if ed is None:
        raise ValueError("unknown edition")
    vid, days = int(voucher["id"]), int(voucher["days"])
    if not 0 < vid < 65535 or not 0 <= days < 65535:
        raise ValueError("id or days out of range")
    return VOUCHER_PAYLOAD.pack(vid, days, ed)


def sign_voucher(seed, voucher):
    body = voucher_bytes(voucher)
    sig = ed25519_sign(seed, b"cafe-voucher|" + body)
    return VOUCHER_TAG + "-" + _group(base64.b32encode(body + sig).decode().rstrip("="))


def parse_voucher(code):
    raw = normalize_code(code)
    if raw.startswith(VOUCHER_TAG):
        raw = raw[len(VOUCHER_TAG):]
    if len(raw) < 100:
        return None
    try:
        blob = base64.b32decode(raw + "=" * (-len(raw) % 8))
    except Exception:
        return None
    need = VOUCHER_PAYLOAD.size + 64
    if len(blob) < need:  # base32 rounds up to a whole number of characters
        return None
    body, sig = blob[:VOUCHER_PAYLOAD.size], blob[VOUCHER_PAYLOAD.size:need]
    vid, days, ed = VOUCHER_PAYLOAD.unpack(body)
    return {"id": vid, "days": days, "edition": "full" if ed == 0 else str(ed)}, sig, body


def verify_voucher(code, public_key=None):
    """(ok, reason, voucher). Reasons: bad_code (malformed), no_public_key (this build has no
    public key), bad_signature (signed by another key, or a character was copied wrong)."""
    parsed = parse_voucher(code)
    if not parsed:
        return False, "bad_code", None
    voucher, sig, body = parsed
    pub_hex = (public_key if public_key is not None else PUBLIC_KEY) or ""
    if not pub_hex:
        return False, "no_public_key", None
    try:
        pub = bytes.fromhex(pub_hex)
    except ValueError:
        return False, "no_public_key", None
    if not ed25519_verify(pub, b"cafe-voucher|" + body, sig):
        return False, "bad_signature", None
    return True, "ok", voucher


def voucher_expiry(started, days):
    """Expiry date for a voucher that started on `started`. days=0 means it never expires."""
    if not days:
        return None
    d = datetime.date.fromisoformat(str(started))
    return (d + datetime.timedelta(days=int(days))).isoformat()


# --------------------------------------------------------------------------- database key wrapping
def _kek(fingerprint, payload):
    """Only stable values: the machine and a fixed label. A renewal or a new expiry must not lose the data."""
    return hashlib.pbkdf2_hmac("sha256", (fingerprint + "|" + normalize_code(payload.get("machine", ""))).encode(),
                               b"cafe-manager-db-key-v1", 20000, 32)


def _stream(key, nonce, n):
    out = b""
    counter = 0
    while len(out) < n:
        out += hashlib.sha256(key + nonce + struct.pack(">I", counter)).digest()
        counter += 1
    return out[:n]


def wrap_key(db_key, fingerprint, payload):
    """Store the database key so only this machine plus this license can unwrap it."""
    kek = _kek(fingerprint, payload)
    nonce = os.urandom(16)
    ct = bytes(a ^ b for a, b in zip(db_key, _stream(kek, nonce, len(db_key))))
    tag = hmac.new(kek, nonce + ct, hashlib.sha256).digest()[:16]
    return {"v": 1, "nonce": nonce.hex(), "ct": ct.hex(), "tag": tag.hex()}


def unwrap_key(blob, fingerprint, payload):
    try:
        kek = _kek(fingerprint, payload)
        nonce = bytes.fromhex(blob["nonce"])
        ct = bytes.fromhex(blob["ct"])
        tag = bytes.fromhex(blob["tag"])
    except (KeyError, TypeError, ValueError):
        return None
    if not hmac.compare_digest(tag, hmac.new(kek, nonce + ct, hashlib.sha256).digest()[:16]):
        return None
    return bytes(a ^ b for a, b in zip(ct, _stream(kek, nonce, len(ct))))


def recovery_code(db_key):
    body = base64.b32encode(db_key).decode().rstrip("=")
    check = hashlib.sha256(db_key).digest()[:2]
    body += base64.b32encode(check).decode().rstrip("=")[:4]
    return "-".join(body[i:i + 5] for i in range(0, len(body), 5))


def parse_recovery_code(code):
    raw = normalize_code(code)
    if len(raw) < 40:
        return None
    body, check = raw[:-4], raw[-4:]
    try:
        key = base64.b32decode(body + "=" * (-len(body) % 8))
        want = base64.b32encode(hashlib.sha256(key).digest()[:2]).decode().rstrip("=")[:4]
    except Exception:
        return None
    if check != want or len(key) != 32:
        return None
    return key
