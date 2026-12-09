"""Scores a job submitted through the "Add a job" GitHub issue form and records it.

Run by .github/workflows/add-job.yml. Reads the issue body from the ISSUE_BODY
environment variable, scores the job with the same scorer as the daily run, adds it
to today's entry in docs/data/history.json (so First Seen / Last Seen are the
submission date) and marks it seen in data/seen_jobs.json.

Only the job link is required: missing details (title, company, location, description)
are read from the posting page with job_page.py. If the page can't be read, the reply
asks for the description to be pasted into the issue, and editing the issue runs this
again.

An issue from the dashboard's Replace button also names the job being replaced
("Replaces job/company/link"). Once the new job is added, the old one is removed from
the dashboard, as if removed with the reason "Replaced".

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
from job_page import JobPageError, fetch_job
from removed_jobs import load_removed, same_job, save_removed
from scorer import classify_region, load_profile, score_job

# Issue form field labels, as defined in .github/ISSUE_TEMPLATE/add-job.yml.
FIELDS = {
    "Job link": "url",
    "Title": "title",
    "Company": "company",
    "Location": "location",
    "Description": "description",
    "Replaces job": "replaces_title",
    "Replaces company": "replaces_company",
    "Replaces link": "replaces_url",
}
REQUIRED = ["url", "title", "company", "description"]
DETAIL_FIELDS = ["title", "company", "location", "description"]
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


def fill_from_page(job: Dict[str, str]) -> Optional[str]:
    """Fills in details missing from the issue by reading the posting. Details typed into
    the issue win. Returns why the page couldn't be read, if it was needed and failed."""
    description = job.get("description", "")
    if job.get("title") and job.get("company") and len(description) >= MIN_DESCRIPTION_CHARS:
        return None
    if not re.match(r"^https?://", job.get("url", "")):
        return None
    try:
        page = fetch_job(job["url"])
    except JobPageError as e:
        return str(e)
    for key in DETAIL_FIELDS:
        if not job.get(key) or (key == "description" and len(job[key]) < len(page[key])):
            job[key] = page[key] or job.get(key, "")
    return None


def validate(job: Dict[str, str], page_problem: Optional[str] = None) -> Optional[str]:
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
    intro = "I couldn't score this job yet"
    if page_problem:
        intro = f"I couldn't read the job's details from its link ({page_problem}), so I couldn't score it yet"
    return (
        f"{intro}:\n\n" + "\n".join(problems) + "\n\nEdit this issue and paste the missing details under their "
        "headings (replace any _No response_), and I'll try again."
    )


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

    status, comment = run(job, issue_number)

    with open(comment_path, "w", encoding="utf-8") as f:
        f.write(comment)
    with open(os.environ.get("GITHUB_OUTPUT", os.devnull), "a", encoding="utf-8") as f:
        f.write(f"status={status}\n")
    print(f"[INFO] {status}\n{comment}")


def replaced_job(job: Dict[str, str]) -> Optional[Dict[str, str]]:
    old = {"title": job.get("replaces_title", ""), "company": job.get("replaces_company", ""), "url": job.get("replaces_url", "")}
    return old if old["url"] or (old["title"] and old["company"]) else None


def run(job: Dict[str, str], issue_number: int):
    problem = validate(job, fill_from_page(job))
    if problem:
        return "invalid", problem
    job["location"] = job.get("location") or "Unknown"
    old = replaced_job(job)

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
    # A replaced job is a different posting (e.g. an aggregator's copy): take it off the dashboard.
    # If it has the same title and company, the new entry already takes its place.
    drop_old = old is not None and not same_job(old, record)
    if drop_old:
        for run_entry in runs:
            run_entry["jobs"] = [j for j in run_entry.get("jobs", []) if not same_job(j, old)]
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
        removed = [entry for entry in removed if not same_job(record, entry)]
        save_removed(removed)
    if drop_old:
        removed = [entry for entry in removed if not same_job(entry, old)]
        removed.append({
            "title": old["title"],
            "company": old["company"],
            "url": old["url"],
            "reason": "Replaced",
            "note": record["url"],
            "removed_at": today,
            "issue": issue_number,
        })
        save_removed(removed)

    status, comment = reply(result, record, existing_run, existing, found_by_search)
    if old:
        old_name = f"**{old['title'] or 'the old job'}**" + (f" at **{old['company']}**" if old["company"] else "")
        comment += f"\n\nThis replaces {old_name}, which is now off your dashboard."
    return status, comment


def reply(result: Dict, record: Dict, existing_run: Optional[Dict], existing: Optional[Dict], found_by_search: bool):
    found = f"**{record['title']}** at **{record['company']}** ({record['location']})"
    if found_by_search:
        old_score = existing.get("match_score") or 0
        return "rescored", (
            f"{found}\n\n{describe(result)}\n\n"
            f"The daily search already found this job (last seen {existing_run.get('run_date')}, "
            f"scored {old_score:.1f} from a shorter description). I re-scored it from the full description "
            "and moved it to **Jobs I added** on your dashboard. "
            "It should show up within a few minutes."
        )
    if existing:
        return "updated", f"{found}\n\n{describe(result)}\n\nUpdated the job on your dashboard. It should show up within a few minutes."
    return "added", (
        f"{found}\n\n{describe(result)}\n\nAdded to **Jobs I added** on your dashboard. "
        "It should show up within a few minutes."
    )


if __name__ == "__main__":
    main()
