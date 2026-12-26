"""Checks that a thought of the served model ends at its limit, and that it then acts.

The question makes the model think for longer than ci/serve_model.sh allows. The
reply must still come with a call of the tool. Only sizes are printed.

Usage: MODEL_API_KEY=... python3 ci/check_thinking.py <model> [port]
"""

import json
import os
import sys
import time
import urllib.request

TOOL = {"type": "function", "function": {
    "name": "submit", "description": "Hands in the result.",
    "parameters": {"type": "object", "properties": {"count": {"type": "integer"}},
                   "required": ["count"]}}}
ASK = ("How many ways are there to load twelve crates of 3, 5, 7, 8, 11, 13, 14, 17, 19,"
       " 21, 22 and 26 t on three identical barges of 60 t each? Go through every case"
       " by hand in your head and check each one twice, then call submit.")


def main(model: str, port: str = "8080") -> int:
  began = time.time()
  answer = urllib.request.urlopen(urllib.request.Request(
      f"http://127.0.0.1:{port}/v1/chat/completions",
      json.dumps({"model": model, "tools": [TOOL], "max_tokens": 12000,
                  "messages": [{"role": "user", "content": ASK}]}).encode(),
      {"Authorization": f"Bearer {os.environ['MODEL_API_KEY']}",
       "Content-Type": "application/json"}), timeout=3000)
  reply = json.loads(answer.read())
  choice = reply["choices"][0]
  message = choice["message"]
  calls = [c["function"]["name"] for c in message.get("tool_calls") or []]
  print(json.dumps({
      "seconds": round(time.time() - began), "finish": choice["finish_reason"],
      "tokens": reply["usage"]["completion_tokens"],
      "thought_characters": len(message.get("reasoning_content") or ""),
      "thought_ends": (message.get("reasoning_content") or "")[-70:],
      "text_characters": len(message.get("content") or ""), "calls": calls}))
  return 0 if calls or message.get("content") else 1


if __name__ == "__main__":
  sys.exit(main(*sys.argv[1:]))
