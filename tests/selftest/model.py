"""A scripted stand-in for the model server, for runs that test the setup.

It answers OpenAI-compatible chat calls with a fixed plan. For the self-test's
made-up task: read the loads, write the answer file, finish. For a real task
(dev-eval with model = scripted): look at what the harness found in the task's
own applications, call some of them, and finish without a deliverable. It refuses
calls without the key, so a key that does not get through the kit's proxy fails
the test. Standard library only.

Usage: MODEL_API_KEY=... python3 tests/selftest/model.py 8080
"""

from __future__ import annotations

import http.server
import json
import os
import re
import sys

WORK = (
    "python3 -c \"import csv, json, os; os.makedirs('/app/output', exist_ok=True);"
    " total = sum(float(r['kN']) for r in csv.DictReader(open('/app/files/loads.csv')));"
    " json.dump({'total_kN': total}, open('/app/output/answer.json', 'w'));"
    " print(total)\""
)
DONE = "The total is 100.0 kN. It is in /app/output/answer.json."
# what the harness wrote down about each kind of record in the applications
LOOK = (
    "cd /tmp/app_records 2>/dev/null || { echo no records; exit 0; }; du -sh .;"
    " for d in *; do echo; echo \"== $d: $(ls $d | wc -l) files,"
    " $(cat $d/* | wc -c) bytes\"; head -c 1500 $d/1.txt; done"
)
LOOKED = "This was a scripted look at the task. Nothing was delivered."
SHOWN = re.compile(r"(?s)<task_applications.*?</task_applications>")


def looked(messages: list[dict]) -> str:
  """The final answer for a real task, with the lists the first prompt held."""
  shown = SHOWN.search(str(messages[1].get("content")))
  return f"{LOOKED}\n\n{shown[0]}" if shown else LOOKED


def look_around(messages: list[dict]) -> tuple[str, list[tuple[str, dict]]]:
  """The plan for a real task: see what the harness shows of its applications."""
  turn = sum(m["role"] == "assistant" for m in messages)
  if turn == 0:
    return "", [("bash", {"command": LOOK}), ("mcp_find", {"query": "list"}),
                ("search_documents", {"query": "shall|must|hold"})]
  if turn == 1:
    text = "\n".join(str(m["content"]) for m in messages if m["role"] == "tool")
    names = list(dict.fromkeys(re.findall(r"\b\w+__\w*list_\w+", text)))
    # without knowing how a tool takes its arguments: one of the two works
    return "", [("mcp_call", {"tool": name, "arguments": args})
                for name in names[:4] for args in ({}, {"request": {}})]
  return looked(messages), []


def reply(req: dict) -> tuple[str, list[tuple[str, dict]]]:
  """Returns (text, [(tool, arguments)]) for one request."""
  messages = req["messages"]
  if "checking engineer" in str(messages[0].get("content")):
    return "No defects found.", []  # the auditor's conversation
  if "/app/files/loads.csv" not in str(messages[1:2]):
    if req.get("tool_choice") == "none":
      return looked(messages), []
    return look_around(messages)
  worked = any(m["role"] == "assistant" for m in messages)
  if worked or req.get("tool_choice") == "none":
    return DONE, []
  return "", [("bash", {"command": WORK})]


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
      made = sum(len(m.get("tool_calls") or []) for m in req["messages"])
      message["tool_calls"] = [
          {"index": n, "id": f"call_{made + n}", "type": "function",
           "function": {"name": name, "arguments": json.dumps(args)}}
          for n, (name, args) in enumerate(calls)]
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
