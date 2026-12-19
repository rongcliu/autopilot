"""Greenhouse adapter: fills the fields every Greenhouse job board has, by Greenhouse's own field ids, through its
widgets the way the page does, and reads each one back.

Built from live pages (KBRA, Brex, IMA on job-boards.greenhouse.io; 2026-12-13). The application form is
<form id="application-form">; its standard fields keep the same ids on every board:
  first_name, last_name, preferred_name, email, phone (text boxes)
  country           the phone's country, a react-select ("United States +1")
  candidate-location  a react-select that searches places as you type ("Fairview, New Jersey, United States")
  gender, hispanic_ethnicity, veteran_status, disability_status, race (EEO react-selects)
react-select: the box is <input role=combobox id=...> inside .select__container; typing filters, the rows are
.select__option, and the choice shows in .select__single-value. The employer's own questions (question_<n>) and the
resume stay with the general engine.
"""
import asyncio
import re

from playwright.async_api import Error as PWError

from . import eeo

HOSTS = ("greenhouse.io",)


def _row(label, value, status, rule, note="", required=False):
    return {"label": label, "value": value, "status": status, "rule": f"greenhouse: {rule}", "note": note,
            "required": required, "adapter": "greenhouse"}


async def detect(frame, host: str) -> bool:
    try:
        return await frame.evaluate("() => !!document.querySelector('form#application-form input#first_name')") and \
            (any(host.endswith(h) for h in HOSTS) or await frame.evaluate(
                "() => !!document.querySelector('form#application-form .select__container')"))
    except PWError:
        return False


class Greenhouse:
    # the fields run() fills, claimed before the engine runs so it does not also work them (6 s saved a page)
    CLAIM = ("form#application-form :is(#first_name, #last_name, #email, #country, #phone, #candidate-location, #gender, "
             "#hispanic_ethnicity, #race, #veteran_status, #disability_status)")
    CONTAINER = ".select__container, .input-wrapper, .field-wrapper"
    def __init__(self, frame, profile):
        self.f = frame
        self.P = profile
        self.rows = []

    async def box(self, fid):
        loc = self.f.locator(f"form#application-form #{fid}").first
        try:
            return loc if await loc.count() and await loc.is_visible() else None
        except PWError:
            return None

    async def label(self, fid, fallback):
        try:
            t = await self.f.locator(f'form#application-form label[for="{fid}"]').first.inner_text(timeout=1000)
            return re.sub(r"\s*\*\s*$", "", re.sub(r"\s+", " ", t)).strip() or fallback
        except PWError:
            return fallback

    async def tag(self, loc):
        try:
            await loc.evaluate("e => (e.closest('.select__container, .input-wrapper, .field-wrapper') || e)"
                               ".setAttribute('data-autopilot-adapted', '1')")
        except PWError:
            pass

    async def text(self, fid, value, rule):
        loc = await self.box(fid)
        if not loc or value in (None, ""):
            return
        lab = await self.label(fid, rule)
        try:
            now = (await loc.input_value()).strip()
            digits = lambda x: re.sub(r"\D", "", x)
            if now == str(value) or (rule == "phone" and digits(now)[-10:] == digits(str(value))[-10:]):
                self.rows.append(_row(lab, now, "kept", rule, "already filled"))
            else:
                await loc.fill(str(value))
                await loc.press("Tab")
                got = (await loc.input_value()).strip()
                ok = got == str(value) or (rule == "phone" and digits(got)[-10:] == digits(str(value))[-10:])
                self.rows.append(_row(lab, got, "filled" if ok else "failed", rule, "" if ok else "the box did not keep it"))
        except PWError as e:
            self.rows.append(_row(lab, "", "failed", rule, str(e).splitlines()[0][:120]))
        await self.tag(loc)

    async def rselect(self, fid, query, wants, rule, keep=None, flag=None):
        """A react-select: kept when its shown value already fits, else type query and click the first row that
        matches one of wants (regexes, in order), then read the shown value back."""
        loc = await self.box(fid)
        if not loc:
            return
        lab = await self.label(fid, rule)
        cont = loc.locator("xpath=ancestor::div[contains(@class,'select__container')][1]")
        shown = cont.locator(".select__single-value")

        async def value():
            if not await shown.count():
                return ""
            if flag and await shown.first.locator(f".iti__flag.iti__{flag}").count():
                return "flag:" + flag      # the phone country shows only its flag and "+1": the flag names the country
            return re.sub(r"\s+", " ", await shown.first.inner_text()).strip()
        try:
            now = await value()
            if now and (now == f"flag:{flag}" or (keep or (lambda t: any(re.search(w, t, re.I) for w in wants)))(now)):
                self.rows.append(_row(lab, "United States +1" if now == "flag:us" else now, "kept", rule, "already chosen"))
                await self.tag(loc)
                return
            await loc.click()
            if query:
                await loc.fill("")
                await loc.press_sequentially(query, delay=40)
            rows = self.f.locator(".select__menu .select__option")
            texts, last, stable = [], None, 0
            for _ in range(40):            # place searches answer late, and in pieces
                await asyncio.sleep(0.15)
                texts = [re.sub(r"\s+", " ", t).strip() for t in await rows.all_inner_texts()]
                stable = stable + 1 if texts == last else 0
                last = texts
                if texts and stable >= 3:
                    break
            pick = None
            for w in wants:
                pick = next((i for i, t in enumerate(texts) if re.search(w, t, re.I)), None)
                if pick is not None:
                    break
            if pick is None:
                await loc.press("Escape")
                self.rows.append(_row(lab, "", "unmatched", rule, "no option matched (options were: " +
                                      " / ".join(texts[:8]) + ")"))
            else:
                await rows.nth(pick).click()
                await asyncio.sleep(0.3)
                got = await value()
                ok = got == f"flag:{flag}" if flag else (got.lower() == texts[pick].lower() or texts[pick].lower().startswith(got.lower()) and bool(got))
                got = texts[pick] if ok and flag else got
                self.rows.append(_row(lab, got, "filled" if ok else "failed", rule,
                                      "" if ok else f'clicked "{texts[pick]}" but it shows "{got}"'))
        except PWError as e:
            self.rows.append(_row(lab, "", "failed", rule, str(e).splitlines()[0][:120]))
        await self.tag(loc)

    async def run(self):
        P = self.P
        await self.text("first_name", P.get("firstName"), "first name")
        await self.text("last_name", P.get("lastName"), "last name")
        await self.text("email", P.get("email"), "email")
        # the phone's country: exactly the United States, never "United States Minor Outlying Islands"
        await self.rselect("country", "United States", [r"^united states\s*\+1$", r"^united states(?! minor)"], "phone country",
                           flag="us")
        await self.text("phone", P.get("phone"), "phone")
        city, state = P.get("city", ""), P.get("state", "")
        await self.rselect("candidate-location", city,
                           [rf"^{re.escape(city)}, {re.escape(state)}, united states", rf"^{re.escape(city)}, {re.escape(state)}"],
                           "location (city)")
        # EEO: the same answers the general rules give
        await self.rselect("gender", "", eeo.gender(P), "gender")
        await self.rselect("hispanic_ethnicity", "", eeo.hispanic(P), "Hispanic/Latino")
        await self.rselect("race", "", eeo.race(P), "race")
        await self.rselect("veteran_status", "", eeo.veteran(P), "veteran")
        await self.rselect("disability_status", "", eeo.disability(P), "disability")
        return self.rows
