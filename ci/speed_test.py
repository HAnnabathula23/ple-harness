"""Measures how fast a served model reads and writes, on made-up requests.

  MODEL_API_KEY=... python3 ci/speed_test.py <model> [base url]

A dev task lasts as long as the model needs to read documents and to write code,
so this decides which open model is worth a run on a free machine.
"""

import json
import os
import pathlib
import sys
import urllib.request

model = sys.argv[1]
base = sys.argv[2] if len(sys.argv) > 2 else "http://127.0.0.1:8080/v1"
source = pathlib.Path(__file__).resolve().parent.parent / "engtools.py"
messages = []
for name, text, most in (
    ("read a file", "Here is a Python file:\n\n"
     + source.read_text(encoding="utf-8")[:9000]
     + "\n\nSay in five lines what it does.", 300),
    ("write a script", "Write a complete, commented Python script that sizes a"
     " square spread footing for a column load of 900 kN, an allowable soil"
     " pressure of 150 kPa and a self-weight allowance of 18 kPa, checks"
     " bearing and punching shear, and saves the results as JSON.", 700),
    ("change that script", "Add a one-way shear check and write the whole script"
     " again.", 700),
):
  messages.append({"role": "user", "content": text})
  request = urllib.request.Request(
      base + "/chat/completions",
      json.dumps({"model": model, "messages": messages, "max_tokens": most}).encode(),
      {"Content-Type": "application/json",
       "Authorization": "Bearer " + os.environ["MODEL_API_KEY"]})
  with urllib.request.urlopen(request, timeout=3600) as answer:
    data = json.load(answer)
  reply, t = data["choices"][0]["message"], data.get("timings") or {}
  messages.append({"role": "assistant", "content": reply.get("content") or ""})
  guessed, right = t.get("draft_n") or 0, t.get("draft_n_accepted") or 0
  print(f"{name:20} read {t.get('prompt_n', 0):5} tokens at"
        f" {t.get('prompt_per_second') or 0:5.1f}/s, wrote {t.get('predicted_n', 0):4}"
        f" at {t.get('predicted_per_second') or 0:5.2f}/s"
        + (f", guesses right {right}/{guessed}" if guessed else ""), flush=True)
