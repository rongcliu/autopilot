"""Lever adapter: fills the fields every Lever application has, by Lever's own field names, and reads each one back.

Built from the live page (Belvedere Trading on jobs.lever.co; 2026-12-13). Lever's form is plain HTML with fixed names:
  name (full name), email, phone, org (current company), urls[LinkedIn] / urls[GitHub] / urls[Portfolio] / ...
  location        #location-input: typing asks Lever for places; the rows are .dropdown-results .dropdown-location
                  ("Fairview, NJ, USA"), and a click writes the place into the hidden #selected-location (JSON)
  eeo[gender], eeo[race], eeo[veteran], eeo[disability]   native <select>s
The race question's label also holds every option's description, which once misled the general rules into "White";
here it is chosen by its field name. The employer's own questions (cards[...]) and the resume stay with the engine.
"""
import asyncio
import json
import re

from playwright.async_api import Error as PWError

from . import eeo


def _row(label, value, status, rule, note="", required=False):
    return {"label": label, "value": value, "status": status, "rule": f"lever: {rule}", "note": note,
            "required": required, "adapter": "lever"}


async def detect(frame, host: str) -> bool:
    try:
        # a Lever host, or a page built like Lever's form (its fixed urls[...] names and hidden selected-location)
        return await frame.evaluate("() => !!document.querySelector('form [name=email]') && "
                                    "(!!document.querySelector('[name=resume]') || !!document.querySelector('#selected-location')) && "
                                    "!!document.querySelector('[name=\"urls[LinkedIn]\"], #selected-location')") and \
            (host.endswith("lever.co") or await frame.evaluate("() => !!document.querySelector('#selected-location')"))
    except PWError:
        return False


class Lever:
    CLAIM = ':is([name=name], [name=email], [name=phone], [name=org], [name="urls[LinkedIn]"], #location-input, [name^="eeo["])'
    CONTAINER = ".application-question, li"
    def __init__(self, frame, profile):
        self.f = frame
        self.P = profile
        self.rows = []

    def el(self, name):
        return self.f.locator(f'[name="{name}"]').first

    async def label(self, name, fallback):
        try:
            t = await self.el(name).evaluate("e => (e.closest('.application-question, li') || e).querySelector('.application-label, label')?.innerText || ''")
            t = re.split(r"\n", t.strip())[0]
            return re.sub(r"\s*[*✱]\s*$", "", t).strip() or fallback
        except PWError:
            return fallback

    async def tag(self, name):
        try:
            await self.el(name).evaluate("e => (e.closest('.application-question, li') || e).setAttribute('data-autopilot-adapted', '1')")
        except PWError:
            pass

    async def text(self, name, value, rule):
        loc = self.el(name)
        try:
            if not value or not await loc.count() or not await loc.is_visible():
                return
        except PWError:
            return
        lab = await self.label(name, rule)
        try:
            now = (await loc.input_value()).strip()
            if now == str(value):
                self.rows.append(_row(lab, now, "kept", rule, "already filled"))
            else:
                await loc.fill(str(value))
                got = (await loc.input_value()).strip()
                self.rows.append(_row(lab, got, "filled" if got == str(value) else "failed", rule))
        except PWError as e:
            self.rows.append(_row(lab, "", "failed", rule, str(e).splitlines()[0][:120]))
        await self.tag(name)

    async def select(self, name, wants, rule):
        loc = self.el(name)
        try:
            if not await loc.count():
                return
        except PWError:
            return
        lab = await self.label(name, rule)
        try:
            opts = await loc.evaluate("s => [...s.options].map(o => [o.value, o.text.trim()])")
            pick = None
            for w in wants:
                pick = next((o for o in opts if o[0] and re.search(w, o[1], re.I)), None)
                if pick:
                    break
            if not pick:
                self.rows.append(_row(lab, "", "unmatched", rule, "no option matched"))
            else:
                now = await loc.input_value()
                if now != pick[0]:
                    await loc.select_option(value=pick[0])
                got = await loc.evaluate("s => s.options[s.selectedIndex] ? s.options[s.selectedIndex].text.trim() : ''")
                self.rows.append(_row(lab, got, ("kept" if now == pick[0] else "filled") if got == pick[1] else "failed", rule))
        except PWError as e:
            self.rows.append(_row(lab, "", "failed", rule, str(e).splitlines()[0][:120]))
        await self.tag(name)

    async def by_hand(self, name, fallback):
        """Lever requires a name and date under the disability question once it is answered. That is the user's signature:
        never filled, only reported, so the run pauses for it instead of ending on a page that will not send."""
        loc = self.el(name)
        try:
            if not await loc.count() or not await loc.evaluate("e => e.required || e.getBoundingClientRect().height > 0"):
                return
            lab, now = await self.label(name, fallback), (await loc.input_value()).strip()
        except PWError:
            return
        row = _row(f"Disability form: {lab}", now, "kept" if now else "unmatched", "disability signature",
                   "already filled" if now else "your signature: type it in the browser", required=True)
        self.rows.append({**row, "byHand": True})
        await self.tag(name)

    async def location(self):
        loc = self.f.locator("#location-input").first
        try:
            if not await loc.count() or not await loc.is_visible():
                return
        except PWError:
            return
        city, abbr = self.P.get("city", ""), self.P.get("stateAbbr", "")
        want = f"{city}, {abbr}"
        lab = await self.label("location", "location")

        async def chosen():
            raw = await self.f.evaluate("() => (document.querySelector('#selected-location') || {}).value || ''")
            try:
                return (json.loads(raw) or {}).get("name", "")
            except ValueError:
                return ""
        try:
            if (await chosen()).lower().startswith(want.lower()):
                self.rows.append(_row(lab, await chosen(), "kept", "location", "already chosen"))
            else:
                await loc.fill("")
                await loc.press_sequentially(city, delay=50)
                rows = self.f.locator(".dropdown-results .dropdown-location")
                for _ in range(30):
                    await asyncio.sleep(0.15)
                    if await rows.count():
                        break
                texts = [t.strip() for t in await rows.all_inner_texts()]
                pick = next((i for i, t in enumerate(texts) if t.lower().startswith(want.lower() + ",") or t.lower() == want.lower()), None)
                if pick is None:
                    self.rows.append(_row(lab, "", "unmatched", "location", "no place named " + want + " (saw " + " / ".join(texts[:5]) + ")"))
                else:
                    await rows.nth(pick).click()
                    await asyncio.sleep(0.3)
                    got = await chosen()
                    ok = got.lower().startswith(want.lower())
                    self.rows.append(_row(lab, got, "filled" if ok else "failed", "location", "" if ok else "Lever did not keep the place"))
        except PWError as e:
            self.rows.append(_row(lab, "", "failed", "location", str(e).splitlines()[0][:120]))
        await self.tag("location")

    async def run(self):
        P = self.P
        await self.text("name", P.get("fullName"), "full name")
        await self.text("email", P.get("email"), "email")
        await self.text("phone", P.get("phone"), "phone")
        # Lever reads the uploaded resume and may put an ended job here (Palantir, 2026-12-16): the current role wins
        await self.text("org", P.get("currentCompany"), "current company")
        await self.text("urls[LinkedIn]", P.get("linkedin"), "linkedin")
        await self.location()
        await self.select("eeo[gender]", eeo.gender(P), "gender")
        await self.select("eeo[race]", eeo.race(P), "race")
        await self.select("eeo[veteran]", eeo.veteran(P), "veteran")
        await self.select("eeo[disability]", eeo.disability(P), "disability")
        await self.by_hand("eeo[disabilitySignature]", "Name")
        await self.by_hand("eeo[disabilitySignatureDate]", "Date")
        return self.rows
