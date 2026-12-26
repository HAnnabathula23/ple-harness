#!/usr/bin/env python3
"""Passes the judge's calls on to the served model, by default without thinking.

The kit gives a judge 14 minutes per answer and 28 per grading, and tries again
when that is over. On four CPUs the model reads a judge's prompt in about 5 minutes
and writes the answer in 5 to 10 more; the judge asks two questions at a time, and
the model answers one after the other. So nearly every answer was cut off half
written, and each new try began at the start: no grading finished.

With `reasoning_effort: none` the model only writes. (With `low` it thinks first, for
up to the server's limit: slower, for a judge that should check more.) And an answer that is not there
in time is not cut off here: the model finishes it, and the judge gets it when it
asks the same question again. Each answer is given out once, so that a judge who
asks something twice at the same time gets two.

Usage: python3 ci/judge.py <port> <host:port of the model server> [none|low]
Prints one line per call, with times and token counts only. Standard library only.
"""

from __future__ import annotations

import http.client
import http.server
import json
import select
import socket
import sys
import threading
import time

LIMIT = 830.0  # seconds; the judge waits 840
LONGEST = 5400.0  # for one answer, with those before it


class Answer:
  """The model's answer to one call, which may outlast it."""

  def __init__(self) -> None:
    self.done = threading.Event()
    self.wanted = True  # someone waits for it
    self.status, self.kind, self.data = 0, "application/json", b""

  def fetch(self, upstream: str, path: str, body: bytes, headers: dict[str, str]) -> None:
    began = time.time()
    server = http.client.HTTPConnection(upstream, timeout=LONGEST)
    try:
      server.request("POST", path, body, headers)
      answer = server.getresponse()
      self.status, self.data = answer.status, answer.read()
      self.kind = answer.getheader("Content-Type") or self.kind
    except (OSError, http.client.HTTPException) as e:
      self.status = 502
      self.data = json.dumps({"error": {"message": f"{type(e).__name__}: {e}"}}).encode()
    finally:
      server.close()
      self.done.set()
    try:
      used = json.loads(self.data).get("usage") or {}
    except (ValueError, AttributeError):
      used = {}
    print(f"answer {self.status} after {time.time() - began:.0f} s, tokens:"
          f" {used.get('prompt_tokens')} in, {used.get('completion_tokens')} out", flush=True)


class Relay(http.server.BaseHTTPRequestHandler):
  upstream, effort = "", "none"
  lock = threading.Lock()
  answers: dict[bytes, list[Answer]] = {}  # by question, those not given out yet

  def do_GET(self) -> None:
    server = http.client.HTTPConnection(self.upstream, timeout=60)
    try:
      server.request("GET", self.path)
      answer = server.getresponse()
      self.reply(answer.status, answer.getheader("Content-Type"), answer.read())
    except (OSError, http.client.HTTPException) as e:
      self.reply(502, "text/plain", str(e).encode())
    finally:
      server.close()

  def do_POST(self) -> None:
    began = time.time()
    body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
    if self.path.endswith("/chat/completions"):
      body = json.dumps({**json.loads(body), "reasoning_effort": self.effort}).encode()
    headers = {k: v for k, v in self.headers.items()
               if k.lower() in ("authorization", "content-type", "accept")}
    with self.lock:
      waiting = self.answers.setdefault(body, [])
      answer = next((a for a in waiting if not a.wanted), None)
      again = answer is not None
      if answer is None:
        answer = Answer()
        waiting.append(answer)
        threading.Thread(
            target=answer.fetch, args=(self.upstream, self.path, body, headers),
            daemon=True).start()
      answer.wanted = True
    while not answer.done.wait(min(2.0, LIMIT)):
      if time.time() - began > LIMIT or self.left():
        break
    there = answer.done.is_set() and not self.left()
    with self.lock:
      answer.wanted = False
      if there:
        waiting.remove(answer)
    print(f"{'asked again' if again else 'asked'}: {'answered' if there else 'not yet'}"
          f" after {time.time() - began:.0f} s", flush=True)
    if there:
      given = self.reply(answer.status, answer.kind, answer.data)
      if not given and answer.status == 200:
        with self.lock:
          waiting.append(answer)  # for the next time it is asked
    else:
      self.reply(504, "application/json", json.dumps(
          {"error": {"message": "the model is still writing"}}).encode())

  def left(self) -> bool:
    """Whether the judge has closed the connection."""
    try:
      ready, _, _ = select.select([self.connection], [], [], 0)
      return bool(ready) and not self.connection.recv(1, socket.MSG_PEEK)
    except OSError:
      return True

  def reply(self, status: int, kind: str | None, data: bytes) -> bool:
    try:
      self.send_response(status)
      self.send_header("Content-Type", kind or "application/json")
      self.send_header("Content-Length", str(len(data)))
      self.end_headers()
      self.wfile.write(data)
      return True
    except OSError:
      print("the judge had left", flush=True)
      return False

  def log_message(self, *args: object) -> None:
    pass


if __name__ == "__main__":
  Relay.upstream = sys.argv[2]
  Relay.effort = sys.argv[3] if len(sys.argv) > 3 else "none"
  # all addresses: the graders' containers reach it over Docker's bridge
  http.server.ThreadingHTTPServer(("0.0.0.0", int(sys.argv[1])), Relay).serve_forever()
