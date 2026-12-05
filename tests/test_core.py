import os
import sys

import yaml

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
from core.dedupe import dup_key, job_id, normalize_url  # noqa: E402
from core.filters import categorize, evaluate, min_years_required  # noqa: E402
from core.models import Job  # noqa: E402

CFG = yaml.safe_load(open(os.path.join(os.path.dirname(__file__), "..", "config.yaml")))


def J(title, loc="Bengaluru", desc="", **kw):
    return Job(company="Acme", title=title, url="https://x.com/1", source="t", location=loc, description=desc, **kw)


def keep(job):
    return evaluate(job, CFG)[0]


def test_keeps_target_roles():
    for t in ["Product Intern", "Associate Product Manager", "APM - Payments", "Junior Product Analyst",
              "Growth Intern", "Growth Marketing Associate", "Founder's Office Intern",
              "Business Analyst Intern", "Product Management Intern (6 months)"]:
        assert keep(J(t, experience="0-1 Yrs")), t


def test_drops_senior_and_sales():
    for t in ["Senior Product Manager", "Lead Product Analyst", "Group Product Manager",
              "Director, Growth", "Inside Sales Executive - Growth", "Software Engineer Intern",
              "Business Development Executive"]:
        assert not keep(J(t)), t


def test_experience_filter():
    assert not keep(J("Product Analyst", desc="We need 3-5 years of experience in analytics"))
    assert keep(J("Product Analyst", desc="0-2 years of experience preferred"))
    assert keep(J("Product Analyst", desc="Founded 10 years ago. Freshers welcome"))
    assert min_years_required("Minimum 4+ yrs of relevant experience") == 4


def test_plain_pm_needs_entry_signal():
    assert not keep(J("Product Manager", desc="Own the roadmap."))
    assert keep(J("Product Manager", desc="Entry-level role, freshers welcome."))


def test_location():
    assert keep(J("Product Intern", loc="Remote"))
    assert keep(J("Product Intern", loc=""))
    assert not keep(J("Product Intern", loc="San Francisco, CA"))
    assert not keep(J("Product Intern", loc="Remote (San Francisco, CA, US; New York, NY, US)"))
    assert keep(J("Product Intern", loc="Remote (IN)"))
    assert keep(J("Product Intern", loc="Remote (US) / Bengaluru, KA, IN"))


def test_types():
    j = J("Product Intern", desc="Stipend + PPO for top performers"); keep(j)
    assert j.job_type == "Intern + PPO" and j.category == "Product"
    j = J("Growth Analyst", desc="0-1 years"); keep(j)
    assert j.job_type == "Full-time (Entry)" and j.category == "Growth"


def test_dedupe():
    a = "https://www.linkedin.com/jobs/view/product-intern-at-acme-4012345678?trk=abc&refId=x"
    b = "https://in.linkedin.com/jobs/view/4012345678/"
    assert normalize_url(a) == normalize_url(b)
    assert job_id("https://jobs.lever.co/acme/123?lever-source=x") == job_id("https://jobs.lever.co/acme/123/")
    assert dup_key("Acme Technologies Pvt Ltd", "Product Intern") == dup_key("ACME", "Product  Intern")


def test_internshala_parsing(monkeypatch, tmp_path):
    import core.scrape as scrape
    from scrapling.parser import Selector
    import sources.internshala as ish

    html = """<div class='container'>
      <div class='individual_internship' internshipid='1' data-href='/internship/detail/product-management-internship-in-bangalore-at-acme-labs1712345'>
        <h3 class='job-internship-name'><a href='/internship/detail/product-management-internship-in-bangalore-at-acme-labs1712345'>Product Management</a></h3>
        <p class='company-name'>Acme Labs</p><div class='locations'><a>Bangalore</a></div></div>
      <div class='individual_internship' internshipid='2' data-href='/internship/detail/growth-intern-at-foo1712346'>
        <h3 class='job-internship-name'><a>Growth Intern</a></h3>
        <p class='company-name'>Foo</p><div class='locations'><a>Work from home</a></div></div></div>"""
    db = str(tmp_path / "a.db")

    def fake_get(url, delay=0):
        return Selector(html, url="https://internshala.com/x", adaptive=True,
                        storage_args={"storage_file": db, "url": "https://internshala.com/x"})
    monkeypatch.setattr(ish, "get_page", fake_get)
    cfg = dict(CFG); cfg["sources"] = {"internshala": {"urls": ["https://internshala.com/internships/x/"]}}
    jobs = ish.fetch(cfg, {})
    assert [(j.title, j.company, j.location) for j in jobs] == [
        ("Product Management", "Acme Labs", "Bangalore"), ("Growth Intern", "Foo", "Work from home")]
    assert jobs[0].url.startswith("https://internshala.com/internship/detail/")

    # Site renames its classes -> adaptive selectors still find the cards
    renamed = html.replace("individual_internship", "intern-card-v2")
    monkeypatch.setattr(ish, "get_page", lambda u, d=0: Selector(
        renamed, url="https://internshala.com/x", adaptive=True,
        storage_args={"storage_file": db, "url": "https://internshala.com/x"}))
    jobs2 = ish.fetch(cfg, {})
    assert len(jobs2) == 2


def test_ats_parsers(monkeypatch):
    import sources.ats_apis as ats
    gh = {"jobs": [{"title": "Product Intern", "absolute_url": "https://boards.greenhouse.io/acme/jobs/1",
                    "location": {"name": "Bengaluru"}, "content": "&lt;p&gt;Hi&lt;/p&gt;", "updated_at": __import__("datetime").date.today().isoformat() + "T00:00:00Z"}]}
    lever = [{"text": "Growth Analyst", "applyUrl": "https://jobs.lever.co/foo/2/apply",
              "categories": {"location": "Mumbai", "commitment": "Full-time"},
              "descriptionPlain": "0-1 years", "lists": [], "createdAt": int(__import__("time").time() * 1000)}]

    def fake_get(url):
        if "greenhouse" in url and "/acme/" in url:
            return gh
        if "lever" in url and "/foo" in url:
            return lever
        return None
    monkeypatch.setattr(ats, "_get", fake_get)

    class Store:
        def read_companies(self):
            return [{"row": 2, "company": "Acme", "slug": "acme", "ats": "auto"},
                    {"row": 3, "company": "Foo", "slug": "foo", "ats": "auto"},
                    {"row": 4, "company": "Nope", "slug": "nope", "ats": "auto"}]
    ctx = {"store": Store()}
    jobs = ats.fetch(CFG, ctx)
    assert {j.source for j in jobs} == {"Greenhouse", "Lever"}
    ups = {u["row"]: u["ats"] for u in ctx["company_updates"]}
    assert ups == {2: "greenhouse", 3: "lever", 4: "not-found"}
    assert keep(jobs[0]) and keep(jobs[1])


def test_row_shape():
    from core.models import COLUMNS
    j = J("Product Intern", desc="<p>Hello</p>"); keep(j)
    row = j.to_row("id1", "dk")
    assert len(row) == len(COLUMNS) and row[COLUMNS.index("Status")] == "New"
    assert "Hello" not in row and "Full JD" not in COLUMNS          # JDs never reach the sheet
    assert row[COLUMNS.index("Apply link")] == "https://x.com/1"


def test_fresher_check():
    # full-time with nothing saying it's for freshers -> dropped
    assert not keep(J("Product Analyst"))
    assert not keep(J("Product Manager", desc="Own the roadmap."))
    assert not keep(J("Growth Marketing Manager", desc="Drive growth."))
    # fresher wording, entry title, or a low number -> kept
    assert keep(J("Product Analyst", desc="Open to 2026 batch graduates"))
    assert keep(J("Product Analyst", experience="0-1 Yrs"))
    assert not keep(J("Associate Product Manager"))            # title alone isn't enough
    assert keep(J("Associate Product Manager", experience="0-2 Yrs"))
    assert keep(J("Product Trainee"))
    # anything that needs 1+ years, or runs past 3, is not a fresher role
    assert not keep(J("Business Analyst I", experience="1+ yrs"))
    assert not keep(J("Product Manager", experience="1-5 Yrs"))
    assert not keep(J("Founder's Office", experience="0-5 Yrs"))
    assert keep(J("Product Intern", desc="1 year of work experience is a plus"))
    assert keep(J("Product Manager", experience="Any (new grads ok)"))
    # too many years, or a range that runs high
    assert not keep(J("Product Analyst", experience="2-4 Yrs"))
    assert not keep(J("Associate Product Manager", experience="1-10 yrs"))
    assert not keep(J("Product Analyst", desc="Minimum 2 years of work experience in product"))
    # interns don't need a signal; fresher-only sites count as one
    assert keep(J("Product Intern"))
    j = J("Business Analyst"); j.source = "Internshala"; assert keep(j)


def test_max_age():
    from datetime import date, timedelta
    old = (date.today() - timedelta(days=20)).isoformat()
    new = (date.today() - timedelta(days=3)).isoformat()
    assert not keep(J("Product Intern", posted_at=old))
    assert keep(J("Product Intern", posted_at=new))
    assert keep(J("Product Intern", posted_at=""))              # unknown date kept
    assert not keep(J("Product Intern", posted_at="Posted 3 weeks ago"))
    assert keep(J("Product Intern", posted_at="Posted 2 weeks ago"))
    assert keep(J("Product Intern", posted_at=(date.today() - timedelta(days=12)).isoformat()))
    assert keep(J("Product Intern", posted_at="Posted 4 days ago"))
    assert keep(J("Product Intern", posted_at="Few hours ago"))


def test_naukri_style_experience_and_type():
    j = J("Product Manager (PM + Scrum Master)", experience="7-11 Yrs", job_type_hint="internship")
    j.source = "Naukri"
    assert not keep(j)
    j = J("Business Analyst", experience="3-8 Yrs"); j.source = "Naukri"
    assert not keep(j)
    j = J("Product Intern - Algo Trading", experience="0-2 Yrs"); j.source = "Naukri"
    assert keep(j) and j.job_type == "Intern"
    j = J("Product Management"); j.source = "Internshala"; j.job_type_hint = "internship"
    assert keep(j) and j.job_type == "Intern"


FIX = os.path.join(os.path.dirname(__file__), "fixtures")


def test_cutshort_parse_real_page():
    from sources.cutshort import parse
    jobs = parse(open(os.path.join(FIX, "cutshort.html")).read())
    assert len(jobs) == 3
    j = jobs[0]
    assert j.title == "Associate Product manager" and j.company == "RoaDo"
    assert j.url.startswith("https://cutshort.io/job/") and j.posted_at == "2026-11-06"
    assert j.experience == "1-10 yrs" and "Bengaluru" in j.location


def test_wellfound_parse_real_page():
    from sources.wellfound import parse
    jobs = parse(open(os.path.join(FIX, "wellfound.html")).read())
    assert len(jobs) == 4
    j = [x for x in jobs if x.url.startswith("https://wellfound.com/jobs/5035144")][0]
    assert j.title == "Product Manager" and j.company == "8th Element Digital"
    assert j.experience == "3+ yrs" and j.location == "Hyderabad" and j.posted_at.startswith("2026-")
    assert not keep(j)          # needs 3+ years -> filtered out


def test_unstop_parse(monkeypatch):
    import sources.unstop as us
    from datetime import date
    today = date.today().isoformat()
    item = {"title": "Product Management Intern", "seo_url": "https://unstop.com/internships/pm-intern-acme-1",
            "organisation": {"name": "Acme"}, "details": "<p>0-1 years</p>", "region": "offline",
            "approved_date": f"{today} 11:45:55 GMT+0530",
            "jobDetail": {"locations": ["Bengaluru"], "min_experience": 0, "max_experience": 1, "timing": "full_time"}}

    class R:
        def __init__(s, items): s.items = items
        def raise_for_status(s): pass
        def json(s): return {"data": {"data": s.items}}
    calls = []
    def fake_get(url, params=None, **k):
        calls.append(params)
        return R([item] if params["page"] == 1 else [])
    monkeypatch.setattr(us.requests, "get", fake_get)
    cfg = dict(CFG); cfg["sources"] = {"unstop": {"kinds": ["internships"], "max_pages": 3}}
    jobs = us.fetch(cfg, {})
    assert len(jobs) == 1 and jobs[0].company == "Acme" and jobs[0].posted_at == today
    assert jobs[0].experience == "0-1 yrs" and keep(jobs[0]) and jobs[0].job_type == "Intern"
    assert len(calls) == 2      # stopped after the empty page


def test_dedupe_posts_and_titles():
    assert normalize_url("https://www.linkedin.com/posts/priya-s_hiring-activity-7260001112223334445-AbCd?utm_source=share") \
        == normalize_url("https://www.linkedin.com/feed/update/urn:li:activity:7260001112223334445/")
    assert normalize_url("https://twitter.com/acme/status/1855") == normalize_url("https://x.com/acme/status/1855?s=20")
    assert dup_key("Acme", "Product Intern - Bangalore") == dup_key("Acme", "Product Internship (Remote)")
    assert dup_key("Acme", "Product Analyst - Payments") != dup_key("Acme", "Product Analyst - Lending")


def test_posts_to_job():
    from sources.posts import to_job, how_to_apply
    hit = {"title": "Priya Sharma on LinkedIn: We're hiring a Product Intern at Zepto!",
           "link": "https://www.linkedin.com/posts/priya_hiring-activity-7260001112223334445-x",
           "snippet": "Location: Bengaluru. Freshers welcome. Send your resume to hiring@zepto.in with subject PI. "
                      "Apply here: https://forms.gle/abc123", "date": "3 hours ago"}
    j = to_job(hit, "LinkedIn post", CFG)
    assert j and j.company == "Zepto" and j.location == "Bengaluru" and j.extra["role"] == "Product Intern"
    assert j.apply_link == "https://forms.gle/abc123" and "hiring@zepto.in" in j.how_to_apply
    assert keep(j) and j.category == "Product"

    # no link: instructions only
    link, how = how_to_apply("Hiring a Growth Intern in Mumbai. DM me your resume or comment 'interested'.")
    assert link == "" and "DM me" in how

    # not a job: someone announcing they joined
    assert to_job({**hit, "title": "Excited to share that I joined Zepto as a Product Intern in Bengaluru"}, "x", CFG) is None
    # senior role in a post is still dropped by the normal filter
    sr = to_job({**hit, "title": "We're hiring a Senior Product Manager in Bengaluru", "snippet": ""}, "x", CFG)
    assert sr is None or not keep(sr)


def test_yc_parse():
    import json
    from scrapling.parser import Selector
    from sources.yc import parse
    data = {"props": {"jobPostings": [
        {"title": "Product Analyst", "url": "/companies/acme/jobs/AbC-product-analyst", "companyName": "Acme",
         "location": "Bengaluru, KA, IN", "minExperience": "Any (new grads ok)", "type": "Full-time", "createdAt": "2 days"}]}}
    page = Selector(f"<div data-page='{json.dumps(data)}'></div>", url="https://www.ycombinator.com/jobs")
    [j] = parse(page)
    assert (j.company, j.location, j.url) == ("Acme", "Bengaluru, KA, IN",
                                              "https://www.ycombinator.com/companies/acme/jobs/AbC-product-analyst")
    assert keep(j)


def test_stipend():
    from core.filters import parse_pay, find_pay
    assert parse_pay("₹ 15,000 /month") == 15000
    assert parse_pay("₹ 25,000-30,000 /month") == 25000          # ranges use the low end
    assert parse_pay("3-5 LPA") == 25000 and parse_pay("₹ 3,00,000 - 4,00,000 /year") == 25000
    assert parse_pay("₹ 2,000 /week") == 8000 and parse_pay("Unpaid") == 0
    assert parse_pay("3 Months") is None
    assert find_pay("Stipend: Rs. 30,000 per month. 2 years experience") == 30000
    assert find_pay("500+ clients, 20 years of history") is None
    # interns under 25k (or unpaid) dropped; unknown pay kept; full-time never dropped on pay
    assert not keep(J("Product Intern", stipend="₹ 15,000 /month"))
    assert not keep(J("Product Intern", stipend="Unpaid"))
    j = J("Product Intern", stipend="₹ 30,000 /month"); assert keep(j) and j.stipend == "₹30k/mo"
    j = J("Product Intern"); assert keep(j) and j.stipend == "Not stated"
    assert not keep(J("Growth Intern", desc="Stipend: 10k per month"))
    assert keep(J("Product Analyst", experience="0-1 Yrs", stipend="₹ 20,000 /month"))


def test_hr_email_and_portal():
    import yaml
    from sources.posts import hr_emails, to_job
    assert hr_emails("Send your resume to careers@acme.in. Privacy: privacy@acme.in") == "Email: careers@acme.in"
    assert hr_emails("Contact support@acme.in for issues") == ""
    cfg = yaml.safe_load(open("config.yaml"))
    j = to_job({"title": "Product Analyst Intern", "link": "https://acme.keka.com/careers/jobdetails/1",
                "snippet": "Product Analyst Intern, Bengaluru"}, "Career portal", cfg)
    assert j and j.company == "Acme"


def test_accented_city():
    assert keep(J("Product Intern", loc="Hyderābād, India"))


def test_himalayas():
    import time
    from sources.himalayas import to_job
    it = {"title": "Product Management Intern", "companyName": "Acme", "applicationLink": "https://h/1",
          "locationRestrictions": ["India"], "minSalary": 360000, "maxSalary": 480000, "currency": "INR",
          "salaryPeriod": "annual", "employmentType": "Intern", "pubDate": str(int(time.time()))}
    j = to_job(it)
    assert j.location == "Remote (India)" and keep(j) and j.stipend == "₹30k/mo"
    assert to_job({**it, "locationRestrictions": ["United States"]}) is None
    from core.filters import parse_pay
    assert parse_pay("₹150000-150000 per annual") == 12500


def test_post_rows_clean():
    import yaml
    from sources.posts import to_job
    cfg = yaml.safe_load(open("config.yaml"))
    t = "Acme Labs Pvt Ltd is hiring for its Founder’s Office in Mumbai! Send your resume to hr@acme.in"
    j = to_job({"title": "x", "link": "https://www.linkedin.com/posts/a_activity-1", "text": t, "author": "Riya S"},
               "LinkedIn post", cfg)
    assert j.company == "Acme Labs Pvt Ltd" and j.title == "Founder’s Office"
    j = to_job({"title": "Hiring", "link": "https://www.reddit.com/r/x/comments/1/",
                "snippet": "We are hiring a Product Analyst Intern in Bangalore. DM me."}, "Reddit post", cfg)
    assert j.company != "We" and j.title == "Product Analyst Intern"
    for bad in ("https://www.google.com/goto?url=x", "https://www.instagram.com/reel/x/"):
        assert to_job({"title": "Hiring", "link": bad, "snippet": "Hiring Product Analyst Intern, Bangalore"},
                      "Email opening", cfg) is None


def test_career_page_discovery():
    from run import new_companies
    from sources.ats_apis import ats_slug
    assert ats_slug("https://jobs.lever.co/cred/abc-123") == ("lever", "cred")
    assert ats_slug("https://job-boards.greenhouse.io/razorpaysoftware/jobs/1") == ("greenhouse", "razorpaysoftware")
    assert ats_slug("https://jobs.ashbyhq.com/Zepto%20Labs/xyz") == ("ashby", "zepto labs")
    assert ats_slug("https://boards.greenhouse.io/embed/job_app?for=x") is None
    assert ats_slug("https://www.linkedin.com/jobs/view/1") is None
    cfg = yaml.safe_load(open("config.yaml"))
    jobs = [Job(company="", title="Product Intern", url="https://jobs.lever.co/acme-labs/1", source="x", location="Bengaluru"),
            Job(company="US Co", title="PM", url="https://jobs.lever.co/usco/1", source="x", location="Remote"),
            Job(company="Known", title="PM", url="https://jobs.lever.co/cred/2", source="x", location="India")]
    assert new_companies(jobs, {"cred"}, cfg, "posts") == [["Acme Labs", "acme-labs", "lever", "found via posts"]]


def test_finance_roles():
    cfg = yaml.safe_load(open("config.yaml"))
    assert categorize("Equity Research Intern", cfg) == "Finance"
    assert categorize("Financial Analyst - Fresher", cfg) == "Finance"
    j = Job(company="A", title="Accounts & Finance Intern", url="u", source="x")
    assert not __import__("run").title_prefilter(j, cfg)


def test_consulting_roles():
    cfg = yaml.safe_load(open("config.yaml"))
    title_prefilter = __import__("run").title_prefilter
    assert categorize("Management Consulting Intern", cfg) == "Consulting"
    assert title_prefilter(Job(company="A", title="Associate Consultant", url="u", source="x"), cfg)
    assert not title_prefilter(Job(company="A", title="SAP FICO Associate Consultant", url="u", source="x"), cfg)


def test_workday_hit():
    from sources.posts import to_job
    cfg = yaml.safe_load(open("config.yaml"))
    hit = {"title": "Analyst - Strategy Consulting", "snippet": "Location: Gurugram, India. Join our consulting team.",
           "link": "https://deloitte.wd1.myworkdayjobs.com/en-US/Careers/job/Gurugram/Analyst_R123"}
    j = to_job(hit, "Career page", cfg)
    assert j and j.company == "Deloitte" and j.location == "India"
