"""Reads a job's details (title, company, location, description) from its posting link.

Used by add_manual_job.py so a job can be added with only its link. Company career
sites are the target: Greenhouse, Lever, Ashby, SmartRecruiters and Workday through their public job
data, and any other site that embeds a schema.org JobPosting in the page (many do, for
Google's job search). Aggregators like LinkedIn and Indeed block automated visits, so
those fail and the job's description has to be pasted instead.
"""

import html
import json
import re
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qs, urlparse

import requests
from bs4 import BeautifulSoup

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36",
    "Accept-Language": "en-US,en;q=0.9",
}
TIMEOUT = 15
BLOCKED_HOSTS = ("linkedin.com", "indeed.com", "glassdoor.com", "ziprecruiter.com", "adzuna.", "metacareers.com")
WORKPLACE_LABELS = {"remote": "Remote", "hybrid": "Hybrid", "telecommute": "Remote"}


class JobPageError(Exception):
    """The posting couldn't be read; the message says why, for the issue reply."""


def fetch_job(url: str) -> Dict[str, str]:
    """Returns title, company, location and description (plain text) for a posting link."""
    host = (urlparse(url).hostname or "").lower()
    if any(blocked in host for blocked in BLOCKED_HOSTS):
        raise JobPageError(f"{host} blocks automated visits")

    for reader in (_greenhouse, _lever, _ashby, _smartrecruiters, _workday):
        try:
            job = reader(url)
        except (requests.RequestException, ValueError, KeyError, TypeError):
            job = None
        if job:
            return _clean(job)

    try:
        response = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
    except requests.RequestException as e:
        raise JobPageError(f"the page couldn't be reached ({type(e).__name__})")
    if response.status_code != 200:
        raise JobPageError(f"the site answered with HTTP {response.status_code}")
    job = _greenhouse_from_page(url, response.text) or _json_ld(response.text)
    if not job:
        raise JobPageError("the page doesn't include the job's details in a form I can read")
    return _clean(job)


# ---- Platform readers. Each returns None when the link isn't theirs. ----

def _greenhouse(url: str) -> Optional[Dict[str, str]]:
    parsed = urlparse(url)
    match = re.match(r"^/([\w-]+)/jobs/(\d+)", parsed.path)
    if not (parsed.hostname or "").endswith("greenhouse.io"):
        return None
    if match:
        return _greenhouse_api(match.group(1), match.group(2))
    query = parse_qs(parsed.query)
    if query.get("for") and query.get("token"):
        return _greenhouse_api(query["for"][0], query["token"][0])
    return None


def _greenhouse_from_page(url: str, page: str) -> Optional[Dict[str, str]]:
    """A company site showing a Greenhouse job (a gh_jid=... link). The board name is
    found in the page, or guessed from the domain (careers.airbnb.com -> airbnb)."""
    job_id = (parse_qs(urlparse(url).query).get("gh_jid") or [""])[0]
    if not job_id.isdigit():
        return None
    boards = re.findall(r"greenhouse\.io/(?:embed/job_board(?:/js)?\?for=|v1/boards/)?([\w-]+)", page)
    host_parts = (urlparse(url).hostname or "").split(".")
    boards += [p for p in host_parts[:-1] if p not in ("www", "careers", "jobs", "job-boards", "boards")]
    for board in dict.fromkeys(b for b in boards if b not in ("embed", "v1", "boards")):
        try:
            job = _greenhouse_api(board, job_id)
        except (requests.RequestException, ValueError, KeyError):
            continue
        if job:
            return job
    return None


def _greenhouse_api(board: str, job_id: str) -> Optional[Dict[str, str]]:
    response = requests.get(f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs/{job_id}", timeout=TIMEOUT)
    if response.status_code != 200:
        return None
    data = response.json()
    company = data.get("company_name")
    if not company:
        company = requests.get(f"https://boards-api.greenhouse.io/v1/boards/{board}", timeout=TIMEOUT).json().get("name")
    workplace = next((str(m.get("value") or "") for m in data.get("metadata") or []
                      if "workplace" in str(m.get("name", "")).lower() or "remote" in str(m.get("name", "")).lower()), "")
    return {
        "title": data.get("title"),
        "company": company or board,
        "location": _with_workplace((data.get("location") or {}).get("name"), workplace),
        "description": html.unescape(data.get("content") or ""),
    }


def _lever(url: str) -> Optional[Dict[str, str]]:
    parsed = urlparse(url)
    match = re.match(r"^/([\w.-]+)/([0-9a-f-]{36})", parsed.path)
    if not (parsed.hostname or "").endswith("lever.co") or not match:
        return None
    site, posting_id = match.groups()
    api = "api.eu.lever.co" if ".eu." in parsed.hostname else "api.lever.co"
    data = requests.get(f"https://{api}/v0/postings/{site}/{posting_id}", timeout=TIMEOUT).json()
    parts = [data.get("openingPlain"), data.get("descriptionBodyPlain") or data.get("descriptionPlain")]
    for section in data.get("lists") or []:
        parts.append(f"{section.get('text', '')}\n{_text(section.get('content', ''))}")
    parts.append(data.get("additionalPlain"))
    # The API has no company name; the page's own JobPosting data does.
    company = None
    try:
        page_job = _json_ld(requests.get(url, headers=HEADERS, timeout=TIMEOUT).text)
        company = page_job and page_job.get("company")
    except requests.RequestException:
        pass
    categories = data.get("categories") or {}
    return {
        "title": data.get("text"),
        "company": company or site,
        "location": _with_workplace(categories.get("location"), data.get("workplaceType")),
        "description": "\n\n".join(p for p in parts if p),
    }


def _ashby(url: str) -> Optional[Dict[str, str]]:
    parsed = urlparse(url)
    match = re.match(r"^/([^/]+)/([0-9a-f-]{36})", parsed.path)
    if not (parsed.hostname or "").endswith("ashbyhq.com") or not match:
        return None
    org, posting_id = match.groups()
    data = requests.get(f"https://api.ashbyhq.com/posting-api/job-board/{org}", timeout=TIMEOUT).json()
    posting = next((j for j in data.get("jobs") or [] if j.get("id") == posting_id), None)
    if not posting:
        return None
    page_job = None
    try:
        page_job = _json_ld(requests.get(url, headers=HEADERS, timeout=TIMEOUT).text)
    except requests.RequestException:
        pass
    workplace = posting.get("workplaceType") or ("Remote" if posting.get("isRemote") else "")
    return {
        "title": posting.get("title"),
        "company": (page_job or {}).get("company") or org,
        "location": _with_workplace(posting.get("location"), workplace),
        "description": posting.get("descriptionPlain") or posting.get("descriptionHtml") or "",
    }


def _smartrecruiters(url: str) -> Optional[Dict[str, str]]:
    """https://jobs.smartrecruiters.com/<Company>/<id>-<slug>"""
    parsed = urlparse(url)
    match = re.match(r"^/([^/]+)/(\d+)", parsed.path)
    if not (parsed.hostname or "").endswith("smartrecruiters.com") or not match:
        return None
    company_id, posting_id = match.groups()
    response = requests.get(f"https://api.smartrecruiters.com/v1/companies/{company_id}/postings/{posting_id}", timeout=TIMEOUT)
    if response.status_code != 200:
        return None
    data = response.json()
    place = data.get("location") or {}
    location = place.get("fullLocation") or ", ".join(p for p in (place.get("city"), place.get("region"), place.get("country")) if p)
    workplace = "remote" if place.get("remote") else ("hybrid" if place.get("hybrid") else "")
    sections = ((data.get("jobAd") or {}).get("sections") or {})
    parts = [f"{(sections.get(k) or {}).get('title', '')}\n{(sections.get(k) or {}).get('text', '')}"
             for k in ("companyDescription", "jobDescription", "qualifications", "additionalInformation")]
    return {
        "title": data.get("name"),
        "company": (data.get("company") or {}).get("name") or company_id,
        "location": _with_workplace(location, workplace),
        "description": "<br>".join(parts),
    }


def _workday(url: str) -> Optional[Dict[str, str]]:
    """https://<tenant>.wd5.myworkdayjobs.com/en-US/<site>/job/<location>/<title_id>"""
    parsed = urlparse(url)
    host = parsed.hostname or ""
    if not host.endswith("myworkdayjobs.com"):
        return None
    tenant = host.split(".")[0]
    match = re.match(r"^/(?:[a-z]{2}-[A-Z]{2}/)?([^/]+)/(job/.+)$", parsed.path)
    if not match:
        return None
    site, job_path = match.groups()
    response = requests.get(f"https://{host}/wday/cxs/{tenant}/{site}/{job_path}", headers=HEADERS, timeout=TIMEOUT)
    if response.status_code != 200:
        return None
    data = response.json()
    info = data["jobPostingInfo"]
    # Workday's organization names often carry an internal code: "2100 NVIDIA USA".
    company = re.sub(r"^\d+\s+", "", ((data.get("hiringOrganization") or {}).get("name") or "").strip())
    return {
        "title": info.get("title"),
        "company": company or tenant,
        "location": info.get("location"),
        "description": info.get("jobDescription") or "",
    }


# ---- Any other site: schema.org JobPosting embedded as JSON-LD. ----

def _json_ld(page: str) -> Optional[Dict[str, str]]:
    soup = BeautifulSoup(page, "html.parser")
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string or "", strict=False)
        except ValueError:
            continue
        posting = _find_job_posting(data)
        if posting:
            org = posting.get("hiringOrganization") or {}
            remote = str(posting.get("jobLocationType") or "").upper() == "TELECOMMUTE"
            return {
                "title": posting.get("title"),
                "company": org.get("name") if isinstance(org, dict) else str(org),
                "location": _with_workplace(_ld_location(posting), "remote" if remote else ""),
                "description": posting.get("description") or "",
            }
    return None


def _find_job_posting(data: Any) -> Optional[Dict[str, Any]]:
    if isinstance(data, list):
        return next((p for p in map(_find_job_posting, data) if p), None)
    if not isinstance(data, dict):
        return None
    kind = data.get("@type")
    if kind == "JobPosting" or (isinstance(kind, list) and "JobPosting" in kind):
        return data
    return _find_job_posting(data.get("@graph") or [])


def _ld_location(posting: Dict[str, Any]) -> str:
    places = posting.get("jobLocation") or []
    if isinstance(places, dict):
        places = [places]
    names: List[str] = []
    for place in places:
        address = (place or {}).get("address") or {}
        if isinstance(address, str):
            names.append(address)
            continue
        country = address.get("addressCountry")
        if isinstance(country, dict):
            country = country.get("name")
        parts = [address.get("addressLocality"), address.get("addressRegion"), country]
        name = ", ".join(str(p) for p in parts if p)
        if name and name not in names:
            names.append(name)
    return "; ".join(names[:3])


# ---- Helpers ----

def _with_workplace(location: Optional[str], workplace: Optional[str]) -> str:
    """Adds Remote/Hybrid to the location, where the scorer looks for it."""
    location = (location or "").strip()
    label = WORKPLACE_LABELS.get(str(workplace or "").strip().lower())
    if label and label.lower() not in location.lower():
        return f"{location} ({label})" if location else label
    return location


def _text(value: str) -> str:
    """Plain text from HTML, keeping paragraph and list breaks."""
    soup = BeautifulSoup(html.unescape(value or ""), "html.parser")
    for br in soup.find_all("br"):
        br.replace_with("\n")
    text = soup.get_text("\n")
    text = re.sub(r"[ \t\xa0]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()


def _clean(job: Dict[str, Any]) -> Dict[str, str]:
    return {
        "title": re.sub(r"\s+", " ", str(job.get("title") or "")).strip(),
        "company": re.sub(r"\s+", " ", str(job.get("company") or "")).strip(),
        "location": re.sub(r"\s+", " ", str(job.get("location") or "")).strip(),
        "description": _text(str(job.get("description") or "")),
    }
