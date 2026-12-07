"""Scores a job submitted through the "Add a job" GitHub issue form and records it.

Run by .github/workflows/add-job.yml. Reads the issue body from the ISSUE_BODY
environment variable, scores the job with the same scorer as the daily run, adds it
to today's entry in docs/data/history.json (so First Seen / Last Seen are the
submission date) and marks it seen in data/seen_jobs.json.

If the daily search already found the job, it is re-scored from the pasted (full)
description, since the search often only had a short preview. The new entry keeps
the original First Seen date.

Writes the reply comment to the path in COMMENT_PATH and sets the step output
`status` to one of: added, updated, rescored, invalid.
"""

from datetime import datetime
import json
import os
import re
from typing import Dict, Optional

from run_daily import (
    HISTORY_PATH,
    PROFILE_PATH,
    _title_company_key,
    _url_key,
    load_seen_jobs,
    save_json,
    save_seen_jobs,
)
from removed_jobs import load_removed, same_job, save_removed
from scorer import classify_region, load_profile, score_job

# Issue form field labels, as defined in .github/ISSUE_TEMPLATE/add-job.yml.
FIELDS = {
    "Job link": "url",
    "Title": "title",
    "Company": "company",
    "Location": "location",
    "Description": "description",
}
REQUIRED = ["url", "title", "company", "description"]
MIN_DESCRIPTION_CHARS = 400


def parse_issue_body(body: str) -> Dict[str, str]:
    """Issue forms render as '### <label>' headings, each followed by the answer."""
    values = {}
    sections = re.split(r"^### +", body or "", flags=re.MULTILINE)
    for section in sections[1:]:
        label, _, answer = section.partition("\n")
        key = FIELDS.get(label.strip())
        if not key:
            continue
        answer = answer.strip()
        if answer == "_No response_":
            answer = ""
        values[key] = answer
    return values


def validate(job: Dict[str, str]) -> Optional[str]:
    problems = [f"- **{label}** is empty" for label, key in FIELDS.items() if key in REQUIRED and not job.get(key)]
    description = job.get("description", "")
    if description and len(description) < MIN_DESCRIPTION_CHARS:
        problems.append(
            f"- **Description** is only {len(description)} characters. Paste the full job description "
            "(on LinkedIn, click \"See more\" first) so the scorer can find methods, seniority and work arrangement."
        )
    if job.get("url") and not re.match(r"^https?://", job["url"]):
        problems.append("- **Job link** should start with http:// or https://")
    if not problems:
        return None
    return "I couldn't score this job yet:\n\n" + "\n".join(problems) + "\n\nEdit the issue to fix this and I'll try again."


def find_existing(history: Dict, job: Dict[str, str]):
    """Most recent history entry for the same posting (by URL or title+company)."""
    url_key, tc_key = _url_key(job), _title_company_key(job)
    for run in sorted(history.get("runs", []), key=lambda r: r.get("run_date", ""), reverse=True):
        for entry in run.get("jobs", []):
            if (url_key and _url_key(entry) == url_key) or _title_company_key(entry) == tc_key:
                return run, entry
    return None, None


def describe(result: Dict) -> str:
    signals = result.get("signals") or {}
    tier = result.get("fit_tier")
    if tier == "Reject":
        tier = "Below threshold"
    lines = [f"**{tier} – {result.get('match_score', 0):.1f}**", ""]
    for label, key in [
        ("Role", "role"),
        ("Seniority", "seniority"),
        ("Methods", "methods"),
        ("Leadership", "leadership"),
        ("Work arrangement", "work_arrangement"),
    ]:
        if signals.get(key):
            lines.append(f"- {label}: {signals[key]}")
    return "\n".join(lines)


def main() -> None:
    issue_number = int(os.environ.get("ISSUE_NUMBER", "0"))
    comment_path = os.environ["COMMENT_PATH"]
    job = parse_issue_body(os.environ.get("ISSUE_BODY", ""))
    job["location"] = job.get("location") or "Unknown"

    status, comment = run(job, issue_number)

    with open(comment_path, "w", encoding="utf-8") as f:
        f.write(comment)
    with open(os.environ.get("GITHUB_OUTPUT", os.devnull), "a", encoding="utf-8") as f:
        f.write(f"status={status}\n")
    print(f"[INFO] {status}\n{comment}")


def run(job: Dict[str, str], issue_number: int):
    problem = validate(job)
    if problem:
        return "invalid", problem

    history = json.load(open(HISTORY_PATH, encoding="utf-8")) if os.path.exists(HISTORY_PATH) else {"runs": []}
    existing_run, existing = find_existing(history, job)
    found_by_search = existing is not None and existing.get("source") != "manual"

    # A location with no recognizable country (e.g. plain "Remote") is taken to be in the US.
    if classify_region(job["location"]) == "unknown":
        job["source_country"] = "us"

    result = score_job(job, load_profile(PROFILE_PATH))
    today = datetime.now().strftime("%Y-%m-%d")

    if existing and not found_by_search:
        # Resubmitting (editing the issue) replaces the earlier manual entry.
        existing_run["jobs"] = [j for j in existing_run["jobs"] if j is not existing]
    first_seen = (existing.get("first_seen") or existing_run.get("run_date")) if existing else today

    record = {
        "title": job["title"],
        "company": job["company"],
        "location": job["location"],
        "region": result.get("region"),
        "posted_at": "",
        "match_score": result.get("match_score"),
        "fit_tier": result.get("fit_tier"),
        "first_seen": first_seen,
        "is_new": True,
        "url": job["url"],
        "signals": result.get("signals", {}),
        "source": "manual",
        "issue": issue_number,
    }

    runs = history.setdefault("runs", [])
    today_run = next((r for r in runs if r.get("run_date") == today), None)
    if today_run is None:
        today_run = {"run_date": today, "jobs": []}
        runs.append(today_run)
        runs.sort(key=lambda r: r.get("run_date", ""))
    today_run["jobs"].append(record)
    history["last_updated"] = datetime.now().isoformat()
    save_json(HISTORY_PATH, history)

    seen = load_seen_jobs()
    seen.mark_seen(record, today)
    save_seen_jobs(seen)

    # Adding a job you removed earlier brings it back.
    removed = load_removed()
    if any(same_job(record, entry) for entry in removed):
        save_removed([entry for entry in removed if not same_job(record, entry)])

    if found_by_search:
        old_score = existing.get("match_score") or 0
        return "rescored", (
            f"{describe(result)}\n\n"
            f"The daily search already found this job (last seen {existing_run.get('run_date')}, "
            f"scored {old_score:.1f} from a shorter description). I re-scored it from the description "
            "you pasted and moved it to **Jobs I added** on your dashboard. "
            "It should show up within a few minutes."
        )
    if existing:
        return "updated", f"{describe(result)}\n\nUpdated the job on your dashboard. It should show up within a few minutes."
    return "added", (
        f"{describe(result)}\n\nAdded to **Jobs I added** on your dashboard. "
        "It should show up within a few minutes."
    )


if __name__ == "__main__":
    main()
