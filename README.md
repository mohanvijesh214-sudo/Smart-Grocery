# Smart Grocery Management System

A responsive, accessible Django web application that helps households reduce food waste, manage stock by batch, predict monthly grocery needs using Pandas, track expiry dates with FEFO deduction, and control spending in Indian Rupees (`₹`).

## Tech Stack
- **Backend:** Python 3.12+, Django 6.x (compatible with Django 5.2 LTS+), PostgreSQL (SQLite for local dev)
- **Frontend:** Django Templates, HTMX, Tailwind CSS, Chart.js, Inter typography, Light & Dark modes
- **Analytics:** Pandas (weighted 90-day moving average prediction)
- **Background Jobs:** Celery + Redis (daily expiry, low-stock, budget, and check-in alerts)
- **Testing:** `pytest` + `pytest-django`

## Features & Modules
1. **Authentication & Household Isolation** — Register, email login (generic failure message), logout, password reset. Every database query is strictly scoped to the logged-in household.
2. **Inventory & Batch Management** — Add, edit, archive/delete (with confirmation dialog), live HTMX search, category & status filters, stock level bars, and `g`/`kg` & `ml`/`litre` unit conversion.
3. **Usage Tracking (FEFO)** — Fast `+`/`-` check-in panel deducting from the earliest-expiring non-expired batch first inside an atomic transaction, exact undo restoration, 3-day check-in reminders, and 14-day Chart.js trend chart.
4. **Monthly Prediction (Pandas)** — Weighted 90-day consumption average (`0.5` recent / `0.3` middle / `0.2` older), excludes wasted quantities, adds safety buffer, subtracts projected usable stock, rounds up countable units (`packet`, `piece`), and asks for a manual estimate when `< 14` days of history exist.
5. **Shopping List** — Auto-generate from predictions (preserving manual & purchased items), inline quantity/price edits with HTMX live budget comparison, and idempotent **Mark as Purchased** (creates one batch & updates expenses).
6. **Expiry Alerts** — Grouped into **Expired**, **Within 3 Days**, **Within 7 Days**, and **Later**, with one-tap **Used** / **Wasted** actions and deduplicated daily in-app + email alerts (`7`, `3`, `1` day thresholds).
7. **Expenses & Budgets** — Monthly budget setting, warnings at **80%** and **100%**, category breakdown bars, and 6-month Chart.js spending trend.
8. **Dashboard** — Summary KPI cards, budget progress bar, Weekly Consumption Chart.js chart, Alerts & Updates notification panel, and Quick Actions.
9. **Voice Assistant Mic** — Floating right-corner microphone button using the Web Speech API (with text fallback) to add items to Shopping List / Inventory, toggle dark/light mode, open the scanner, or navigate to any screen.
10. **Product Scanner & Auto Expiry Estimation** — Live camera barcode scanner (`BarcodeDetector` + `html5-qrcode` fallback), photo upload scan, built-in product/barcode catalog lookup, automatic editable expiry date estimation by shelf life, and one-tap **Add to Shopping List / Inventory / Both** (`/scan/`).

## Quick Start (Local Development)

```powershell
cd smart_grocery
copy .env.example .env
python -m pip install -r requirements.txt
python manage.py migrate
python manage.py seed_data
python manage.py runserver
```

Open **http://127.0.0.1:8000/** and sign in with the seeded demo account:
- **Email:** `meera@sharmafamily.in`
- **Password:** `Kitchen@2026`

## Running Celery + Redis (Optional for Scheduled Alerts)

Start Redis, then run worker and beat in separate terminals:

```powershell
celery -A config worker --loglevel=info
celery -A config beat --loglevel=info
```

In development, email alerts are printed to the Django console (`EMAIL_BACKEND=django.core.mail.backends.console.EmailBackend`).

## Running Tests

```powershell
pytest
```

All **30 tests** cover authentication & cross-household data isolation, login rate limiting, open-redirect protection, security headers (`CSP`, `Permissions-Policy`), FEFO stock deduction & undo, unit conversions (`g`/`kg`, `ml`/`litre`), negative-stock prevention, Pandas weighted prediction & manual-estimate fallback, idempotent shopping-list purchases, deduplicated expiry alerts (`7`, `3`, `1` days), monthly budget totals & 80%/100% warnings, voice command parsing, barcode lookup, and auto expiry-date estimation.
