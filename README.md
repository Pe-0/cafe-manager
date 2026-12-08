# Cafe Manager / نظام إدارة الكافيه

Cashier + stock + manager system for a cafe or tea shop. Runs on Windows as a single `.exe`, works offline, no installation, no monthly fee. Arabic (RTL) and English.

نظام كاشير ومخزن وإدارة للكافيه. ملف `.exe` واحد على ويندوز، بيشتغل بدون إنترنت.

## Download / التحميل
Go to **Releases > latest** and download `CafeManager.exe`. Put it in its own folder and double click it: the app opens in your browser at `http://127.0.0.1:8080`.

The first time it opens the **activation page** with a machine code. Send that code to the owner; he sends back a **code** (`CM1-...`) or a `license.json`. Paste it on that page and press تفعيل. The program then opens normally on that computer, and the period starts that day.

All data is saved next to the exe in the `data` folder (`cafe.db`, encrypted). Copy that folder to back up.

Windows may show "unknown publisher" (the exe is not code-signed). Choose More info > Run anyway.

## License and encryption / الترخيص والتشفير
- **The program only runs where it was licensed.** Each computer gets a different machine code. A license signed for one computer does not work on another, and a copied `CafeManager.exe` shows the activation page and cannot open any database.
- **The database is encrypted** (SQLCipher, AES-256). Without the license on that machine the file is unreadable, and opening it with any normal SQLite tool gives "file is not a database".
- **Renewals keep the data.** The database key is wrapped for this machine only, so pasting a new code (a renewal, a longer period) opens the same database; nothing is exported or rebuilt.
- **Recovery code.** A separate recovery code opens the data if Windows is reinstalled or the computer is replaced. The program writes it once at setup to **`RECOVERY-CODE-cafe.txt` next to the exe**: move that file off the machine (print it, or keep it on your phone). The admin can show the code again in Settings > الترخيص.
- An existing unencrypted `cafe.db` from an older build is encrypted in place on the first run, and a copy from before the change is kept as `cafe-before-encryption-....db` in the hidden snapshot folder described under Automatic cloud backup.
- What encryption does not do: it does not stop the person who is signed in from reading the numbers, and it does not survive a lost recovery code plus a dead machine. Keep the recovery file off the computer.

### First-time setup (owner only): double-click setup.bat

One double-click does the whole first run, with nothing to edit and nothing to type in a console:

1. creates the private key in `%USERPROFILE%\.cafe\license.key` if there is none;
2. writes that key's `PUBLIC_KEY` line into `license.py` for you, then reads the file back and
   refuses to continue if the change did not take;
3. runs the tests, builds `dist\CafeManager.exe`, and self-tests the exe;
4. writes 100 codes (20 for each duration) to `codes-all.txt` and `codes-all-paste.txt`;
5. writes `CafeManager-Shop.zip`: the exe plus the shop's Arabic guide.

It ends with a summary naming every finished file and its full path, and the window stays open.

Running it again is safe: the key is kept, an existing code batch is kept (a batch made with a
different key is moved aside to `codes-all-old-<date>.txt`, never overwritten), and only the build
and the package are made again. If a step fails it stops there, prints one line saying which step
and what to do, and writes the same into `setup-log.txt`. The console is English only.

> Keep this zip to yourself. It contains `setup.py` and `keygen.py`, the tools that make codes and
> licenses. Give a shop only `CafeManager-Shop.zip` and one code.

`setup.bat` only has to find some Python to start with; `setup.py` does the choosing. It tries
`py -3.14` down to `py -3.10`, then the usual install folders under
`%LOCALAPPDATA%\Programs\Python` and `%LOCALAPPDATA%\Python\pythoncore-3.*-64`, then `python`,
`python3` and `py -3`, and prints **one line for each one it tries**: the command, the exit code, the
version it answered with, and why it was used or left alone (no answer, too old, no wheel for that
version). It uses the first that can import SQLCipher, installing the wheel (`sqlcipher3-wheels`) into
it if needed, then restarts itself in that Python so the whole run happens there. If no interpreter has
SQLCipher it uses the newest Python it found and says so plainly: that build stores the database as a
plain SQLite file instead of an encrypted one, and everything else works the same. Python 3.15 and
newer have no encryption wheel yet, so a machine with only 3.15 gets exactly that build. Everything it
printed is also in `setup-log.txt`.

Everything below is the same work one step at a time, for when something needs doing on its own.

### Making a license file by hand (advanced)

`keygen.bat` is the menu for single actions (create the key, show the public key, one license file,
one batch of codes, where the private key is). From a command prompt the same things are:

```
python keygen.py --new            # creates the key and prints the PUBLIC_KEY line
python keygen.py --pub            # prints it again
python keygen.py "SNWK7-DFFMY-4CUTW-4ECJC-VY4PL-U" "Cafe El Nour" -o license.json
python keygen.py "..." "Cafe El Nour" --days 365 -o license.json      # a license that expires
```

The private key stays in `%USERPROFILE%\.cafe\license.key` and never goes into the program, the
repo or the zip. Back it up somewhere safe: it is the only thing that can sign licenses. Send the
shop `license.json`; a license with no `--days` never expires.

### The package you give the cafe

`setup.bat` already writes it. To rebuild just the package after a change, double-click
**`make-shop-package.bat`**. It runs the tests, builds `dist\CafeManager.exe`, checks the exe with
`--selftest`, then writes **`CafeManager-Shop.zip`** holding exactly two files:

| File | What it is |
|---|---|
| `CafeManager.exe` | the program |
| `README-AR.txt` | the shop's guide: how to open it, paste the code, where the backups live, what to do when the licence runs out |

It refuses to run when `license.py` has no `PUBLIC_KEY`, and it checks the finished zip before
saying it is ready: exactly those two names, the exe byte-identical to the build, and no keygen,
codes, tests, source, `.git` or private key anywhere in it. It also reads the owner's private key,
if one is on the machine, and refuses to pack an exe that carries it. Anything wrong and the zip is
deleted, so a bad package cannot be sent by mistake.

### Handing out codes for a period (daily / monthly / yearly / 3 years / 5 years)

`setup.bat` writes the first batch. For more, one command each:

```bat
python keygen.py --batch-all                      :: 100 codes: 20 of each duration, in codes-all.txt
python keygen.py --batch 20 --preset month        :: 20 monthly codes
python keygen.py --batch 20 --preset 3y -o b3y.txt
```

Each command also writes `<file>-paste.txt`: the bare codes, one block per duration, ready to paste
into a chat. A code starts on the day the shop activates it and lasts the period it carries. The
codes are signed with your private key, so they are made **on your machine**, never here. Keep the
files private: anyone holding one of your codes can activate a computer with it.

## First login / الدخول لأول مرة
| Role | Username | Password |
|---|---|---|
| Manager | `admin` | `admin123` |
| Cashier | `cashier` | `cashier123` |

**Change both passwords first** (Settings > Change password, or Staff > Edit user). Demo products and stock are included; delete or edit them.

## Features
**Cashier (one sign-in = one shift)**
- Signing in starts a shift: the cashier enters the **opening float** (the cash already in the drawer) before the first order. Nothing can be sold before that, so the closing figure means something.
- **Tables and order numbers**: tap a table chip (1-8) or type any table number. Every order gets its own number starting from **1001**, separate from the sale id, so the number on the slip never changes when the order is paid.
- **New order**: menu by category, tap to add, quantity stepper per line, a note for the kitchen.
- **Waiter slip** (80 mm thermal): order number and table large, cashier, time, items and quantities, the note, a **WAITING** band, and **no prices**. Printed when the order is saved, before any money is taken.
- **Addition slip**: adding items to a waiting order prints the same order number with only the new lines, marked as an addition.
- **Waiting board**: every unpaid order stays on the board with its total; edit, reprint or void it from the card.
- **Payment**: cash only, with the tendered amount (quick buttons) and the change shown live. Paying deducts stock and recipes, writes the sale and clears the order from the board.
- **Payment history**: order number, table, time, cashier, items, tendered, change and total, with **undo** (payment reversed, stock returned, order back on the board) and **void** (nothing deleted: the order and its sale are marked void and stay in the log).
- **Close shift**: expected = float + cash paid - voids. The cashier types the counted cash, the difference shows live, and the app prints the close receipt (no item detail) for the owner to count. After closing, the drawer is frozen: the POS shows "shift closed" and the next sign-in starts a new shift.
- Cashier sees only his own sales of today. Every void, undo and close is logged with user and time.
- Stock view for the cashier: receive stock, record waste (no costs or profit shown).

**شغل الكاشير بالعربي**
- كل دخول = شيفت: لازم تكتب عهدة البداية الأول، وبعدها بس تقدر تفتح أوردرات.
- ترابيزة + رقم أوردر من 1001، وورقة الويتر 80 مم بدون أسعار وفيها شريط WAITING.
- الأوردر يفضل في الانتظار لحد ما يتدفع، وأي إضافة تطبع ورقة إضافة بنفس رقم الأوردر.
- الدفع كاش: المستلم والباقي، وسجل الدفع فيه تراجع (يرجع الأوردر للانتظار) وإلغاء (مفيش حذف، بيتسجل ملغي).
- قفل الشيفت: المتوقع = العهدة + المدفوع - الملغي، والفرق بيظهر فوراً، والإيصال بيتطبع لعدّ الأونر.

**Manager (admin)**
- Dashboard for any date range: revenue, cost of goods, gross profit, expenses, waste, **net profit or loss**, money paid out (stock purchases + expenses), stock value, best sellers, sales by day / payment type / cashier, voided sales
- Products and **recipes**: each product uses ingredients. Example: 1 kg tea = 1000 g, a cup uses 1 spoon of tea + 1 spoon of sugar (set the spoon weight per ingredient). Every sale deducts both from stock automatically.
- Cost and profit per cup, using the real average purchase cost
- Stock: units in g / ml / pcs, shown as kg / litre; receive stock with the amount paid (average cost updates), waste, count corrections, low-stock alerts
- **Estimates**: how many cups the remaining stock can make per product, and days left from the last 7 days of use
- Expenses (rent, salaries, electricity...) feed the profit figure
- Void a sale (stock is returned)
- **Restore a backup**: Settings > Restore takes a `cafe.db` file, keeps a safety copy of the current database first (`cafe-before-restore-....db` in the same hidden snapshot folder), and only accepts a real Cafe Manager database (admin only)
- Staff: add cashiers, reset passwords, disable users
- **Activity log**: every login/logout, sale, stock change, price change and more, with user and time
- **Sign-in sessions**: when each person signed in, how long, actions done, sales made, drawer difference
- CSV export of sales, database backup download

## Automatic cloud backup (works offline)
The shop PC is the source of truth and never waits for the internet. Every sale is written to `cafe.db` first; a background thread uploads what changed as soon as a connection exists.

- **Offline is normal.** Nothing is marked as sent until the cloud accepted it, so the queue is simply everything that is still different. The app checks the connection every 15 seconds while it is offline and flushes the whole queue the moment it comes back, then continues on its normal 30 second rhythm.
- **Failures retry by themselves** with backoff (2s, 5s, 10s, 30s, 60s, 120s, 300s, with jitter), and a failed upload never blocks or loses a sale.
- **Snapshots.** A real copy of `cafe.db` is written at shift close, after a reconnect, once a day and on demand, keeping the newest 10. The copies are not kept next to the exe: they go to a hidden folder in the Windows user's AppData, `%LOCALAPPDATA%\SysCache\sys-<hash>\`. The folder name comes from this machine, so each PC gets its own, and Windows hides it from a casual look around. Settings > Backups shows the exact path, how many copies there are and the newest one. When the cloud is configured the same file is uploaded to Supabase Storage with a small `backups` row (name, size, sha256), keeping the newest 10 there too.
- **One honest status line** in the header on every screen: online or offline, the time of the last successful upload, and how many changes are waiting. Hovering it shows the last error.
- **One-time setup.** Each shop has its own cloud account: Settings > Phone sync takes that account's email and password once, both of them, and nothing turns on until both are there. After that nothing needs a button; the manual export and the hidden local snapshot folder stay as the fallback. The shop appears in the cloud under its cafe name and machine code, not its login email.

What it uploads: ingredients, products, recipes, users, the three public settings, sales, sale items, drawer rows, stock moves, expenses, shifts, the activity log, and open orders with their lines (so the phone can show the waiting board).

## Security notes
- **The database is encrypted with SQLCipher when the build has it.** The key never sits in the exe: it is wrapped for this machine and this license, and the recovery code is the separate way back in. Keep `RECOVERY-CODE-cafe.txt` off the computer. A build made on a Python with no SQLCipher wheel (3.15 and newer) stores the database as a plain SQLite file instead; the setup summary and the License screen both say so in red.
- The shipped logins `admin/admin123` and `cashier/cashier123` are **blocked**: the app asks for a new password at the first sign-in and refuses to sell until it is changed. Change both before the shop opens.
- Passwords are stored salted + PBKDF2-hashed. Cashier accounts cannot see costs, profit, logs or reports (enforced on the server, not only hidden).
- The server listens on this computer only. To use it from other devices on the shop Wi-Fi start it with `CafeManager.exe --lan` (then everyone on that network can reach the login page, so keep passwords strong).

## Run from source
```
python cafe_server.py            # Python 3.10+; with sqlcipher3-wheels the database is encrypted, without it it is plain SQLite
python test_license.py           # license signatures, machine binding, key wrapping, recovery codes, keygen
python test_license_db.py        # activation refusal paths, in-place encryption, recovery, hard failure
python test_voucher.py           # voucher codes: activation, binding, expiry, renewal keeps the data
python test_api.py               # API tests (sale, stock, report, cashier order flow, restore guard)
python test_sync.py              # cloud sync tests (queue, reconnect flush, encrypted snapshots, retention)
python test_ui.py                # UI script check: no two top-level names in index.html shadow each other
```
Tests sign their own throwaway license with a test key (`testkit.py`); the shipped `license.py` carries only the owner's public key.

## Build the exe
`build.bat` on Windows does everything (tests, packaging, and a check that SQLCipher is inside the exe):
```
python keygen.py --new           # once: paste the printed key into license.py as PUBLIC_KEY
build.bat                        # -> dist\CafeManager.exe
```
The spec refuses to build while `PUBLIC_KEY` in `license.py` is empty, because such an exe could never be activated. Pushing to `main` runs the same steps in GitHub Actions and publishes `dist/CafeManager.exe` to the `latest` release.
