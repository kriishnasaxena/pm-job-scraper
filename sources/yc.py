"""YC startup jobs (ycombinator.com/jobs).

The listing page embeds every posting as JSON in its data-page attribute,
including location and minimum experience, so no detail pages are fetched.
Most YC roles are US-based, so the location filter does a lot of work here.
"""
import json

from core.models import Job
from core.scrape import get_page

BASE = "https://www.ycombinator.com"


def parse(page) -> list[Job]:
    node = page.css("[data-page]")
    if not node:
        return []
    data = json.loads(node[0].attrib["data-page"])
    out = []
    for p in (data.get("props") or {}).get("jobPostings") or []:
        url = p.get("url") or ""
        out.append(Job(
            company=p.get("companyName") or "",
            title=p.get("title") or "",
            url=BASE + url if url.startswith("/") else url,
            source="YC Startups",
            location=p.get("location") or "",
            experience=p.get("minExperience") or "",
            job_type_hint=p.get("type") or "",
            posted_at=f"{p['createdAt']} ago" if p.get("createdAt") else "",
        ))
    return out


def fetch(cfg, ctx):
    sc = cfg["sources"]["yc"]
    delay = cfg.get("request_delay", 1.5)
    jobs, seen, errors = [], set(), []
    for url in sc["urls"]:
        try:
            found = parse(get_page(url, delay))
        except Exception as e:
            errors.append(f"{url}: {e}")
            continue
        if not found:
            errors.append(f"{url}: 0 listings parsed (site layout may have changed)")
        for j in found:
            if j.url not in seen:
                seen.add(j.url)
                jobs.append(j)
    if errors:
        ctx.setdefault("warnings", []).extend(errors)
        if not jobs:
            raise RuntimeError("; ".join(errors[:2]))
    return jobs
