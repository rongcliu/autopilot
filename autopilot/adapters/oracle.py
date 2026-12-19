"""Oracle Recruiting (Candidate Experience) adapter for its cx-select lists: the address block and the contact lists,
filled the way the page's own list component expects (real clicks and typing), each one read back.

Built from the live page (Tiffany & Co. on eljs.fa.us2.oraclecloud.com; 2026-12-13). Its boxes are
<input class="cx-select-input" role=combobox id="<name>-<n>">; the rows open in <div role=listbox id="<id>-listbox">
as <div role=option id="<id>-listitem-<k>">; the box then shows the choice. Field names, the same on every Oracle site:
  country, addressLine1 (searches addresses as you type), postalCode, city, region2 (State), region1 (County), title,
  country-codes-dropdownphoneNumber (the phone's country code)
The address lists depend on each other (Country brings the address boxes; ZIP narrows City, State and County), so
they are filled in that order. Oracle sites drawn with Oracle JET lists (oj-select-single, Howmet) are left to the
engine, which sets those through the JET component's own data and value.
"""
import asyncio
import re

from playwright.async_api import Error as PWError


def _row(label, value, status, rule, note="", required=False):
    return {"label": label, "value": value, "status": status, "rule": f"oracle: {rule}", "note": note,
            "required": required, "adapter": "oracle"}


async def detect(frame, host: str) -> bool:
    try:
        return await frame.evaluate("() => !!document.querySelector('input.cx-select-input[id^=\"country-\"], "
                                    "input.cx-select-input[id^=\"postalCode-\"]')") and \
            (host.endswith("oraclecloud.com") or await frame.evaluate("() => !!document.querySelector('.cx-select-container')"))
    except PWError:
        return False


class Oracle:
    CLAIM = ("input.cx-select-input:is([id^='country-'], [id^='addressLine1-'], [id^='postalCode-'], [id^='city-'], "
             "[id^='region2-'], [id^='region1-']):not([id*='codes'])")
    CONTAINER = ".input-row"
    def __init__(self, frame, profile):
        self.f = frame
        self.P = profile
        self.rows = []

    async def present(self, name, wait=0.0):
        end = asyncio.get_event_loop().time() + wait
        while True:
            try:
                ids = await self.f.evaluate("n => [...document.querySelectorAll('input.cx-select-input')].map(e => e.id)"
                                            ".filter(id => new RegExp('^' + n + '-\\\\d+$').test(id))", name)
            except PWError:
                ids = []
            if ids or asyncio.get_event_loop().time() >= end:
                return ids[0] if ids else None
            await asyncio.sleep(0.25)

    async def label(self, el_id, fallback):
        try:
            t = await self.f.evaluate("id => { const r = document.getElementById(id).closest('.input-row'); "
                                      "return r && r.querySelector('label') ? r.querySelector('label').innerText : ''; }", el_id)
            return re.sub(r"\s*\*\s*$", "", re.sub(r"\s+", " ", t)).strip() or fallback
        except PWError:
            return fallback

    async def tag(self, el_id):
        try:
            await self.f.evaluate("id => { const e = document.getElementById(id); (e.closest('.input-row') || e).setAttribute('data-autopilot-adapted', '1'); }", el_id)
        except PWError:
            pass

    async def choose(self, name, query, fits, rule, wait=0.0, free_text=False):
        """Type query into the list box and click the first row that fits; read the box back. free_text: a box that
        may keep typed text when no row fits (Address Line 1)."""
        el_id = await self.present(name, wait)
        if not el_id:
            return
        box = self.f.locator(f"#{el_id}")
        lab = await self.label(el_id, rule)
        try:
            now = (await box.input_value()).strip()
            if now and fits(now):
                self.rows.append(_row(lab, now, "kept", rule, "already chosen"))
                await self.tag(el_id)
                return
            await box.click()
            await box.fill("")
            await box.press_sequentially(query, delay=50)
            opts = self.f.locator(f"#{el_id}-listbox [role=option]")
            texts, last, stable = [], None, 0
            for _ in range(30):
                await asyncio.sleep(0.15)
                texts = [re.sub(r"\s+", " ", t).strip() for t in await opts.all_inner_texts()]
                stable = stable + 1 if texts == last else 0
                last = texts
                if texts and stable >= 3:
                    break
            pick = next((i for i, t in enumerate(texts) if fits(t)), None)
            if pick is None:
                if free_text:
                    await box.press("Escape")
                    await box.fill(query)
                    self.rows.append(_row(lab, query, "guessed", rule, "no suggestion matched, so it was typed. Check it"))
                else:
                    await box.press("Escape")
                    self.rows.append(_row(lab, "", "unmatched", rule, "no option fits (saw " + " / ".join(texts[:6]) + ")"))
            else:
                await opts.nth(pick).click()
                await asyncio.sleep(0.6)
                got = (await box.input_value()).strip()
                ok = bool(got) and (fits(got) or texts[pick].lower().startswith(got.lower()))
                self.rows.append(_row(lab, got, "filled" if ok else "failed", rule,
                                      "" if ok else f'clicked "{texts[pick]}" but the box shows "{got}"'))
        except PWError as e:
            self.rows.append(_row(lab, "", "failed", rule, str(e).splitlines()[0][:120]))
        await self.tag(el_id)

    async def run(self):
        P = self.P
        city, state, abbr, zip_, county = P.get("city", ""), P.get("state", ""), P.get("stateAbbr", ""), P.get("zip", ""), P.get("county", "")
        street = P.get("address1", "")
        low = lambda x: (x or "").lower()
        await self.choose("country", "United States", lambda t: low(t) in ("united states", "united states of america"), "country")
        # Country brings the address boxes: wait for them
        # the same street, spelled out or not ("12 Maple Street" = "12 Maple Street"), and nothing longer ("12 Maple Street 2")
        abbr_st = lambda x: re.sub(r"\b(avenue|street|road|drive|boulevard|lane|court)\b",
                                   lambda m: {"avenue": "ave", "street": "st", "road": "rd", "drive": "dr", "boulevard": "blvd",
                                              "lane": "ln", "court": "ct"}[m.group(1)], low(x).replace(".", ""))
        same_street = lambda t: re.match(re.escape(abbr_st(street)) + r"(?:,|$)", abbr_st(t).strip()) is not None
        await self.choose("addressLine1", street, same_street, "address line 1", wait=4, free_text=True)
        await self.choose("postalCode", zip_, lambda t: low(t).startswith(zip_), "zip", wait=2)
        await self.choose("city", city, lambda t: low(t).startswith(low(city)), "city", wait=2)
        await self.choose("region2", abbr, lambda t: low(t) in (low(abbr), low(state)) or low(t).startswith(low(state)), "state", wait=2)
        await self.choose("region1", county, lambda t: low(t).startswith(low(county)), "county", wait=2)
        return self.rows
