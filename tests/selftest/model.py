"""A scripted stand-in for the model server, for the dev-eval self-test.

It answers OpenAI-compatible chat calls with a fixed plan: read the loads, write
the answer file, finish. It refuses calls without the key, so a key that does
not get through the kit's proxy fails the test. Standard library only.

Usage: MODEL_API_KEY=... python3 tests/selftest/model.py 8080
"""

from __future__ import annotations

import http.server
import json
import os
import sys

WORK = (
    "python3 -c \"import csv, json, os; os.makedirs('/app/output', exist_ok=True);"
    " total = sum(float(r['kN']) for r in csv.DictReader(open('/app/files/loads.csv')));"
    " json.dump({'total_kN': total}, open('/app/output/answer.json', 'w'));"
    " print(total)\""
)
DONE = "The total is 100.0 kN. It is in /app/output/answer.json."


def reply(req: dict) -> tuple[str, list[dict]]:
  """Returns (text, tool calls) for one request."""
  messages = req["messages"]
  if "checking engineer" in str(messages[0].get("content")):
    return "No defects found.", []  # the auditor's conversation
  worked = any(m["role"] == "assistant" for m in messages)
  if worked or req.get("tool_choice") == "none":
    return DONE, []
  return "", [{"index": 0, "id": "call_0", "type": "function", "function": {
      "name": "bash", "arguments": json.dumps({"command": WORK})}}]


class Handler(http.server.BaseHTTPRequestHandler):

  def send(self, code: int, kind: str, body: bytes) -> None:
    self.send_response(code)
    self.send_header("Content-Type", kind)
    self.send_header("Content-Length", str(len(body)))
    self.end_headers()
    self.wfile.write(body)

  def do_GET(self) -> None:  # noqa: N802
    self.send(200, "application/json", b'{"status": "ok"}')

  def do_POST(self) -> None:  # noqa: N802
    req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
    if self.headers.get("Authorization") != f"Bearer {os.environ['MODEL_API_KEY']}":
      self.send(401, "application/json", b'{"error": {"message": "wrong key"}}')
      return
    text, calls = reply(req)
    message = {"role": "assistant", "content": text}
    if calls:
      message["tool_calls"] = calls
    finish = "tool_calls" if calls else "stop"
    usage = {"prompt_tokens": 1000, "completion_tokens": 50, "total_tokens": 1050,
             "prompt_tokens_details": {"cached_tokens": 0}}
    base = {"id": "selftest", "created": 0, "model": req.get("model", "selftest")}
    if not req.get("stream"):
      self.send(200, "application/json", json.dumps({
          **base, "object": "chat.completion", "usage": usage,
          "choices": [{"index": 0, "message": message, "finish_reason": finish}],
      }).encode())
      return
    chunk = {**base, "object": "chat.completion.chunk"}
    events = [
        {**chunk, "choices": [{"index": 0, "delta": message, "finish_reason": None}]},
        {**chunk, "choices": [{"index": 0, "delta": {}, "finish_reason": finish}]},
        {**chunk, "choices": [], "usage": usage},
    ]
    body = "".join(f"data: {json.dumps(e)}\n\n" for e in events) + "data: [DONE]\n\n"
    self.send(200, "text/event-stream", body.encode())


if __name__ == "__main__":
  http.server.ThreadingHTTPServer(("0.0.0.0", int(sys.argv[1])), Handler).serve_forever()
