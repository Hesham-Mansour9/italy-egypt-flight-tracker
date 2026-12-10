# Italy → Egypt True-Cost Flight Deal Tracker

An automated Python flight deal tracker for **Italy → Egypt** flights that ranks carriers by **True Total Price** (`Base Fare + Carry-On Bag Fee + Checked Bag Fee`) across full-service airlines and ultra-low-cost carriers, tracks price history in SQLite, guards against API quota exhaustion, and pushes instant **Telegram** (plus **Email/SMTP** fallback) alerts.

---

## Key Features

- **Italy → Egypt Airport Coverage**:
  - **Italian origins**: Milan (`MXP`, `BGY`, `LIN`), Rome (`FCO`), Venice (`VCE`), Naples (`NAP`), Bologna (`BLQ`).
  - **Egyptian destinations**: Cairo (`CAI`), Sphinx Intl (`SPX`), Alexandria (`ALY` / `HBE` auto-normalized).
  - **Optional Red Sea hubs**: Sharm El Sheikh (`SSH`) & Hurghada (`HRG`) via `INCLUDE_RED_SEA_HUBS=true`.
- **8 Target Carriers & Baggage Normalization Engine** (`config/airline_baggage_rules.yaml`):
  - **EgyptAir (`MS`)**: Carry-on (8 kg) + checked bag (23 kg) included (`€0` add-on).
  - **Nile Air (`NP`)**: Carry-on (7 kg) + checked bag (30 kg) included (`€0` add-on).
  - **ITA Airways (`AZ`)**: Carry-on (8 kg) included; adds Economy Light → Classic checked bag fee (`~€60/dir`) unless Classic fare is detected.
  - **Neos (`NO`)**: Carry-on (8 kg) included; adds Promo hold-bag fee (`€50` for 15 kg / `€75` for 23 kg) unless Relax fare is detected.
  - **Wizz Air & Wizz Air Malta (`W6`/`W4`)**: Adds dynamic seasonal **WIZZ Priority** trolley + checked bag tier (`10/20/26/32 kg`) + **€65–€75 gate penalty warning**.
  - **easyJet (`U2`)**: Adds dynamic large cabin bag + hold bag tier (`15/23 kg` + `3 kg` increments) + **€60 gate penalty warning**.
  - **Air Cairo (`SM`)**: 7 kg carry-on included; 23 kg checked bag included on standard fares (adds fee if Promo Light `0` bags reported).
  - **Air Arabia Egypt (`E5`)**: 10 kg carry-on **included free**; adds pre-booked `20/30/40 kg` checked weight tier.
- **Anti-Spam Deal Thresholds**:
  - Alerts ONLY when `True Total Price <= TARGET_BUDGET_EUR` (default `€130`) OR a new lowest price beats the previously recorded lowest price by `>= MIN_PRICE_DROP_EUR` (default `€10`).
  - Suppresses identical repeats within `ALERT_COOLDOWN_HOURS`.
- **Multi-Provider Waterfall + Quota Guard**:
  - `SerpApiProvider` (batched multi-airport Google Flights query — 1 credit per date across all Italian origins & Egyptian destinations!).
  - `DuffelProvider` (NDC flight offers + bag counts).
  - `DirectGoogleFlightsProvider` (zero-API-key `fast-flights` fallback).
  - SQLite `api_quota_ledger` + `query_cache` prevents accidental free-tier overages.

---

## Step-by-Step Setup Guide

### 1. Get Flight API Keys (Free Tiers)

#### Option A: SerpApi Google Flights (Recommended Primary)
1. Create a free account at [serpapi.com](https://serpapi.com/).
2. Copy your **API Key** from the SerpApi Dashboard (free tier includes monthly search credits).
3. Because this tracker sends comma-separated multi-airport queries (`MXP,BGY,LIN,FCO,VCE,NAP,BLQ` → `CAI,SPX,ALY`), **1 search covers all airports for a date**.
4. Keep `SERPAPI_DAILY_LIMIT=8` and `SERPAPI_MONTHLY_LIMIT=200` (or adjust to match your plan). When the cap is reached, `PROVIDER_MODE=auto` automatically switches to the free `DirectGoogleFlightsProvider`.

#### Option B: Duffel API (Optional Secondary / NDC)
1. Sign up at [duffel.com](https://duffel.com/) and generate a Test or Live Access Token.
2. Set `DUFFEL_ACCESS_TOKEN=...` in `.env` or GitHub Secrets.

#### Option C: 100% Free No-Key Mode
Set `PROVIDER_MODE=google_flights_direct` to poll Google Flights directly using `fast-flights` with zero paid API keys.

---

### 2. Create Your Telegram Bot & Get Chat ID

1. Open Telegram and message **`@BotFather`**.
2. Send `/newbot`, choose a name (e.g. `Italy Egypt Flight Deals`), and a username ending in `bot`.
3. Copy the HTTP API token (`123456789:ABCdef...`) → this is `TELEGRAM_BOT_TOKEN`.
4. **Important**: Open your new bot in Telegram and press **Start** (or send `/start`).
5. Visit `https://api.telegram.org/bot<YOUR_BOT_TOKEN>/getUpdates` in your browser and copy `"chat":{"id": 123456789}` → this is `TELEGRAM_CHAT_ID`.

#### Optional Email / SMTP Fallback (Gmail Example)
1. Enable 2-Factor Authentication on your Google Account.
2. Create an **App Password** under Google Account → Security → App Passwords.
3. Set `SMTP_HOST=smtp.gmail.com`, `SMTP_PORT=587`, `SMTP_USERNAME=you@gmail.com`, `SMTP_PASSWORD=<16-char-app-password>`, `SMTP_FROM_EMAIL=you@gmail.com`, `SMTP_TO_EMAIL=you@gmail.com`.

---

### 3. Local Installation & Testing

```bash
git clone <your-repo-url>
cd italy-egypt-flight-tracker

python -m venv .venv
# Windows PowerShell:
.\.venv\Scripts\Activate.ps1
# macOS / Linux:
# source .venv/bin/activate

pip install -r requirements.txt
pip install -e .

cp .env.example .env
# Edit .env with your API keys and Telegram bot credentials
```

Run the built-in local verification commands:

```bash
# Run unit & integration tests
pytest -v

# Run a 3-cycle local demo (budget trigger -> anti-spam suppression -> €15 drop trigger)
python -m flight_tracker.cli demo

# Run a live dry-run scan without sending alerts
python -m flight_tracker.cli scan --dry-run

# Send a test Telegram (or SMTP fallback) message
python -m flight_tracker.cli test-notify

# Inspect tracked lowest prices & API quota usage
python -m flight_tracker.cli history
python -m flight_tracker.cli quota
```

---

## 4. Deploy 24/7 for Free on GitHub Actions

1. Push this repository to GitHub (keep `.env` and `data/` untracked via `.gitignore`).
2. Go to **Repository → Settings → Secrets and variables → Actions**.
3. Under **Secrets**, add:
   - `TELEGRAM_BOT_TOKEN`
   - `TELEGRAM_CHAT_ID`
   - `NTFY_TOPIC` *(optional ntfy.sh push notification topic alongside Telegram)*
   - `SERPAPI_API_KEY` *(optional if using `google_flights_direct`)*
   - `DUFFEL_ACCESS_TOKEN` *(optional)*
   - `SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `SMTP_FROM_EMAIL`, `SMTP_TO_EMAIL` *(optional email fallback)*
4. *(Optional)* Under **Variables**, override any defaults such as `TARGET_BUDGET_EUR`, `CHECKED_BAG_WEIGHT_KG`, `INCLUDE_RED_SEA_HUBS`, `TRIP_TYPE`, or `PROVIDER_MODE`.
5. Go to **Actions → Italy-Egypt Flight Deal Tracker → Run workflow** to trigger an immediate manual run.

### Cron Schedule & GitHub Free Tier Notes
- The workflow defaults to `*/30 * * * *` (every 30 minutes).
- **Public repositories** get **unlimited** free GitHub Actions minutes.
- **Private repositories** get **2,000 free minutes/month**: at ~30–40 seconds per run every 30 minutes (`1,440 runs/month`), total usage is ~750–950 minutes/month — comfortably free!
- To switch to every 10 minutes (`*/10 * * * *`), edit `.github/workflows/flight_tracker.yml` (recommended for public repos or when paired with `google_flights_direct`).
- Note: `.github/workflows/flight_tracker.yml` persists `data/flight_tracker.db` across runs via `actions/cache/restore@v4` and `actions/cache/save@v4`, keeping your SQLite price history and API quota counters intact without cluttering git commits.
