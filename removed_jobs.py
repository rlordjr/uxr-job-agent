"""The list of jobs removed from the dashboard with its Remove button.

Kept in docs/data/removed_jobs.json so the dashboard can read it too. A job matches
an entry by URL or by title+company (the same rules as data/seen_jobs.json).
"""

import json
import os
from typing import Any, Dict, List

REMOVED_PATH = os.path.join(os.path.dirname(__file__), "docs", "data", "removed_jobs.json")


def _norm(value: Any) -> str:
    return (value or "").strip().lower()


def url_key(job: Dict[str, Any]) -> str:
    return _norm(job.get("url"))


def title_company_key(job: Dict[str, Any]) -> str:
    return f"{_norm(job.get('title'))}|{_norm(job.get('company'))}"


def same_job(a: Dict[str, Any], b: Dict[str, Any]) -> bool:
    return bool(url_key(a) and url_key(a) == url_key(b)) or title_company_key(a) == title_company_key(b)


def load_removed() -> List[Dict[str, Any]]:
    if not os.path.exists(REMOVED_PATH):
        return []
    with open(REMOVED_PATH, "r", encoding="utf-8") as f:
        return json.load(f).get("jobs", [])


def save_removed(entries: List[Dict[str, Any]]) -> None:
    os.makedirs(os.path.dirname(REMOVED_PATH), exist_ok=True)
    with open(REMOVED_PATH, "w", encoding="utf-8") as f:
        json.dump({"jobs": entries}, f, indent=2, ensure_ascii=False)


def is_removed(job: Dict[str, Any], removed: List[Dict[str, Any]]) -> bool:
    return any(same_job(job, entry) for entry in removed)
