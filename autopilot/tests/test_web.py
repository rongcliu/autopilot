"""Checks for the web window: the page drives the real Runner against the mock site, and the tracker behaves.

Run from the project folder:  python -m autopilot.tests.test_web        (HEADED=1 to watch)
Throwaway answer bank, vault, logs and browser profiles, a stand-in for Claude, and a stub for Gmail.
"""
import asyncio
import json
import os
import re
import sys
import tempfile
import threading
import traceback
import urllib.request
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit

from playwright.async_api import async_playwright

from autopilot import answers, career_boards, company_boards, credentials, job_search, paths, server
from autopilot.runner import Runner, Stopped
from autopilot.tests.test_e2e import GmailStub, check, results, serve
from autopilot.worker import Worker

HERE = Path(__file__).parent
KEY = "apply.tracker.v1"
REAL_LINKEDIN_JOB = job_search._linkedin_job     # main() stubs it so tests never reach LinkedIn


def raw_get(url, headers=None):
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


async def company_checks(page):
    """Company sites: jobs read straight from Greenhouse, Lever and Ashby boards (no internet: answers are faked)."""
    import time
    from datetime import datetime, timedelta, timezone

    import pandas as pd

    tmp = Path(tempfile.mkdtemp(prefix="apply_companies_"))
    old = company_boards.COMPANIES
    company_boards.COMPANIES = tmp / "companies.json"
    company_boards._cache.clear()
    company_boards.COMPANIES.write_text(json.dumps({"companies": [
        {"name": "Acme Capital", "board": "greenhouse", "id": "acmecap"},
        {"name": "Lever Bank", "link": "https://jobs.lever.co/leverbank/abc"},
        {"name": "Ashby Pay", "board": "ashby", "id": "ashbypay"},
        {"name": "Gone Co", "board": "greenhouse", "id": "goneco"},
        {"name": "Bad", "board": "workday", "id": "x"}, {"name": "Bad id", "board": "lever", "id": "../etc"}]}))
    check("Company list reads ids and careers links and skips unknown boards or bad ids",
          [(c["board"], c["id"]) for c in company_boards.load_companies()]
          == [("greenhouse", "acmecap"), ("lever", "leverbank"), ("ashby", "ashbypay"), ("greenhouse", "goneco")])
    now = datetime.now(timezone.utc)
    recent = (now - timedelta(days=1)).isoformat()       # inside "past 3 days" whenever the tests run
    recent_ms = int((now - timedelta(days=1)).timestamp() * 1000)

    def gh_job(n, title, where, posted=recent):
        return {"id": n, "title": title, "absolute_url": f"https://acme.example/careers/{n}",
                "location": {"name": where}, **({"first_published": posted} if posted else {})}
    gh = {"jobs": [
        gh_job(11, "Finance Intern, Summer 2027", "Lakeside, New Jersey, United States"),
        gh_job(12, "Finance Intern", "London, United Kingdom"),
        gh_job(13, "Software Engineer Intern", "New York, NY"),
        gh_job(14, "Finance Intern", "Louisville, KY"),
        gh_job(15, "Finance Analyst", "Lakeside, NJ"),
        gh_job(16, "2028 Summer Intern", "Lakeside, NJ"),     # names no field: its department does
        gh_job(17, "Software Engineering Summer Analyst", "Lakeside, NJ"),
        gh_job(18, "Account Executive Intern", "Lakeside, NJ"),
        gh_job(19, "Finance Intern (undated)", "Lakeside, NJ", posted=None),
        gh_job(20, "Finance Intern", "Newark, DE"),
        gh_job(21, "Finance Intern", "Newark, England"),
        {**gh_job(22, "Finance Intern", "Lakeside, NJ"), "absolute_url": "javascript:alert(1)"}]}
    departments = {"departments": [{"name": "Investment Banking", "jobs": [{"id": 16}, {"id": 17}]},
                                   {"name": "Sales", "jobs": [{"id": 18}]}]}
    lever = [{"text": "Corporate Finance Intern", "hostedUrl": "https://jobs.lever.co/leverbank/l1", "createdAt": recent_ms,
              "categories": {"commitment": "Intern", "location": "Remote", "allLocations": ["Remote"]}, "country": "US",
              "workplaceType": "remote", "descriptionPlain": "Join our FP&A team.",
              "lists": [{"text": "Requirements", "content": "<li>Finance major</li><li>3.0 GPA</li>"}],
              "salaryRange": {"min": 25, "max": 30, "currency": "USD", "interval": "per-hour-wage"}},
             {"text": "Finance Intern (Canada)", "hostedUrl": "https://jobs.lever.co/leverbank/l2", "createdAt": recent_ms,
              "categories": {"commitment": "Intern", "location": "Toronto, ON", "allLocations": ["Toronto, ON"]}, "country": "CA"},
             {"text": "Finance Intern (West)", "hostedUrl": "https://jobs.lever.co/leverbank/l3", "createdAt": recent_ms,
              "categories": {"commitment": "Intern", "location": "Remote - California", "allLocations": ["Remote - California"]},
              "workplaceType": "remote"}]
    ashby = {"jobs": [{"title": "Finance & Strategy Intern", "jobUrl": "https://jobs.ashbyhq.com/ashbypay/a1", "isListed": True,
                       "location": "New York, NY (HQ)", "publishedAt": recent, "employmentType": "Intern",
                       "address": {"postalAddress": {"addressLocality": "Fairview", "addressRegion": "NJ", "addressCountry": "USA"}},
                       "secondaryLocations": [], "descriptionHtml": "<h2>What you'll do</h2><ul><li>Build models</li></ul>"},
                      {"title": "Finance Intern", "jobUrl": "https://jobs.ashbyhq.com/ashbypay/a2", "isListed": True,
                       "location": "Lakeside, NJ", "publishedAt": "2026-01-02T12:00:00Z", "employmentType": "Intern",
                       "address": {"postalAddress": {"addressLocality": "Lakeside", "addressRegion": "NJ", "addressCountry": "USA"}}},
                      {"title": "Treasury Intern", "jobUrl": "https://jobs.ashbyhq.com/ashbypay/a3", "isListed": True,
                       "location": "Boston, MA", "publishedAt": recent, "employmentType": "Intern", "isRemote": True,
                       "address": {"postalAddress": {"addressLocality": "Boston", "addressRegion": "MA", "addressCountry": "USA"}}}]}
    asked = []

    def fake_get(url):
        asked.append(url)
        if url.endswith("/boards/acmecap/jobs"):
            return gh
        if url.endswith("/boards/acmecap/departments"):
            return departments
        if "/boards/acmecap/jobs/11" in url:
            return {"content": "&lt;h3&gt;Qualifications&lt;/h3&gt;&lt;ul&gt;&lt;li&gt;Pursuing a degree in Finance&lt;/li&gt;&lt;/ul&gt;"}
        if "/boards/acmecap/jobs/" in url:
            return {"content": "&lt;p&gt;Other job&lt;/p&gt;"}
        if "api.lever.co/v0/postings/leverbank" in url:
            return lever
        if "api.ashbyhq.com/posting-api/job-board/ashbypay" in url:
            return ashby
        if "/boards/slowco/" in url:
            time.sleep(2.5)
            return {"jobs": []}
        raise OSError("404")

    places = {"07990": {"lat": 40.59, "lon": -74.63, "city": "Fairview", "state": "NJ"},
              "nj/lakeside": {"lat": 40.57, "lon": -74.61, "city": "Lakeside", "state": "NJ"},
              "nj/fairview": {"lat": 40.59, "lon": -74.63, "city": "Fairview", "state": "NJ"},
              "ny/new york": {"lat": 40.71, "lon": -74.01, "city": "New York", "state": "NY"},
              "de/newark": {"lat": 39.68, "lon": -75.75, "city": "Newark", "state": "DE"},
              "ma/boston": {"lat": 42.36, "lon": -71.06, "city": "Boston", "state": "MA"},
              "ky/louisville": {"lat": 38.19, "lon": -85.68, "city": "Louisville", "state": "KY"}}
    try:
        check("Title match: Account Executive Intern is not a finance internship",
              job_search.match_level("Account Executive Intern", ["finance intern"]) == 0
              and job_search.match_level("Account Executive Intern", ["accounting intern"]) == 0
              and job_search.match_level("National Accounts Intern", ["accounting intern"]) == 0)
        check("Title match: Software Engineering Summer Analyst is not a finance internship",
              job_search.match_level("Software Engineering Summer Analyst", ["finance intern"]) == 0
              and job_search.match_level("Investments Technology Intern", ["finance intern"]) == 0
              and job_search.match_level("Finance Systems Engineer Intern", ["finance intern"]) == 2)
        check("Title match: trading and quant titles match their own words and count as finance",
              job_search.match_level("Quantitative Trading Intern", ["quantitative trading intern"]) == 2
              and job_search.match_level("Quant Trader Intern", ["quantitative trading intern"]) == 2
              and job_search.match_level("Quantitative Trading Intern", ["finance intern"]) == 2)
        spots = {t: company_boards._spots(t, c) for t, c in [("Newark, DE", ""), ("Newark, England", ""), ("Newark", "GB"),
                                                               ("Vancouver, WA", ""), ("Remote - California", "")]}
        check("Places: a named state or country beats the usual town of that name",
              spots["Newark, DE"] == [("Newark, DE", "us")] and all(k == "abroad" for _, k in spots["Newark, England"])
              and all(k == "abroad" for _, k in spots["Newark"]) and spots["Vancouver, WA"] == [("Vancouver, WA", "us")]
              and spots["Remote - California"] == [("Remote", "remote:CA")], spots)
        with patch.object(company_boards, "_get_json", side_effect=fake_get), \
                patch.object(job_search, "_geo", side_effect=places.get), \
                patch("jobspy.scrape_jobs") as spy:
            code, out = job_search.search({"term": "finance intern", "location": "07990", "radius": "25",
                                           "board": "companies", "mode": "internships"})
            got = {l["url"]: l for l in out["listings"]}
            check("Company sites alone don't call the job boards", code == 200 and not spy.called, (code, out))
            check("Company sites keep matching internships near the place or remote, nothing abroad, too far, off-topic,"
                  " remote from another state, or with a link that isn't a web page",
                  sorted(got) == ["https://acme.example/careers/11", "https://acme.example/careers/16",
                                  "https://acme.example/careers/19", "https://jobs.ashbyhq.com/ashbypay/a1",
                                  "https://jobs.ashbyhq.com/ashbypay/a2", "https://jobs.ashbyhq.com/ashbypay/a3",
                                  "https://jobs.lever.co/leverbank/l1"], sorted(got))
            row = got.get("https://acme.example/careers/11", {})
            check("A company-site row links to the company's own posting and names its source",
                  row.get("board") == "Company sites" and row.get("company") == "Acme Capital"
                  and row.get("location") == "Lakeside, NJ" and row.get("posted") == recent[:10], row)
            lev = got.get("https://jobs.lever.co/leverbank/l1", {})
            check("A remote Lever job is kept as remote with its hourly pay",
                  lev.get("remote") is True and lev.get("pay") == "$25.00–$30.00/hr" and lev.get("employment") == "Internship", lev)
            check("A remote job with an office far away is kept as remote",
                  got.get("https://jobs.ashbyhq.com/ashbypay/a3", {}).get("remote") is True)
            check("The search doesn't wait for Greenhouse descriptions",
                  not any(re.search(r"/acmecap/jobs/\d+$", u) for u in asked), asked)
            check("1 of 4 company sites failing is reported, the rest still count",
                  any("1 of 4 company sites didn't answer (Gone Co)" in n for n in out["notices"]), out["notices"])
            code, about = job_search.description({"url": "https://acme.example/careers/11"})
            desc = job_search._saved("https://acme.example/careers/11").get("text", "")
            check("A Greenhouse description is read when its result is opened, and kept for the row tags",
                  "## Qualifications" in about.get("text", "") and "* Pursuing a degree in Finance" in desc, (about, desc))
            ash = job_search._saved("https://jobs.ashbyhq.com/ashbypay/a1").get("text", "")
            check("Ashby descriptions turn into headings and bullets", "## What you'll do" in ash and "* Build models" in ash, ash)

            code, out = job_search.search({"term": "finance intern", "location": "07990", "radius": "25", "workplace": "remote",
                                           "board": "companies", "mode": "internships"})
            check("Remote only keeps remote jobs, shown as Remote, even with an office listed",
                  sorted((l["url"], l["location"]) for l in out["listings"])
                  == [("https://jobs.ashbyhq.com/ashbypay/a3", "Remote"), ("https://jobs.lever.co/leverbank/l1", "Remote")],
                  out["listings"])

            calls = len(asked)
            code, out = job_search.search({"term": "finance intern", "location": "", "board": "companies",
                                           "mode": "internships", "hours": "72"})
            urls = sorted(l["url"] for l in out["listings"])
            check("A board read in the last half hour is not read again (a failed one is asked again)",
                  not any(u.endswith("/acmecap/jobs") or "postings/leverbank" in u or "job-board/ashbypay" in u
                          for u in asked[calls:]) and any(u.endswith("/goneco/jobs") for u in asked[calls:]), asked[calls:])
            check("Date posted applies to company sites too (the January posting and the undated one are left out)",
                  "https://jobs.ashbyhq.com/ashbypay/a2" not in urls and "https://acme.example/careers/19" not in urls
                  and "https://acme.example/careers/14" in urls, urls)
            check("Remote from California only is kept when no place is given", "https://jobs.lever.co/leverbank/l3" in urls, urls)

            code, out = job_search.search({"term": "finance intern", "location": "NYC", "radius": "5",
                                           "board": "companies", "mode": "internships"})
            check("NYC is placed on the map, so the radius applies (Lakeside is 30 miles away)",
                  code == 200 and not any("Lakeside" in l["location"] for l in out["listings"])
                  and not any("Couldn't place" in n for n in out["notices"]), out)
            line = next(r for r in out["report"] if r["site"] == "companies")
            check("Company sites count the matches outside the radius and say why", "no office known within 5 mi" in line["text"], line)
            code, out = job_search.search({"term": "finance intern", "location": "Nowhere, NJ", "radius": "5",
                                           "board": "companies", "mode": "internships"})
            spots = {l["location"] for l in out["listings"]}
            check("A place that can't be found keeps offices in its state and says so",
                  "Lakeside, NJ" in spots and "Louisville, KY" not in spots
                  and any("Couldn't place Nowhere, NJ on the map" in n and "New Jersey" in n for n in out["notices"]), out)

            same = pd.DataFrame([{"title": "Finance Intern, Summer 2027", "company": "Acme Capital Inc.", "site": "linkedin",
                                  "job_url": "https://www.linkedin.com/jobs/view/999", "location": "Lakeside, NJ",
                                  "job_url_direct": "https://other.example/apply/5"},
                                 {"title": "2028 Summer Intern - NYC", "company": "Acme", "site": "indeed",
                                  "job_url": "https://www.indeed.com/viewjob?jk=16", "location": "New York, NY",
                                  "job_url_direct": "https://acme.example/careers/16"}])
            spy.return_value = same
            code, out = job_search.search({"term": "finance intern", "location": "07990", "radius": "25",
                                           "board": "all", "mode": "internships"})
            acme = [l for l in out["listings"] if l["title"] == "Finance Intern, Summer 2027"]
            check("The same job on LinkedIn and the company site is one row that starts at the company's link",
                  len(acme) == 1 and acme[0]["url"] == "https://acme.example/careers/11" and not acme[0]["direct"]
                  and acme[0]["board"] == "Company sites, LinkedIn", acme)
            check("A board row whose company link is a company-site row's own link is that row, whatever its title",
                  not any(l["url"].startswith("https://www.indeed.com") for l in out["listings"])
                  and any(l["url"] == "https://acme.example/careers/16" and "Indeed" in l["board"] for l in out["listings"]),
                  out["listings"])
            check("All boards skips ZipRecruiter and Glassdoor and suggests a browser search",
                  {s for c in spy.call_args_list for s in c.kwargs["site_name"]} == {"linkedin", "indeed"}
                  and all(any(r["site"] == site and r["state"] == "skipped" and "search it in your browser" in r["text"]
                              for r in out["report"]) for site in ("zip_recruiter", "glassdoor")), out["report"])

            job_search._reset_linkedin_state()
            spy.reset_mock()
            spy.return_value = None
            spy.side_effect = RuntimeError("boom")
            code, out = job_search.search({"term": "finance intern", "location": "07990", "radius": "25",
                                           "board": "all", "mode": "internships"})
            check("A failing board search still shows the company-site jobs, with a notice",
                  code == 200 and any(l["board"] == "Company sites" for l in out["listings"])
                  and any("LinkedIn could not complete the search" in n for n in out["notices"]), (code, out))
            spy.side_effect = None

            spy.reset_mock()
            code, out = job_search.search({"term": "", "board": "companies", "mode": "gigs", "minimum": "20"})
            check("Part-time gigs don't search company sites, and say why on its line",
                  code == 200 and not out["listings"] and not spy.called
                  and [(r["site"], r["state"]) for r in out["report"]] == [("companies", "skipped")]
                  and "internships" in out["report"][0]["text"], out)

            company_boards._cache.clear()
            company_boards.COMPANIES.write_text(json.dumps({"companies": [
                {"name": "Acme Capital", "board": "greenhouse", "id": "acmecap"},
                {"name": "Slow Co", "board": "greenhouse", "id": "slowco"}]}))
            with patch.object(company_boards, "DEADLINE", 1):
                started = time.time()
                code, out = job_search.search({"term": "finance intern", "board": "companies", "mode": "internships"})
                took = time.time() - started
            check("A slow company site is skipped and named; the search doesn't wait for it",
                  code == 200 and took < 2.4 and out["listings"]
                  and any("Skipped 1 slow company site (Slow Co)" in n for n in out["notices"]), (took, out))
            time.sleep(2)

            company_boards._cache.clear()
            company_boards.COMPANIES = tmp / "none.json"
            code, out = job_search.search({"term": "finance intern", "board": "companies", "mode": "internships"})
            check("With no companies listed it says where to add them", "profile/companies.json" in " ".join(out["notices"]), out)
        with patch.object(company_boards, "_get_json", side_effect=OSError("offline")):
            company_boards._cache.clear()
            company_boards.COMPANIES = tmp / "companies.json"
            code, out = job_search.search({"term": "finance intern", "board": "companies", "mode": "internships"})
            check("Every company site failing is an error, not an empty result",
                  code == 502 and "Company sites could not complete the search" in out.get("error", ""), (code, out))
        options = await page.locator("#internshipsSearch select[name=board] option").evaluate_all("os => os.map(o => o.value)")
        check("Job board menu offers Company sites", "companies" in options and options[0] == "all", options)
    finally:
        company_boards.COMPANIES = old
        company_boards._cache.clear()


def board_checks():
    import pandas as pd

    js = (HERE.parent / "web" / "app.js").read_text(encoding="utf-8")
    facts = js.split("async function loadRowFacts(")[1].split("async function loadAbout(")[0]
    check("The rows don't load LinkedIn pages in the background",
          "isLinkedIn(" not in facts and ".slice(0, 30)" not in facts and "sleep(2500)" not in facts)
    check("ZipRecruiter offers a browser search when skipped or blocked",
          'r.site === "zip_recruiter" && (r.state === "skipped" || r.state === "trouble") ? zipRecruiterButton(query)' in js)
    check("Glassdoor offers a browser search when skipped or blocked",
          'r.site === "glassdoor" && (r.state === "skipped" || r.state === "trouble")' in js and "glassdoorButton(query)" in js)

    query = {"term": "finance", "board": "linkedin"}
    with patch("jobspy.scrape_jobs", return_value=pd.DataFrame()) as scrape:
        job_search.search(dict(query, board="zip_recruiter"))
        check("ZipRecruiter alone still calls the job boards", scrape.call_count == 1 and scrape.call_args.kwargs["site_name"] == ["zip_recruiter"])

    job_search._reset_linkedin_state()
    with patch("jobspy.scrape_jobs", return_value=pd.DataFrame()) as scrape, patch.object(job_search, "time") as clock:
        clock.monotonic.return_value = 100
        job_search.search(query)
        job_search.search(query)
        check("The same LinkedIn search reuses its results", scrape.call_count == 1)
        job_search.search(dict(query, term="accounting"))
        check("A different LinkedIn search asks again", scrape.call_count == 2)
        clock.monotonic.return_value = 700
        job_search.search(query)
        check("LinkedIn results expire after ten minutes", scrape.call_count == 3)

    job_search._reset_linkedin_state()
    limited = pd.DataFrame()
    limited.attrs["warnings"] = {"linkedin": ["Rate limit reached"]}
    with patch("jobspy.scrape_jobs", side_effect=[RuntimeError("HTTP 429"), limited, pd.DataFrame()]) as scrape, \
            patch.object(job_search, "time") as clock, patch.object(job_search, "_linkedin_job", REAL_LINKEDIN_JOB), \
            patch("jobspy.util.RequestsRotating.get") as get:
        clock.monotonic.return_value = 0
        job_search.search(query)
        clock.monotonic.return_value = 61
        code, out = job_search.search(query)
        line = out["report"][0]
        check("LinkedIn pauses after a 429 and rounds the minutes up",
              scrape.call_count == 1 and "paused" in line["text"] and "4 min" in line["text"], line)
        job = {"url": "https://www.linkedin.com/jobs/view/98765"}
        code, about = job_search.description(job)
        check("A paused LinkedIn description makes no request", not get.called and "limiting requests" in about["note"], about)
        clock.monotonic.return_value = 300
        job_search.search(query)
        code, out = job_search.search(query)
        check("A second limit, even in a warning, pauses LinkedIn for 15 minutes",
              scrape.call_count == 2 and "15 min" in out["report"][0]["text"], out)
        clock.monotonic.return_value = 1200
        job_search.search(query)
        get.return_value.status_code = 429
        job_search.description(job)
        code, cached = job_search.search(query)
        code, out = job_search.search(dict(query, term="accounting"))
        check("A clean search resets the pause and a job page's 429 pauses searches too",
              get.call_count == 1 and scrape.call_count == 3 and "5 min" in out["report"][0]["text"], out)
        check("A saved LinkedIn search still shows during a pause", cached["report"][0]["state"] == "ok", cached)
    job_search._reset_linkedin_state()

    indeed = dict(query, board="indeed")
    with patch("jobspy.scrape_jobs", side_effect=[RuntimeError("timed out"), pd.DataFrame()]) as scrape:
        check("Indeed gets one retry after a timeout", job_search.search(indeed)[0] == 200 and scrape.call_count == 2)
    with patch("jobspy.scrape_jobs", side_effect=RuntimeError("HTTP 403")) as scrape:
        check("Indeed gets no retry after a 403", job_search.search(indeed)[0] == 502 and scrape.call_count == 1)

    first = pd.DataFrame([{"site": "indeed", "title": "Finance", "job_url": "https://example.org/one"}])
    first.attrs["errors"] = {"zip_recruiter": "HTTP 503"}
    first.attrs["warnings"] = {"indeed": ["partial"], "zip_recruiter": ["partial"]}
    second = pd.DataFrame([{"site": "zip_recruiter", "title": "Banking", "job_url": "https://example.org/two"}])
    with patch.dict(job_search.BOARD_GROUPS, both=["indeed", "zip_recruiter"]), \
            patch("jobspy.scrape_jobs", side_effect=[first, second]) as scrape:
        code, out = job_search.search(dict(query, board="both"))
        check("Only the site with a 503 is retried, keeping the other site's rows and warnings",
              [c.kwargs["site_name"] for c in scrape.call_args_list] == [["indeed", "zip_recruiter"], ["zip_recruiter"]]
              and len(out["listings"]) == 2 and [r["state"] for r in out["report"]] == ["partial", "ok"], out)

    def rows(site, *urls, error=None):
        frame = pd.DataFrame([{"site": site, "title": f"Finance {u}", "job_url": f"https://example.org/{u}"} for u in urls])
        if error:
            frame.attrs["errors"] = {site: error}
        return frame

    # a retry keeps what the first try sent; a board that fails twice keeps its rows, marked partial
    with patch("jobspy.scrape_jobs", side_effect=[rows("indeed", "a", "b", error="HTTP 503"), rows("indeed", "b", "c")]) as scrape:
        code, out = job_search.search(indeed)
        check("A retry merges both tries, each posting once",
              sorted(l["url"] for l in out["listings"]) == ["https://example.org/a", "https://example.org/b", "https://example.org/c"]
              and out["report"][0]["text"] == "3 shown", out)
    with patch("jobspy.scrape_jobs", side_effect=[rows("indeed", "a", error="timed out"), rows("indeed", error="timed out")]):
        code, out = job_search.search(indeed)
        check("A board that fails its retry keeps its first rows, marked partial",
              code == 200 and len(out["listings"]) == 1 and out["report"][0]["state"] == "partial", out)

    # counts: one posting from two search terms is counted once; the same link from two boards is one row naming both
    with patch("jobspy.scrape_jobs", side_effect=[rows("indeed", "a", "b"), rows("indeed", "a")]):
        code, out = job_search.search(dict(indeed, term="finance, accounting"))
        check("The same posting from two searches counts once", out["report"][0]["text"] == "2 shown", out["report"])
    same = rows("glassdoor", "a")
    with patch.dict(job_search.BOARD_GROUPS, both=["indeed", "glassdoor"]), \
            patch("jobspy.scrape_jobs", side_effect=lambda **kw: rows("indeed", "a") if kw["site_name"] == ["indeed"] else same):
        code, out = job_search.search(dict(query, board="both"))
        check("The same link from two boards is one row naming both, and each board counts it",
              len(out["listings"]) == 1 and set(out["listings"][0]["board"].split(", ")) == {"Indeed", "Glassdoor"}
              and [r["text"] for r in out["report"]] == ["1 shown", "1 shown"], out)
    with patch("jobspy.scrape_jobs", return_value=pd.concat([rows("indeed", "a"), pd.DataFrame([{"site": "indeed", "title": "No link"}])])):
        code, out = job_search.search(indeed)
        check("A board's line gives reasons even when some rows show", out["report"][0]["text"] == "1 shown of 2 found: 1 no link", out)

    # LinkedIn: a burst of 429s is one pause; a 429 on a later term shows the pause next to the rows that came
    job_search._reset_linkedin_state()
    with patch.object(job_search, "time") as clock:
        clock.monotonic.return_value = 0
        job_search._linkedin_pause(limited=True)
        clock.monotonic.return_value = 10
        message = job_search._linkedin_pause(limited=True)
        check("A burst of 429s is one 5-minute pause, not a jump to 30", "5 min" in message and job_search._linkedin_step == 1, message)
    job_search._reset_linkedin_state()
    with patch("jobspy.scrape_jobs", side_effect=[rows("linkedin", "a"), RuntimeError("HTTP 429")]):
        code, out = job_search.search(dict(query, term="finance, accounting"))
        line = out["report"][0]
        check("A 429 on one LinkedIn term shows the pause next to the rows that came",
              code == 200 and line["state"] == "partial" and line["text"].startswith("1 shown; paused") and "5 min" in line["text"], line)
    job_search._reset_linkedin_state()

    # the 12-second gap between LinkedIn searches, and a saved search that never waits behind another
    with patch.object(job_search, "LINKEDIN_GAP", 12), patch.object(job_search, "time") as clock, \
            patch("jobspy.scrape_jobs", return_value=rows("linkedin", "a")):
        clock.monotonic.return_value = 100
        job_search.search(query)
        job_search.search(dict(query, term="accounting"))
        check("LinkedIn searches wait 12 seconds apart", [c.args[0] for c in clock.sleep.call_args_list] == [12],
              clock.sleep.call_args_list)
        done = []
        with job_search._linkedin_lock:      # another LinkedIn search is running
            waiter = threading.Thread(target=lambda: done.append(job_search.search(query)))
            waiter.start()
            waiter.join(2)
            check("A saved LinkedIn search shows without waiting for another search", bool(done))
    job_search._reset_linkedin_state()

    # second review: exact links group before fuzzy matching, in either order
    def job(site, url, **extra):
        return {"site": site, "title": "Finance Intern", "company": "Acme", "location": "Newark, NJ",
                "job_url": f"https://example.org/{url}", **extra}
    for order in (["b", "a"], ["a", "b"]):
        frames = {"linkedin": pd.DataFrame([job("linkedin", "a")]), "indeed": pd.DataFrame([job("indeed", u) for u in order])}
        with patch.dict(job_search.BOARD_GROUPS, both=["linkedin", "indeed"]), \
                patch("jobspy.scrape_jobs", side_effect=lambda **kw: frames[kw["site_name"][0]]):
            code, out = job_search.search(dict(query, board="both"))
            texts = {r["site"]: r["text"] for r in out["report"]}
            check(f"Two Indeed openings stay two rows next to LinkedIn's copy of one ({' then '.join(order)})",
                  len(out["listings"]) == 2 and texts == {"linkedin": "1 shown", "indeed": "2 shown"}, out)
        job_search._reset_linkedin_state()
    blank = pd.DataFrame([{"site": "indeed", "title": None, "job_url": "", "job_url_direct": "https://example.org/x"},
                          {"site": "indeed", "title": "Analyst", "job_url": "", "job_url_direct": "https://example.org/y"}])
    blank.attrs["errors"] = {"indeed": "HTTP 502"}
    titled = pd.DataFrame([{"site": "indeed", "title": "Analyst", "job_url": "", "job_url_direct": "https://example.org/x"}])
    with patch("jobspy.scrape_jobs", side_effect=[blank, titled]):
        code, out = job_search.search(indeed)
        check("A retry keeps postings apart by their employer link and keeps the copy with a title",
              sorted(l["url"] for l in out["listings"]) == ["https://example.org/x", "https://example.org/y"], out)
    first_try = rows("linkedin", "a", error="HTTP 503")
    with patch("jobspy.scrape_jobs", side_effect=[first_try, rows("linkedin", "b")]) as scrape:
        code, out = job_search.search(query)
        code, again = job_search.search(query)
        check("A saved LinkedIn search is the merged answer, both tries",
              scrape.call_count == 2 and len(out["listings"]) == 2 and len(again["listings"]) == 2, again)
    job_search._reset_linkedin_state()
    with patch("jobspy.scrape_jobs", side_effect=[rows("linkedin", "a", error="timed out"), RuntimeError("HTTP 429")]):
        code, out = job_search.search(query)
        line = out["report"][0]
        check("A 429 on the retry shows the pause next to the first try's rows",
              line["state"] == "partial" and line["text"].startswith("1 shown; paused"), line)
    job_search._reset_linkedin_state()
    partial = rows("linkedin", "a")
    partial.attrs["warnings"] = {"linkedin": ["search page 2: timed out"]}
    with patch("jobspy.scrape_jobs", return_value=partial) as scrape:
        job_search.search(query)
        job_search.search(query)
        check("A partial LinkedIn answer isn't saved for reuse", scrape.call_count == 2)
    job_search._reset_linkedin_state()
    real_import = __import__
    no_jobspy = lambda name, *a, **k: (_ for _ in ()).throw(ImportError(name)) if name == "jobspy" else real_import(name, *a, **k)
    with patch("builtins.__import__", side_effect=no_jobspy), \
            patch.object(company_boards, "matching_jobs", return_value=([], 0, [], [])):
        code, out = job_search.search(dict(query, board="all", mode="internships", term="finance intern"))
        states = {r["site"]: r["state"] for r in out["report"]}
        check("Without the search library, company sites still search and each board says why",
              code == 200 and states["zip_recruiter"] == "skipped" and states["linkedin"] == "trouble"
              and states["companies"] == "ok", out)
        code, out = job_search.search(indeed)
        check("Without the search library, a board-only search says so on its line",
              code == 503 and out["report"][0]["text"] == "The job-board search could not load", out)

    # every way a search ends carries its board lines
    code, out = job_search.search(dict(query, board="glassdoor", hours="6"))
    check("Glassdoor alone at 6 hours says why on its line", [(r["site"], r["state"]) for r in out["report"]] == [("glassdoor", "skipped")], out)
    with patch.object(job_search, "_linkedin_search", side_effect=RuntimeError("boom")), \
            patch.object(company_boards, "matching_jobs", return_value=([], 0, [], [])), \
            patch("jobspy.scrape_jobs", return_value=pd.DataFrame()):
        code, out = job_search.search(dict(query, board="all", mode="internships", term="finance intern"))
        check("A search that breaks still names each board, ZipRecruiter with its browser search",
              code == 502 and ("zip_recruiter", "skipped") in [(r["site"], r["state"]) for r in out["report"]]
              and ("linkedin", "trouble") in [(r["site"], r["state"]) for r in out["report"]], out)
    job_search._reset_linkedin_state()


async def jobspy_checks(page):
    import pandas as pd

    await page.keyboard.press("Control+4")
    panel = page.locator("#internshipsSearch")
    form = panel.locator("form")
    listing = {"title": "Finance Intern", "company": "Example Bank", "site": "indeed",
               "job_url": "https://example.org/jobs/125", "location": pd.NA,
               "description": "## About the role\nYou will build models.\n\n**Qualifications:**\n\n"
                              "* Pursuing a bachelor's degree in Finance or Accounting\n"
                              "* Minimum 3.2 GPA, graduating in 2028\n* Strong Excel skills\n\n## Benefits\n* Free lunch"}
    frame = pd.DataFrame([listing, listing, dict(listing, job_url="file:///local")])
    frame.attrs["errors"] = {"linkedin": "rate limited"}
    tracker = "JSON.stringify([T.apps, T.batch])"
    before = await page.evaluate(tracker)
    with patch("jobspy.scrape_jobs", return_value=frame) as scrape:
        await form.get_by_label("Job title or keywords").fill("finance intern")
        await form.get_by_label("Central location").fill("New York")
        await form.get_by_label("Search radius").fill("1x0")
        check("Miles take numbers only", await form.get_by_label("Search radius").input_value() == "10")
        await form.get_by_label("Central location").fill("New York!")
        check("Location drops characters a place never has", await form.get_by_label("Central location").input_value() == "New York")
        for bad, why in [("0", "1 to 100"), ("150", "1 to 100")]:
            await form.get_by_label("Search radius").fill(bad)
            check(f"Miles {bad} is refused", why in await form.get_by_label("Search radius").evaluate("e => e.validationMessage"))
        await form.get_by_label("Search radius").fill("10")
        for bad in ("123", "N."):
            await form.get_by_label("Central location").fill(bad)
            check(f"Location {bad!r} is refused", await form.get_by_label("Central location").evaluate("e => !!e.validationMessage"))
            await form.get_by_role("button", name="Search jobs").click()
            check(f"A bad location does not search ({bad})", not scrape.called)
        await form.get_by_label("Central location").fill("New York")
        places = {"07990": {"lat": 40.59, "lon": -74.63, "city": "Fairview", "state": "NJ"},
                  "nj/lakeside": {"lat": 40.57, "lon": -74.61, "city": "Lakeside", "state": "NJ"},
                  "ky/louisville": {"lat": 38.19, "lon": -85.68, "city": "Louisville", "state": "KY"}}
        near = [dict(listing, title="Finance Intern", location="Lakeside, NJ, USA", job_url="https://example.org/near"),
                dict(listing, title="Finance Intern", location="Louisville, KY, USA", job_url="https://example.org/far", company="Far Co"),
                dict(listing, title="Finance Intern", location="Nowhere, ZZ", job_url="https://example.org/unknown", company="Odd Co")]
        with patch.object(job_search, "_geo", side_effect=places.get), \
                patch("jobspy.scrape_jobs", return_value=pd.DataFrame(near)) as near_scrape:
            code, out = job_search.search({"term": "finance intern", "location": "07990", "radius": "40", "board": "all", "mode": "internships"})
            li = next(c.kwargs for c in near_scrape.call_args_list if c.kwargs["site_name"] == ["linkedin"])
            others = [c.kwargs for c in near_scrape.call_args_list if c.kwargs["site_name"] != ["linkedin"]]
            check("LinkedIn gets the town for a ZIP code and its own nearest wider distance",
                  li["location"] == "Fairview, NJ" and li["distance"] == 50
                  and all(c["location"] == "07990" and c["distance"] == 40 for c in others), [li, others])
            check("Results farther than the radius are left out, and it says so",
                  sorted(l["url"] for l in out["listings"]) == ["https://example.org/near", "https://example.org/unknown"]
                  and any("Left out 1 posting more than 40 miles" in n for n in out["notices"]), out)
        check("Server refuses a bad radius or place", job_search.search({"term": "x", "location": "New York", "radius": "abc"})[0] == 400
              and job_search.search({"term": "x", "location": "12", "radius": "10"})[0] == 400
              and job_search.search({"term": "x", "location": "<b>", "radius": ""})[0] == 400)
        await form.get_by_label("Date posted").select_option("24")
        await form.get_by_role("button", name="Search jobs").click()
        result = panel.locator("li.agenda-row")
        await result.first.wait_for()
        calls = [c.kwargs for c in scrape.call_args_list]
        check("All boards asks the library for LinkedIn and Indeed only, without descriptions",
              sorted((c["site_name"], c["fetch_description"]) for c in calls)
              == [(["indeed"], False), (["linkedin"], False)], calls)
        check("The library asks LinkedIn for ten jobs and other boards for 25",
              all(c["results_wanted"] == (10 if c["site_name"] == ["linkedin"] else 25) for c in calls), calls)
        check("The library sends keywords, board and location to the library",
              scrape.call_args.kwargs["search_term"] == "finance intern"
              and scrape.call_args.kwargs["job_type"] == "internship"
              and scrape.call_args.kwargs["distance"] == 10 and scrape.call_args.kwargs["hours_old"] == 24
              and scrape.call_args.kwargs["location"] == "New York")
        check("A search shows one usable posting and reports partial board failure",
              await result.count() == 1 and "Example Bank" in await result.inner_text()
              and "LinkedIn" in await panel.locator("[role=status]").inner_text())
        status_rows = await panel.locator(".status-row:not(.note)").all_inner_texts()
        check("Every board gets its own line, in menu order, Glassdoor's and ZipRecruiter's with their buttons",
              [r.split("\n")[0] for r in status_rows] == ["LinkedIn", "Indeed", "Glassdoor", "ZipRecruiter", "Company sites",
                                                             "Career boards"]
              and "paused" in status_rows[0] and "2 no link" in status_rows[1]
              and await panel.locator(".status-row.skipped").filter(has_text="ZipRecruiter")
              .get_by_role("button", name="Search on ZipRecruiter").count() == 1
              and await panel.locator(".status-row.skipped").filter(has_text="Glassdoor")
              .get_by_role("button", name="Search on Glassdoor").count() == 1, status_rows)
        check("A search result offers Fill, Queue, Save and Open posting",
              await result.locator(".listing-acts button").all_text_contents() == ["Fill", "Queue", "Save", "Open posting"])
        with patch.object(server.webbrowser, "open", return_value=True) as opened:
            async with page.expect_response(lambda r: r.url.endswith("/api/open")):
                await result.get_by_role("button", name="Open posting").click()
            opened.assert_called_once_with(listing["job_url"])
        await result.locator(".listing-facts .tag").first.wait_for()
        row_facts = await result.locator(".listing-facts .tag").all_inner_texts()
        check("Each row shows Major, Year, GPA and Visa in that order without opening it",
              row_facts == ["Major: Finance, Accounting", "Year: Grad 2028", "GPA: 3.2+", "Visa: not listed"], row_facts)
        await result.get_by_role("button", name="About the job").click()
        about = result.locator(".listing-about")
        await about.locator(".about-quals").wait_for()
        quals = await about.locator(".about-quals li").all_inner_texts()
        check("About the job shows the qualifications first, without benefits",
              len(quals) == 3 and "3.2 GPA" in quals[1] and "Free lunch" not in " ".join(quals), quals)
        facts = await about.locator(".about-facts .tag").all_inner_texts()
        check("About the job sums up GPA, graduation year and major",
              "GPA: 3.2+" in facts and "Year: Grad 2028" in facts and any(f.startswith("Major: Finance") for f in facts), facts)
        check("About the job marks requirement words", "3.2 GPA" in await about.locator(".about-quals mark").all_inner_texts())
        await about.locator("summary").click()
        check("The full description is there too", "You will build models." in await about.locator(".about-text").inner_text()
              and "Free lunch" in await about.locator(".about-text").inner_text())
        await result.locator(".listing-title").click()
        check("Clicking the title closes it again", await about.count() == 0)
        with patch.object(server.webbrowser, "open", return_value=True) as opened:
            async with page.expect_response(lambda r: r.url.endswith("/api/open")):
                await page.get_by_role("button", name="Search on ZipRecruiter").click()
            opened.assert_called_once_with("https://www.ziprecruiter.com/jobs-search?search=finance+intern&location=New+York&radius=10&days=1")
        with patch.object(server.webbrowser, "open", return_value=True) as opened:
            async with page.expect_response(lambda r: r.url.endswith("/api/open")):
                await page.get_by_role("button", name="Search on Glassdoor").click()
            opened.assert_called_once_with("https://www.glassdoor.com/Job/jobs.htm?sc.keyword=finance+intern&locKeyword=New+York"
                                           "&radius=10&fromAge=1&jobType=internship")
        for site, name in [("glassdoor", "Glassdoor"), ("zip_recruiter", "ZipRecruiter")]:
            url = f"https://example.org/{site}/42"
            scrape.return_value = pd.DataFrame([dict(listing, site=site, job_url=url)])
            await form.get_by_label("Job board").select_option(site)
            await form.get_by_role("button", name="Search jobs").click()
            await result.get_by_text(name, exact=False).wait_for()
            check(f"{name} search uses the selected board and offers Fill, Queue, Save, Open",
                  scrape.call_args.kwargs["site_name"] == [site]
                  and scrape.call_args.kwargs["fetch_description"] == (site == "glassdoor") and
                  await result.locator(".listing-acts button").all_text_contents() == ["Fill", "Queue", "Save", "Open posting"])
            with patch.object(server.webbrowser, "open", return_value=True) as opened:
                async with page.expect_response(lambda r: r.url.endswith("/api/open")):
                    await result.get_by_role("button", name="Open posting").click()
                opened.assert_called_once_with(url)
        job_search._reset_linkedin_state()
        await page.get_by_role("button", name="Part-time gigs", exact=True).click()
        gigs = page.locator("#gigsSearch")
        gig_form = gigs.locator("form")
        check("Gig filters are independent", await gig_form.get_by_label("Central location").input_value() == ""
              and await gig_form.get_by_label("Search radius").is_disabled()
              and await gig_form.get_by_label("Minimum pay").input_value() == "19")
        base = dict(listing, title="Bank Teller", is_remote=True, job_type="parttime", interval="hourly",
                    min_amount=19, max_amount=23, currency="USD")
        variations = [{}, {"min_amount": 17}, {"min_amount": None}, {"interval": "yearly"},
                      {"min_amount": 17, "max_amount": 18.99}, {"min_amount": 17, "max_amount": 19},
                      {"min_amount": 19, "max_amount": None}, {"min_amount": 18, "max_amount": None},
                      {"min_amount": None, "max_amount": None},
                      {"title": "Finance Internship"}, {"job_type": "fulltime"}, {"is_remote": False},
                      {"title": "Hybrid Teller"}, {"currency": "CAD"}, {"salary_source": "estimated"},
                      {"date_posted": "2000-01-01"}]
        scrape.return_value = pd.DataFrame([dict(base, **changes, job_url=f"https://example.org/gig/{i}")
                                            for i, changes in enumerate(variations)])
        await gig_form.get_by_label("Date posted").select_option("6")
        await gig_form.get_by_label("Work setting").select_option("remote")
        await gig_form.get_by_role("button", name="Search jobs").click()
        await gigs.get_by_text("$17.00–$23.00/hr", exact=True).wait_for()
        check("Remote part-time search includes reported rates that reach $19",
              await gigs.locator(".listing-pay").all_text_contents() ==
              ["$19.00–$23.00/hr", "$17.00–$23.00/hr", "Up to $23.00/hr", "$17.00–$19.00/hr", "From $19.00/hr"]
              and sorted(s for c in scrape.call_args_list[-2:] for s in c.kwargs["site_name"]) == ["indeed", "linkedin"]
              and scrape.call_args.kwargs["job_type"] == "parttime" and scrape.call_args.kwargs["is_remote"]
              and scrape.call_args.kwargs["hours_old"] == 6 and scrape.call_args.kwargs["location"] is None)
        await gig_form.get_by_label("Minimum pay").fill("24")
        await gig_form.get_by_role("button", name="Search jobs").click()
        await gigs.get_by_text("No matching postings.", exact=False).wait_for()
        check("Gigs support a higher minimum and offer Glassdoor in the browser",
              await gigs.locator("li").count() == 0
              and await gigs.get_by_role("button", name="Search on Glassdoor").count() == 1)
        lines = await gigs.locator(".status-row").all_inner_texts()
        check("No postings: one line per board, saying why its postings were left out and that company sites are skipped",
              any(l.startswith("Indeed") and "none shown" in l and "under $24/hr" in l for l in lines)
              and any(l.startswith("Glassdoor") and "search it in your browser" in l for l in lines)
              and any(l.startswith("Company sites") and "not searched" in l for l in lines), lines)
        check("Gig search's board menu reads All job boards",
              await gig_form.locator('select[name=board] option[value="all"]').inner_text() == "All job boards")
        check("Board line counts what a board sent and why rows were left out",
              job_search.board_count(0, 0) == "no postings" and job_search.board_count(5, 2) == "2 shown of 5 found"
              and job_search.board_count(3, 0, __import__("collections").Counter({"not part-time": 2, "no hourly pay listed": 1}))
              == "3 found, none shown: 2 not part-time, 1 no hourly pay listed")
        await page.get_by_role("button", name="Internships", exact=True).click()
        check("Switching back retains internship filters and results",
              await form.get_by_label("Central location").input_value() == "New York" and await result.count() == 1
              and await form.get_by_label("Date posted").input_value() == "24")
        check("Searching and opening keep tracker and queue intact",
              await page.evaluate(tracker) == before and await page.is_visible("#view-jobs"))
        scrape.return_value = pd.DataFrame()
        await form.get_by_label("Job board").select_option("indeed")
        await form.get_by_role("button", name="Search jobs").click()
        await panel.get_by_text("No matching postings.", exact=False).wait_for()
        check("Empty search clears previous results", await result.count() == 0 and
              scrape.call_args.kwargs["site_name"] == ["indeed"])

        # one row per job across boards, newest first, the employer's own link used for the fill
        linked = patch.object(job_search, "_linkedin_job", return_value=("Requirements:\n- Rising junior", "https://example.org/apply/1", [])).start()
        rows = [dict(listing, site="linkedin", job_url="https://www.linkedin.com/jobs/view/1", date_posted="2026-12-01", description=None),
                dict(listing, site="indeed", job_url="https://www.indeed.com/viewjob?jk=1", job_url_direct="https://example.org/apply/1",
                     date_posted="2026-12-01", description=None),
                dict(listing, title="Treasury Intern", job_url="https://example.org/jobs/7", date_posted="2026-12-05", description=None)]
        scrape.return_value = pd.DataFrame(rows)
        await form.get_by_label("Job board").select_option("all")
        await form.get_by_label("Date posted").select_option("")
        await form.get_by_role("button", name="Search jobs").click()
        await result.get_by_text("Treasury Intern").wait_for()
        titles = await result.locator("strong").all_inner_texts()
        check("Results merge the same job from two boards and sort newest first",
              [t.split("\n")[0] for t in titles] == ["Treasury Intern", "Finance Intern"]
              and "LinkedIn, Indeed" in await result.nth(1).inner_text(), [titles, await result.nth(1).inner_text()])
        check("Listing a LinkedIn job doesn't read its page", not linked.called)
        await result.nth(1).get_by_role("button", name="About the job").click()
        await result.nth(1).locator(".about-quals").wait_for()
        check("Opening a LinkedIn job loads its facts", linked.call_args.args == ("1",)
              and await result.nth(1).locator(".about-facts .tag").all_inner_texts()
              == ["Major: not listed", "Year: Rising junior", "GPA: not listed", "Visa: not listed"], linked.call_args)
        await result.nth(1).get_by_role("button", name="About the job").click()
        check("Opening a LinkedIn job fills its row's tags, which stay after it closes",
              await result.nth(1).locator(".listing-about").count() == 0
              and "Year: Rising junior" in await result.nth(1).locator(".listing-facts").inner_text())
        status_text = await panel.locator("[role=status]").inner_text()
        check("The search status never prints 'null'", "null" not in status_text, status_text)
        await result.nth(1).get_by_role("button", name="Save").click()
        saved = await page.evaluate("T.apps.filter(a => a.source === 'jobspy').map(a => [a.status, a.url, a.company])")
        check("Save adds the result to the tracker as Saved, with the employer's own link",
              saved == [["Saved", "https://example.org/apply/1", "Example Bank"]], saved)
        check("A saved result shows its tracker status", "Saved" in await result.nth(1).inner_text())
        await result.nth(0).get_by_role("button", name="Queue").click()
        queued = await page.evaluate("T.batch.items.filter(i => i.status === 'waiting').map(i => [i.url, i.label])")
        check("Queue adds the result with its company and title", [
            "https://example.org/jobs/7", "Example Bank · Treasury Intern"] in queued, queued)
        await page.evaluate("""() => { const real = window.fetch; window.fetch = (path, opt) => String(path).endsWith('/api/jobspy/search')
            ? (window.fetch = real, Promise.reject(new TypeError('Failed to fetch'))) : real(path, opt); }""")
        await form.get_by_role("button", name="Search jobs").click()
        await panel.get_by_text("AutoPilot's search did not answer", exact=False).wait_for()
        check("A search that never reaches Apply's server says so and leaves the form ready",
              await form.get_by_role("button", name="Search jobs").is_enabled()
              and await panel.locator(".stale, [aria-busy=true]").count() == 0)
        await page.reload()
        await page.keyboard.press("Control+4")
        check("The last search's results come back after a reload",
              await panel.locator("li.agenda-row").count() == 2 and await form.get_by_label("Job board").input_value() == "all")
        check("A restored search keeps its board lines and the ZipRecruiter button",
              await panel.locator(".status-row").filter(has_text="Indeed").count() == 1
              and await panel.locator(".status-row.skipped").filter(has_text="ZipRecruiter")
              .get_by_role("button", name="Search on ZipRecruiter").count() == 1)
        await result.nth(1).locator(".listing-facts").get_by_text("Rising junior").wait_for()
        await result.nth(1).get_by_role("button", name="About the job").click()
        await result.nth(1).locator(".about-quals").wait_for()
        check("A saved description comes back after a reload without reading LinkedIn again",
              "Rising junior" in await result.nth(1).locator(".about-quals").inner_text() and linked.call_count == 1, linked.call_count)
        patch.stopall()
        await result.nth(0).get_by_role("button", name="About the job").click()
        await result.nth(0).get_by_text("did not include a description", exact=False).wait_for()
        check("A result without a description says so", await result.nth(0).get_by_role("button", name="Open posting").count() == 1)
        # several searches at once, merged; one company under two names is one job; off-topic titles sort last
        job_search._reset_linkedin_state()
        rows = [dict(listing, title="Marketing Intern", company="Acme", job_url="https://example.org/jobs/20", date_posted="2026-12-08"),
                dict(listing, title="Accounting Intern", company="The Port Authority of NY & NJ (PANYNJ)", location="Jersey City, NJ, USA",
                     job_url="https://example.org/jobs/21", date_posted="2026-12-02"),
                dict(listing, site="glassdoor", title="Accounting Intern", company="Port Authority of NY and NJ", location="Jersey City, NJ",
                     job_url="https://example.org/jobs/22", date_posted="2026-12-03"),
                dict(listing, title="2027 Summer Analyst Program", company="Big Bank", job_url="https://example.org/jobs/23",
                     date_posted="2026-12-01")]
        scrape.reset_mock()
        scrape.return_value = pd.DataFrame(rows)
        await form.get_by_label("Job title or keywords").fill("finance intern, accounting intern")
        await form.get_by_role("button", name="Search jobs").click()
        await result.get_by_text("Marketing Intern").wait_for()
        titles = await result.locator("strong").evaluate_all("els => els.map(e => e.firstChild.textContent)")
        check("Comma-separated keywords run one search each",
              sorted({c.kwargs["search_term"] for c in scrape.call_args_list}) == ["accounting intern", "finance intern"])
        check("Best match puts off-topic titles last and merges one company's two names",
              titles == ["Accounting Intern", "2027 Summer Analyst Program", "Marketing Intern"]
              and "Indeed, Glassdoor" in await result.nth(0).inner_text()
              and "loose match" in (await result.nth(2).inner_text()).lower(),   # the tag capitalizes itself in CSS
              [titles, (await result.nth(0).inner_text())[:300], (await result.nth(2).inner_text())[:300]])
        tools = panel.locator(".job-search-tools")
        await tools.get_by_label("Filter results").fill("port -marketing")
        await panel.get_by_text("Showing 1 of 3").wait_for()    # the filter redraws on the next frame
        check("The filter keeps words and drops -words", await result.count() == 1
              and "Showing 1 of 3" in await tools.inner_text())
        await tools.get_by_label("Filter results").fill("")
        await tools.get_by_label("Sort results").select_option("new")
        titles = await result.locator("strong").evaluate_all("els => els.map(e => e.firstChild.textContent)")
        check("Newest sort ignores the match level", titles[0] == "Marketing Intern", titles)
        await tools.get_by_label("Sort results").select_option("best")
        await page.evaluate("""() => { T.apps.push(cleanApp({ id: 'skip-acme', company: 'Acme', role: 'Marketing Intern',
            status: 'Skipped', date: today(), url: 'https://example.org/jobs/20' })); save(); refreshJobResults(); }""")
        check("Applied and skipped results hide by default", await result.count() == 2
              and "(1)" in await tools.inner_text())
        await tools.get_by_label("Hide applied and skipped", exact=False).uncheck()
        check("Unhiding shows them again", await result.count() == 3)
        await tools.get_by_label("Hide applied and skipped", exact=False).check()

        # LinkedIn walls off signed-out visitors: Open posting, Queue and Fill use the company's own link from its page
        html = ('<div class="show-more-less-html__markup"><p>Qualifications:</p><ul><li>3.0 GPA</li></ul></div>'
                '<code id="applyUrl" style="display: none"><!--"https://www.linkedin.com/jobs/view/externalApply/2?url='
                'https%3A%2F%2Fexample%2Eorg%2Fcompany%2F2%3Fsrc%3Dli&urlHash=x"--></code>')
        page_reply = type("R", (), {"status_code": 200, "text": html, "url": "https://www.linkedin.com/jobs/view/2"})()
        with patch("jobspy.util.RequestsRotating.get", return_value=page_reply):
            text, direct, _ = REAL_LINKEDIN_JOB("2")
        check("LinkedIn's page gives the description and the company's own apply link",
              "3.0 GPA" in text and direct == "https://example.org/company/2?src=li", [text, direct])
        check("LinkedIn's newer page data and its company-website link name the company link too",
              job_search.apply_link_in(r'x \"offsiteApplyUrl\":\"https://example.org/co/3?a=1&b=2\",\"y') == "https://example.org/co/3?a=1&b=2"
              and job_search.apply_link_in('<a href="https://www.linkedin.com/safety/go/?url=https%3A%2F%2Fexample.org%2Fco%2F4&amp;urlhash=x">')
              == "https://example.org/co/4"
              and job_search.apply_link_in('<a href="https://www.linkedin.com/safety/go/?url=https%3A%2F%2Fexample.org%2Fco%2F4">',
                                           redirects=False) == ""
              and job_search.apply_link_in('"offsiteApplyUrl":"https://www.linkedin.com/jobs/view/5"') == "")
        facts_page = type("R", (), {"status_code": 200, "url": "https://www.linkedin.com/jobs/view/7", "text":
                         '<html><head><title>DC Fabricators hiring Intern in Florence, NJ | LinkedIn</title></head><body>'
                         '<h1 class="top-card-layout__title">Intern</h1></body></html>'})()
        with patch("jobspy.util.RequestsRotating.get", return_value=facts_page):
            facts = job_search.linkedin_job_facts("https://www.linkedin.com/jobs/view/7/")
        check("A LinkedIn job's title, company and place come from its public page",
              facts == {"title": "Intern", "company": "DC Fabricators", "location": "Florence, NJ"}, facts)
        indeed_rows = pd.DataFrame([dict(listing, title="Intern", company="DC Fabricators Inc", location="Florence, NJ",
                                         site="indeed", job_url="https://www.indeed.com/viewjob?jk=1", job_url_direct=d)
                                    for d in ("https://www.indeed.com/applystart?jk=1", "https://example.org/dcf/intern")]
                                   + [dict(listing, title="Intern", company="Other Co", location="Florence, NJ", site="indeed",
                                           job_url="https://www.indeed.com/viewjob?jk=2", job_url_direct="https://example.org/other")])
        with patch("jobspy.scrape_jobs", return_value=indeed_rows) as indeed:
            found = job_search.elsewhere_link("Intern", "DC Fabricators", "Florence, NJ")
            missing = job_search.elsewhere_link("Analyst", "DC Fabricators", "Florence, NJ")
        check("A signed-out LinkedIn job's company link is found through the same job on Indeed",
              found == "https://example.org/dcf/intern" and missing == ""
              and indeed.call_args.kwargs["site_name"] == ["indeed"], [found, missing])
        job_search._reset_linkedin_state()
        scrape.return_value = pd.DataFrame([dict(listing, title="Finance Intern", company="Solo Co", site="linkedin",
                                                 job_url="https://www.linkedin.com/jobs/view/2", description=None)])
        with patch.object(job_search, "_linkedin_job", return_value=("", "https://example.org/company/2", [])):
            await form.get_by_role("button", name="Search jobs").click()
            await result.get_by_text("Solo Co", exact=False).wait_for()
            with patch.object(server.webbrowser, "open", return_value=True) as opened:
                async with page.expect_response(lambda r: r.url.endswith("/api/open")):
                    await result.get_by_role("button", name="Open posting").click()
                opened.assert_called_once_with("https://example.org/company/2")
            await result.get_by_role("button", name="Queue").click()
            queued = await page.evaluate("T.batch.items.filter(i => i.status === 'waiting').map(i => i.url)")
            check("A LinkedIn result opens and queues on the company's own site", "https://example.org/company/2" in queued, queued)
            check("The runner swaps a LinkedIn job link for the company's own link",
                  job_search.linkedin_apply_link("https://www.linkedin.com/jobs/view/2/") == "https://example.org/company/2")
        await page.evaluate("() => { T.apps = T.apps.filter(a => a.id !== 'skip-acme'); save(); }")
        await page.evaluate("""() => { T.apps = T.apps.filter(a => a.source !== 'jobspy');
            T.batch.items = T.batch.items.filter(i => !i.url.startsWith('https://example.org/')); save(); renderBatch(); renderSidebar(); }""")


async def recruiting_checks(page):
    await page.keyboard.press("Control+5")
    await page.click("#addFirm")
    await page.get_by_label("Company", exact=True).fill("EY")
    await page.locator("#modal select[name=status]").select_option("Reached out")
    await page.click("#modal .btn.primary")
    check("W5 target firm and status", "Reached out" in await page.inner_text("#firmList"))
    await page.click("#addChat")
    fields = {"Person": "Alex", "Firm": "EY", "Role / title": "Audit associate", "Date": "2099-12-01",
              "Time": "14:30", "Notes": "Discuss campus recruiting", "Follow-up date": "2099-12-03"}
    for label, value in fields.items():
        await page.get_by_label(label, exact=True).fill(value)
    await page.get_by_label("Thank-you sent").check()
    await page.click("#modal .btn.primary")
    await page.reload()
    chats = await page.inner_text("#chatList")
    check("W5 recruiting tab and chat survive reload", await page.is_visible("#view-recruiting") and
          all(s in chats for s in [*fields.values(), "Thank-you sent", "Scheduled"]))
    for selector, label in [("#chatList", "Alex"), ("#firmList", "EY")]:
        await page.locator(selector + " .recruit-row").click()
        await page.click("#modal .btn.danger")
        await page.click("#modal .btn.danger")
        await page.reload()
        check("W5 trash removes " + label, label not in await page.inner_text(selector))
        await page.click("#trashBtn")
        await page.get_by_role("button", name="Restore").click()
        await page.keyboard.press("Escape")
        check("W5 restore returns " + label, label in await page.inner_text(selector))


async def tracker_checks(page):
    await page.evaluate("""key => {
        const apps = Array.from({length:220}, (_, i) => ({id:'legacy-' + i, company:'Company ' + i,
            role:'Analyst', status:'Submitted', date:'2026-10-10'}));
        localStorage.setItem(key, JSON.stringify({apps, imported:T.imported, ui:{order:'asc'}}));
    }""", KEY)
    await page.reload()
    check("W5 migration preserves all 220 legacy IDs", await page.evaluate("""() =>
        T.apps.length === 220 && T.apps.every((a,i) => a.id === 'legacy-' + i && a.stage === 'Applied')
    """))
    rows = [
        ("offer", "2026-11-14", "Submitted", "Offer"),
        ("first", "2026-11-10", "Interview", None),
        ("oa", "2026-10-10", "Rejected", "Online assessment"),
        ("applied", "2026-10-08", "Submitted", None),
        ("skip", "2026-10-01", "Skipped", "Offer"),
        ("soon", "2026-10-04", "Saved", None),
        ("later", "2026-11-05", "Started", None),
        ("undated", "2026-11-06", "Ready to submit", None),
    ]
    apps = [dict(id=k, company=k, role="Finance Intern", date=date, status=status, stage=stage)
            for k, date, status, stage in rows]
    apps[5]["deadline"], apps[6]["deadline"] = "2026-12-01", "2026-12-03"
    # Preserve the replay key from the run completed earlier in this test.
    await page.evaluate("""([key, apps]) => localStorage.setItem(key, JSON.stringify({
        apps, imported: JSON.parse(localStorage.getItem(key)).imported, ui: {order:'asc', tab:'linkedin'}
    }))""", [KEY, apps])
    await page.reload()
    check("W5 legacy tab migrates", await page.is_visible("#view-recruiting"))
    await page.keyboard.press("Control+2")  # the tracker list shows beside ~/apply
    months = page.locator('[data-section="jobs"] .group-toggle')
    check("W5 months newest first, only newest expanded",
          [await b.get_attribute("aria-expanded") for b in await months.all()] == ["true", "false"]
          and "Nov 2026" in await months.first.inner_text() and "Oct 2026" in await months.last.inner_text())
    jobs = page.locator('[data-section="jobs"] [data-id]')
    ids = "els => els.map(e => e.dataset.id)"
    check("W5 newest applications first", await jobs.evaluate_all(ids) == ["offer", "first"])
    await months.last.click()
    await page.reload()
    check("W5 month expansion persists", await jobs.count() == 5)
    await page.click("#sortToggle")
    await page.reload()
    check("W5 sort migrates only once", "Oct 2026" in await months.first.inner_text())
    await page.click("#sortToggle")
    await page.locator(".status-filters button").filter(has_text="Submitted").click()
    check("W5 status filter counts and rows", await jobs.evaluate_all(ids) == ["offer", "applied"]
          and "2" in await page.locator('.status-filters [aria-pressed="true"]').inner_text())
    check("W5 upcoming sorted by deadline", await page.locator('[data-section="upcoming"] [data-id]').evaluate_all(ids)
          == ["soon", "later", "undated"])
    await page.keyboard.press("Control+6")
    funnel = await page.locator("#funnel .fn-stage title").evaluate_all("els => els.map(e => e.textContent)")
    check("W5 Ctrl+6 shows cumulative funnel and conversion rates", await page.is_visible("#view-stats")
          and [t.split(" (")[0] for t in funnel] == ["Applications: 4", "Online assessment: 3", "First round: 2",
                                                     "Second round: 1", "Final round: 1", "Offer: 1"], funnel)
    check("W5 response, rejection and interviews per 100", await page.locator(".metrics:not(.week) dd").all_inner_texts()
          == ["75%", "25%", "50"])
    check("W5 monthly bars use submitted applications",
          await page.locator("#trackerStats section:last-child .bar-row > span:last-child").all_inner_texts() == ["2", "2"])

    server.IMPORT_FILE.write_text(json.dumps({"apps": [dict(apps[0], id="trk-new", stage=None),
        dict(id="trk-prog", company="Northfield", role="Finance Fellowship", status="Submitted")],
        "queue": [{"id": "q1", "company": "EY"}]}), encoding="utf-8")
    await page.reload()
    await page.keyboard.press("Control+2")
    await page.locator('[data-section="programs"] [data-id="trk-prog"]').wait_for()
    # poll from here: wait_for_function evaluates a string, which the page's CSP refuses now and then
    for _ in range(40):
        if "Imported" in " ".join(await page.locator(".toast.ok").all_inner_texts()):
            break
        await page.wait_for_timeout(250)
    merged = await page.evaluate("[T.apps.length, (T.apps.find(a => a.id === 'offer') || {}).stage]")
    linkedin = await page.inner_text('[data-section="linkedin"]')
    check("W5 import merges, preserves stage and populates queue",
          merged == [9, "Offer"] and "to connect" in linkedin.lower() and not server.IMPORT_FILE.exists(),
          [merged, linkedin[:200], server.IMPORT_FILE.exists()])


async def productivity_checks(page, site, runner, in_runner, tmp, app_open):
    # Ctrl+K jumps to an application
    await page.keyboard.press("Control+k")
    await page.fill(".palette-input", "acme")
    await page.keyboard.press("Enter")
    check("W8 Ctrl+K finds and opens an application", (await page.inner_text("#modalTitle")) == "Acme Analytics")
    await page.keyboard.press("Escape")

    # right-click menu
    await page.locator('[data-section="upcoming"] .side-row[data-id]').first.click(button="right")
    menu = await page.locator("#ctxMenu .ctx-item").all_inner_texts()
    check("W8 right-click shows quick actions", menu[:3] == ["I submitted it", "Fill now", "Add to queue"]
          and "Set status: Interview" in menu, menu[:4])
    await page.keyboard.press("Escape")
    check("W8 Esc closes the menu", await page.is_hidden("#ctxMenu"))

    # today: its own tab, so a run's log on ~/apply never hides it
    await page.evaluate("welcome()")
    check("W8 ~/apply points to ~/today with the count", "need" in await page.inner_text("#todaySummary"),
          await page.inner_text("#todaySummary"))
    await page.evaluate("$('#blocks').replaceChildren(); stepBlock('Opening the link')")  # what a run does to ~/apply
    await page.keyboard.press("Control+1")
    check("W8 Ctrl+1 opens ~/today", await page.is_visible("#view-today") and not await page.is_visible("#view-apply"))
    agenda = await page.inner_text("#agenda")
    check("W8 today lists the application waiting on Submit", "Submit Acme Analytics" in agenda, agenda[:200])
    check("W8 ~/today tab shows how many things need you", (await page.inner_text("#todayCount")).strip().isdigit())
    await page.keyboard.press("Control+2")
    await page.evaluate("welcome()")
    await page.keyboard.press("Control+1")

    # application names link to their posting (or program page, or a web search when no link is saved)
    with patch.object(server.webbrowser, "open", return_value=True) as opened:
        async with page.expect_response(lambda r: r.url.endswith("/api/open")):
            await page.locator("#agenda .app-link", has_text="Acme Analytics").first.click()
        check("W8 Today name opens the posting in the browser", opened.call_args_list[-1].args[0] == f"{site}/posting.html",
              opened.call_args_list)
        check("W8 clicking the name does not navigate the app window", page.url.startswith("http://127.0.0.1"))
        await page.keyboard.press("Control+2")
        await page.evaluate("""() => { T.apps.push({id:'nolink', type:'program', company:'Pathway', role:'Leadership Summit', status:'Saved',
            date:'2026-11-01', created: Date.now(), url:'', info:''}); save(); renderSidebar(); }""")
        async with page.expect_response(lambda r: r.url.endswith("/api/open")):
            await page.locator('[data-section="programs"] .app-line', has_text="Leadership Summit").locator(".row-link").click()
        check("W8 no link saved: the name searches the web for it",
              "google.com/search?q=Pathway+Leadership+Summit" in opened.call_args_list[-1].args[0], opened.call_args_list[-1])
        await page.locator('[data-section="programs"] .side-row', has_text="Leadership Summit").click()
        await page.fill('#modal input[name="info"]', "https://example.org/pathway-summit")
        await page.click("#modal .btn.primary")
        async with page.expect_response(lambda r: r.url.endswith("/api/open")):
            await page.locator('[data-section="programs"] .app-line', has_text="Leadership Summit").locator(".row-link").click()
        check("W8 a saved program page wins", opened.call_args_list[-1].args[0] == "https://example.org/pathway-summit")
        bad = [app_open({"what": "web", "url": u})[0] for u in
               ["javascript:alert(1)", "https:///x", "https://a b.com", None, "file:///C:/x"]]
        check("W8 web opener refuses non-web links", bad == [400] * 5, bad)
    await page.evaluate("T.apps = T.apps.filter(a => a.id !== 'nolink'); save(); renderSidebar();")

    # a link added while a single fill runs goes next, alone (other waiting links stay put), and Stop holds it
    got = await page.evaluate("""async () => {
        const real = { batchNext, startRun }; let next = 0, started = [];
        batchNext = () => { next++; }; startRun = async (u) => { started.push(u); return true; };
        const saved = JSON.stringify(T.batch); const busy = S.busy, url = S.url;
        T.batch.items.push({ id: 'old1', url: 'https://jobs.example.org/old', label: 'old', status: 'waiting', note: '' });
        S.busy = true; S.url = 'https://jobs.example.org/now';
        $('#linkInput').value = 'https://jobs.example.org/now'; goPressed();
        const same = T.batch.items.filter(i => i.url.endsWith('/now')).length;
        $('#linkInput').value = 'https://jobs.example.org/next'; goPressed();
        const queued = [T.batch.active, T.batch.next.length, $('#linkInput').value];
        S.busy = false;
        handle({ type: 'finished', seq: 1e9, outcome: 'final page' });
        await new Promise(r => setTimeout(r, 1700));
        const first = [next, [...started], T.batch.items.find(i => i.id === 'old1').status, T.batch.next.length];
        T.batch.items = T.batch.items.filter(i => i.id !== 'old1'); T.batch.running = '';
        S.busy = true; $('#linkInput').value = 'https://jobs.example.org/third'; goPressed(); S.busy = false;
        handle({ type: 'stopped', seq: 1e9 + 1, text: 'Stopped.' });
        handle({ type: 'finished', seq: 1e9 + 2, outcome: 'stopped' });
        await new Promise(r => setTimeout(r, 1700));
        const again = [...document.querySelectorAll('#blocks .btn')].some(b => b.textContent === 'Fill again');
        const afterStop = [started.length, T.batch.next.length];
        batchNext = real.batchNext; startRun = real.startRun;
        T.batch = JSON.parse(saved); S.busy = busy; S.url = url; save(); renderBatch(); setRunState('idle');
        return [same, queued, first, afterStop, again];
    }""")
    check("W8 Enter while a fill runs puts the new link next (not the one filling, not the whole queue)",
          got[0] == 0 and got[1] == [False, 1, ""] and got[2] == [0, ["https://jobs.example.org/next"], "waiting", 0], got)
    check("W8 Stop on a single fill holds the next link, and the stopped block offers Fill again",
          got[3] == [1, 0] and got[4], got)

    # Stop turns into Delete once the run has stopped (Trash, queue row, tab), and back
    got = await page.evaluate("""async () => {
        const real = { api, stop }, saved = JSON.stringify(T), s = { ...S }, calls = [];
        api = async (p, b) => { calls.push([p, b]); return {}; };
        const btn = $('#stopBtn'), look = () => [btn.textContent, btn.disabled];
        const wait = (ms) => new Promise(r => setTimeout(r, ms));
        const U = 'https://jobs.example.org/del', out = {};
        let seq = 2e9, run = 900;
        const go = (...evs) => evs.forEach((e) => handle({ seq: ++seq, run, ...e }));
        const begin = (kind) => { run++; T.batch.items = [{ id: 'd1', url: U, label: 'Del Co', status: 'running', note: '' }]; T.batch.running = 'd1';
          T.batch.active = false; T.batch.next = [];
          if (kind === 'tracked') T.apps.push(cleanApp({ id: 'del-app', company: 'Del Co', role: 'Intern', status: 'Saved', url: U }));
          go({ type: 'start', url: U }); };
        const inTrash = () => T.trash.filter((t) => normUrl(t.item.url) === normUrl(U)).length;
        begin('tracked'); out.running = look();
        go({ type: 'stopped', text: 'Stopped.' }, { type: 'finished', outcome: 'stopped' }); out.stopped = look();
        btn.click(); out.doubleClick = inTrash();
        await wait(650); btn.click();
        out.deleted = [inTrash(), T.apps.some((a) => a.id === 'del-app'), T.batch.items.length, ...look()];
        out.closed = calls.some(([p, b]) => p === '/api/close_run' && b.urls.includes(U));
        out.log = [...document.querySelectorAll('#blocks .block-cmd')].pop().textContent;
        const undo = [...document.querySelectorAll('#toasts .toast-btn')].pop(); undo.click();
        out.undone = [inTrash(), T.apps.some((a) => a.id === 'del-app'), T.batch.items.length];
        T.apps = T.apps.filter((a) => a.id !== 'del-app');
        begin('untracked'); out.reset = look();
        calls.length = 0; btn.dispatchEvent(new MouseEvent('click', { shiftKey: true, bubbles: true }));
        await wait(20); out.shiftCalls = calls.map((c) => c[0]).filter((p) => p === '/api/stop').length;
        go({ type: 'stopped', text: 'Stopped.' }, { type: 'finished', outcome: 'stopped' });
        out.shift = [inTrash(), T.batch.items.length, ...look()];
        begin(); go({ type: 'done', dry: true, text: 'x', log: {} }, { type: 'finished', outcome: 'final page' }); out.done = look();
        begin(); go({ type: 'error', text: 'x' }, { type: 'finished', outcome: 'error' }); out.error = look();
        begin(); T.batch.active = true; T.batch.items.push({ id: 'd2', url: U + '2', label: 'n', status: 'waiting', note: '' });
        const bn = batchNext; batchNext = () => {};
        go({ type: 'error', text: 'x' }, { type: 'finished', outcome: 'error' }); out.queueGoing = look();
        await wait(1600); batchNext = bn;
        api = real.api; Object.assign(T, JSON.parse(saved)); Object.assign(S, s); S.over = false;
        $('#toasts').replaceChildren(); save(); renderSidebar(); renderBatch(); setRunState('idle');
        return out;
    }""")
    check("W8 Stop turns into Delete when the run stops or fails, and back on a new run; never after a finished fill",
          got["running"] == ["Stop", False] and got["stopped"] == ["Delete", False] and got["reset"] == ["Stop", False]
          and got["done"] == ["Stop", True] and got["error"] == ["Delete", False] and got["queueGoing"] == ["Stop", True], got)
    check("W8 Delete moves the application to Trash, drops its queue row, closes its tab and can be undone",
          got["doubleClick"] == 0 and got["deleted"] == [1, False, 0, "Stop", True] and got["closed"]
          and got["log"] == "Deleted Del Co. In Trash." and got["undone"] == [0, True, 1], got)
    check("W8 Shift+click on Stop stops and deletes in one go", got["shiftCalls"] == 1 and got["shift"] == [1, 0, "Stop", True], got)

    # Stop ends the filling of a page right away, not once the page is full
    async def stop_mid_fill():
        runner.stopped = False
        runner.stop_event.clear()
        asyncio.get_running_loop().call_later(0.2, runner.stop)
        t0 = asyncio.get_running_loop().time()
        try:
            await runner.stoppable(asyncio.sleep(20))
            return "went on"
        except Stopped:
            return asyncio.get_running_loop().time() - t0
        finally:
            runner.stopped = False
            runner.stop_event.clear()
    took = await asyncio.to_thread(in_runner, stop_mid_fill())
    check("W8 Stop ends a page that is still filling right away", isinstance(took, float) and took < 2, took)

    # the queue: two links, Shift+Enter, Start queue, each stops on its final page
    check("W8 job ids in links stay apart, tracking parameters do not", await page.evaluate(
        "normUrl('https://a.com/careers?gh_jid=1') !== normUrl('https://a.com/careers?gh_jid=2') && "
        "normUrl('https://www.a.com/careers/?utm_source=x&gh_jid=1') === normUrl('https://a.com/careers?gh_jid=1')"))
    links = [f"{site}/posting.html?ref=1", f"{site}/posting.html?ref=2"]  # same posting, tracking links
    await page.fill("#linkInput", " ".join(links))
    await page.press("#linkInput", "Shift+Enter")
    check("W8 Shift+Enter queues both links", await page.locator(".batch-row").count() == 2
          and await page.input_value("#linkInput") == "")
    await page.get_by_role("button", name="Start queue").click()
    for _ in range(300):
        state = await page.evaluate("[T.batch.active, T.batch.running, T.batch.items.map(i => i.status)]")
        if not state[0] and not state[1]:
            break
        if await page.locator(".block.pause:not(.resolved)").count():
            try:
                in_runner(runner.page.fill("#badge", "B-1234"))
            except Exception:
                pass
            await page.click(".block.pause:not(.resolved) .btn.amber")
        await page.wait_for_timeout(1000)
    statuses = await page.evaluate("T.batch.items.map(i => i.status)")
    check("W8 queue filled both links to their final pages", statuses == ["ready", "ready"], state)
    tabs = in_runner(asyncio.sleep(0, runner.context.pages))
    finals = [p for p in tabs if p.url.split("?")[0].endswith("step3.html")]
    check("W8 each queued application waits in its own tab", len(finals) >= 3, [p.url for p in tabs])
    check("W8 queue submitted nothing", in_runner(runner.page.evaluate("() => !localStorage.submitted")))

    # Fill again on a ready row: its tab was closed, so fill it again from the link and stop on the final page
    ready_url = await page.evaluate("T.batch.items[0].url")
    shown = (await page.evaluate(f"api('/api/show_run', {{url: {json.dumps(ready_url)}}})")).get("shown")
    check("W8b ready row has Show tab and Fill again", await page.locator(".batch-row.bs-ready").first.locator(".btn", has_text="Show tab").count() == 1
          and await page.locator(".batch-row.bs-ready").first.locator(".icon-btn[aria-label='Fill again']").count() == 1)
    finals_before = len([p for p in in_runner(asyncio.sleep(0, runner.context.pages)) if not p.is_closed() and p.url.split("?")[0].endswith("step3.html")])
    await page.locator(".batch-row.bs-ready").first.locator(".icon-btn[aria-label='Fill again']").click()
    for _ in range(120):
        state = await page.evaluate("[T.batch.running, T.batch.items.map(i => i.status)]")
        if not state[0] and state[1][0] != "waiting":
            break
        if await page.locator(".block.pause:not(.resolved)").count():
            try:
                in_runner(runner.page.fill("#badge", "B-1234"))
            except Exception:
                pass
            await page.click(".block.pause:not(.resolved) .btn.amber")
        await page.wait_for_timeout(1000)
    statuses = await page.evaluate("T.batch.items.map(i => i.status)")
    check("W8b Fill again refills it to its final page", statuses == ["ready", "ready"], (shown, state))
    finals_after = len([p for p in in_runner(asyncio.sleep(0, runner.context.pages)) if not p.is_closed() and p.url.split("?")[0].endswith("step3.html")])
    check("W8b Fill again opens a new final-page tab", finals_after == finals_before + 1, (finals_before, finals_after))
    check("W8b Fill again submitted nothing", in_runner(runner.page.evaluate("() => !localStorage.submitted")))

    # Skip: changed my mind on a filled application. Kept as Skipped, off the queue and Today, its tab closed, Undo restores it
    def open_tabs():
        return [p for p in in_runner(asyncio.sleep(0, runner.context.pages)) if not p.is_closed()]
    before = len(open_tabs())
    await page.locator(".batch-row .btn", has_text="Skip").first.click()
    await page.wait_for_timeout(1000)
    acme = await page.evaluate("T.apps.filter(a => a.company === 'Acme Analytics').map(a => [a.status, a.skippedFrom])")
    check("W9 Skip keeps the application as Skipped", acme == [["Skipped", "Ready to submit"]], acme)
    check("W9 Skip takes it off the queue", await page.evaluate("T.batch.items.length") == 0)
    left = open_tabs()
    check("W9 Skip closes the tabs it was filled in", len(left) == before - 3, (before, [p.url for p in left]))
    check("W9 Skip submitted nothing", all(in_runner(p.evaluate("() => !localStorage.submitted")) for p in left if p.url.startswith(site)))
    today_apps = "agendaItems().map(i => i.app && i.app.company)"
    check("W9 Skip takes it off Today", "Acme Analytics" not in await page.evaluate(today_apps))
    await page.locator(".toast .toast-btn", has_text="Undo").click()
    acme = await page.evaluate("T.apps.filter(a => a.company === 'Acme Analytics').map(a => a.status)")
    check("W9 Undo restores the status it had", acme == ["Ready to submit"], acme)
    check("W9 restored application is back on Today", "Acme Analytics" in await page.evaluate(today_apps))

    # I submitted it, then the duplicate guard
    await page.locator(".block.done .btn", has_text="I submitted it").last.click()
    acme = await page.evaluate("T.apps.filter(a => a.company === 'Acme Analytics').map(a => [a.status, a.stage])")
    check("W8 'I submitted it' marks the application", acme == [["Submitted", "Applied"]], acme)
    await page.fill("#linkInput", f"{site}/posting.html")
    await page.press("#linkInput", "Enter")
    await page.wait_for_selector("#modal:not([hidden])")
    check("W8 duplicate guard asks before filling a submitted application",
          (await page.inner_text("#modalTitle")) == "Already applied?" and await page.inner_text("#runState") != "working")
    await page.keyboard.press("Escape")
    await page.fill("#linkInput", "")
    added = await page.evaluate(f"addToBatch(['{site}/posting.html?ref=3'], {{quiet: true}})")
    check("W8 queue skips applications already submitted", added == 0)

    # a pause does not hold up the queue: the first moves on by itself, the second by "Skip to next"
    unclear = [f"{site}/unclear_apply.html?q=1", f"{site}/unclear_apply.html?q=2"]
    await page.evaluate("S.parkAfterMs = 1500")
    await page.evaluate(f"addToBatch({json.dumps(unclear)}, {{quiet: true}}); startBatch()")
    skipped_by_hand = False
    for _ in range(120):
        state = await page.evaluate("[T.batch.active, T.batch.running, T.batch.items.map(i => i.status)]")
        if not state[0] and not state[1]:
            break
        if state[2] == ["paused", "running"] and not skipped_by_hand:
            skip_btn = page.locator(".block.pause:not(.resolved) .btn", has_text="Skip to next")
            if await skip_btn.count():
                await skip_btn.click()
                skipped_by_hand = True
        await page.wait_for_timeout(250)
    parked = await page.evaluate("T.batch.items.map(i => [i.status, i.note.startsWith('Needs you')])")
    check("W10 queue moves past pauses, each left as needs you", parked == [["paused", True], ["paused", True]], parked)
    check("W10 Skip to next button worked", skipped_by_hand)
    check("W10 parked runs leave the run idle", await page.text_content("#runState") == "idle")
    tabs = [p for p in in_runner(asyncio.sleep(0, runner.context.pages)) if not p.is_closed()]
    check("W10 parked applications keep their tabs open", sum("unclear_apply" in p.url for p in tabs) == 2, [p.url for p in tabs])
    check("W10 parked applications submitted nothing", all(in_runner(p.evaluate("() => !localStorage.submitted")) for p in tabs if "unclear_apply" in p.url))
    check("W10 Show tab finds the parked tab", (await page.evaluate(f"api('/api/show_run', {{url: {json.dumps(unclear[0])}}})")).get("shown") is True)
    await page.locator(".batch-row.bs-paused .icon-btn[aria-label='Fill again']").first.click()
    check("W10 Fill again puts it back in the queue", await page.evaluate("T.batch.items[0].status") == "waiting")
    redo = page.locator(".batch-row.bs-waiting .icon-btn[aria-label='Fill again']")
    check("W10b a waiting row (queue stopped) has the Fill again icon", await redo.count() == 1)
    await redo.first.click()
    await page.wait_for_timeout(1500)
    state = await page.evaluate("[T.batch.active, T.batch.items.map(i => i.status)]")
    check("W10b Fill again fills that one now without starting the queue", state == [False, ["running", "paused"]], state)
    await page.evaluate("api('/api/stop', {})")
    for _ in range(60):
        if await page.inner_text("#runState") == "idle":
            break
        await page.wait_for_timeout(250)
    await page.evaluate("T.batch.items = []; save(); renderBatch(); S.parkAfterMs = 60000")

    # saved answers: approve everything shown in one click
    await page.click("#answersBtn")
    approve = page.locator("#modal .answers-tools .btn.primary")
    await approve.wait_for()
    await page.fill("#modal .answers-search", "zzzz-no-match")
    check("W8 answers search filters", "No saved answers match" in await page.inner_text("#modalBody"))
    await page.fill("#modal .answers-search", "")
    await approve.click()
    for _ in range(20):
        if await page.is_hidden("#reviewBadge"):
            break
        await page.wait_for_timeout(250)
    check("W8 approve all shown clears the review badge", await page.is_hidden("#reviewBadge"))
    await page.keyboard.press("Escape")

    # accounts list and the fix list open from Ctrl+K, and never show a password
    await page.evaluate("openAccounts()")
    await page.wait_for_selector("#modal:not([hidden])")
    acct_text = await page.inner_text("#modal")
    check("W10 accounts list shows the saved sign-in without its password", "127.0.0.1" in acct_text and "Passwords stay encrypted" in acct_text, acct_text[:200])
    await page.keyboard.press("Escape")
    await page.evaluate("openFixList()")
    await page.wait_for_selector("#modal:not([hidden])")
    check("W10 fix list shows the field that stopped a run", "Badge number" in await page.inner_text("#modal"))
    await page.keyboard.press("Escape")
    fit = await page.evaluate("""[fitScore({role: 'Summer Analyst Intern, Investment Banking', location: 'New York, NY'}),
        fitScore({role: 'Senior Manager, Software', location: 'Austin'})]""")
    check("W10 fit score ranks a NYC finance internship above a senior role", fit[0] >= 4 and fit[1] == 0, fit)

    # backup a few seconds after a change, listed and restorable
    for _ in range(20):
        if list((tmp / "backups").glob("tracker-*.json")):
            break
        await page.wait_for_timeout(500)
    files = list((tmp / "backups").glob("tracker-*.json"))
    check("W8 tracker backed up to a dated file", len(files) == 1
          and "Acme Analytics" in files[0].read_text(encoding="utf-8"), files)
    await page.evaluate("openBackups()")
    await page.wait_for_selector("#modal .table")
    check("W8 backups dialog lists it", await page.locator("#modal tbody tr").count() == 1)
    await page.keyboard.press("Escape")

    # CSV export
    await page.evaluate("exportCsv()")
    for _ in range(20):
        if list((tmp / "exports").glob("applications-*.csv")):
            break
        await page.wait_for_timeout(250)
    csvs = list((tmp / "exports").glob("applications-*.csv"))
    check("W8 CSV export written", len(csvs) == 1 and "Acme Analytics" in csvs[0].read_text(encoding="utf-8-sig"))

    # ping only when the window is in the background
    flashed = await page.evaluate("""() => {
        let n = 0;
        window.pywebview = {api: {flash: async () => { n++; }}};
        ping('pause');                                  // focused: no ping
        const real = document.hasFocus;
        document.hasFocus = () => false;
        ping('pause');                                  // background: ping
        T.ui.ping = false; ping('pause');               // turned off: no ping
        T.ui.ping = true; document.hasFocus = real; delete window.pywebview;
        return n;
    }""")
    check("W8 ping flashes only in the background and when on", flashed == 1, flashed)


async def main():
    srv, base = serve()
    tmp = Path(tempfile.mkdtemp(prefix="apply_web_"))
    paths.RUNS, paths.HISTORY = tmp / "runs", tmp / "history.json"
    paths.UNKNOWN_FIELDS = tmp / "unknown_fields.jsonl"
    server.IMPORT_FILE = tmp / "tracker.json"
    server.NEW_JOBS = tmp / "new_jobs.json"
    server.BACKUP_DIR, server.EXPORT_DIR = tmp / "backups", tmp / "exports"
    server.DRAFTS_STATE = tmp / "drafts.json"
    job_search.DESCRIPTIONS, job_search._descriptions = tmp / "job_descriptions.json", None
    job_search.PLACES, job_search._places = tmp / "places.json", {"new york": None}
    job_search._geo = lambda path: None        # no lookups on the internet during tests (one check fakes them)
    company_boards.COMPANIES = tmp / "companies.json"   # no company sites listed: no reads on the internet (one check fakes them)
    career_boards.load_boards = lambda: []              # nor career boards: never the live ACCA site
    job_search._linkedin_job = lambda job_id: ("", "", ["no LinkedIn during tests"])
    store = answers.AnswerStore(tmp / "answers.json")
    vault = credentials.Vault(tmp / "creds.dat")
    os.environ["FAKE_CLAUDE_CALLS"] = str(tmp / "claude_calls.jsonl")
    runner = Runner(lambda e: None, store, vault, claude_command=[sys.executable, str(HERE / "fake_claude.py")],
                    browser_profile=tmp / "browser", headless=not os.environ.get("HEADED"))
    runner._gmail = lambda: GmailStub(f"{base}/autopilot/tests/mock_site/activate.html")
    runner.settle_timeout = 6
    runner.unknown_path = tmp / "unknown_fields.jsonl"
    worker = Worker(lambda e: None, store, vault, runner=runner)
    from autopilot import mail_status
    app = server.App(port=0, worker=worker, store=store,
                     mail=mail_status.MailSync(state_path=tmp / "mail_status.json", scanner=lambda days: []))   # never real Gmail
    app._reveal = lambda folder: None   # do not open Explorer during tests
    job_search.signed_search = None     # never Alex's signed-in LinkedIn during tests
    httpd = app.serve()
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{app.port}/"
    site = f"{base}/autopilot/tests/mock_site"

    def in_runner(coro):  # run something on the runner's own browser (it lives on the worker's loop)
        return asyncio.run_coroutine_threadsafe(coro, worker.loop).result(30)

    errors = []
    try:
        print("W1. Server safety")
        check("W1 API refuses calls without the token", raw_get(url + "api/status") == 403)
        check("W1 API refuses a foreign Host header",
              raw_get(url + "api/status", {"Host": "evil.example", "X-AutoPilot-Token": app.token}) == 403)
        check("W1 API answers with the token", raw_get(url + "api/status", {"X-AutoPilot-Token": app.token}) == 200)

        with patch.object(server.webbrowser, "open") as opened:
            invalid = [None, {}, "http://www.linkedin.com/search/results/people/?keywords=EY",
                       "https://www.linkedin.com.example/search/results/people/?keywords=EY",
                       "https://www.linkedin.com@elsewhere.example/search/results/people/?keywords=EY",
                       "https://www.linkedin.com:443/search/results/people/?keywords=EY",
                       "https://www.linkedin.com/redirect?url=elsewhere"]
            check("W1 external opener rejects malformed and non-search URLs",
                  all(app.open_thing({"what": "url", "url": v})[0] == 400 for v in invalid) and not opened.called)

        async with async_playwright() as pw:
            browser = await pw.chromium.launch(channel="chrome", headless=not os.environ.get("HEADED"))
            ctx = await browser.new_context(viewport={"width": 1320, "height": 860})
            page = await ctx.new_page()
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
            missing = []   # which address a "Failed to load resource" was
            page.on("response", lambda r: missing.append(r.url) if r.status == 404 else None)
            await page.goto(url)

            print("W2. Layout and tabs")
            # header: tabs, the ~/today count, search, pill and icons fit side by side at any width (no overlap, no clipping)
            await page.evaluate("document.querySelector('#todayCount').textContent = '15'; document.getElementById('winCtrls').hidden = false")  # as in the desktop window
            bad = []
            for width in (1600, 1320, 1180, 1050, 960, 860, 760, 660, 560):
                await page.set_viewport_size({"width": width, "height": 860})
                await page.wait_for_timeout(50)
                problem = await page.evaluate("""() => {
                  const bar = document.querySelector('.tabbar').getBoundingClientRect();
                  const tabs = document.querySelector('.tabs').getBoundingClientRect();
                  const items = [...document.querySelectorAll('#sideOpen, .tab-tools > *, .win-ctrls:not([hidden]) > *')]
                    .filter((e) => e.offsetParent).map((e) => [e.id || e.className, e.getBoundingClientRect()]);
                  const out = items.filter(([, r]) => r.right > bar.right + 0.5 || r.left < bar.left - 0.5).map(([n]) => 'clipped ' + n);
                  for (let i = 1; i < items.length; i++) if (items[i][1].left < items[i - 1][1].right - 0.5) out.push('overlap ' + items[i][0]);
                  const first = document.querySelector('.tab-tools').getBoundingClientRect();
                  if (tabs.right > first.left + 0.5) out.push('tabs run into search');
                  const strip = document.querySelector('.tabs');  // too narrow for every tab: the strip scrolls, it never spills
                  if (strip.scrollWidth > strip.clientWidth + 1 && (getComputedStyle(strip).overflowX === 'visible' || innerWidth >= 640)) out.push('tabs cut off');
                  return out.join(', ');
                }""")
                if problem:
                    bad.append(f"{width}px: {problem}")
                if os.environ.get("HEADER_SHOTS"):  # look at it: HEADER_SHOTS=<folder>
                    await page.screenshot(path=os.path.join(os.environ["HEADER_SHOTS"], f"header_{width}.png"),
                                          clip={"x": 0, "y": 0, "width": width, "height": 46})
            await page.set_viewport_size({"width": 1320, "height": 860})
            await page.evaluate("document.getElementById('winCtrls').hidden = true; renderAgenda()")
            check("W2 header fits without overlap or clipping from 560 to 1600px", not bad, bad)
            names = await page.locator(".section-head .name").all_inner_texts()
            check("W2 sidebar has the four sections",
                  names == ["Job Applications", "Upcoming Applications", "Program Applications", "LinkedIn"], names)
            await page.click("#tab-recruiting")
            check("W2 click switches to ~/recruiting", await page.is_visible("#view-recruiting") and not await page.is_visible("#view-apply"))
            await page.keyboard.press("Control+2")
            check("W2 Ctrl+2 switches back to ~/apply",
                  await page.is_visible("#view-apply") and await page.get_attribute("#tab-apply", "aria-selected") == "true")
            await page.keyboard.press("Control+5")
            check("W2 Ctrl+5 switches to ~/recruiting", await page.is_visible("#view-recruiting"))
            await page.keyboard.press("Control+2")
            await page.keyboard.press("Control+b")
            check("W2 Ctrl+B hides the sidebar", await page.evaluate("document.getElementById('app').classList.contains('side-hidden')"))
            await page.keyboard.press("Control+b")

            print("W3. Pasting a link runs the existing workflow")
            redirect = "https://www.linkedin.com/safety/go/?" + urlencode({"url": f"{site}/posting.html"})
            await page.fill("#linkInput", redirect)
            await page.press("#linkInput", "Enter")
            await page.wait_for_selector(".block.pause", timeout=180000)
            pause_text = await page.inner_text(".block.pause")
            check("W3 paused for the unknown required question", "Badge number" in pause_text, pause_text[:120])
            in_runner(runner.page.fill("#badge", "B-1234"))
            await page.click(".block.pause .btn.amber")
            await page.wait_for_selector(".block.done", timeout=180000)
            check("W3 Apply unwraps the LinkedIn redirect", runner.log.get("opened") == f"{site}/posting.html")
            check("W3 reached the final page", "Ready for your review and Submit" in await page.inner_text(".block.done"))
            check("W3 did not submit", in_runner(runner.page.evaluate("() => !localStorage.submitted")))
            sheet = await page.inner_text(".block.done .review-sheet summary")
            check("W3 review sheet lists what to check before Submit", "Review sheet:" in sheet and "filled from your profile" in sheet, sheet)
            check("W3 runner is on the Review page", runner.page.url.split("?")[0].endswith("step3.html"), runner.page.url)
            stats = await page.inner_text("#stats")
            check("W3 stats shown", "filled" in stats and "page" in stats, stats)
            check("W3 run state says ready", (await page.text_content("#runState")) == "ready for Submit")

            print("W4. Tracker")
            jobs = page.locator('[data-section="upcoming"] [data-id]')
            await jobs.first.wait_for()
            check("W4 finished run added to Upcoming Applications", "Acme Analytics" in await jobs.first.inner_text()
                  and await page.locator('[data-section="jobs"] [data-id]').count() == 0)
            await page.reload()
            await page.wait_for_selector(".block.done", timeout=15000)
            check("W4 entry survives a reload, no duplicate", await jobs.count() == 1, await jobs.count())
            check("W4 last run shown again after reload", await page.is_visible(".block.done"))

            # add a program with a deadline in 2 days through the + button
            await page.hover('[data-section="programs"] .section-head')
            await page.click('[data-section="programs"] .section-head .icon-btn')
            await page.fill('#modal input[name="company"]', "Pathway")
            await page.fill('#modal input[name="role"]', "Accounting Leadership Program")
            due = await page.evaluate("(() => { const d = new Date(Date.now() + 2 * 864e5); "
                                      "return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0'); })()")
            await page.fill('#modal input[name="deadline"]', due)
            await page.click("#modal .btn.primary")
            await page.reload()
            check("W4 added program persists",
                  "Pathway" in await page.inner_text('[data-section="programs"]'))
            badge = page.locator('[data-section="programs"] .due')
            check("W4 deadline listed and highlighted", await badge.count() == 1 and
                  "urgent" in (await badge.get_attribute("class")) and "in 2d" in await badge.inner_text())

            await jobs.first.click()
            await page.get_by_label("Notes", exact=True).fill("Follow up after finals")
            await page.get_by_text("Find people on LinkedIn", exact=True).click()
            with patch.object(server.webbrowser, "open", return_value=True) as opened:
                for button in await page.locator(".search-links button").all():
                    async with page.expect_response(lambda r: r.url.endswith("/api/open")):
                        await button.click()
                keywords = [parse_qs(urlsplit(c.args[0]).query)["keywords"][0] for c in opened.call_args_list]
                check("W4 five company-specific LinkedIn searches", len(keywords) == 5
                      and all("Acme Analytics" in k for k in keywords)
                      and all(any(term in k for k in keywords) for term in ["Northfield", "Pathway", "recruiter", "analyst", "Northfield"]))
            await page.locator(".application-people").get_by_text("Add person").click()
            check("W4 person inherits application and company", await page.locator('[name="company"]').input_value() == "Acme Analytics"
                  and bool(await page.locator('[name="appId"]').input_value()))
            await page.fill('#modal input[name="name"]', "Test Person")
            await page.keyboard.press("Control+Enter")
            check("W4 application draft retained", await page.get_by_label("Notes", exact=True).input_value() == "Follow up after finals"
                  and "Test Person" in await page.inner_text(".application-people"))
            await page.click("#modal .btn.primary")
            await page.reload()
            check("W4 person persists under company in LinkedIn", "Test Person" in await page.inner_text('[data-section="linkedin"] .group'))
            await page.locator('[data-section="upcoming"] .people-toggle').first.click()
            check("W4 person nested under application", "Test Person" in await page.inner_text('[data-section="upcoming"] .linked-people'))

            # trash and restore
            await page.click('[data-section="programs"] .side-row')
            await page.click("#modal .btn.danger")
            await page.click("#modal .btn.danger")
            check("W4 trash removes the entry", "Pathway" not in await page.inner_text('[data-section="programs"]'))
            await page.keyboard.press("Control+2")  # the trash sits under the tracker, on ~/apply
            await page.click("#trashBtn")
            await page.click('#modal .table .btn:has-text("Restore")')
            await page.keyboard.press("Escape")
            check("W4 restore brings it back", "Pathway" in await page.inner_text('[data-section="programs"]'))

            print("W8. Productivity: Ctrl+K, quick actions, today, queue, duplicates, answers, backups, export, ping")
            await productivity_checks(page, site, runner, in_runner, tmp, app.open_thing)

            print("W5. Recruiting and stats")
            await recruiting_checks(page)
            await tracker_checks(page)

            print("W9. Job finder results land in the tracker and Today")
            with patch.object(job_search, "LINKEDIN_GAP", 0), patch.object(job_search, "RETRY_BACKOFF", 0):
                board_checks()
                await jobspy_checks(page)
                job_search._reset_linkedin_state()
                await company_checks(page)
                job_search._reset_linkedin_state()
            found = await page.evaluate("today()")
            server.NEW_JOBS.write_text(json.dumps([{"id": "find:https://example.com/jobs/1", "company": "Finder Capital",
                "role": "2028 Summer Analyst", "location": "New York, NY", "posted": "2026-11-30",
                "url": "https://example.com/jobs/1", "found": found},
                {"id": "find:https://example.com/jobs/2", "company": "Local Savings Bank", "role": "Part Time Teller",
                 "location": "Lakeside, NJ · 1.4 mi · $21/hr · Part time", "posted": "", "kind": "local",
                 "url": "https://example.com/jobs/2", "found": found}]), encoding="utf-8")
            await page.evaluate("importNewJobs()")
            await page.evaluate("importNewJobs()")
            got = await page.evaluate("T.apps.filter(a => a.company === 'Finder Capital').map(a => [a.status, a.source])")
            check("W9 new role added once as Saved", got == [["Saved", "finder"]], got)
            got = await page.evaluate("T.apps.filter(a => a.company === 'Local Savings Bank').map(a => [a.status, a.source])")
            check("W9 local job added once as Saved, tagged local", got == [["Saved", "local"]], got)
            check("W9 local job kept out of Today", not await page.evaluate(
                "agendaItems().some(i => i.app && i.app.company === 'Local Savings Bank')"))
            await page.keyboard.press("Control+4")
            jobs = await page.inner_text("#paidJobs")
            check("W9 Ctrl+4 opens ~/jobs with the local job, distance and pay",
                  await page.is_visible("#view-jobs") and "Local Savings Bank" in jobs and "1.4 mi" in jobs and "$21/hr" in jobs, jobs[:300])
            check("W9 ~/jobs tab counts new paid jobs", (await page.inner_text("#jobsCount")).strip() == "1")
            check("W9 finance posting not in ~/jobs", "Finder Capital" not in jobs)
            await page.click('#paidJobs .paid-filters button:has-text("Remote only")')
            check("W9 Remote only filter hides the branch job", "Local Savings Bank" not in await page.inner_text("#paidJobs"))
            await page.click('#paidJobs .paid-filters button:has-text("Within 5 mi")')
            check("W9 new role listed in Today", await page.evaluate(
                "agendaItems().some(i => i.tag === 'new' && i.app && i.app.company === 'Finder Capital')"))
            await page.reload()
            await page.wait_for_function("typeof T !== 'undefined' && T.apps.length > 0")
            check("W9 not added again after a reload",
                  await page.evaluate("T.apps.filter(a => a.company === 'Finder Capital').length") == 1)

            print("W6. Bad saved data")
            await page.evaluate(f"localStorage.setItem('{KEY}', '{{not json')")
            await page.reload()
            await page.wait_for_selector(".toast.warn")
            toast_text = await page.inner_text(".toasts")
            backups = await page.evaluate(f"Object.keys(localStorage).filter(k => k.startsWith('{KEY}.corrupt.')).length")
            check("W6 corrupt data: warning shown and a backup kept", "could not be read" in toast_text and backups == 1, toast_text[:150])
            check("W6 corrupt data: page still works", await page.locator(".section-head").count() == 4)
            await page.evaluate(f"""localStorage.setItem('{KEY}', JSON.stringify({{version: 1,
                apps: [{{id: 'a1', type: 'job', company: 'Good Co', role: 'Intern', status: 'Submitted', date: '2026-11-01'}},
                       {{garbage: true}}, 'nope'], people: 'not a list', ui: {{tab: 'weird', sidebar: 'x'}}}}))""")
            await page.reload()
            await page.wait_for_selector(".toast.warn")
            check("W6 partly bad data: good entry kept, bad ones skipped",
                  "Good Co" in await page.inner_text('[data-section="jobs"]') and "2 unreadable" in await page.inner_text(".toasts"))
            await page.evaluate("""key => localStorage.setItem(key, JSON.stringify({
                apps: [{id:'a', company:'EY', status:'Interview', stage:{}, created:1e30}],
                people: [{id:'p',name:'Pat',appId:[]}], firms:[null,{id:'f',company:'EY',status:22,notes:{}}],
                chats:[false,{id:'c',person:'Alex',status:'lost',time:'40:90',date:[],followup:'tomorrow',thankYou:'yes'}],
                trash:[{kind:'chat',item:{id:'t',person:'Lee',time:[]}}, {kind:'other',item:{}}],
                ui:{jobFilter:{},orderMigrated:[],groups:{'month:x':'no'},tab:42}
            }))""", KEY)
            await page.reload()
            check("W6 corrupt new fields sanitized and valid records retained", await page.evaluate("""() =>
              T.apps[0].stage === 'First round' && T.people[0].appId === '' &&
              T.firms.length === 1 && T.firms[0].status === 'Researching' && T.firms[0].notes === '' &&
              T.chats.length === 1 && T.chats[0].status === 'Scheduled' && T.chats[0].time === '' &&
              !T.chats[0].date && !T.chats[0].followup && T.chats[0].thankYou === false &&
              T.trash.length === 1 && T.trash[0].item.time === '' && T.ui.jobFilter === 'All' && T.ui.order === 'desc'
            """))
            await page.evaluate(f"localStorage.setItem('{KEY}', '')")
            await page.reload()
            check("W6 empty data: clean start", await page.locator(".section-head").count() == 4)

            await page.evaluate("""() => {
                window.pywebview = {api: {
                    get_view: async () => ({zoom:1,opacity:0.92,max_zoom:1.5}),
                    set_view: async (zoom, opacity) => ({zoom,opacity,max_zoom:1.5}),
                    minimize: () => { window.testMinimized = true; }, close: () => { window.testClosed = true; }
                }};
                window.dispatchEvent(new Event('pywebviewready'));
            }""")
            await page.click("#viewBtn")
            await page.get_by_title("Zoom out (Ctrl+-)", exact=True).click()
            check("W7 zoom popover and bridge", await page.inner_text("#viewPop .val") == "90%")
            await page.locator("#viewPop").get_by_role("button", name="18%", exact=True).click()
            check("W7 see-through bridge", await page.evaluate("VIEW.opacity === 0.82"))
            await page.keyboard.press("Escape")
            await page.click("#winMin")
            await page.click("#winClose")
            check("W7 window controls call bridge", await page.evaluate("window.testMinimized && window.testClosed"))
            check("W7 no page errors", not errors, (errors[:3], missing[:5]))
            await browser.close()
    except Exception:
        traceback.print_exc()
        check("no crash", False)
    finally:
        app.shutdown()
        srv.shutdown()
    failed = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(failed)} passed, {len(failed)} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
