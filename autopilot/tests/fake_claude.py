"""Stand-in for `claude -p --output-format json` in tests. Reads the prompt on stdin, answers every
question, and appends one line per call to the file named by FAKE_CLAUDE_CALLS so tests can count calls.
Questions mentioning a badge number get null (a fact the profile does not have)."""
import json
import os
import sys

prompt = sys.stdin.read()
marker = "JOB AND QUESTIONS\n"
data = json.loads(prompt[prompt.index(marker) + len(marker):])
answers = []
for q in data["questions"]:
    if q.get("current"):
        continue
    text = q["question"].lower()
    if "badge" in text:
        answers.append({"key": q["key"], "answer": None, "reason": "the profile has no badge number"})
    elif q["kind"] in ("choice", "multi") and q.get("options"):
        answers.append({"key": q["key"], "answer": q["options"][0], "reason": "first option (test)"})
    else:
        answers.append({"key": q["key"], "answer": f"Test answer about: {q['question'][:60]} - I would bring the same care I used running Summit Resale.", "reason": "test"})
calls = os.environ.get("FAKE_CLAUDE_CALLS")
if calls:
    with open(calls, "a", encoding="utf-8") as f:
        f.write(json.dumps([q["question"] for q in data["questions"] if not q.get("current")]) + "\n")
print(json.dumps({"type": "result", "is_error": False, "result": json.dumps({"answers": answers})}))
