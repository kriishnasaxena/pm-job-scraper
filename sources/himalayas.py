"""Himalayas remote jobs open to India, via its free public API (himalayas.app/jobs/api)."""
import time
from datetime import datetime, timezone

import requests

from core.models import Job, clean_text

API = "https://himalayas.app/jobs/api/search"


def to_job(it: dict) -> Job | None:
    where = it.get("locationRestrictions") or []
    if where and "India" not in where:          # remote, but only for other countries
        return None
    pay = ""
    if it.get("minSalary") and it.get("currency") == "INR":
        pay = f"₹{it['minSalary']}-{it.get('maxSalary') or it['minSalary']} per {it.get('salaryPeriod') or 'year'}"
    posted = ""
    if it.get("pubDate"):
        posted = datetime.fromtimestamp(int(it["pubDate"]), timezone.utc).strftime("%Y-%m-%d")
    return Job(company=it.get("companyName", ""), title=it.get("title", ""),
               url=it.get("applicationLink") or it.get("guid", ""), source="Himalayas",
               location="Remote (India)" if where else "Remote", description=clean_text(it.get("description", "")),
               posted_at=posted, stipend=pay, job_type_hint=it.get("employmentType", ""))


def fetch(cfg, ctx):
    sc = cfg["sources"]["himalayas"]
    jobs, errors, seen = [], [], set()
    for term in sc["search_terms"]:
        try:
            r = requests.get(API, params={"q": term, "country": "India"}, timeout=(5, 20),
                             headers={"User-Agent": "pm-job-scraper"})
            r.raise_for_status()
            items = r.json().get("jobs") or []
        except Exception as e:
            errors.append(f"'{term}': {e.__class__.__name__} {str(e)[:80]}")
            continue
        for it in items:
            j = to_job(it)
            if j and j.url not in seen:
                seen.add(j.url)
                jobs.append(j)
        time.sleep(1)
    if errors:
        ctx.setdefault("warnings", []).extend(errors)
        if not jobs:
            raise RuntimeError("; ".join(errors[:2]))
    return jobs
