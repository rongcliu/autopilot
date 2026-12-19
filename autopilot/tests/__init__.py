"""Tests run against a made-up person (fixture_profile/), never the real profile folder."""
import os
from pathlib import Path

os.environ["AUTOPILOT_PROFILE_DIR"] = str(Path(__file__).resolve().parent / "fixture_profile")
