# Licensing, packaging and database encryption

Goal: one `CafeManager.exe` that runs on the shop PC it was licensed for, and does not run when
someone copies the folder to another machine. Best effort, no illusions: see "What this does not
stop" at the end.

## Scheme

1. **Machine code.** On first run the app computes a fingerprint from stable Windows values:
   `HKLM\SOFTWARE\Microsoft\Cryptography\MachineGuid` and the serial number of the system drive
   (`GetVolumeInformationW` through ctypes). Both are joined, hashed with SHA-256, and shown as a
   short grouped code (`XXXX-XXXX-XXXX-XXXX`) so the owner can send it by message.
   Values that change with hardware upgrades (MAC, CPU id) are deliberately left out.

2. **License file.** `license.json` next to the exe (or in `%PROGRAMDATA%\CafeManager`) holds:
   ```json
   {"machine":"<fingerprint hash>","cafe":"My Cafe","issued":"2026-12-08","expires":null,
    "edition":"full","sig":"<base64 ed25519 signature over the canonical payload>"}
   ```
   The payload that is signed is the JSON of every field except `sig`, sorted keys, no spaces.

3. **Verification.** The exe carries only the **public** key. On start it reads the license,
   recomputes this machine's fingerprint, checks the signature and the machine match, and checks
   `expires` if set. The same check runs inside the request handler for every `/api/*` call, so a
   patched startup check does not open the app.

4. **Activation screen.** No valid license: the server starts, serves one page, and every API call
   except `license_info` and `license_install` is refused. The page shows the machine code, a paste
   box for the license text, and the cafe name from the license once it is valid.

5. **Keygen (owner only).** `keygen.bat` next to `keygen.py` is the double-click front end: a menu,
   a labelled block for anything that has to be copied, and a `pause` so the window stays open. It
   checks for Python first and prints install instructions instead of closing on an error. The same
   tool from a command prompt is `keygen.py`, run on the owner's PC, not shipped in the exe. It writes
   `license.json` for one machine code:
   `python keygen.py <machine-code> "Cafe name" --preset month` (or `--days 365`, or nothing for a
   license that never expires). The private key lives in `%USERPROFILE%\.cafe\license.key`, never
   in the repo, never in a zip, never in the exe. `keygen.py --new` creates a key pair the first
   time and prints the public key to paste into `license.py`.

6. **Voucher codes (a batch the owner can hand out).** A machine-bound license cannot exist before
   the machine does, so a shop that buys a month cannot be given a file in advance. Instead the
   owner mints **codes**: a signed duration, bound to a computer at the moment it is first used.
   `python keygen.py --batch-all` writes 100 codes (20 for each of daily / monthly / yearly / 3
   years / 5 years) to `codes-all.txt` plus `codes-all-paste.txt` with the bare codes, one block per
   duration, ready to paste into a chat. `--batch 20 --preset month` writes one duration only.

   A code is `CM1-` then base32 of `[id:2][days:2][edition:1][ed25519 signature:64]` = 69 bytes,
   137 characters, grouped in fives so it can be read aloud or typed in a pinch.

   Activation: the shop pastes the code on the activation page (or Settings > الترخيص). The program
   checks the signature with the public key it already carries, then writes
   `{"kind":"voucher","voucher":"CM1-...","id":12,"days":365,"started":"2026-12-08","machine":"..."}`
   to `license.json` and records the same binding in `data/voucher.json`. The period starts on the
   day of first activation.

   - The **same code pasted again does not restart the period**: the earliest known start wins, and
     the record in the data folder outlives a reinstall of the exe.
   - A **different code renews**: the database key is derived from the machine only, so a renewal (or
     any new code) opens the existing database. The shop keeps its sales.
   - **Expiry** is checked at startup and on every API call. An expired code leaves the activation
     page up with "الترخيص خلص" and the paste box, so a new code gets the shop back in without a
     reinstall and without touching the data.
   - **Database wiped, same computer:** the binding lives in the data folder and in `license.json`,
     both outside the database, so the period continues; if both are deleted the same code starts
     again from that day, but the encrypted sales are gone with them.
   - **Refusals name the cause** on the activation page, one short sentence each: `no_public_key`
     (this build was made without a public key, so it accepts nothing), `bad_signature` (the code
     does not match this program's key, which also covers a character copied wrong), `bad_code`
     (incomplete or not a code at all), `wrong_machine` (a license file for another computer) and
     `expired`.
   - **Windows reinstalled or a new computer:** the shop needs a new code (or the old one, which
     starts a fresh period there). Its data is only readable with the recovery code.

## Crypto without dependencies

The exe must stay standard library only, so Ed25519 is a small pure-Python implementation
(`license.py`): SHA-512 from hashlib, the standard ref10 arithmetic in plain Python. Verification
takes a few milliseconds, which is fine for one check per request (cached after the first).

## Packaging

- `cafe.spec` for PyInstaller: `--onefile`, windowed, icon `assets/cafe.ico`, version resource from
  `assets/version_info.txt`, and `index.html` bundled.
- **Data next to the exe.** `data_dir()` already uses `os.path.dirname(sys.executable)` when frozen,
  which is the folder the exe sits in, not the `_MEIPASS` temp dir. That stays, so `data/cafe.db`,
  `data/backups/` and `license.json` survive updates. A test asserts the frozen branch.
- Sources are not shipped: PyInstaller embeds compiled modules, docstrings are stripped by
  `python -OO -m compileall` before the build, and the `.py` files are excluded from the bundle.
- `build.bat`: one click on Windows, checks Python, installs PyInstaller, runs both test files,
  builds the exe, and prints the output path.
- The GitHub Actions workflow builds the same spec and publishes `CafeManager.exe` to `latest`.

## One-click setup

`setup.bat` -> `setup.py` does the first run in five steps: key, `license.py`, build, codes, shop
package. It patches `license.py` itself, replacing the `PUBLIC_KEY = "..."` line with the key it
just made, saves the previous file as `license.py.bak` the first time, then reads the file back and
refuses to continue when the change did not take. Nobody has to open `license.py` in an editor, and
no step needs a command typed by hand.

`setup.bat` chooses the Python before anything else: it tries `py -3.14`, `-3.13`, `-3.12`, `-3.11`,
`-3.10`, the install folders under `%LOCALAPPDATA%\Programs\Python` and
`%LOCALAPPDATA%\Python\pythoncore-3.*-64`, then `python`, `python3` and `py -3`, and keeps the first
interpreter that can import SQLCipher, installing `sqlcipher3-wheels` into it when it is missing.
Interpreters older than 3.10 are skipped, and 3.15 and newer have no wheel at all. When no interpreter
has SQLCipher, it falls back to the newest one it found and builds anyway: the program then stores its
database as a plain SQLite file, the setup summary says so in one line, and the License screen shows a
red "not encrypted" tag. It prints one line naming the interpreter it chose and why, and logs every
attempt and its pip output. A failed test is reported the same way - one line naming the test and the
reason, with the traceback kept in the log.

It is safe to run twice: an existing key is kept, an existing code batch is kept when its codes
verify against that key, and a batch signed by a different key is moved to
`codes-all-old-<date>.txt` rather than overwritten. Every step that fails stops the run with one
line naming the step and what to do, mirrored into `setup-log.txt`.

The repo copy of `license.py` keeps an empty `PUBLIC_KEY`; a CI build (GitHub Actions) still needs
the public key in `license.py` in the repository, because a runner cannot run `setup.bat`.

## Shop package

`make-shop-package.bat` -> `shop_package.py` builds and packs what a cafe receives, and nothing else:

    CafeManager-Shop.zip
      CafeManager.exe      the one-file build
      README-AR.txt        the shop's guide (UTF-8 with BOM, CRLF, so Notepad shows the Arabic)

Refusals before anything is packed: `license.py` has no `PUBLIC_KEY`; a test fails; PyInstaller
fails; `dist/CafeManager.exe` is missing or smaller than 3 MB; `--selftest` does not print
`public_key=yes`; the owner's private key file is found inside the exe.

Checks on the finished zip, before it is reported ready: the member list is exactly those two
names, the exe inside is byte-identical to the build and the same size, the README still carries
the activation and backup instructions, no member name contains keygen / codes / test / license.py
/ .git / .key / .db / .py / .bat / .spec / voucher, and `testzip()` passes. Any problem deletes the
zip.

`--selftest` now also requires a public key inside the build (`public_key=yes`), so a package built
from a source tree without one cannot pass the packaging step.

## Developer bypass

For the owner's own machine and for CI, a bypass file is honoured only when its content is the
HMAC of a fixed phrase with a secret that is not in the repo, and only when the file sits next to
the exe (CI writes it from a repository secret). Without the secret the file does nothing. Before
selling, the owner deletes the secret from the repository secrets and the bypass file from his
machine; the code path stays but is unreachable without the secret.

## What this does not stop

- Anyone with a debugger can patch the fingerprint or the verification call out of the exe. This is
  a speed bump for casual copying, not a lock.
- A determined person can extract the public key and write their own keygen only by breaking
  Ed25519, which is out of reach; but they can instead patch the check, which is easy.
- Python bytecode can be decompiled to near-source. Stripping docstrings and not shipping `.py`
  files raises the effort, nothing more.
- MachineGuid and volume serial can be spoofed on a VM, and a cloned disk image can carry the same
  MachineGuid, so a full disk clone of the shop PC would still activate. Re-imaging the shop PC
  changes the serial and needs a new license, which is the intended trade.
- A voucher code cannot be stopped from being used on a second computer: offline software has no
  way to ask whether a code was already used elsewhere. Each code carries its own number, so the
  owner's own list is the record of who got what. Making that enforceable needs a server.

## As built (2026-12-08)

Files, all next to the exe unless stated:

| File | What it is | Who has it |
|---|---|---|
| `license.json` | signed license for this machine, or a voucher code bound to it (`kind: voucher`); override with `CAFE_LICENSE` | the shop PC |
| `data/voucher.json` | which code this computer started with and when, so a reinstall cannot restart a period | the shop PC |
| `data/cafe.db` | SQLCipher database, AES-256 | the shop PC |
| `data/key.wrap` | the database key, wrapped with PBKDF2(fingerprint + machine code) and an HMAC tag; depends on the machine only, so a renewal or a new code keeps the data | the shop PC |
| `RECOVERY-CODE-cafe.txt` | the raw database key as a typed code, written once at setup | **moved off the machine by the owner** |
| `~/.cafe/license.key` | Ed25519 private key (hex) | the build machine only |

Endpoints: `POST /api/license_info` (public, shows the machine code and the reason a license was
refused), `POST /api/license_install` (public, takes `{license, recovery}`), `POST /api/license`
(admin, status plus the recovery code). Every other `/api/*` call returns 403 `license` until a
license verifies, and `/` serves `activate.html` instead of the app.

Database key: 32 random bytes at first activation, wrapped and stored in `data/key.wrap`. Unwrapping
needs this machine's fingerprint and this license's machine code, so copying `data/` to another
computer, or replacing the license with one for a different machine, does not open it. Renewing a
license for the same machine code keeps working. The recovery code is the same 32 bytes plus a
4-character check, so a new license on a reinstalled Windows can open the old data through the
"كود الاستعادة" field on the activation page.

Plaintext migration: on first run, if `data/cafe.db` still starts with `SQLite format 3`, it is
encrypted through `sqlcipher_export` into a temporary file, the table list is compared with the
original, and only then is it swapped in. A copy from before the change is kept at
`data/backups/cafe-before-encryption-<time>.db`, and a `db_encrypted` row is written to the activity
log. If any step fails the original file is left alone.

No silent fallback: `main()` exits with code 2 and a dialog when the build is frozen and SQLCipher is
missing. `cafe.spec` refuses to build while `license.py` has no `PUBLIC_KEY`, and `build.bat` and the
workflow run `CafeManager.exe --selftest`, which exits non-zero when SQLCipher did not make it into
the exe.

Tests: `test_license.py` (crypto against a reference implementation, machine binding, tampered and
forged licenses, expiry, key wrapping, recovery codes, the keygen CLI), `test_license_db.py`
(no license, other machine, junk, activation, restart, tampered license, recovery, damaged key file,
in-place migration, frozen build without the cipher, expired license), plus the existing API and sync
tests, which now run against an encrypted database and check that snapshots are encrypted too.

Still unverified without Windows: the real MachineGuid and volume serial values, the PyInstaller
onefile build, and the SQLCipher DLL inside the exe.
