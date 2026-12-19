# AutoPilot (desktop app)

Paste a job application link and the app fills the application in Chrome, page by page.
It stops on the final page. It never clicks Submit: you review and submit yourself.

Full guide: autopilot/README.md

## Find jobs

Open **~/jobs** (Ctrl+5) and choose a search. Each keeps its filters and results while you switch.

- **Internships** starts with “finance intern.” Change the keywords for another field, or choose **Remote only** to look for remote internships. Internships can have any pay level.
- **Part-time gigs** searches regular part-time jobs. Leave the title blank for a broad search or enter a role such as “bank teller.” The minimum starts at **$19/hour** and can be raised. A posted pay range matches if it reaches your minimum, so a $17–$23/hour role appears at $19/hour. Some boards include estimates in their pay data. Check the posting for the employer’s terms.

Enter a city and state or ZIP code to activate a **5, 10, 25, 50, or 100 mile** search radius. Each board applies the radius around your location. For a remote search across locations, choose **Remote only** and leave the location blank.

Choose **Past 6 hours**, **Past 24 hours**, **Past 3 days**, **Past 7 days**, or **Any time**. The six-hour search uses LinkedIn, Indeed (US), and ZipRecruiter. Glassdoor (US) supports whole days.

**Open posting** opens a result in your default browser for a manual application. If ZipRecruiter blocks a search, **Search on ZipRecruiter** opens its search page. Its website uses whole days, and you can check pay on the posting.
You can search before setting up a profile or resume.


## Folders
- autopilot/ - the whole app: Python code, web/ (the window), js/ (fill rules run inside job pages),
  adapters/ (Workday, Greenhouse, Lever, Oracle, Dayforce), resume_builder/, tests/
- profile/ - your data: profile.yaml, resume.md, answers, resume files (only the example is in git)
- .local/ - sign-ins, tracker, history, tailored resumes (never in git)
- .env - Gmail, shared password and calendar secrets (never in git; template: .env.example)

## Requirements
- Windows, Python 3.10+, Google Chrome
- Claude Code CLI (`claude`), signed in, for drafting answers to new questions (optional)

## Setup
1. Install packages:
   python -m pip install -r autopilot/requirements.txt
   python -m playwright install chromium
   cd autopilot/resume_builder && npm install     (Node.js; builds the Word copy of the resume that forms upload)
2. Copy profile/profile.example.yaml to profile/profile.yaml and fill in your details.
3. Add profile/resume.md (your resume as text, with a PROFESSIONAL EXPERIENCE section).
4. Put your resume PDF and Word file in profile/resume/ and point resume_file in profile.yaml at the PDF.
5. Optional, for email verification and password resets: copy .env.example to .env and fill it in
   (see Gmail in autopilot/README.md).

## Run
python -m autopilot
(or double-click autopilot/Start AutoPilot.bat)

## Tests
python -m autopilot.tests.test_e2e
python -m autopilot.tests.test_web
The tests run against a made-up person in autopilot/tests/fixture_profile/, never your own profile.

## Not included
Personal data and secrets: the profile, resume, saved answers, sign-ins, tracker history (.local/),
.env, Gmail tokens and credentials.

## Disclaimer
AutoPilot automates steps you could do by hand on job sites. Check each site's terms before using it. It never clicks the
final Submit; you review and submit every application yourself. Use it at your own risk.

## License
PolyForm Noncommercial 1.0.0 (see LICENSE): free to read, use and modify for non-commercial purposes.
