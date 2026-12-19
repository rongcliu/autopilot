"""LinkedIn's later pages: loaded in the background, 429s waited out, other boards not asked again by "more" polls.
Run: python -m autopilot.tests.test_linkedin_pages"""
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from autopilot import job_search

FAILS = []


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  ({detail})"))
    if not ok:
        FAILS.append(name)


def page(site, start, n):
    return pd.DataFrame([{"site": site, "title": f"Finance Intern {start + i}", "company": f"{site} Co {start + i}",
                          "job_url": f"https://www.linkedin.com/jobs/view/{1000 + start + i}" if site == "linkedin"
                          else f"https://www.indeed.com/viewjob?jk={start + i}", "location": "Lakeside, NJ",
                          "date_posted": "2026-12-12", "job_type": "internship"} for i in range(n)])


def limited():
    frame = pd.DataFrame()
    frame.attrs["errors"] = {"linkedin": "429 Client Error: Too Many Requests"}
    return frame


def fake(sizes, limits=()):
    """scrape_jobs: LinkedIn pages of the given sizes by offset (a 429 first at the offsets in limits); Indeed 3 rows."""
    calls, hit = [], set()

    def scrape_jobs(**kw):
        calls.append(kw)
        if kw["site_name"] != ["linkedin"]:
            return page("indeed", 0, 3)
        start = kw.get("offset", 0)
        if start in limits and start not in hit:
            hit.add(start)
            return limited()
        n = sizes[start // 10] if start // 10 < len(sizes) else 0
        return page("linkedin", start, n)
    return scrape_jobs, calls


def main():
    tmp = Path(tempfile.mkdtemp(prefix="li_pages_"))
    job_search.DESCRIPTIONS, job_search._descriptions = tmp / "d.json", None
    job_search.PLACES, job_search._places = tmp / "p.json", {}
    job_search._geo = lambda path: None
    body = {"term": "finance intern", "board": "both", "mode": "internships"}
    quick = dict(LINKEDIN_GAP=0, LINKEDIN_PAGE_GAP=0, LINKEDIN_PAGE_BACKOFF=(0.2, 0.2), RETRY_BACKOFF=0)

    # 1: every page comes within the first wait, one 429 waited out
    job_search._reset_linkedin_state()
    scrape, calls = fake([10, 10, 10, 10, 4], limits={20})
    with patch.multiple(job_search, **quick), patch("jobspy.scrape_jobs", side_effect=scrape):
        code, out = job_search.search(dict(body))
    li = [c for c in calls if c["site_name"] == ["linkedin"]]
    check("All LinkedIn pages load, past a 429", code == 200 and sum("linkedin" in l["url"] for l in out["listings"]) == 44,
          (code, len(out["listings"])))
    check("Each page asks for 10 from the next offset", [c.get("offset", 0) for c in li] == [0, 10, 20, 20, 30, 40]
          and all(c["results_wanted"] == 10 for c in li), [c.get("offset", 0) for c in li])
    check("Nothing left loading", out["pending"] is False, out.get("pending"))
    line = next(r for r in out["report"] if r["site"] == "linkedin")
    check("LinkedIn line counts every page", line["text"] == "44 shown" and line["state"] == "ok", line)

    # 2: a short first page has no later pages
    job_search._reset_linkedin_state()
    scrape, calls = fake([5])
    with patch.multiple(job_search, **quick), patch("jobspy.scrape_jobs", side_effect=scrape):
        code, out = job_search.search(dict(body))
    check("A short first page asks LinkedIn once", sum(c["site_name"] == ["linkedin"] for c in calls) == 1 and not out["pending"])

    # 3: slow pages: the search answers with page one, "more" polls add the rest without asking Indeed again
    job_search._reset_linkedin_state()
    scrape, calls = fake([10, 10, 10, 3])
    with patch.multiple(job_search, LINKEDIN_FIRST_WAIT=0, LINKEDIN_GAP=0, LINKEDIN_PAGE_GAP=0.3, RETRY_BACKOFF=0), \
            patch("jobspy.scrape_jobs", side_effect=scrape):
        code, out = job_search.search(dict(body))
        first = sum("linkedin" in l["url"] for l in out["listings"])
        check("A slow LinkedIn answers with what it has and says more are coming",
              out["pending"] is True and first < 33 and "loading more" in next(
                  r for r in out["report"] if r["site"] == "linkedin")["text"], (first, out["pending"]))
        indeed = sum(c["site_name"] != ["linkedin"] for c in calls)
        deadline = time.time() + 10
        while time.time() < deadline:
            code, out = job_search.search(dict(body, more=True))
            if not out["pending"]:
                break
            time.sleep(0.2)
        check("Polls bring every page", sum("linkedin" in l["url"] for l in out["listings"]) == 33 and not out["pending"],
              len(out["listings"]))
        check("Polls don't search Indeed again", sum(c["site_name"] != ["linkedin"] for c in calls) == indeed == 1, indeed)
        check("Polls don't ask LinkedIn for page one again", sum(c["site_name"] == ["linkedin"] and not c.get("offset")
                                                              for c in calls) == 1)
        check("Indeed rows stay in the polled answer", sum("indeed" in l["url"] for l in out["listings"]) == 3)

    # 4: a new search stops an older one's background pages
    job_search._reset_linkedin_state()
    scrape, calls = fake([10] * 25)
    with patch.multiple(job_search, LINKEDIN_FIRST_WAIT=0, LINKEDIN_GAP=0, LINKEDIN_PAGE_GAP=0.3, RETRY_BACKOFF=0), \
            patch("jobspy.scrape_jobs", side_effect=scrape):
        job_search.search(dict(body))
        time.sleep(0.5)
        job_search.search(dict(body, term="accounting intern"))
        old = lambda: sum(c["site_name"] == ["linkedin"] and c["search_term"] == "finance intern" for c in calls)
        time.sleep(1)
        before = old()
        time.sleep(1.5)
        check("A new search stops the old search's pages", old() == before and before < 25, (before, old()))

    # 5: LinkedIn keeps limiting: give up, keep what came, say it may be partial
    job_search._reset_linkedin_state()
    calls = []

    def stingy(**kw):
        calls.append(kw)
        if kw["site_name"] != ["linkedin"]:
            return page("indeed", 0, 1)
        return page("linkedin", 0, 10) if not kw.get("offset") else limited()
    with patch.multiple(job_search, **quick), patch("jobspy.scrape_jobs", side_effect=stingy):
        code, out = job_search.search(dict(body))
    line = next(r for r in out["report"] if r["site"] == "linkedin")
    check("Repeated 429s on later pages keep page one, marked partial",
          sum("linkedin" in l["url"] for l in out["listings"]) == 10 and line["state"] == "partial"
          and not out["pending"], line)
    check("Later-page 429s don't pause LinkedIn for other searches", job_search._linkedin_pause() == "")

    # 6: a warm-up loads a saved search ahead; running it later is instant and asks LinkedIn nothing
    job_search._reset_linkedin_state()
    scrape, calls = fake([10, 10, 10, 2])
    with patch.multiple(job_search, LINKEDIN_FIRST_WAIT=0, LINKEDIN_GAP=0, LINKEDIN_PAGE_GAP=0.1, RETRY_BACKOFF=0), \
            patch("jobspy.scrape_jobs", side_effect=scrape):
        gen = job_search._search_gen
        code, out = job_search.search(dict(body, warm=True))
        check("A warm-up doesn't count as a new search", job_search._search_gen == gen and out["pending"] is True)
        deadline = time.time() + 10
        while out["pending"] and time.time() < deadline:
            time.sleep(0.2)
            code, out = job_search.search(dict(body, warm=True, more=True))
        asked = sum(c["site_name"] == ["linkedin"] for c in calls)
        start = time.time()
        code, out = job_search.search(dict(body))
        check("A warmed search answers at once with every page", time.time() - start < 2 and not out["pending"]
              and sum("linkedin" in l["url"] for l in out["listings"]) == 32, len(out["listings"]))
        check("A warmed search asks LinkedIn nothing", sum(c["site_name"] == ["linkedin"] for c in calls) == asked)
        line = next(r for r in out["report"] if r["site"] == "linkedin")
        check("A warmed search's LinkedIn line is clean", line["state"] == "ok", line)

    # 7: a warm-up steps aside while Alex's own search loads its pages
    job_search._reset_linkedin_state()
    scrape, calls = fake([10] * 25)
    with patch.multiple(job_search, LINKEDIN_FIRST_WAIT=0, LINKEDIN_GAP=0, LINKEDIN_PAGE_GAP=0.2, RETRY_BACKOFF=0), \
            patch("jobspy.scrape_jobs", side_effect=scrape):
        job_search.search(dict(body, term="warm intern", warm=True))
        job_search.search(dict(body))
        warm = lambda: sum(c["site_name"] == ["linkedin"] and c["search_term"] == "warm intern" for c in calls)
        time.sleep(0.5)
        before = warm()
        time.sleep(1.5)
        check("A warm-up waits while Alex's search loads", warm() == before, (before, warm()))
    job_search._reset_linkedin_state()

    # 8: Alex's signed-in search adds its postings beside the public feed's
    from autopilot import linkedin_signed
    from datetime import date
    row = linkedin_signed.card_row("4477725432", "Tax Accountant Intern (Verified job)\nTax Accountant Intern\nMunich Re\n"
                                   "Princeton, NJ (Hybrid)\n1 connection works here\nPosted 2 days ago\n2 days ago",
                                   today=date(2026, 12, 13))
    check("A signed-in job card reads title, company, place and date",
          row and (row["title"], row["company"], row["location"], row["date_posted"], row["job_url"]) ==
          ("Tax Accountant Intern", "Munich Re", "Princeton, NJ", "2026-12-11", "https://www.linkedin.com/jobs/view/4477725432"),
          row)
    row = linkedin_signed.card_row("1234567", "Personal Lines Intern\nHilb Group\nRoseland, NJ\nSaved")
    check("A card with one title line and no date still reads", row and row["company"] == "Hilb Group"
          and row["date_posted"] is None, row)
    check("Search link carries keywords, time and page",
          linkedin_signed.search_url("spring intern", "72", False, 25)
          == "https://www.linkedin.com/jobs/search-results/?keywords=spring+intern&f_TPR=r259200&start=25")
    job_search._reset_linkedin_state()
    signed_calls = []

    def signed(term, hours, remote):
        signed_calls.append(term)
        return [dict(page("linkedin", 500, 1).to_dict("records")[0], title="Signed Finance Intern", company="Signed Co",
                     job_url=f"https://www.linkedin.com/jobs/view/{9000 + i}") for i in range(30)], ""
    scrape, calls = fake([10, 3])
    with patch.multiple(job_search, signed_search=signed, **quick), patch("jobspy.scrape_jobs", side_effect=scrape):
        code, out = job_search.search(dict(body))
        line = next(r for r in out["report"] if r["site"] == "linkedin")
        check("Signed-in postings join the public ones", sum("linkedin" in l["url"] for l in out["listings"]) == 43
              and "30 from your LinkedIn sign-in" in line["text"], (len(out["listings"]), line))
        job_search.search(dict(body, more=True))
        job_search.search(dict(body))
        check("The signed-in search is asked once an hour per keyword", signed_calls == ["finance intern"], signed_calls)
    job_search._reset_linkedin_state()
    with patch.multiple(job_search, signed_search=lambda *a: ([], "not signed in"), **quick), \
            patch("jobspy.scrape_jobs", side_effect=fake([3])[0]):
        code, out = job_search.search(dict(body))
        line = next(r for r in out["report"] if r["site"] == "linkedin")
        check("Not signed in: the line says how to get the full list", "sign in to LinkedIn once" in line["text"], line)
    job_search._reset_linkedin_state()
    print(f"\n{'all passed' if not FAILS else f'{len(FAILS)} failed'}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    raise SystemExit(main())
