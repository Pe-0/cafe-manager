# Cafe Manager / نظام إدارة الكافيه

Cashier + stock + manager system for a cafe or tea shop. Runs on Windows as a single `.exe`, works offline, no installation, no monthly fee. Arabic (RTL) and English.

نظام كاشير ومخزن وإدارة للكافيه. ملف `.exe` واحد على ويندوز، بيشتغل بدون إنترنت.

## Download / التحميل
Go to **Releases > latest** and download `CafeManager.exe`. Double click it. A black window opens (the server) and your browser opens the app at `http://127.0.0.1:8080`. Close the black window to stop it.
All data is saved next to the exe in the `data` folder (`cafe.db`). Copy that folder to back up.

Windows may show "unknown publisher" (the exe is not code-signed). Choose More info > Run anyway.

## First login / الدخول لأول مرة
| Role | Username | Password |
|---|---|---|
| Manager | `admin` | `admin123` |
| Cashier | `cashier` | `cashier123` |

**Change both passwords first** (Settings > Change password, or Staff > Edit user). Demo products and stock are included; delete or edit them.

## Features
**Cashier**
- Touch-friendly menu with search and categories, "can make N" per item
- Dine-in / takeaway, discount, cash / card / wallet, printable receipt
- Warns before selling something that is out of stock
- Drawer: opening cash and closing count per sign-in session
- Stock view for the cashier: receive stock, record waste (no costs or profit shown)
- Sees only his own sales of today

**Manager (admin)**
- Dashboard for any date range: revenue, cost of goods, gross profit, expenses, waste, **net profit or loss**, money paid out (stock purchases + expenses), stock value, best sellers, sales by day / payment type / cashier, voided sales
- Products and **recipes**: each product uses ingredients. Example: 1 kg tea = 1000 g, a cup uses 1 spoon of tea + 1 spoon of sugar (set the spoon weight per ingredient). Every sale deducts both from stock automatically.
- Cost and profit per cup, using the real average purchase cost
- Stock: units in g / ml / pcs, shown as kg / litre; receive stock with the amount paid (average cost updates), waste, count corrections, low-stock alerts
- **Estimates**: how many cups the remaining stock can make per product, and days left from the last 7 days of use
- Expenses (rent, salaries, electricity...) feed the profit figure
- Void a sale (stock is returned)
- Staff: add cashiers, reset passwords, disable users
- **Activity log**: every login/logout, sale, stock change, price change and more, with user and time
- **Sign-in sessions**: when each person signed in, how long, actions done, sales made, drawer difference
- CSV export of sales, database backup download

## Security notes
- Passwords are stored salted + PBKDF2-hashed. Cashier accounts cannot see costs, profit, logs or reports (enforced on the server, not only hidden).
- The server listens on this computer only. To use it from other devices on the shop Wi-Fi start it with `CafeManager.exe --lan` (then everyone on that network can reach the login page, so keep passwords strong).

## Run from source
```
python cafe_server.py            # Python 3.9+, standard library only
python test_api.py               # API tests
```

## Build the exe
Pushing to `main` runs GitHub Actions, which builds `CafeManager.exe` on Windows and publishes it to the `latest` release. Manual build:
```
pip install pyinstaller
pyinstaller --onefile --name CafeManager --add-data "index.html;." cafe_server.py
```
