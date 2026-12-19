"""Where everything lives. Code is in autopilot/, the user's editable data in profile/, private data in .local/."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# The user's data. AUTOPILOT_PROFILE_DIR points the app at another folder (the tests use a made-up persona).
PROFILE_DIR = Path(os.environ["AUTOPILOT_PROFILE_DIR"]).resolve() if os.environ.get("AUTOPILOT_PROFILE_DIR") else ROOT / "profile"
PROFILE = PROFILE_DIR / "profile.yaml"
ANSWERS = PROFILE_DIR / "learned_answers.json"        # the answer bank
RESUME_MD = PROFILE_DIR / "resume.md"
STANDING_MD = PROFILE_DIR / "answers.md"
STORIES_MD = PROFILE_DIR / "stories.md"               # the user's own stories and reasons, for written answers
WRITING_MD = PROFILE_DIR / "writing.md"               # voice and shape rules for written answers
BASE_TEX = PROFILE_DIR / "latex" / "resume_base.tex"  # the base resume (LaTeX); tailored copies start from it
OFFER_TEX = PROFILE_DIR / "latex" / "incoming_offer.tex"
COMPANIES = ROOT / "profile" / "companies.json"             # job-search lists shared by every profile
CAREER_BOARDS = ROOT / "profile" / "career_boards.json"
RESUME_DIR = PROFILE_DIR / "resume"                   # the resume files the fills upload (git-ignored)

APP = ROOT / "autopilot"
JS = APP / "js"                                        # scripts the app runs inside job pages
ENGINE_JS = JS / "engine.js"                           # the fill rules
ACCOUNT_FILL_JS = JS / "account_fill.js"               # sign-in / create-account forms
RESUME_BUILDER = APP / "resume_builder"                # LaTeX -> PDF / Word resume tool
TECTONIC = RESUME_BUILDER / "tectonic" / "tectonic.exe"
ENV = ROOT / ".env"                                    # Gmail / shared password / calendar secrets (git-ignored)

LOCAL = ROOT / ".local" / "apply_desktop"              # .local/ is git-ignored
BROWSER_PROFILE = LOCAL / "browser_profile"
CREDENTIALS = LOCAL / "credentials.dat"               # encrypted with Windows DPAPI
RUNS = LOCAL / "runs"                                  # one JSON log per application
HISTORY = LOCAL / "history.json"                       # every application the app worked on
UNKNOWN_FIELDS = LOCAL / "unknown_fields.jsonl"        # required fields nothing could fill (labels only, no answers)
GMAIL_TOKEN = LOCAL / "gmail_token.json"               # Gmail API sign-in (python -m autopilot.gmail_helper)
GMAIL_CLIENT = LOCAL / "gmail_credentials.json"        # Gmail API OAuth client from Google Cloud
ACCOUNTS_LOG = LOCAL / "accounts_log.csv"              # accounts the old account bot made, if any
