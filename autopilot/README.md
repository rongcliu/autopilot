# AutoPilot (desktop app)

Paste a job application link, press **Fill application**, and the app takes the application to its final page in a visible Chrome window. It never clicks Submit. You review and submit.

## Start it

Double-click the **AutoPilot** shortcut on the Desktop (or `autopilot/Start AutoPilot.bat`, or `python -m autopilot` from the project folder). It starts a small server on `127.0.0.1:47615` and opens a frameless window (no title bar, no maximize: minimize and X sit at the top right, drag the tab bar or the Tracker header to move it, drag the right or bottom edge to resize). Opening it again brings the open window forward. Closing it stops the app. The window uses `pywebview` (`python -m pip install pywebview`); without it the page opens as a Chrome app window instead.

## The window

Open **~/jobs** (Ctrl+5) to search LinkedIn, Indeed (US), Glassdoor (US), and ZipRecruiter.
Choose **Internships** or **Part-time gigs**. Each search has its own role, central location, mileage radius,
posting window, and remote setting. Gigs require part-time work and reported hourly pay that reaches your chosen minimum (initially $19/hour).
For remote roles across locations, leave the center blank. Glassdoor supports windows of 24 hours or longer.
Each result has **Fill** (starts now; while another fill runs it goes next in the queue), **Queue**, **Save** (to the
tracker as Saved: internships under Upcoming and in Today for 3 days, gigs under Paid jobs) and **Open posting**. Fill and
Queue start on the employer's own page when the board gives one. The same job found on two boards shows once ("LinkedIn,
Indeed"), results are newest first (or highest pay), each says if it is already in the tracker, and **Queue all** queues
every result you have not applied to. The last search of each kind comes back after a restart. Searching alone never
changes the tracker or the queue.

**Company sites** (Job board menu; also part of "All boards") reads internships straight from finance firms' own career
sites on Greenhouse, Lever and Ashby, through the free public job feeds those sites publish. These postings link to the
company's own application, so they never hit LinkedIn's sign-in wall, and they show up as soon as the firm posts them.
Titles must match your keywords; offices abroad, or farther than the radius, are left out (remote US jobs stay). The
firms are listed in `profile/companies.json`: add one with its careers link, like
`{"name": "Acme", "link": "https://jobs.lever.co/acme"}`. Boards are re-read at most every 30 minutes. A search waits
at most 20 seconds for the boards and names any it skipped. Greenhouse descriptions load after the results appear.

- **Left: the tracker.** Job Applications, Program Applications, Upcoming Deadlines (by type, red within 3 days, amber within 7), LinkedIn (people, grouped by company) and Trash. Entries are in date order (the arrows icon flips it) and grouped by company when a company has more than one. Every run that reaches the final page is added automatically as "Ready to submit"; past runs from `history.json` are added the first time. Use **+** on a section to add one by hand, and click an entry to edit it, set a deadline or status, or load its link.
- **Right: two tabs.** `~/apply` is the fill: paste a link, press Enter. Every step shows up as a block. `~/linkedin` looks up a LinkedIn job link (shows the employer's link and ATS, then **Fill application** starts the same fill) and keeps the list of people you sent requests to.
- **Keys:** Ctrl+K jumps to anything, Ctrl+1/2/3 switch tabs, Ctrl+B hides the tracker, Ctrl+L jumps to the link box, Shift+Enter queues the link, Ctrl+Enter is Continue, / searches the tracker, ? lists them all.
- The tracker is saved in the window's browser storage (localStorage, kept in `.local/apply_desktop/webview/`). Deleting that folder erases the tracker. If the saved data is ever unreadable, the tracker starts fresh and keeps the old text under `apply.tracker.v1.corrupt.<time>`.

## Getting more done

- **Queue (batch fill).** Paste several links at once into the link box, press Shift+Enter on a link, or use **Queue** in the composer (Ctrl+K, "Queue every Saved and Started link" adds every tracked link, soonest deadline first). **Start queue** fills them one after another. Each stops on its final page in its own browser tab, so you review and Submit them in a row. It never submits. A pause (CAPTCHA, unknown question) waits for you like a single run, Stop pauses the queue, and links you already submitted are skipped. The queue is saved with the tracker.
- **I submitted it.** After you click Submit in the browser, press **I submitted it** (on the finished run, in the queue, in the application dialog, in Today, or by right-clicking the entry). It sets Submitted, stage Applied, dated today.
- **Skip.** Changed your mind? Skip (the x in Today, or Skip in the queue, on a finished run, in the application dialog or the right-click menu) closes that application's browser tab, takes it off Today and the queue, and keeps it in the tracker as Skipped. Undo in the message, or Restore on the entry, puts its old status back. It never clicks anything on the page.
- **Today.** The top of `~/apply` lists what needs you: applications waiting on Submit, deadlines within 7 days, overdue ones, coffee chats today or tomorrow, thank-yous not sent, follow-up dates, people who accepted (message them, copy the saved follow-up draft) and requests with no reply after 7 days. Each row has one-click actions and a snooze (3 days). Ctrl+K, "Today" brings it back after a run.
- **New postings.** `scrapling_jobs/watch_jobs.py` runs every 30 minutes when its schedule is on (Windows Task Scheduler, task "Apply - find new finance jobs"; `--install` sets it up, `--uninstall` removes it). It reads the public Greenhouse and Lever feeds in `find_jobs.py`, keeps student and entry-level US finance roles, and flags only postings it has not seen before. Each new one gets a Windows notification, a line in `.local/jobs/new_jobs.csv`, and is added to the tracker as Saved and listed in Today for 3 days (Fill now, Queue, Skip). Log: `.local/jobs/watch.log`. It never applies.
- **Links to the posting.** Every application name (in Today, the queue, and the link icon on a tracker row) opens its page in your normal browser. It opens the Program page if you saved one in the application dialog, otherwise the posting link, otherwise a web search for the company and role (dotted underline means a search).
- **Already applied?** Filling a link the tracker already has as Submitted, Interview or Rejected asks first.
- **Pings.** When a run pauses for you, fails, or the queue finishes while the window is in the background, the app chimes and flashes its taskbar button. The bell in the top bar turns it off.
- **Review sheet.** When a run reaches the final page, one list shows what to check before Submit: AI-written answers (purple), guesses, and fields left blank, each with its page number, plus how many fields came straight from your profile and approved answers.
- **Fit and contacts in Today.** New postings show a fit score (0-5: student or entry level, finance role, near you or remote, deadline soon) and are sorted by it. Any application at a firm where your LinkedIn list has people says "you know N here".
- **Accounts.** Ctrl+K, "Accounts" lists every site with a saved sign-in, its status and date (never the password); sites whose last sign-in failed are marked. Each run also says up front what the vault knows about the site's account.
- **Answers drafted ahead.** When an application lands in the tracker (the job finder, + New, or one due within 14 days), the app reads the posting once and has Claude draft three answers in the background: why this firm, why this role, why you are a good fit. They are saved for that employer only, marked Needs review. Today shows "3 answers drafted, 2 to review"; **Answers** opens them to edit and approve (right-click an entry: "Draft answers now" for any other). During the fill, a question like "Why Evercore?" or "What draws you to Evercore?" uses the draft, so the run makes no Claude call for it. A draft is skipped when it is longer than the field allows, and never replaces an answer you wrote or approved. State: `.local/apply_desktop/drafts.json`.
- **Gmail status sync (read-only).** On start and every 30 minutes (or Ctrl+K, "Check Gmail for application updates") the app reads recent application emails with the same read-only Gmail access the run uses (IMAP opened read-only with BODY.PEEK, or the read-only API token). It never sends, replies, moves, labels, deletes or marks mail read. Each email is sorted as a confirmation, assessment (HireVue, online test), interview, offer or rejection and matched to a tracker entry by the firm name (and role words when a firm has several entries). A confirmation for one clear entry sets it Submitted with the email's date and a note. Everything else waits in Today ("Rejection email: Lazard", **Mark rejected** / Dismiss) for one click; a guess between roles says "check it is this role". The first check looks back 30 days. Only the kind, date, subject and sender are kept, in `.local/apply_desktop/mail_status.json`.
- **Fix list.** Every required field that stops a run is logged (label, ATS, page; never your answer) to `.local/apply_desktop/unknown_fields.jsonl`. Ctrl+K, "Fields the app could not fill" lists them, most frequent first: candidates for new fill rules.
- **Ctrl+K** searches every application, person, firm and chat, plus actions (new entry, saved answers, history, export, backups).
- **Right-click** an application in the tracker for I submitted it, Fill now, Add to queue, any status, Edit and Trash.
- **Saved answers** opens on the ones that need review, has a search box, and **Approve all shown** approves the filtered list in one click.
- **Backups and export.** A few seconds after every change the tracker is copied to `.local/apply_desktop/backups/tracker-YYYY-MM-DD.json` (one per day, 30 kept). `~/stats` opens with **This week** (submitted in the last 7 days, ready to submit, new postings, and response rate by where each application came from), then **Export CSV** (applications and people, to `.local/apply_desktop/exports/`) and **Backups** (restore any day).

First time only:
1. From the project folder, run `python -m pip install -r autopilot/requirements.txt`.
2. Make sure `claude` is signed in: run `claude` once in a terminal. The window's bottom-right corner shows how Claude is signed in.

## What one press does

1. Opens the link in its own Chrome window (its own profile in `.local/apply_desktop/browser_profile`, so sign-ins persist between runs).
2. On a job posting, clicks **Apply** (or Workday's **Apply Manually**, or a job board's **Apply on company site**). Opened straight on a form that shows the posting above it, it keeps that posting text for Claude and the pay rule.
3. On a sign-in or create-account page: signs in with the saved password for that site. With no saved password, it creates the account with a new random password and saves it first. Accounts the old account bot made are signed in with its shared password from `.env`.
4. Fills each page with the fill rules in `js/engine.js`, presses **Next**, and repeats.
5. Stops on the page that has a Submit button. The window says "Ready for your review and Submit."

## When it stops and asks you

The big status box turns amber, the button becomes **Continue**, and the message tells you what to do. Do it in the browser, then press Continue.
- A CAPTCHA or "are you human" check.
- A verification email (unless Gmail is set up, see below).
- Required questions nothing could answer (each one is listed by name).
- Next did nothing (it quotes the page's error message).
- No Next or Submit button, an account it has no password for, or a failed sign-in that the password reset (below) could not fix.

If you press Continue without filling a listed field, it goes on anyway and the page's own error tells you what is missing.

## Answers: rules first, AI only for new questions

For each field, in order:
1. **Fixed rules** in `engine.js` (contact, education, work history, work authorization, self-ID, salary rule, consents).
2. **Saved answers** in `profile/learned_answers.json`. No AI call.
3. **Claude** for questions nothing else covers. One call per page, batched.

Every Claude answer is saved and marked **Needs review**. Next time the same question comes up it is filled from the saved answer with no AI call. Where each kind is reused:
- Dropdowns, yes/no and short answers: on any employer's form, matched by similar wording.
- Long general answers ("Describe a project..."): only for the exact same question.
- Answers about one employer ("Why Acme?"): only at that employer.

Short answers you type in the browser are saved too, when you leave the field or when Next is pressed. Essays, pay, names, dates and sensitive fields are not saved this way.

At the end, the window lists every AI-written answer in purple with its page number. **Saved answers** opens the list: **Edit** (also approves), **Approve**, **Delete**, or show only the ones that need review. Answers with a problem carry a warning, and "Only with problems" filters to them: two different answers to what reads as the same question, an AI answer used on an application before you approved it, or a general answer that names one employer. You can also edit the JSON file directly. A typo in it stops the run with the line number and never overwrites the file.

### Claude with no API key

It runs `claude -p --output-format json` (Claude Code in non-interactive mode) with every API-billing variable removed (`ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`, `ANTHROPIC_BASE_URL`, Bedrock/Vertex/Foundry). So it always uses your signed-in Claude Pro plan. Checked on 2026-11-28: `claude auth status` reports `authMethod: claude.ai`, `subscriptionType: pro`, and a test call succeeded with the API variables removed.

Claude gets no tools, no MCP servers, no Chrome and no saved session. It only sees the prompt: `profile/resume.md`, `profile/answers.md`, the `about:` part of `profile.yaml`, the Writing rules from `profile/writing.md`, the job posting text, and the questions. It returns null instead of inventing facts it does not have, and the app then asks you.

Tradeoffs of this approach:
- **Speed:** 10 to 60 seconds per page that has new questions. Pages with only known questions take about 1 second.
- **Usage limits:** calls count toward your Pro plan's usage limits. If you hit the limit, the questions stay blank and the app asks you to fill them.
- **Sign-in:** if `claude` is signed out, the app says so and keeps going without AI.
- The alternative, the Anthropic API with a key, would be faster to start and need no CLI, but it bills per token. You asked for no API keys.

Drafted ahead (see Answers drafted ahead above): "why this firm / this role / good fit" questions are matched by what they ask, not word for word, and only at that employer (and, for "why this role", that role).

Turn Claude off with `claude: enabled: false` in `profile.yaml`.

## Your profile: `profile/profile.yaml`

Name, contact, address, education, work history, skills, salary rule, signature, the `about:` text Claude uses (current position, goals, wants), the resume file, the account email, and Claude on/off. **Edit profile** opens it. **Check profile** validates it. Every run validates the profile too, and a problem stops the run with a plain message, for example `work job 2: 'start' must look like MM/YYYY (got '2026-09')`. Facts must still match the resume PDF.

## Passwords

Stored only in `.local/apply_desktop/credentials.dat`, encrypted with Windows DPAPI. Only your Windows account on this PC can decrypt it. Passwords are never shown, logged or put in the profile. Each new site gets its own random 16-character password.

## Gmail (verification and password-reset emails)

The app reads Gmail (read-only, `autopilot/mailbox.py`) in this order:
1. **App password (recommended, does not expire).** Turn on 2-Step Verification, make an app password at myaccount.google.com/apppasswords, and add a line `GMAIL_APP_PASSWORD=...` to `.env` in the project folder. It signs in to Gmail over IMAP as `APPLY_EMAIL` and never marks, moves or deletes mail.
2. The Gmail API token, `.local/apply_desktop/gmail_token.json`. It expires about every 7 days. Make or renew it with `python -m autopilot.gmail_helper` (needs an OAuth Desktop client from Google Cloud saved as `.local/apply_desktop/gmail_credentials.json`).

With either one, the app opens the verification link or types the code. Without one, it asks you.

## Failed sign-in: automatic password reset

When sign-in fails with the saved password (usually an older account with a different password), the app:
0. first tries `APPLY_PASSWORD` from `.env` (an earlier reset may have set it already); if that signs in, it is saved and nothing else happens. Otherwise it
1. clicks the site's **Forgot password** link and sends the reset email to the account email,
2. waits up to 3 minutes for the reset email in Gmail and opens its link (only links on the site's own domain),
3. sets the new password to `APPLY_PASSWORD` from `.env`, signs in with it and goes on filling. It is saved in the encrypted vault only once that sign-in works, so an unconfirmed reset never replaces the old password.

On Workday and iCIMS every employer shares one email domain, so only a link to this employer's own site (its tenant host, or its `/recruiting/<tenant>` path on a shared Workday host) is used. A reset or verification email from another employer is ignored, and a link that redirects elsewhere is never given the password.

It tries once per site per run. If Gmail is not set up, no email arrives, or the site refuses the password (for example "used before"), it falls back to the usual "Sign in yourself" pause. The reset clicks go through the same click guard: a Send or Submit word is accepted only on a page with an email box or password boxes and no other fields, so it can never press an application's Submit. The password is never shown or logged.

## Logs and history

- **Past applications** lists every run: date, company, role, result and number of AI answers.
- Each run writes a full log to `.local/apply_desktop/runs/`: every field on every page, what was filled and why, AI answers, pauses and every button clicked.
- **Dry run** (checkbox): opens the link, clicks Apply on a posting, and shows what it would fill on the first form page, with colored outlines in the browser. It fills nothing, creates no accounts, asks no AI and presses no Next.

## Safety

- Only one run at a time: a second start request is refused, even when two arrive at once.
- The resume and saved answers go only to the frame being filled right now. Other tabs, ads, CAPTCHA frames and chat widgets get nothing, and the engine is never put into them.
- An Apply button that submits a form is never clicked on a posting: the app asks you.
- Every click goes through one function that re-reads the button text right before clicking. It refuses anything with submit, send, finish, complete, confirm, apply (on a form), delete, withdraw or sign out.
- The page counts as final as soon as any Submit-like button shows. The app stops there even if a Next button also exists.
- Optional cookies are declined.
- CAPTCHAs are never solved by the app.

## Tests

```
python -m autopilot.tests.test_e2e
python -m autopilot.tests.test_drafts
python -m autopilot.tests.test_mail_status
```
`test_drafts` checks the answers drafted ahead (26 checks on 2026-12-02): which questions they match, that another employer or a too-short field never gets them, and that an answer you edited is never replaced.
Add `HEADED=1` to watch. It uses a throwaway browser, answer bank, vault and log folder, a stand-in for Claude, and a mock site in `tests/mock_site/`: a posting, then create account, verify email, sign in, 2 question pages, then Review with Submit. Also covered: a failed sign-in fixed by the password reset (H), a reset email that never arrives (I), a stale saved password where the .env one works (J), CAPTCHA, a stuck Next, a second run (sign-in and saved answers), dry run, the Lever-style fixture, the Submit guard, and broken profile and answer files. 72 checks passed on 2026-12-02. The test web server serves only the fixture folders, never the real resume, answers or `.env`.

```
python -m autopilot.tests.test_web
```
The window: the page runs the same mock-site flow through the real server (paste, pause, Continue, final page, nothing submitted), then checks tabs and shortcuts, the tracker (auto-add, reload, + add, deadlines, people, trash), the LinkedIn lookup, unreadable or empty saved data, and that the API refuses calls without the token. W8 covers Ctrl+K, the right-click menu, Today, a two-link queue run to two final pages (nothing submitted), I submitted it, the duplicate guard, Approve all, backups, CSV export, pings and the posting links. Backups and exports go to a temp folder during tests. 98 checks passed on 2026-12-02.

## Files

| File | What it does |
|---|---|
| `server.py` | Local server for the window, launcher, API |
| `mail_status.py` | Read-only Gmail status sync: sorts application emails and matches them to tracker entries |
| `drafts.py` | Drafts the company-specific answers before a run, in the background |
| `worker.py` | Runs the Runner on a background thread |
| `web/` | The window: `index.html`, `style.css`, `app.js` (tracker in localStorage) |
| `runner.py` | The page loop, account step, pauses, logs |
| `answers.py` | Saved-answer bank |
| `claude_cli.py` | `claude -p` call, prompt, reply parsing |
| `credentials.py` | DPAPI password vault |
| `mailbox.py` | Reads Gmail (IMAP app password or API token) for verification and reset emails |
| `profile_loader.py` | Loads and validates `profile.yaml` |
| `js/probe.js` | Reads a page: fields, buttons, CAPTCHA, errors |
| `js/glue.js` | Connects `engine.js` to the app |
| `js/engine.js` | The fill rules: what goes in each box |
| `js/account_fill.js` | Fills sign-in and create-account forms |
| `gmail_helper.py` | Gmail API sign-in and reading (optional) |
| `resume_builder/` | Builds the resume PDF and Word file from `profile/latex/` |
| `tests/` | `test_e2e.py`, `test_web.py`; saved job-site pages in `mock_site/` and `engine_pages/` |
