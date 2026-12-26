"""A scripted stand-in for Google's Gemini API, for the workflow's self-test.

With a Gemini model the harness speaks to the kit's proxy, and the proxy to
Google (ci/google_proxy.sh). In the self-test this server takes Google's place, so
the proxy, its settings and the keys are tested without a real key. The plan is
that of model.py. Like Gemini 3 it signs its tool calls, and refuses a
conversation in which a call comes back without its signature.

Usage: python3 tests/selftest/google.py 8079
"""

from __future__ import annotations

import http.server
import json
import sys

import model

KEY, SIGNATURE = "selftest", "c2VsZi10ZXN0"


def answer(body: dict) -> tuple[int, dict]:
  """Returns (HTTP status, reply) for one generateContent request."""
  parts = [p for c in body["contents"] for p in c["parts"]]
  calls = [p for p in parts if "functionCall" in p or "function_call" in p]
  signed = [p.get("thoughtSignature") or p.get("thought_signature") for p in calls]
  if any(s != SIGNATURE for s in signed):
    return 400, {"error": {"code": 400, "status": "INVALID_ARGUMENT", "message":
                           "Function call is missing a thought_signature"}}
  text = json.dumps(body)
  if "checking engineer" in text:
    said = [{"text": "No defects found."}]
  elif "/app/files/loads.csv" not in text:
    said = [{"text": "OK"}]  # the proxy's first question
  elif calls:
    said = [{"text": model.DONE}]
  else:
    said = [{"functionCall": {"name": "bash", "args": {"command": model.WORK}},
             "thoughtSignature": SIGNATURE}]
  return 200, {
      "candidates": [{"index": 0, "finishReason": "STOP", "content": {
          "role": "model", "parts": [{"text": "A thought.", "thought": True}, *said]}}],
      "usageMetadata": {"promptTokenCount": 1000, "candidatesTokenCount": 40,
                        "thoughtsTokenCount": 10, "totalTokenCount": 1050},
      "modelVersion": "selftest", "responseId": "selftest"}


class Handler(http.server.BaseHTTPRequestHandler):

  def do_POST(self) -> None:  # noqa: N802
    body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
    if self.headers.get("x-goog-api-key") != KEY:
      code, reply = 401, {"error": {"code": 401, "message": "wrong key"}}
    else:
      code, reply = answer(body)
    data = json.dumps(reply)
    streamed = code == 200 and ":streamGenerateContent" in self.path
    if streamed:
      data = f"data: {data}\r\n\r\n"
    self.send_response(code)
    self.send_header(
        "Content-Type", "text/event-stream" if streamed else "application/json")
    self.send_header("Content-Length", str(len(data.encode())))
    self.end_headers()
    self.wfile.write(data.encode())


if __name__ == "__main__":
  http.server.ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), Handler).serve_forever()
