"""Maintains a rolling history dataset consumed by the GitHub Pages dashboard.

Each run appends today's top matches (from output/results.json) to
docs/data/history.json as one "run" entry. Old runs beyond HISTORY_RETENTION_DAYS
are dropped to keep the file small. The dashboard (docs/index.html) reads this
file client-side and computes its own "last 7 days, deduped, top 20" view.
"""

from datetime import datetime, timedelta
import json
import os

OUTPUT_DIR = os.path.join(os.path.dirname(__file__), "output")
RESULTS_PATH = os.path.join(OUTPUT_DIR, "results.json")
DOCS_DATA_DIR = os.path.join(os.path.dirname(__file__), "docs", "data")
HISTORY_PATH = os.path.join(DOCS_DATA_DIR, "history.json")

HISTORY_RETENTION_DAYS = 30


def load_json(path, default):
    if not os.path.exists(path):
        return default
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def save_json(path, payload):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)


def job_key(job):
    return f"{(job.get('title') or '').strip().lower()}|{(job.get('company') or '').strip().lower()}"


def main():
    today_results = load_json(RESULTS_PATH, [])
    history = load_json(HISTORY_PATH, {"runs": []})

    run_date = datetime.now().strftime("%Y-%m-%d")

    # Trim each job record down to only what the dashboard needs (keep the file lean).
    trimmed_jobs = []
    for job in today_results:
        trimmed_jobs.append({
            "title": job.get("title"),
            "company": job.get("company"),
            "location": job.get("location"),
            "region": job.get("region"),
            "posted_at": job.get("posted_at"),
            "match_score": job.get("match_score"),
            "fit_tier": job.get("fit_tier"),
            "first_seen": job.get("first_seen"),
            "is_new": job.get("is_new"),
            "url": job.get("url"),
            "signals": job.get("signals", {}),
        })

    # Keep jobs added by hand today (add_manual_job.py). They were scored from the full
    # description, so they replace the search's copy of the same job.
    manual_today = [
        j for r in history.get("runs", []) if r.get("run_date") == run_date
        for j in r.get("jobs", []) if j.get("source") == "manual"
    ]
    manual_keys = {job_key(j) for j in manual_today}
    trimmed_jobs = [j for j in trimmed_jobs if job_key(j) not in manual_keys]

    runs = [r for r in history.get("runs", []) if r.get("run_date") != run_date]
    runs.append({"run_date": run_date, "jobs": trimmed_jobs + manual_today})

    cutoff = (datetime.now() - timedelta(days=HISTORY_RETENTION_DAYS)).strftime("%Y-%m-%d")
    runs = [r for r in runs if r.get("run_date", "") >= cutoff]
    runs.sort(key=lambda r: r.get("run_date", ""))

    save_json(HISTORY_PATH, {"runs": runs, "last_updated": datetime.now().isoformat()})
    print(f"[INFO] Dashboard history updated: {len(runs)} run(s) retained, {len(trimmed_jobs)} jobs added for {run_date}.")


if __name__ == "__main__":
    main()
