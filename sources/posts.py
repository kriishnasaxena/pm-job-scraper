"""Hiring posts from LinkedIn feed posts, X (Twitter) and Reddit, plus career-portal
pages (Keka, Darwinbox, ...) and openings that ask you to email HR.

None of these can be read without logging in, so we search Google for
recent public posts through Serper (serper.dev, free key, env SERPER_API_KEY).
Each hit becomes a Job only if it reads like a hiring post for a target role
in India. Many posts have no apply link, so we also pull out how to apply
(email, "DM me", "comment below", a form link).
"""
import os
import re
import time

import requests

from core.models import Job, clean_text

SERPER_URL = "https://google.serper.dev/search"
SITES = {
    "linkedin": ("site:linkedin.com/posts", "LinkedIn post"),
    "x": ("(site:x.com OR site:twitter.com)", "X post"),
    "reddit": ("site:reddit.com", "Reddit post"),
    # career portals Indian startups use, and job boards we have no API for.
    # These skip the hiring words: Google ignores everything past 32 words.
    "portals": ("(site:keka.com OR site:darwinbox.in OR site:zohorecruit.in OR site:freshteam.com "
                "OR site:turbohire.co)", "Career portal"),
    "boards": ("(site:iimjobs.com OR site:hirist.com OR site:foundit.in OR site:workable.com "
               "OR site:recruitee.com)", "Job board"),
    # company career pages; each company found here is added to the Companies tab
    "ats": ("(site:boards.greenhouse.io OR site:job-boards.greenhouse.io OR site:jobs.lever.co "
            "OR site:jobs.ashbyhq.com OR site:myworkdayjobs.com)", "Career page"),   # Workday: big consulting/finance firms
    # any page asking you to mail HR
    "email": ('("send your resume to" OR "share your cv at" OR "mail your resume" OR "email your cv")', "Email opening"),
}
PORTAL_HOSTS = ("keka.com", "darwinbox.in", "zohorecruit.in", "freshteam.com", "turbohire.co",
                "workable.com", "recruitee.com", "iimjobs.com", "hirist.com", "foundit.in",
                "greenhouse.io", "lever.co", "ashbyhq.com", "myworkdayjobs.com")
_NO_HIRING_WORDS = ("portals", "boards", "email", "ats")
HIRING_WORDS = '("hiring" OR "looking for" OR "applications open" OR "opening" OR "apply")'

_HIRING_RE = re.compile(
    r"\bhiring\b|looking for|we'?re looking|applications? (?:are )?open|opening|vacanc|"
    r"\bapply\b|send (?:your |me your )?(?:cv|resume)|share (?:your )?(?:cv|resume)|\bdm\b|join (?:us|our team)", re.I)
# "Excited to share that I joined Acme as a Product Intern" is not a job
_SELF_RE = re.compile(
    r"(?:excited|happy|thrilled|delighted|pleased) to (?:share|announce)|i(?:'ve| have)? (?:joined|accepted|started)|"
    r"my (?:first|new) (?:day|role|job)|#opentowork|looking for (?:a |an )?(?:new )?(?:role|opportunit|job)", re.I)
_URL_RE = re.compile(r"https?://[^\s<>\"')\]]+")
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_HOW_RE = re.compile(
    r"\b(dm|inbox|comment|send|share|e-?mail|mail|apply|fill|form|reach out|drop|message|whatsapp|link in)\b", re.I)
_COMPANY_RE = re.compile(
    r"(?:\bat|@|\bjoin|\bhiring for)\s+([A-Z][\w&.\-]*(?:\s+[A-Z][\w&.\-]*){0,2})")
_IS_HIRING_RE = re.compile(r"((?:[A-Z][\w.\-]*|&)(?:[ \t]+(?:[A-Z][\w.\-]*|&)){0,7})[ \t]+(?:is|are)[ \t]+(?:now[ \t]+)?hiring")
# hosts whose hits are never a job page we can use
_SKIP_HOSTS = ("google.com", "instagram.com", "youtube.com", "facebook.com", "tiktok.com")
_OWN_HOSTS = ("linkedin.com", "x.com", "twitter.com", "reddit.com", "redd.it", "t.co")


_ROLE_TAIL = ("intern", "internship", "associate", "analyst", "manager", "role", "trainee")


def find_role(text: str, cfg: dict) -> tuple[str, str]:
    """(matched role phrase, a clean title like 'Product Analyst Intern') or ('', '')."""
    import string
    low = text.lower()
    for phrases in cfg["categories"].values():
        for p in phrases:
            m = re.search(r"(?<![a-z])" + re.escape(p.lower()) + r"(?![a-z])", low)
            if m:
                role = text[m.start():m.end()]
                nxt = re.match(r"\W*(\w+)", text[m.end():])
                if nxt and nxt.group(1).lower() in _ROLE_TAIL:
                    role_title = f"{role} {nxt.group(1)}"
                else:
                    role_title = role
                return role, string.capwords(role_title) if role_title.islower() else role_title
    return "", ""


def find_location(text: str, cfg: dict) -> str:
    for loc in cfg["allowed_locations"]:
        if re.search(r"(?<![a-z])" + re.escape(loc.lower()) + r"(?![a-z])", text.lower()):
            return loc.title()
    return ""


def how_to_apply(text: str) -> tuple[str, str]:
    """(external apply link, human instructions). Either can be ''."""
    links = [u.rstrip(".,;:!") for u in _URL_RE.findall(text) if not u.endswith(("…", "..."))]
    link = next((u for u in links if not any(h in u.split("/")[2] for h in _OWN_HOSTS)
                 or "lnkd.in" in u), "")
    bits = []
    emails = sorted(set(e.rstrip(".") for e in _EMAIL_RE.findall(text)))
    if emails:
        bits.append("Email: " + ", ".join(emails))
    for sent in re.split(r"(?<=[.!?])\s+|\n+", text):
        sent = sent.strip()
        if _HOW_RE.search(sent) and 8 < len(sent) < 220 and not _URL_RE.fullmatch(sent):
            bits.append(sent)
        if len(bits) >= 3:
            break
    return link, " · ".join(dict.fromkeys(bits))[:400]


def hr_emails(text: str) -> str:
    """'Email: hr@acme.com' when a job description asks you to mail your CV, else ''."""
    found = []
    for m in _EMAIL_RE.finditer(text or ""):
        near = text[max(0, m.start() - 80): m.end() + 40].lower()
        e = m.group(0).rstrip(".")
        if re.search(r"resume|\bcv\b|apply|send|share|mail|reach", near) and not re.search(r"no-?reply|privacy|example", e):
            found.append(e)
    return "Email: " + ", ".join(dict.fromkeys(found)) if found else ""


def author(hit_title: str, url: str) -> str:
    m = re.match(r"(.{2,60}?) on (?:LinkedIn|X|Twitter)\b", hit_title)
    if m:
        return m.group(1).strip()
    m = re.search(r"reddit\.com/(r/[^/]+)", url)
    return m.group(1) if m else ""


def to_job(hit: dict, label: str, cfg: dict) -> Job | None:
    """Turn one search hit (title, link, snippet, date, optional text) into a Job, or None."""
    text = clean_text(f"{hit.get('title', '')}\n{hit.get('text') or hit.get('snippet', '')}")
    host = hit.get("link", "").split("/")[2] if hit.get("link", "").count("/") >= 2 else ""
    if not host or any(host.endswith(h) for h in _SKIP_HOSTS):   # redirects, reels, videos
        return None
    portal = next((h for h in PORTAL_HOSTS if host.endswith(h)), "")
    # a job page on a career portal is an opening by definition; posts must read like one
    if not portal and (not _HIRING_RE.search(text) or _SELF_RE.search(text)):
        return None
    role, title = find_role(text, cfg)
    location = find_location(text, cfg)
    if not role or not location:          # posts rarely have a location field: require India in the text
        return None
    link, how = how_to_apply(text)
    m = next((x for x in _IS_HIRING_RE.finditer(text)
              if x.group(1).split()[0].lower() not in ("we", "i", "our", "they", "who", "team", "hey", "hi")),
             None) or _COMPANY_RE.search(text)
    poster = hit.get("author") or author(hit.get("title", ""), hit.get("link", ""))
    company = m.group(1).strip(" &") if m else (f"Post by {poster}" if poster else "")
    from sources.ats_apis import ats_slug, company_from_slug
    if ats_slug(hit["link"]):                                       # jobs.lever.co/acme -> Acme
        company = company_from_slug(ats_slug(hit["link"])[1])
    elif portal and host != portal and not host.startswith("www."):   # acme.keka.com -> Acme
        company = host.split(".")[0].replace("-", " ").title()
    return Job(company=company, title=title, url=hit["link"], source=label, location=location,
               description=text, posted_at=hit.get("date", ""), apply_link=link,
               how_to_apply=how or ("" if portal else "See the post"), extra={"role": role})


def _search(q: str, key: str, sc: dict) -> list[dict]:
    r = requests.post(SERPER_URL, headers={"X-API-KEY": key},
                      json={"q": q, "gl": "in", "num": 10, "tbs": sc.get("time_filter", "qdr:d")}, timeout=25)
    r.raise_for_status()
    return r.json().get("organic", [])


def _linkedin_text(url: str, cfg: dict) -> tuple[str, str]:
    """Public LinkedIn post pages carry the post text in og:description and
    '... | Author Name' in og:title (no login)."""
    from core.scrape import get_page
    page = get_page(url, cfg.get("request_delay", 1.5))
    meta = lambda p: (page.css(f"meta[property='{p}']") or [None])[0]
    desc, title = meta("og:description"), meta("og:title")
    who = title.attrib.get("content", "").rsplit("|", 1)[-1].strip() if title is not None and "|" in title.attrib.get("content", "") else ""
    return (desc.attrib.get("content", "") if desc is not None else ""), who


def fetch(cfg, ctx):
    sc = cfg["sources"]["posts"]
    key = os.environ.get("SERPER_API_KEY")
    if not key:
        raise RuntimeError("SERPER_API_KEY not set (free key at serper.dev)")
    # GitHub starts scheduled runs at uneven times, so gate on the last run, not the clock hour.
    every = sc.get("every_hours", 1)
    stamp = "state/posts_last_run"
    if not ctx.get("forced") and os.path.exists(stamp) and time.time() - os.path.getmtime(stamp) < every * 3600 - 600:
        ctx.setdefault("warnings", []).append(f"skipped: ran less than {every}h ago")
        return []
    os.makedirs("state", exist_ok=True)
    open(stamp, "w").close()

    terms = [f'"{t}"' for t in sc["role_terms"]]
    chunks = [terms[i:i + 4] for i in range(0, len(terms), 4)]   # keeps queries under Google's 32 words
    jobs, errors, seen, pages = [], [], set(), 0
    for site in sc["sites"]:
        prefix, label = SITES[site]
        for chunk in chunks:
            hiring = "" if site in _NO_HIRING_WORDS else HIRING_WORDS + " "
            q = f"{prefix} {hiring}({' OR '.join(chunk)})"
            try:
                hits = _search(q, key, sc)
            except Exception as e:
                errors.append(f"{site}: {str(e)[:120]}")
                continue
            for h in hits:
                if not h.get("link") or h["link"] in seen:
                    continue
                seen.add(h["link"])
                # snippets are cut short; read the full public post for apply details
                if site == "linkedin" and "/posts/" in h["link"] and pages < sc.get("max_post_pages", 15):
                    pages += 1
                    try:
                        text, who = _linkedin_text(h["link"], cfg)
                        h["text"], h["author"] = text or None, who
                    except Exception as e:
                        errors.append(f"post page: {str(e)[:80]}")
                job = to_job(h, label, cfg)
                if job:
                    jobs.append(job)
    if errors:
        ctx.setdefault("warnings", []).extend(errors[:10])
        if not jobs and len(errors) >= len(sc["sites"]) * len(chunks):
            raise RuntimeError("; ".join(errors[:3]))
    return jobs
