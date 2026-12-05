"""Decides which jobs are fresher PM / growth roles and labels them."""
import re

from .models import Job

_YEARS_RE = re.compile(
    r"(\d{1,2})\s*(?:\+|-|–|—|to)?\s*(\d{1,2})?\s*\+?\s*(?:years?|yrs?)",
    re.I,
)
_FRESHER_RE = re.compile(
    r"\bfreshers?\b|\b0\s*(?:-|–|to)\s*[12]\s*(?:years?|yrs?)|\b0\s*\+?\s*(?:years?|yrs?)|entry[- ]level|"
    r"new grads?\b|recent grad|graduates? (?:welcome|can apply)|no (?:prior )?experience (?:required|needed)|"
    r"final[- ]year|\b20\d\d (?:batch|graduates|pass[- ]?outs?)\b|campus hir", re.I)
# Titles that are fresher roles by definition ("associate"/"junior"/"APM" often want 1-3 yrs, so they don't count)
_ENTRY_TITLE_RE = re.compile(r"\b(?:trainee|graduate|fresher|entry[- ]level|intern(?:ship)?)\b", re.I)
_INTERN_RE = re.compile(r"\bintern(ship)?s?\b|\btrainee\b|\bapprentice", re.I)
_PPO_RE = re.compile(r"\bppo\b|pre[- ]placement offer", re.I)


def _norm(s: str) -> str:
    return " " + re.sub(r"[^a-z0-9&'’+.]+", " ", (s or "").lower()).strip() + " "


def _has_any(text: str, phrases) -> bool:
    t = _norm(text)
    return any(_norm(p) in t for p in phrases)


def categorize(title: str, cfg: dict) -> str:
    for cat, phrases in cfg["categories"].items():
        if _has_any(title, phrases):
            return cat
    return ""


def year_range(exp: str) -> tuple[int | None, int | None]:
    """Experience fields like '3-8 Yrs', '0-1 years', '2+ years' -> (min, max). No context needed."""
    m = re.search(r"(\d{1,2})\s*(?:\+|-|–|to)?\s*(\d{1,2})?\s*\+?\s*(?:years?|yrs?)", exp or "", re.I)
    if not m:
        return None, None
    return int(m.group(1)), int(m.group(2)) if m.group(2) else None


def years_from_field(exp: str) -> int | None:
    return year_range(exp)[0]


def min_years_required(text: str) -> int | None:
    """Smallest 'N years' requirement mentioned near experience wording."""
    if not text:
        return None
    best = None
    for m in _YEARS_RE.finditer(text):
        # look at a small window around the match for experience context
        window = text[max(0, m.start() - 60): m.end() + 40].lower()
        if not any(w in window for w in ("experience", "exp", "work", "industry", "relevant")):
            continue
        n = int(m.group(1))
        if n > 25:
            continue
        best = n if best is None else min(best, n)
    return best


def job_type(job: Job) -> str:
    trusted_hint = job.source in ("Internshala", "Lever", "Ashby", "Unstop") and _INTERN_RE.search(job.job_type_hint or "")
    is_intern = bool(_INTERN_RE.search(job.title or "")) or bool(trusted_hint)
    if is_intern and _PPO_RE.search(f"{job.title} {job.description}"):
        return "Intern + PPO"
    if is_intern:
        return "Intern"
    return "Full-time (Entry)"


def posted_date(text: str):
    """Best-effort posting date from ISO dates or phrases like '3 days ago'. None if unknown."""
    from datetime import date, datetime, timedelta
    if not text:
        return None
    t = str(text).strip().lower()
    m = re.match(r"(\d{4}-\d{2}-\d{2})", t)
    if m:
        try:
            return datetime.strptime(m.group(1), "%Y-%m-%d").date()
        except ValueError:
            return None
    today = date.today()
    if any(w in t for w in ("just now", "today", "hour", "minute", "few")):
        return today
    if "yesterday" in t:
        return today - timedelta(days=1)
    m = re.search(r"(\d+|a|an)\+?\s*(day|week|month|year)s?\s*ago", t)
    if m:
        n = 1 if m.group(1) in ("a", "an") else int(m.group(1))
        days = {"day": 1, "week": 7, "month": 30, "year": 365}[m.group(2)] * n
        return today - timedelta(days=days)
    return None


_REMOTE = ("remote", "anywhere", "work from home")
_FOREIGN_RE = re.compile(r"\b(US|USA|United States|UK|GB|Canada|EU|Europe|Singapore|UAE)\b")


def location_ok(location: str, cfg: dict) -> bool:
    if not location or not location.strip():
        return True
    if _has_any(location, [l for l in cfg["allowed_locations"] if l not in _REMOTE]):
        return True
    # "Remote (US)" is not remote for us
    return _has_any(location, _REMOTE) and not _FOREIGN_RE.search(location)


def evaluate(job: Job, cfg: dict) -> tuple[bool, str]:
    """Returns (keep, reason). Fills job.category / job.job_type when kept."""
    title = job.title or ""
    if not title.strip():
        return False, "no title"
    if _has_any(title, cfg["exclude_titles"]):
        return False, "excluded title"
    if _has_any(title, cfg["exclude_seniority"]):
        return False, "senior"
    cat = categorize(title, cfg)
    if not cat:
        return False, "not a target role"
    if not location_ok(job.location, cfg):
        return False, "location"

    max_age = cfg.get("max_age_days")
    if max_age:
        from datetime import date
        d = posted_date(job.posted_at)
        if d is not None and (date.today() - d).days > max_age:
            return False, f"posted more than {max_age} days ago"

    jt = job_type(job)
    exp_text = f"{job.experience} {job.description}"
    yrs, top = year_range(job.experience)
    if yrs is None:
        yrs = min_years_required(job.description)
    # full-time must be open to 0 years; interns may ask for a little
    limit = cfg.get("max_min_years", 0) if jt == "Full-time (Entry)" else 1
    if yrs is not None and yrs > limit:
        return False, f"needs {yrs}+ yrs"
    if top is not None and top > cfg.get("max_max_years", 3):
        return False, f"range goes up to {top} yrs"

    # Full-time roles must show they're meant for freshers: fresher wording,
    # an entry-level title, a known low experience number, or a fresher-only site.
    if jt == "Full-time (Entry)" and cfg.get("require_fresher_signal", True) and not (
            _FRESHER_RE.search(exp_text) or _ENTRY_TITLE_RE.search(title) or yrs is not None
            or job.source in cfg.get("fresher_sources", [])):
        return False, "no fresher signal"

    job.category = cat
    job.job_type = jt
    if not job.experience and yrs is not None:
        job.experience = f"{yrs}+ yrs"
    return True, "ok"
