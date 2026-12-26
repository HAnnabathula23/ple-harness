#!/usr/bin/env python3
"""Passes the judge's calls on to the served model, and turns its thinking off.

The kit gives a judge 14 minutes per answer and 28 per grading. On four CPUs the
model reads the judge's prompt in 5 minutes, and thinking and writing took it 14 to
23 more, so no grading finished. With `reasoning_effort: none` it only writes.
An answer that still takes too long is given up in time, so that the judge's
second try does not have to wait for it; it finds the prompt already read.

Usage: python3 ci/judge.py <port> <host:port of the model server>
Prints one line per call, with times and token counts only. Standard library only.
"""

from __future__ import annotations

import http.client
import http.server
import json
import sys
import time

LIMIT = 830  # seconds; the judge waits 840


class Relay(http.server.BaseHTTPRequestHandler):
  upstream = ""

  def do_GET(self) -> None:
    self.pass_on()

  def do_POST(self) -> None:
    self.pass_on()

  def pass_on(self) -> None:
    began = time.time()
    body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
    if self.path.endswith("/chat/completions"):
      body = json.dumps({**json.loads(body), "reasoning_effort": "none"}).encode()
    headers = {k: v for k, v in self.headers.items()
               if k.lower() in ("authorization", "content-type", "accept")}
    server = http.client.HTTPConnection(self.upstream, timeout=LIMIT)
    try:
      server.request(self.command, self.path, body or None, headers)
      answer = server.getresponse()
      status, kind, data = answer.status, answer.getheader("Content-Type"), answer.read()
    except OSError as e:  # a timeout too: closing the connection frees the model
      status, kind = 504, "application/json"
      data = json.dumps({"error": {"message": f"{type(e).__name__}: {e}"}}).encode()
    finally:
      server.close()
    if self.command == "POST":
      try:
        used = json.loads(data).get("usage")
      except (ValueError, AttributeError):
        used = None
      print(f"{status} after {time.time() - began:.0f} s, tokens: {used}", flush=True)
    try:
      self.send_response(status)
      self.send_header("Content-Type", kind or "application/json")
      self.send_header("Content-Length", str(len(data)))
      self.end_headers()
      self.wfile.write(data)
    except OSError:
      print("the judge had left", flush=True)

  def log_message(self, *args: object) -> None:
    pass


if __name__ == "__main__":
  Relay.upstream = sys.argv[2]
  # all addresses: the graders' containers reach it over Docker's bridge
  http.server.ThreadingHTTPServer(("0.0.0.0", int(sys.argv[1])), Relay).serve_forever()
