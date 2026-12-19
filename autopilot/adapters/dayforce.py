"""Dayforce adapter: fills Dayforce's candidate form by its own field ids, through its Ant Design widgets, and reads each
value back.

Built from the live page (Midwest BankCentre on jobs.dayforcehcm.com; 2026-12-13). Every field id is
jobPostingApplication_<section>_<name>, the same on every Dayforce site, for example
  personalInfo_firstName / _lastName / _email / _confirmEmail / _address1 / _city / _postalCode / _linkedInURL /
  _mobilePhone (text boxes); personalInfo_countryCode / _stateCode / _preferredContactMethod / _candidateSource /
  _prefixId (Ant Design selects); educationHistory_<n>_schoolName / _degreeName / _majorName / _gpa / _city (text)
  and _countryCode / _stateCode (selects); reference_<n>_* (someone else's details: never the user's)
Ant Design select: the box is <input role=combobox> inside .ant-select; clicking .ant-select-selector opens a portal
.ant-select-dropdown whose rows are .ant-select-item-option[title], drawn a screenful at a time (scrolled for more);
the choice shows in .ant-select-selection-item. Text boxes are plain .ant-input.
"""
import asyncio
import re

from playwright.async_api import Error as PWError

PRE = "jobPostingApplication_"


def _row(label, value, status, rule, note="", required=False):
    return {"label": label, "value": value, "status": status, "rule": f"dayforce: {rule}", "note": note,
            "required": required, "adapter": "dayforce"}


async def detect(frame, host: str) -> bool:
    try:
        return await frame.evaluate(f"() => !!document.querySelector('[id^=\"{PRE}personalInfo_\"]')")
    except PWError:
        return False


class Dayforce:
    CLAIM = ("#jobPostingApplication_personalInfo_firstName, #jobPostingApplication_personalInfo_lastName, #jobPostingApplication_personalInfo_email, #jobPostingApplication_personalInfo_confirmEmail, #jobPostingApplication_personalInfo_linkedInURL, #jobPostingApplication_personalInfo_mobilePhone, #jobPostingApplication_personalInfo_address1, #jobPostingApplication_personalInfo_city, #jobPostingApplication_personalInfo_postalCode, #jobPostingApplication_personalInfo_countryCode, #jobPostingApplication_personalInfo_stateCode, #jobPostingApplication_personalInfo_preferredContactMethod, #jobPostingApplication_personalInfo_candidateSource, #jobPostingApplication_educationHistory_0_schoolName, #jobPostingApplication_educationHistory_0_degreeName, #jobPostingApplication_educationHistory_0_majorName, #jobPostingApplication_educationHistory_0_gpa, #jobPostingApplication_educationHistory_0_city, #jobPostingApplication_educationHistory_0_countryCode, #jobPostingApplication_educationHistory_0_stateCode, "
             "[id^='jobPostingApplication_reference_']")
    CONTAINER = ".ant-form-item"
    def __init__(self, frame, profile):
        self.f = frame
        self.P = profile
        self.rows = []

    def el(self, fid):
        return self.f.locator(f"#{PRE}{fid}").first

    async def has(self, fid):
        try:
            return await self.el(fid).count() > 0
        except PWError:
            return False

    async def label(self, fid, fallback):
        try:
            t = await self.f.evaluate("id => { const l = document.querySelector(`label[for='${id}']`); return l ? (l.getAttribute('title') || l.innerText) : ''; }", PRE + fid)
            return re.sub(r"\s+", " ", t).strip() or fallback
        except PWError:
            return fallback

    async def tag(self, fid):
        try:
            await self.el(fid).evaluate("e => (e.closest('.ant-form-item') || e).setAttribute('data-autopilot-adapted', '1')")
        except PWError:
            pass

    async def text(self, fid, value, rule):
        if not await self.has(fid) or value in (None, ""):
            return
        loc = self.el(fid)
        lab = await self.label(fid, rule)
        try:
            now = (await loc.input_value()).strip()
            digits = lambda x: re.sub(r"\D", "", x)
            same = lambda a: a == str(value) or (rule == "phone" and digits(a)[-10:] == digits(str(value))[-10:])
            if same(now):
                self.rows.append(_row(lab, now, "kept", rule, "already filled"))
            else:
                await loc.fill(str(value))
                await loc.press("Tab")
                got = (await loc.input_value()).strip()
                self.rows.append(_row(lab, got, "filled" if same(got) else "failed", rule))
        except PWError as e:
            self.rows.append(_row(lab, "", "failed", rule, str(e).splitlines()[0][:120]))
        await self.tag(fid)

    async def select(self, fid, fits, rule, query=""):
        """An Ant Design select: open it, type query when it searches, scroll its drawn rows until one fits, click it,
        read .ant-select-selection-item back."""
        if not await self.has(fid):
            return
        inp = self.el(fid)
        sel = inp.locator("xpath=ancestor::div[contains(concat(' ',normalize-space(@class),' '),' ant-select ')][1]")
        shown = sel.locator(".ant-select-selection-item")
        lab = await self.label(fid, rule)

        async def value():
            if not await shown.count():
                return ""
            return ((await shown.first.get_attribute("title")) or await shown.first.inner_text()).strip()
        try:
            now = await value()
            if now and fits(now):
                self.rows.append(_row(lab, now, "kept", rule, "already chosen"))
                await self.tag(fid)
                return
            if await self.f.evaluate("() => [...document.querySelectorAll('[role=dialog]')].some(d => d.getBoundingClientRect().width > 0)"):
                # a window covers the form (the SMS consent after the phone number): this list is filled on the next
                # pass, once you have answered it
                self.rows.append(_row(lab, "", "unmatched", rule, "a window on the page covers this list; I fill it after you answer that window",
                                      required=True))
                await self.tag(fid)   # this row replaces the engine's "no option matched" for the same list
                return
            await sel.locator(".ant-select-selector").first.click(timeout=5000)
            if query and "ant-select-show-search" in (await sel.get_attribute("class") or ""):
                await inp.press_sequentially(query, delay=40)
            dd = self.f.locator(".ant-select-dropdown:not(.ant-select-dropdown-hidden)").last
            await dd.wait_for(timeout=4000)
            hit, seen = None, []
            for _ in range(40):
                await asyncio.sleep(0.12)
                opts = dd.locator(".ant-select-item-option")
                titles = [(await opts.nth(i).get_attribute("title")) or (await opts.nth(i).inner_text()) for i in range(await opts.count())]
                seen = titles
                hit = next((i for i, t in enumerate(titles) if t and fits(t.strip())), None)
                if hit is not None:
                    await opts.nth(hit).click()
                    break
                holder = dd.locator(".rc-virtual-list-holder")
                if not await holder.count():
                    break
                moved = await holder.first.evaluate("h => { const t = h.scrollTop; h.scrollTop = t + h.clientHeight; return h.scrollTop !== t; }")
                if not moved:
                    break
            if hit is None:
                await inp.press("Escape")
                self.rows.append(_row(lab, "", "unmatched", rule, "no option fits (saw " + " / ".join(seen[:6]) + ")"))
            else:
                await asyncio.sleep(0.4)
                got = await value()
                ok = bool(got) and fits(got)
                self.rows.append(_row(lab, got, "filled" if ok else "failed", rule, "" if ok else "the list did not keep it"))
        except PWError as e:
            self.rows.append(_row(lab, "", "failed", rule, str(e).splitlines()[0][:120]))
        await self.tag(fid)

    async def clear_references(self):
        """Reference rows ask about someone else: any of the user's own details found there are taken out."""
        mine = {str(self.P.get(k, "")).strip().lower() for k in ("firstName", "lastName", "email", "phone", "fullName")} - {""}
        ids = await self.f.evaluate(f"() => [...document.querySelectorAll('input[id^=\"{PRE}reference_\"]')].map(e => e.id.slice({len(PRE)}))")
        for fid in ids:
            try:
                loc = self.el(fid)
                v = (await loc.input_value()).strip().lower()
                if v and (v in mine or re.sub(r"\D", "", v)[-10:] == re.sub(r"\D", "", self.P.get("phone", ""))[-10:]):
                    await loc.fill("")
                    self.rows.append(_row(await self.label(fid, "reference"), "", "blank", "reference",
                                          "a reference is someone else: your own details were taken out"))
            except PWError:
                pass
            await self.tag(fid)

    async def pre(self):
        """The lists, before the engine types the phone number (that opens the SMS consent window over the form)."""
        P = self.P
        low = lambda x: (x or "").strip().lower()
        p, e = "personalInfo_", "educationHistory_0_"
        await self.select(p + "countryCode", lambda t: low(t) in ("united states of america", "united states"), "country", "United States")
        await self.select(p + "stateCode", lambda t: low(t) in (low(P.get("state")), low(P.get("stateAbbr"))), "state", P.get("state", ""))
        await self.select(e + "countryCode", lambda t: low(t) in ("united states of america", "united states"), "school country", "United States")
        await self.select(e + "stateCode", lambda t: low(t) in (low(P.get("state")), low(P.get("stateAbbr"))), "school state", P.get("state", ""))
        return self.rows

    async def run(self):
        P = self.P
        low = lambda x: (x or "").strip().lower()
        p = "personalInfo_"
        for fid, key, rule in (("firstName", "firstName", "first name"), ("lastName", "lastName", "last name"),
                               ("email", "email", "email"), ("confirmEmail", "email", "email"),
                               ("linkedInURL", "linkedin", "linkedin"), ("mobilePhone", "phone", "phone"),
                               ("address1", "address1", "address line 1"), ("city", "city", "city"),
                               ("postalCode", "zip", "zip")):
            await self.text(p + fid, P.get(key), rule)
        await self.select(p + "countryCode", lambda t: low(t) in ("united states of america", "united states"), "country", "United States")
        await self.select(p + "stateCode", lambda t: low(t) in (low(P.get("state")), low(P.get("stateAbbr"))), "state", P.get("state", ""))
        await self.select(p + "preferredContactMethod", lambda t: low(t) == "email", "preferred contact")
        await self.select(p + "candidateSource", lambda t: "linkedin" in low(t).replace(" ", ""), "heard about us", "LinkedIn")
        e = "educationHistory_0_"
        await self.text(e + "schoolName", P.get("school"), "school")
        await self.text(e + "degreeName", P.get("degree"), "degree")
        await self.text(e + "majorName", P.get("major"), "major")
        await self.text(e + "gpa", P.get("gpa"), "GPA")
        await self.text(e + "city", P.get("campus"), "school city")
        await self.select(e + "countryCode", lambda t: low(t) in ("united states of america", "united states"), "school country", "United States")
        await self.select(e + "stateCode", lambda t: low(t) in (low(P.get("state")), low(P.get("stateAbbr"))), "school state", P.get("state", ""))
        await self.clear_references()
        return self.rows
