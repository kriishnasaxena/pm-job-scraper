"""Entry point.

  python run.py --group fast          # APIs, LinkedIn/Naukri/Indeed, Internshala, YC
  python run.py --group browser       # browser-based sources (phase 4)
  python run.py --group all
  python run.py --dry-run             # no Google creds needed; writes ./out/*.csv
  python run.py --only internshala    # run a single source
  python run.py --only posts          # LinkedIn/X/Reddit hiring posts (needs SERPER_API_KEY)
"""
import argparse
import importlib
import os
import sys
import time
import traceback
from collections import Counter
from datetime import datetime

import yaml

from core.dedupe import dup_key, job_id
from core.filters import _REMOTE, _has_any, evaluate
from core.models import IST
from sources.ats_apis import ats_slug, company_from_slug
from sources.posts import hr_emails

SOURCE_MODULES = {
    "ats_apis": "sources.ats_apis",
    "jobspy": "sources.jobspy_boards",
    "internshala": "sources.internshala",
    "yc": "sources.yc",
    "unstop": "sources.unstop",
    "instahyre": "sources.instahyre",
    "cutshort": "sources.cutshort",
    "wellfound": "sources.wellfound",
    "posts": "sources.posts",
    "himalayas": "sources.himalayas",
}


def title_prefilter(job, cfg):
    """Cheap title/seniority/category check before the full filter."""
    from core.filters import categorize, _has_any
    t = job.title or ""
    return bool(t.strip()) and not _has_any(t, cfg["exclude_titles"]) \
        and not _has_any(t, cfg["exclude_seniority"]) and bool(categorize(t, cfg))


def new_companies(jobs, known: set, cfg, source: str) -> list[list]:
    """Companies whose career pages (Greenhouse/Lever/Ashby) showed up with an India job.
    Added to the Companies tab so every later run checks all their openings."""
    out = []
    for j in jobs:
        found = ats_slug(j.url) or ats_slug(j.apply_link)
        india = [l for l in cfg["allowed_locations"] if l not in _REMOTE]   # "Remote" alone may be US-only
        if not found or found[1] in known or not _has_any(j.location or "", india):
            continue
        known.add(found[1])
        name = j.company if j.company and not j.company.startswith("Post by") else company_from_slug(found[1])
        out.append([name, found[1], found[0], f"found via {source}"])
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--group", default="fast", choices=["fast", "browser", "all"])
    ap.add_argument("--only", help="run just one source by name")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--prune", action="store_true",
                    help="re-check rows still marked New against the current filters and delete failures")
    ap.add_argument("--backfill", action="store_true",
                    help="look back max_age_days on LinkedIn/Naukri/Indeed instead of a few hours")
    ap.add_argument("--config", default="config.yaml")
    args = ap.parse_args()

    with open(args.config, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)

    if args.dry_run:
        from core.sheet import LocalStore
        store = LocalStore()
    else:
        from core.sheet import SheetStore
        sheet_id = os.environ.get("SHEET_ID")
        creds = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON")
        if not sheet_id or not creds:
            sys.exit("Missing SHEET_ID or GOOGLE_SERVICE_ACCOUNT_JSON (or use --dry-run).")
        store = SheetStore(sheet_id, creds)

    if args.prune and hasattr(store, "prune"):
        from core.models import Job

        def _keep(row):
            j = Job(company=row.get("Company", ""), title=row.get("Role", ""), url=row.get("Apply link", ""),
                    source=row.get("Source", ""), location=row.get("Location", ""),
                    posted_at=row.get("Posted on", ""),
                    experience=row.get("Exp", ""), stipend=row.get("Stipend", ""))
            if not j.experience:   # Naukri URLs carry experience: ...-3-to-8-years-...
                import re
                m = re.search(r"-(\d{1,2})-to-(\d{1,2})-years", j.url)
                if m:
                    j.experience = f"{m.group(1)}-{m.group(2)} Yrs"
            return title_prefilter(j, cfg) and evaluate(j, cfg)[0]
        print(f"Pruned {store.prune(_keep)} rows that no longer pass the filters.", flush=True)

    seen_ids, seen_dups = store.seen()
    run_at = datetime.now(IST).strftime("%Y-%m-%d %H:%M")
    total_new = 0
    known_slugs = {c["slug"].lower() for c in store.read_companies()}

    for name, mod_path in SOURCE_MODULES.items():
        sc = cfg["sources"].get(name, {})
        if args.only and name != args.only:
            continue
        if not args.only and (not sc.get("enabled") or (args.group != "all" and sc.get("group") != args.group)):
            continue

        mod = importlib.import_module(mod_path)
        ctx = {"store": store, "backfill": args.backfill, "forced": bool(args.only)}
        t0 = time.time()
        fetched = kept = new = 0
        rows = []
        err = ""
        print(f"[{name}] starting…", flush=True)
        try:
            jobs = mod.fetch(cfg, ctx)
            fetched = len(jobs)
            found = new_companies(jobs, known_slugs, cfg, name) if name != "ats_apis" else []
            if found:
                store.add_companies(found)
                print(f"[{name}] {len(found)} new companies for the Companies tab: "
                      f"{', '.join(r[0] for r in found[:10])}", flush=True)

            # 1) title-level filter + dedupe
            candidates = []
            for j in jobs:
                if not j.url or not title_prefilter(j, cfg):
                    continue
                jid = job_id(j.url)
                # same company + role, or the same apply link shared in several posts
                keys = {dup_key(j.company, j.extra.get("role") or j.title)} if j.company.strip() else set()
                if j.apply_link:
                    keys.add("apply:" + job_id(j.apply_link))
                if jid in seen_ids or keys & seen_dups:
                    continue
                seen_ids.add(jid); seen_dups |= keys   # also dedupes within this run
                candidates.append((j, jid, " ".join(sorted(keys))))

            # 2) full filter (experience, location, entry-level checks)
            per_company = Counter()
            for j, jid, dk in candidates:
                ok, _reason = evaluate(j, cfg)
                if ok and not j.how_to_apply:       # JDs that say "send your CV to hr@..."
                    j.how_to_apply = hr_emails(j.description)
                if ok:
                    rows.append(j.to_row(jid, dk))
                    per_company[j.company] += 1
                    new += 1
            kept = new

            if name == "ats_apis" and ctx.get("company_updates"):
                comp_by_row = {c["row"]: c["company"] for c in store.read_companies()}
                for u in ctx["company_updates"]:
                    if u["ats"] != "not-found":
                        u["matching"] = per_company.get(comp_by_row.get(u["row"], ""), 0)
                store.update_companies(ctx["company_updates"])
        except Exception as e:
            err = f"{e.__class__.__name__}: {str(e)[:300]}"
            traceback.print_exc()

        warn = "; ".join(ctx.get("warnings", [])[:5])
        msg = err or (f"warnings: {warn}"[:500] if warn else "")
        # Save straight away, so a slow source later on can't lose this work
        try:
            store.add_jobs(rows)
            store.log_health([[run_at, name, fetched, kept, new, msg]])
        except Exception as e:
            print(f"[{name}] couldn't write to sheet: {e}", flush=True)
        total_new += new
        print(f"[{name}] fetched={fetched} new={new} {('ERR ' + err) if err else ''} "
              f"({time.time() - t0:.0f}s)", flush=True)

    print(f"Done. {total_new} new jobs added.", flush=True)


if __name__ == "__main__":
    main()
