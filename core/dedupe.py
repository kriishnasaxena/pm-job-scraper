"""IDs used to recognise a job we've already put in the sheet."""
import hashlib
import re
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode

# Query params that change between visits but don't change the job
_TRACKING = {"utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
             "ref", "refid", "trk", "trackingid", "src", "source", "gh_src", "lever-source"}


_ID_PATTERNS = [
    (r"linkedin\.com/jobs/view/(?:[^/]*?-)?(\d+)", "linkedin"),
    (r"linkedin\.com/(?:posts/[^?#]*?activity-|feed/update/urn:li:(?:activity|share|ugcPost):)(\d+)", "linkedin-post"),
    (r"(?:twitter|x)\.com/[^/]+/status(?:es)?/(\d+)", "x"),
    (r"reddit\.com/r/[^/]+/comments/([a-z0-9]+)", "reddit"),
]

# Trailing bits that don't change the role: "Product Intern - Bangalore", "(Remote)", "2026"
_TITLE_NOISE = re.compile(
    r"\([^)]*\)|\[[^\]]*\]|\b20\d\d\b|\b\d+\s*months?\b"
    r"|\s[-–|,]\s*(?:remote|hybrid|on-?site|wfh|work from home|india|bengaluru|bangalore|mumbai|pune|"
    r"hyderabad|chennai|delhi|new delhi|ncr|gurugram|gurgaon|noida|kolkata|ahmedabad|jaipur)\b.*$", re.I)


def normalize_url(url: str) -> str:
    if not url:
        return ""
    p = urlsplit(url.strip())
    q = [(k, v) for k, v in parse_qsl(p.query) if k.lower() not in _TRACKING]
    path = p.path.rstrip("/")
    # Same job or post under different URLs: keep only the numeric id
    for pat, tag in _ID_PATTERNS:
        m = re.search(pat, url)
        if m:
            return f"{tag}:{m.group(1)}"
    return urlunsplit((p.scheme.lower(), p.netloc.lower().removeprefix("www."), path, urlencode(q), ""))


def job_id(url: str) -> str:
    return hashlib.sha1(normalize_url(url).encode()).hexdigest()[:16]


def dup_key(company: str, title: str) -> str:
    """Catches the same role posted on several sites (e.g. LinkedIn + Naukri)."""
    def n(s):
        s = (s or "").lower()
        s = re.sub(r"\b(pvt|private|ltd|limited|inc|llp|technologies|technology|labs|india)\b", " ", s)
        return re.sub(r"[^a-z0-9]+", "", s)
    t = _TITLE_NOISE.sub(" ", title or "")
    t = re.sub(r"\binternship\b", "intern", t, flags=re.I)
    return f"{n(company)}|{n(t)}"
