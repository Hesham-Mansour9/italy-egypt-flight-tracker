"""Silent fallback watchdog ensuring GitHub Actions flight_deal_scanner.yml runs every ~15 min."""

from __future__ import annotations

import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

REPO_ROOT = Path(__file__).resolve().parents[1]
REPO_SLUG = "Hesham-Mansour9/italy-egypt-flight-tracker"
WORKFLOW_FILE = "flight_deal_scanner.yml"
ACTIVE_STATUSES = {"in_progress", "queued", "waiting", "requested", "pending"}
LOG_PATH = REPO_ROOT / "data" / "watchdog.log"
MAX_LOG_LINES = 200


def should_dispatch_fallback(
    runs: list[dict[str, Any]],
    now_utc: datetime,
    max_stale_minutes: float = 18.0,
) -> tuple[bool, str]:
    """Return (dispatch_needed, reason) from recent GitHub Actions workflow runs."""
    if not runs:
        return True, "no_runs_found"

    for run in runs:
        if str(run.get("status", "")).lower() in ACTIVE_STATUSES:
            return False, "run_already_active"

    latest_ts = str(runs[0].get("created_at") or "").strip()
    if not latest_ts:
        return True, "missing_created_at"

    latest_dt = datetime.fromisoformat(latest_ts.replace("Z", "+00:00")).astimezone(timezone.utc)
    age_minutes = max(0.0, (now_utc - latest_dt).total_seconds() / 60.0)
    if age_minutes < max_stale_minutes:
        return False, f"healthy_age_{age_minutes:.1f}m"
    return True, f"stale_age_{age_minutes:.1f}m"


def _get_github_token() -> str:
    """Retrieve cached GitHub OAuth token non-interactively via git credential fill."""
    env = os.environ.copy()
    env["GCM_INTERACTIVE"] = "never"
    env["GIT_TERMINAL_PROMPT"] = "0"
    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.run(
        ["git", "credential", "fill"],
        input="protocol=https\nhost=github.com\n\n",
        capture_output=True,
        text=True,
        env=env,
        timeout=15,
        check=True,
        creationflags=creation_flags,
    )
    for line in proc.stdout.splitlines():
        if line.startswith("password="):
            return line.split("=", 1)[1].strip()
    raise RuntimeError("No GitHub token returned by git credential fill.")


def _append_log(line: str) -> None:
    """Append a single timestamped line to data/watchdog.log, capped at MAX_LOG_LINES."""
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    existing: list[str] = []
    if LOG_PATH.exists():
        existing = LOG_PATH.read_text(encoding="utf-8", errors="replace").splitlines()
    existing.append(line)
    LOG_PATH.write_text("\n".join(existing[-MAX_LOG_LINES:]) + "\n", encoding="utf-8")


def run_watchdog(max_stale_minutes: float = 18.0) -> str:
    """Check GitHub Actions recency and trigger workflow_dispatch only if schedule stalled."""
    now_utc = datetime.now(timezone.utc)
    token = _get_github_token()
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    base = f"https://api.github.com/repos/{REPO_SLUG}"

    with httpx.Client(timeout=20.0) as client:
        resp = client.get(f"{base}/actions/runs?per_page=3", headers=headers)
        resp.raise_for_status()
        runs = resp.json().get("workflow_runs", [])
        needs_dispatch, reason = should_dispatch_fallback(runs, now_utc, max_stale_minutes=max_stale_minutes)
        if needs_dispatch:
            disp = client.post(
                f"{base}/actions/workflows/{WORKFLOW_FILE}/dispatches",
                headers=headers,
                json={"ref": "main"},
            )
            disp.raise_for_status()
            status = f"{now_utc.isoformat()} DISPATCHED ({reason}) status={disp.status_code}"
        else:
            status = f"{now_utc.isoformat()} SKIPPED ({reason})"

    _append_log(status)
    return status


if __name__ == "__main__":
    try:
        print(run_watchdog())
    except Exception as exc:
        _append_log(f"{datetime.now(timezone.utc).isoformat()} ERROR ({type(exc).__name__}: {exc})")
        raise SystemExit(1)
