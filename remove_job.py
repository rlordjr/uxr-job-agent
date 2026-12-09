"""Removes a job from the dashboard, as requested with the dashboard's Change button.

Run by .github/workflows/remove-job.yml. The dashboard opens an issue whose body uses
"### <field>" headings (Title, Company, Job link, Reason, Note). This adds the job to
docs/data/removed_jobs.json and deletes it from docs/data/history.json. The daily run
then leaves it out of the email and the dashboard (it stays in the CSV attachment).
A "Replaced" removal carries the new posting's link as its note; the dashboard sends
that posting through the Add a job form separately.

Writes the reply comment to COMMENT_PATH and sets the step output `status` to
removed or invalid.
"""

from datetime import datetime
import json
import os
import re
from typing import Dict

from removed_jobs import load_removed, same_job, save_removed
from run_daily import HISTORY_PATH, save_json

FIELDS = {"Title": "title", "Company": "company", "Job link": "url", "Reason": "reason", "Note": "note"}
REASONS = {"Not interested", "Job closed", "Other", "Replaced"}


def parse_issue_body(body: str) -> Dict[str, str]:
    values = {}
    for section in re.split(r"^### +", body or "", flags=re.MULTILINE)[1:]:
        label, _, answer = section.partition("\n")
        key = FIELDS.get(label.strip())
        if key:
            answer = answer.strip()
            values[key] = "" if answer == "_No response_" else answer
    return values


def run(job: Dict[str, str], issue_number: int):
    if not job.get("title") or not job.get("company"):
        return "invalid", "I couldn't tell which job to remove: the title or company is missing."
    if job.get("reason") not in REASONS:
        return "invalid", f"Unknown reason: {job.get('reason')!r}. Use one of: {', '.join(sorted(REASONS))}."

    history = json.load(open(HISTORY_PATH, encoding="utf-8")) if os.path.exists(HISTORY_PATH) else {"runs": []}
    dropped = 0
    for run_entry in history.get("runs", []):
        kept = [j for j in run_entry.get("jobs", []) if not same_job(j, job)]
        dropped += len(run_entry.get("jobs", [])) - len(kept)
        run_entry["jobs"] = kept
    save_json(HISTORY_PATH, history)

    removed = [e for e in load_removed() if not same_job(e, job)]
    removed.append({
        "title": job["title"],
        "company": job["company"],
        "url": job.get("url", ""),
        "reason": job["reason"],
        "note": job.get("note", ""),
        "removed_at": datetime.now().strftime("%Y-%m-%d"),
        "issue": issue_number,
    })
    save_removed(removed)

    reason = job["reason"] + (f": {job['note']}" if job.get("note") else "")
    if job["reason"] == "Replaced":
        return "removed", (
            f"Removed **{job['title']}** at **{job['company']}**, replaced by {job.get('note') or 'a new posting'}.\n\n"
            f"Deleted {dropped} dashboard entr{'y' if dropped == 1 else 'ies'}. The new posting is added "
            "once its **Add a job** issue is submitted."
        )
    return "removed", (
        f"Removed **{job['title']}** at **{job['company']}** ({reason}).\n\n"
        f"Deleted {dropped} dashboard entr{'y' if dropped == 1 else 'ies'}. It won't appear on the "
        "dashboard or in the daily email again. To bring it back, submit it with **Add a job**."
    )


def main() -> None:
    status, comment = run(parse_issue_body(os.environ.get("ISSUE_BODY", "")), int(os.environ.get("ISSUE_NUMBER", "0")))
    with open(os.environ["COMMENT_PATH"], "w", encoding="utf-8") as f:
        f.write(comment)
    with open(os.environ.get("GITHUB_OUTPUT", os.devnull), "a", encoding="utf-8") as f:
        f.write(f"status={status}\n")
    print(f"[INFO] {status}\n{comment}")


if __name__ == "__main__":
    main()
