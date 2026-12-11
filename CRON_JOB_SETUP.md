# 24/7 Cloud Scheduling Setup (`cron-job.org` -> GitHub Actions)

GitHub's free-tier native `schedule:` cron can lag or drop runs, and your local Windows Task Scheduler backup (`ItalyEgyptFlightTrackerWatchdog`) only runs while your laptop is awake.

Connecting **[cron-job.org](https://cron-job.org)** (100% free) to GitHub's `workflow_dispatch` REST API guarantees your scanner runs **every 15 minutes, 24/7 in the cloud**, even when your laptop is turned off.

---

## Step 1: Create a Minimal-Permission GitHub Fine-Grained Token

1. Sign in to GitHub and open **Fine-grained Personal Access Tokens**:
   `https://github.com/settings/personal-access-tokens/new`
2. Fill in the fields:
   - **Token name**: `cron-job-org-italy-egypt-tracker`
   - **Expiration**: `90 days` or `Custom` (up to 1 year)
   - **Resource owner**: `Hesham-Mansour9`
   - **Repository access**: Select **Only select repositories** -> choose **`Hesham-Mansour9/italy-egypt-flight-tracker`**
3. Under **Permissions** -> **Repository permissions**:
   - **Actions**: Set to **`Read and write`** *(this is the only permission required; `Metadata: Read-only` is auto-selected by GitHub)*
   - Leave every other permission set to `No access`.
4. Click **Generate token** and copy the token (`github_pat_...`).

---

## Step 2: Create the 15-Minute Job on `cron-job.org`

1. Create a free account / log in at **[https://console.cron-job.org/](https://console.cron-job.org/)** and click **CREATE CRONJOB**.
2. **Common Tab**:
   - **Title**: `Italy-Egypt Flight Deal Tracker`
   - **URL**:
     ```text
     https://api.github.com/repos/Hesham-Mansour9/italy-egypt-flight-tracker/actions/workflows/flight_deal_scanner.yml/dispatches
     ```
   - **Execution schedule**: Select **Every `15` minutes**
3. **Advanced Tab**:
   - **Request method**: `POST`
   - **Headers** (add these 4 rows — replace `<YOUR_GITHUB_PAT>` with your token from Step 1):

     | Header Key | Header Value |
     | :--- | :--- |
     | `Accept` | `application/vnd.github+json` |
     | `Authorization` | `Bearer <YOUR_GITHUB_PAT>` |
     | `X-GitHub-Api-Version` | `2022-11-28` |
     | `Content-Type` | `application/json` |

   - **Request body**:
     ```json
     {"ref":"main"}
     ```
   - **Request timeout**: `30` seconds
4. Click **TEST RUN** to verify you receive **`204 No Content`** (GitHub's success status code for `workflow_dispatch`), then click **CREATE**.

---

## How Overlap & Duplicate Protection Works

- **Workflow Concurrency Guard**: `.github/workflows/flight_deal_scanner.yml` sets `concurrency.group: italy-egypt-flight-tracker` (`cancel-in-progress: false`), so overlapping triggers never run simultaneously or corrupt the SQLite cache.
- **8-Minute Query Cache + 12-Hour Alert Cooldown**: Even if two triggers fire back-to-back, SQLite caches identical Google Flights queries (`SEARCH_CACHE_TTL_MINUTES=8`) and deduplicates already-sent deal fingerprints (`ALERT_COOLDOWN_HOURS=12`).
- **Passive Local Backup**: Your Windows Task Scheduler job (`ItalyEgyptFlightTrackerWatchdog`) automatically skips dispatching whenever a GitHub Actions run occurred within the last **18 minutes**, acting solely as a zero-duplicate safety net.
