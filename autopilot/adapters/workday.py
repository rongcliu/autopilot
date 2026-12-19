"""Workday adapter: fills Workday's own fields by their data-fkit-id / data-automation-id names, the way the page's own
widgets expect (real clicks and key presses), and reads each one back.

Built from live pages (Broadridge, S&P Global, NVIDIA; 2026-12-13). Workday names every field the same way on every
tenant, for example:
  name--legalName--firstName, address--addressLine1, address--countryRegion (State), phoneNumber--phoneType,
  phoneNumber--countryPhoneCode, source--source, country--country, previousWorker--candidateIsPreviousWorker,
  workExperience-<n>--jobTitle / --companyName / --location / --currentlyWorkHere / --startDate / --endDate /
  --roleDescription, education-<n>--schoolName / --degree / --fieldOfStudy / --gradeAverage / --lastYearAttended.
Its widgets:
  text box      a plain <input>/<textarea>; typing with real keys is what its React code listens to
  list button   <button aria-haspopup=listbox>: click, then the [role=option] row; the button then shows the choice
  prompt        multiSelectContainer: type, press Enter (twice when the first answer is the alphabetical list), wait
                for the rows to stop changing, click the [data-automation-id=promptOption]; a chip (selectedItem) shows it
  date          dateSectionMonth-input / dateSectionYear-input spin buttons: click the month, type MM then YYYY; the
                display divs (dateSectionMonth-display) show what Workday kept
  radio/check   real clicks on the input
Every field the adapter handles is tagged data-autopilot-adapted, so the general engine leaves it alone; everything else on
the page (the employer's own questions, disclosures) still goes to the engine.
"""
import asyncio
import re

from playwright.async_api import Error as PWError

HOSTS = (".myworkdayjobs.com", ".myworkdaysite.com")


def handles(host: str) -> bool:
    return any(host.endswith(h) for h in HOSTS)


async def detect(frame, host: str) -> bool:
    """A Workday host, or a page built from Workday's form kit (its fields carry data-fkit-id)."""
    if handles(host):
        return True
    try:
        return await frame.evaluate("() => !!document.querySelector('[data-automation-id^=\"formField-\"][data-fkit-id]')")
    except PWError:
        return False


def _row(label, value, status, rule, note="", required=False):
    return {"label": label, "value": value, "status": status, "rule": f"workday: {rule}", "note": note,
            "required": required, "adapter": "workday"}


class Workday:
    CLAIM = ("[data-fkit-id]:is([data-fkit-id^='name--legalName--'], [data-fkit-id^='address--'], [data-fkit-id^='phoneNumber--'], "
             "[data-fkit-id='source--source'], [data-fkit-id='country--country'], [data-fkit-id='previousWorker--candidateIsPreviousWorker'], "
             "[data-fkit-id='linkedInAccount--linkedInAccount'], [data-fkit-id$='--jobTitle'], [data-fkit-id$='--companyName'], "
             "[data-fkit-id$='--location'], [data-fkit-id$='--currentlyWorkHere'], [data-fkit-id$='--startDate'], [data-fkit-id$='--endDate'], "
             "[data-fkit-id$='--roleDescription'], [data-fkit-id$='--schoolName'], [data-fkit-id$='--degree'], [data-fkit-id$='--fieldOfStudy'], "
             "[data-fkit-id$='--gradeAverage'], [data-fkit-id$='--lastYearAttended'])")
    CONTAINER = None   # the claimed [data-fkit-id] element is the field itself
    def __init__(self, frame, profile):
        self.f = frame
        self.P = profile
        self.rows = []

    # ---------- small pieces ----------
    def field(self, fkit):
        return self.f.locator(f'[data-fkit-id="{fkit}"]').first

    async def exists(self, fkit):
        try:
            return await self.field(fkit).count() > 0 and await self.field(fkit).is_visible()
        except PWError:
            return False

    async def tag(self, fkit):
        try:
            await self.field(fkit).evaluate("e => e.setAttribute('data-autopilot-adapted', '1')")
        except PWError:
            pass

    async def label(self, fkit, fallback):
        try:
            t = await self.field(fkit).locator("label, legend").first.inner_text(timeout=1000)
            return re.sub(r"\s*\*\s*$", "", re.sub(r"\s+", " ", t)).strip() or fallback
        except PWError:
            return fallback

    async def text(self, fkit, value, rule):
        """A text box: kept when it already says the same, else typed with real keys and read back."""
        if not await self.exists(fkit) or value in (None, ""):
            return
        box = self.field(fkit).locator("input:not([type=hidden]), textarea").first
        lab = await self.label(fkit, rule)
        try:
            now = (await box.input_value()).strip()
            digits = lambda x: re.sub(r"\D", "", x)
            if now == str(value).strip() or (rule == "phone" and digits(now)[-10:] == digits(str(value))[-10:]):
                self.rows.append(_row(lab, now, "kept", rule, "already filled"))
            else:
                await box.click()
                await box.fill("")
                await box.fill(str(value))
                await box.press("Tab")
                got = (await box.input_value()).strip()
                ok = got == str(value).strip()
                self.rows.append(_row(lab, got, "filled" if ok else "failed", rule, "" if ok else "the box did not keep it"))
        except PWError as e:
            self.rows.append(_row(lab, "", "failed", rule, str(e).splitlines()[0][:120]))
        await self.tag(fkit)

    async def listbox(self, fkit, wants, rule, keep_if=None, query=None):
        """A list button: picks the first option matching one of wants (regexes, in order), read back from the button.
        Some tenants draw the same field as a prompt (NVIDIA / S&P's "How Did You Hear About Us?"): then the prompt
        is searched for query and the first row matching wants is taken."""
        if not await self.exists(fkit):
            return
        if not await self.field(fkit).locator("button[aria-haspopup=listbox]").count():
            if query and await self.field(fkit).locator("[data-automation-id=multiSelectContainer]").count():
                await self.prompt(fkit, query, lambda t: any(re.search(w, t, re.I) for w in wants), rule)
            return
        btn = self.field(fkit).locator("button[aria-haspopup=listbox]").first
        lab = await self.label(fkit, rule)
        try:
            now = re.sub(r"\s+", " ", await btn.inner_text()).strip()
            if keep_if and now and not re.match(r"^select one$", now, re.I) and keep_if(now):
                self.rows.append(_row(lab, now, "kept", rule, "already chosen"))
                await self.tag(fkit)
                return
            await btn.click()
            # the list this button opened (a popup), never the chips of a prompt elsewhere on the page, which are
            # [role=option] rows too (Maersk 2026-12-14: Phone Device Type read "LinkedIn / United States (+1)")
            opts = self.f.locator("[role=listbox]:not([data-automation-id=selectedItemList]) [role=option]:visible")
            opts = opts.filter(has_not=self.f.locator("[data-automation-id=selectedItem]"))
            await opts.first.wait_for(timeout=4000)
            texts = [re.sub(r"\s+", " ", t).strip() for t in await opts.all_inner_texts()]
            pick = None
            for w in wants:
                pick = next((i for i, t in enumerate(texts) if re.search(w, t, re.I)), None)
                if pick is not None:
                    break
            if pick is None:
                await btn.press("Escape")
                self.rows.append(_row(lab, "", "unmatched", rule, "no option matched (options were: " +
                                      " / ".join(texts[:8]) + ")"))
            else:
                await opts.nth(pick).click()
                await asyncio.sleep(0.4)
                got = re.sub(r"\s+", " ", await btn.inner_text()).strip()
                ok = got.lower() == texts[pick].lower()
                self.rows.append(_row(lab, got, "filled" if ok else "failed", rule,
                                      "" if ok else f'clicked "{texts[pick]}" but the button shows "{got}"'))
        except PWError as e:
            self.rows.append(_row(lab, "", "failed", rule, str(e).splitlines()[0][:120]))
        await self.tag(fkit)

    async def prompt(self, fkit, query, exact, rule):
        """A prompt (search list): one chip that equals exact (case ignored)."""
        if not await self.exists(fkit):
            return
        root = self.field(fkit)
        lab = await self.label(fkit, rule)
        chips = root.locator("[data-automation-id=selectedItem]")

        async def chip_texts():
            return [re.sub(r"\s+", " ", t).strip() for t in await chips.all_inner_texts()]
        try:
            have = await chip_texts()
            if any(exact(t) for t in have):
                self.rows.append(_row(lab, ", ".join(have), "kept", rule, "already chosen"))
                await self.tag(fkit)
                return
            box = root.locator("input[data-uxi-widget-type=selectinput], input[placeholder=Search]").first
            await box.click()
            await box.fill(query)
            opts = self.f.locator("[data-automation-id=promptOption]:visible")
            hit = None
            for _enter in range(2):          # the first Enter can bring the alphabetical list, the second searches
                await box.press("Enter")
                last, stable = None, 0
                for _ in range(30):          # rows arrive a few at a time: wait until they stop changing
                    await asyncio.sleep(0.15)
                    cur = [re.sub(r"\s+", " ", t).strip() for t in await opts.all_inner_texts()]
                    stable = stable + 1 if cur == last else 0
                    last = cur
                    if cur and stable >= 3:
                        break
                hit = next((i for i, t in enumerate(last or []) if exact(t)), None)
                if hit is not None:
                    break
            if hit is None:
                await box.press("Escape")
                self.rows.append(_row(lab, "", "unmatched", rule, f'no option named "{query}"'))
            else:
                await opts.nth(hit).click()
                await asyncio.sleep(0.5)
                have = await chip_texts()
                ok = any(exact(t) for t in have)
                self.rows.append(_row(lab, ", ".join(have), "filled" if ok else "failed", rule,
                                      "" if ok else "the chip did not appear"))
        except PWError as e:
            self.rows.append(_row(lab, "", "failed", rule, str(e).splitlines()[0][:120]))
        await self.tag(fkit)

    async def date(self, fkit, mm_yyyy, rule):
        """Month/year spin buttons: click the month, type MM and YYYY with real keys, read the display back."""
        if not await self.exists(fkit) or not mm_yyyy:
            return
        mm, yyyy = mm_yyyy.split("/")
        root = self.field(fkit)
        lab = await self.label(fkit, rule)

        async def shown():
            m = root.locator("[data-automation-id=dateSectionMonth-display]")
            y = root.locator("[data-automation-id=dateSectionYear-display]")
            mt = (await m.first.inner_text()).strip() if await m.count() else mm
            yt = (await y.first.inner_text()).strip() if await y.count() else ""
            return mt, yt
        try:
            mt, yt = await shown()
            if mt.lstrip("0") == mm.lstrip("0") and yt == yyyy:
                self.rows.append(_row(lab, f"{mm}/{yyyy}", "kept", rule, "already filled"))
            else:
                month = root.locator("[data-automation-id=dateSectionMonth-input]")
                year = root.locator("[data-automation-id=dateSectionYear-input]")
                # focus, not click: Workday draws the MM / YYYY display over the input, and it takes the pointer
                if await month.count():
                    await month.first.focus()
                    for k in ("Backspace", "Backspace"):
                        await month.first.press(k)
                    await month.first.press_sequentially(mm, delay=60)
                await year.first.focus()                   # never trust focus to move on by itself
                for k in ("Backspace",) * 4:
                    await year.first.press(k)
                await year.first.press_sequentially(yyyy, delay=60)
                await year.first.press("Tab")
                await asyncio.sleep(0.2)
                mt, yt = await shown()
                ok = mt.lstrip("0") == mm.lstrip("0") and yt == yyyy
                self.rows.append(_row(lab, f"{mt}/{yt}", "filled" if ok else "failed", rule,
                                      "" if ok else f"wanted {mm}/{yyyy}"))
        except PWError as e:
            self.rows.append(_row(lab, "", "failed", rule, str(e).splitlines()[0][:120]))
        await self.tag(fkit)

    async def check(self, fkit, want, rule):
        if not await self.exists(fkit):
            return
        box = self.field(fkit).locator("input[type=checkbox]").first
        lab = await self.label(fkit, rule)
        try:
            changed = await box.is_checked() != want
            if changed:
                await box.click()
                await asyncio.sleep(0.3)
            ok = await box.is_checked() == want
            self.rows.append(_row(lab, "checked" if want else "", ("filled" if changed else "kept") if ok else "failed", rule))
        except PWError as e:
            self.rows.append(_row(lab, "", "failed", rule, str(e).splitlines()[0][:120]))
        await self.tag(fkit)

    async def radio(self, fkit, want_value, want_label, rule):
        if not await self.exists(fkit):
            return
        root = self.field(fkit)
        lab = await self.label(fkit, rule)
        try:
            r = root.locator(f'input[type=radio][value="{want_value}"]').first
            if not await r.is_checked():
                await r.click()
                await asyncio.sleep(0.2)
            ok = await r.is_checked()
            self.rows.append(_row(lab, want_label, "filled" if ok else "failed", rule))
        except PWError as e:
            self.rows.append(_row(lab, "", "failed", rule, str(e).splitlines()[0][:120]))
        await self.tag(fkit)

    async def ids(self, pattern):
        """The fkit ids on the page matching a pattern, in page order."""
        return await self.f.evaluate("p => [...document.querySelectorAll('[data-fkit-id]')].map(e => e.getAttribute('data-fkit-id'))"
                                     ".filter(id => new RegExp(p).test(id))", pattern)

    # ---------- the steps ----------
    async def my_information(self):
        P = self.P
        await self.radio("previousWorker--candidateIsPreviousWorker", "false", "No", "worked here before")
        await self.listbox("country--country", [r"^united states of america$", r"^united states$"], "country",
                           keep_if=lambda t: t.lower().startswith("united states"))
        await self.text("name--legalName--firstName", P.get("firstName"), "first name")
        await self.text("name--legalName--lastName", P.get("lastName"), "last name")
        await self.text("address--addressLine1", P.get("address1"), "address line 1")
        await self.text("address--city", P.get("city"), "city")
        await self.listbox("address--countryRegion", [rf"^{re.escape(P.get('state', ''))}$"], "state",
                           keep_if=lambda t: t.lower() == P.get("state", "").lower())
        await self.text("address--postalCode", P.get("zip"), "zip")
        # The user's own cell phone: "Mobile" / "Cell", else a personal phone (Maersk offers only Office Landline /
        # Office Mobile / Private Phone, 2026-12-14); never an office line
        await self.listbox("phoneNumber--phoneType", [r"^mobile$", r"^(?:home |personal |private )?cell", r"^(?:personal |private )?mobile",
                                                      r"^(?:private|personal) (?:phone|mobile|cell)"], "phone type",
                           keep_if=lambda t: re.search(r"mobile|cell|private|personal", t, re.I) and not re.search(r"office|work|business", t, re.I))
        await self.prompt("phoneNumber--countryPhoneCode", "United States of America",
                          lambda t: t.lower().startswith("united states of america") and "+1" in t, "phone country code")
        await self.text("phoneNumber--phoneNumber", P.get("phone"), "phone")
        await self.listbox("source--source", [r"^linked\s*in$", r"linked\s*in"], "heard about us",
                           keep_if=lambda t: "linkedin" in t.lower().replace(" ", ""), query="LinkedIn")

    async def my_experience(self):
        P = self.P
        jobs = P.get("work") or []
        entries = sorted({m.group(1) for i in await self.ids(r"^workExperience-\d+--jobTitle$")
                          for m in [re.match(r"^(workExperience-\d+)--", i)] if m},
                         key=lambda e: int(e.split("-")[1]))
        for n, e in enumerate(entries[:len(jobs)]):
            j = jobs[n]
            await self.text(f"{e}--jobTitle", j.get("title"), "job title")
            await self.text(f"{e}--companyName", j.get("company"), "employer")
            await self.text(f"{e}--location", j.get("location"), "job location")
            await self.check(f"{e}--currentlyWorkHere", bool(j.get("current")), "current job")
            await self.date(f"{e}--startDate", j.get("start"), "work start date")
            if not j.get("current"):
                await self.date(f"{e}--endDate", j.get("end"), "work end date")
            await self.text(f"{e}--roleDescription", j.get("desc"), "role description")
        for e in sorted({m.group(1) for i in await self.ids(r"^education-\d+--schoolName$")
                         for m in [re.match(r"^(education-\d+)--", i)] if m})[:1]:
            await self.text(f"{e}--schoolName", P.get("school"), "school")
            await self.listbox(f"{e}--degree", [r"^bachelor'?s?(?: degree)?$", r"^b\.?\s?s\.?$", r"^bachelor of science",
                                                r"^bachelor"], "degree",
                               keep_if=lambda t: re.match(r"^(bachelor|b\.?\s?s\b)", t, re.I) and not re.search(r"post|pre", t, re.I))
            major = P.get("major") or ""
            await self.prompt(f"{e}--fieldOfStudy", major, lambda t: t.strip().lower() == major.lower(), "major")
            await self.text(f"{e}--gradeAverage", P.get("gpa"), "GPA")
            if await self.exists(f"{e}--lastYearAttended"):
                await self._year(f"{e}--lastYearAttended", str(P.get("gradYear")), "edu grad date (year)")
        await self.text("linkedInAccount--linkedInAccount", P.get("linkedin"), "linkedin")

    async def _year(self, fkit, yyyy, rule):
        """A year-only date (education's To year)."""
        root = self.field(fkit)
        lab = await self.label(fkit, rule)
        try:
            year = root.locator("[data-automation-id=dateSectionYear-input]").first
            disp = root.locator("[data-automation-id=dateSectionYear-display]").first
            if (await disp.inner_text()).strip() != yyyy:
                await year.focus()
                for k in ("Backspace",) * 4:
                    await year.press(k)
                await year.press_sequentially(yyyy, delay=60)
                await year.press("Tab")
                await asyncio.sleep(0.2)
            got = (await disp.inner_text()).strip()
            self.rows.append(_row(lab, got, "filled" if got == yyyy else "failed", rule))
        except PWError as e:
            self.rows.append(_row(lab, "", "failed", rule, str(e).splitlines()[0][:120]))
        await self.tag(fkit)

    async def run(self):
        # the fields of whichever step is showing; a step without them adds nothing
        if await self.ids(r"^(name--legalName--firstName|address--addressLine1|phoneNumber--phoneNumber)$"):
            await self.my_information()
        if await self.ids(r"^(workExperience-\d+--jobTitle|education-\d+--schoolName|linkedInAccount--linkedInAccount)$"):
            await self.my_experience()
        return self.rows
