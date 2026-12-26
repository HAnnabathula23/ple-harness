#!/usr/bin/env python3
"""Passes model calls on to open models that Baseten hosts, within its limits.

A new workspace there starts with a credit, without a payment method. Its terms
rule out training on what customers send, and these endpoints keep nothing of it
(docs.baseten.co/inference/model-apis/overview, "Data retention"), so the dev
tasks may go there. The harness and the kit see an ordinary OpenAI-compatible
server on this machine. For each call this relay

- puts in the key, which so never reaches a task's containers, and Baseten's own
  name for the model;
- waits while the model's tokens per minute are used up. A new workspace has
  100,000, cached ones included: about two calls of a long conversation. Jobs on
  other machines share them, so it goes by the numbers in Baseten's answers;
- tries again when Baseten is busy;
- names the conversation, so that Baseten finds its beginning in the cache;
- adds up what the calls cost, and refuses more once the work of this run has
  cost SPEND_LIMIT dollars. The judge's calls (<model>-judge) still pass.

Usage:
  python3 ci/hosted.py settings <model>   # the harness's switches for a dev run
  BASETEN_API_KEY=... MODEL_API_KEY=... \\
    python3 ci/hosted.py start <folder for server.log> "<model> ..." [port]

`settings` fails if the model is none of MODELS. `start` leaves the relay running
once every model has answered a first question. Callers present MODEL_API_KEY.
HOSTED_BASE points the relay elsewhere, for tests. Its log has one line per call,
with times, token counts and dollars only. Standard library only.
"""

from __future__ import annotations

import hashlib
import http.client
import http.server
import json
import os
import random
import re
import secrets
import select
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

BASE = os.environ.get("HOSTED_BASE", "https://inference.baseten.co/v1")
# Baseten's name for a model, and its price for a million tokens: read, read from
# the cache, written (baseten.co/pricing, December 26, 2026). All but the last see
# pictures.
MODELS = {
    "glm-5.4": ("zai-org/GLM-5.4", 1.40, 0.18, 4.40),
    "glm-5.2": ("zai-org/GLM-5.2", 1.40, 0.14, 4.40),
    "kimi-k3.1-pro": ("moonshotai/Kimi-K3.1-Pro", 2.00, 0.20, 10.00),
    "deepseek-v4.1-flash": ("deepseek-ai/DeepSeek-V4.1-Flash-1214", 0.25, 0.005, 1.00),
    "nemotron-3.5-super-vl": (
        "nvidia/NVIDIA-Nemotron-3.5-Super-VL-120B-A12B", 0.20, 0.04, 0.50),
    "gpt-oss-120b": ("openai/gpt-oss-120b", 0.10, 0.10, 0.50),
}
BLIND = ("gpt-oss-120b",)
# For a real task within GitHub's six hours. A minute's tokens hold one prompt of
# this size, and the budget keeps a task at about 4 dollars with GLM
SETTINGS = ("TIME_LIMIT_SEC=17000 COMPACT_AT_TOKENS=70000 MAX_OUTPUT_TOKENS=24000"
            " TOKEN_BUDGET=12000000")
JUDGE = "glm-5.4"  # grades the rubric tasks, whatever model works
# how hard a model thinks when the call does not say. Some of these models do not
# think at all by default
EFFORT = "high"
SPEND_LIMIT = float(os.environ.get("SPEND_LIMIT", "5"))
PATIENCE = float(os.environ.get("PATIENCE", "600"))  # seconds a call may wait and retry
AGAIN = (408, 409, 429, 500, 502, 503, 504, 529)
CALL_SEC = 1300  # Baseten ends a call after 1,200
PICTURE = re.compile(r'data:image/[^"]+')
PICTURE_TOKENS = 2500  # about one page
SALT = secrets.token_bytes(16)


class Allowance:
  """What is left of a model's tokens per minute, by Baseten's own count."""

  def __init__(self) -> None:
    self.lock = threading.Lock()
    self.limit = 0.0  # unknown before the first answer: until then nothing waits
    self.left = self.at = 0.0
    self.per_char = 0.3  # tokens, as counted in the last answer

  def told(self, headers: http.client.HTTPMessage) -> None:
    """Takes over the numbers of an answer. They come back evenly over a minute."""
    limit, left = (headers.get(f"x-ratelimit-{w}-tokens") or "" for w in ("limit", "remaining"))
    if limit.isdigit() and left.isdigit():
      with self.lock:
        if float(limit) != self.limit:
          print(f"the limit is {int(limit):,} tokens a minute", flush=True)
        self.limit, self.left, self.at = float(limit), float(left), time.monotonic()

  def tokens(self, text: str) -> float:
    pictures = len(PICTURE.findall(text))
    return len(PICTURE.sub("", text)) * self.per_char + pictures * PICTURE_TOKENS

  def wait(self, tokens: float) -> float:
    """Seconds until a call of so many tokens fits. If it fits now, takes them."""
    with self.lock:
      if not self.limit:
        return 0.0
      now = time.monotonic()
      self.left = min(self.limit, self.left + (now - self.at) * self.limit / 60)
      self.at = now
      short = min(tokens, self.limit * 0.95) - self.left
      if short > 0:
        return short * 60 / self.limit
      self.left -= tokens
      return 0.0


class Costs:
  """Dollars spent so far, on the work and on judging it."""

  def __init__(self) -> None:
    self.lock = threading.Lock()
    self.spent = {"work": 0.0, "judge": 0.0}
    self.calls = {"work": 0, "judge": 0}

  def add(self, kind: str, dollars: float) -> str:
    with self.lock:
      self.spent[kind] += dollars
      self.calls[kind] += 1
      return ", ".join(f"{k} ${self.spent[k]:.3f} ({self.calls[k]} calls)"
                       for k in self.spent if self.calls[k])


def conversation(call: dict) -> str:
  """An id that all calls of one conversation share, by how it begins."""
  start = json.dumps(call.get("messages", [])[:2], sort_keys=True)
  return str(uuid.UUID(bytes=hashlib.sha256(SALT + start.encode()).digest()[:16]))


def problem(message: str, code: str = "") -> bytes:
  return json.dumps({"error": {"message": message, "code": code or None}}).encode()


def connect() -> tuple[http.client.HTTPConnection, str]:
  url = urllib.parse.urlsplit(BASE)
  kind = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
  return kind(url.netloc, timeout=CALL_SEC), url.path


class Relay(http.server.BaseHTTPRequestHandler):
  protocol_version = "HTTP/1.1"
  allowances = {name: Allowance() for name in MODELS}
  costs = Costs()

  def do_GET(self) -> None:  # noqa: N802
    self.reply(200, json.dumps({"object": "list", "data": [
        {"id": name, "object": "model"} for name in MODELS]}).encode())

  def do_POST(self) -> None:  # noqa: N802
    body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
    if self.headers.get("Authorization") != f"Bearer {os.environ['MODEL_API_KEY']}":
      self.reply(401, problem("wrong key"))
      return
    call = json.loads(body)
    name = str(call.get("model"))
    model, kind = name.removesuffix("-judge"), "judge" if name.endswith("-judge") else "work"
    if model not in MODELS or not self.path.endswith("/chat/completions"):
      self.reply(404, problem(f"no model {name} at {self.path}"))
    elif kind == "work" and self.costs.spent[kind] >= SPEND_LIMIT:
      print(f"{name}: refused, the work has cost ${SPEND_LIMIT:.2f}", flush=True)
      self.reply(402, problem("this run may not cost more (SPEND_LIMIT)"))
    else:
      self.pass_on(model, kind, {"reasoning_effort": EFFORT, **call, "model": MODELS[model][0]})

  def pass_on(self, model: str, kind: str, call: dict) -> None:
    allowance, text = self.allowances[model], json.dumps(call)
    headers = {
        "Authorization": f"Bearer {os.environ['BASETEN_API_KEY']}",
        "Content-Type": "application/json",
        "x-session-affinity": conversation(call),
    }
    began, refused = time.monotonic(), 0
    while True:
      tokens = allowance.tokens(text)
      while (pause := allowance.wait(tokens)) > 0:
        if self.left():
          print(f"{model}: the caller left while it waited", flush=True)
          self.close_connection = True
          return
        time.sleep(min(pause, 5) + random.random() / 10)
      server, path = connect()
      sent = time.monotonic()
      try:
        server.request("POST", path + "/chat/completions", text.encode(), headers)
        answer = server.getresponse()
        allowance.told(answer.headers)
        if answer.status == 200:
          used = self.hand_over(answer)
          self.note(model, kind, sent - began, time.monotonic() - sent, used, text)
          return
        status, data = answer.status, answer.read()
        asked = answer.headers.get("Retry-After") or ""
      except (OSError, http.client.HTTPException) as e:
        status, data, asked = 502, problem(f"{type(e).__name__}: {e}"), ""
      finally:
        server.close()
      refused += 1
      if status == 429 and refused > 2 and tokens > allowance.limit * 0.95 > 0:
        # more than a whole minute's tokens: this never passes, so the harness
        # has to shorten the conversation, as when a model's context is full
        status, data = 400, problem(
            f"This model's maximum context length is {allowance.limit * 0.9:.0f} tokens."
            f" However, your messages resulted in {tokens:.0f} input tokens.",
            "context_length_exceeded")
      pause = float(asked) if asked.replace(".", "", 1).isdigit() else min(5 * 2 ** refused, 60)
      over = time.monotonic() + pause - began > PATIENCE
      print(f"{model}: HTTP {status} after {time.monotonic() - sent:.0f} s"
            + ("" if status not in AGAIN else ", given up" if over else f", again in {pause:.0f} s"),
            flush=True)
      if status not in AGAIN or over:
        self.reply(status, data)
        return
      time.sleep(pause)

  def hand_over(self, answer: http.client.HTTPResponse) -> dict:
    """Passes an answer on as it comes. Returns its token counts."""
    if "event-stream" not in (answer.getheader("Content-Type") or ""):
      data = answer.read()
      self.reply(200, data)
      return json.loads(data).get("usage") or {}
    used, ended = {}, False
    try:
      self.send_response(200)
      self.send_header("Content-Type", "text/event-stream")
      self.send_header("Transfer-Encoding", "chunked")
      self.end_headers()
      for line in answer:
        if b'"usage"' in line:
          try:
            used = json.loads(line.removeprefix(b"data:")).get("usage") or used
          except ValueError:
            pass
        ended = ended or line.startswith(b"data: [DONE]")
        self.wfile.write(b"%x\r\n%s\r\n" % (len(line), line))
        self.wfile.flush()
      if ended:
        self.wfile.write(b"0\r\n\r\n")
    except (OSError, http.client.HTTPException):
      ended = False  # one of the two sides has gone
    if not ended:  # without the last piece the caller sees that it is not whole
      self.close_connection = True
    return used

  def note(self, model: str, kind: str, waited: float, took: float, used: dict,
           text: str) -> None:
    """Prints what a call cost. If it broke off, its count is missing: an estimate."""
    allowance = self.allowances[model]
    if used and not PICTURE.search(text):
      allowance.per_char = (used.get("prompt_tokens") or 0) / len(text) or allowance.per_char
    read = used.get("prompt_tokens") or int(allowance.tokens(text))
    written = used.get("completion_tokens") or 0
    cached = (used.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
    _, fresh, again, out = MODELS[model]
    dollars = ((read - cached) * fresh + cached * again + written * out) / 1e6
    print(f"{model} ({kind}): waited {waited:.0f} s, took {took:.0f} s, tokens {read:,} in"
          f" ({cached:,} cached), {written:,} out, ${dollars:.4f}"
          f"{'' if used else ' at least: it broke off'}; so far {self.costs.add(kind, dollars)}",
          flush=True)

  def left(self) -> bool:
    """Whether the caller has closed the connection."""
    try:
      ready, _, _ = select.select([self.connection], [], [], 0)
      return bool(ready) and not self.connection.recv(1, socket.MSG_PEEK)
    except OSError:
      return True

  def reply(self, status: int, data: bytes) -> None:
    try:
      self.send_response(status)
      self.send_header("Content-Type", "application/json")
      self.send_header("Content-Length", str(len(data)))
      self.end_headers()
      self.wfile.write(data)
    except OSError:
      self.close_connection = True

  def log_message(self, *args: object) -> None:
    pass


def ask(port: str, name: str) -> str:
  """Asks a model a first question. Returns what is wrong, or ""."""
  body = {"model": name, "max_tokens": 2000, "reasoning_effort": "low",
          "messages": [{"role": "user", "content": "Say OK."}]}
  request = urllib.request.Request(
      f"http://127.0.0.1:{port}/v1/chat/completions", json.dumps(body).encode(),
      {"Authorization": f"Bearer {os.environ['MODEL_API_KEY']}"})
  try:
    with urllib.request.urlopen(request, timeout=CALL_SEC) as answer:
      return "" if json.load(answer).get("choices") else "an answer without content"
  except urllib.error.HTTPError as e:
    return f"HTTP {e.code}: {e.read().decode(errors='replace')[:400]}"
  except (OSError, ValueError) as e:
    return f"{type(e).__name__}: {e}"


def start(folder: str, names: list[str], port: str) -> None:
  """Starts the relay beside this process and tries every model through it."""
  os.makedirs(folder, exist_ok=True)
  path = os.path.join(folder, "server.log")
  with open(path, "w", encoding="utf-8") as log:
    subprocess.Popen([sys.executable, os.path.abspath(__file__), "serve", port],
                     stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                     start_new_session=True)
  for _ in range(100):
    try:
      socket.create_connection(("127.0.0.1", int(port)), 1).close()
      break
    except OSError:
      time.sleep(0.1)
  wrong = {name: ask(port, name) for name in dict.fromkeys([*names, f"{JUDGE}-judge"])}
  with open(path, encoding="utf-8") as log:
    print(log.read().strip())
  for name, what in wrong.items():
    if what:  # fails here, not in the middle of a task
      print(f"::error::{name} did not answer: {' '.join(what.split())}")
  sys.exit(any(wrong.values()))


def main() -> None:
  what, *rest = sys.argv[1:] or [""]
  if what == "settings":
    if rest[0] not in MODELS:
      sys.exit(1)
    print(f"{SETTINGS} VISION={int(rest[0] not in BLIND)}")
  elif what == "start":
    if not os.environ.get("BASETEN_API_KEY"):
      sys.exit("::error::this model needs the secret BASETEN_API_KEY")
    start(rest[0], rest[1].split(), rest[2] if len(rest) > 2 else "8080")
  elif what == "serve":
    # all addresses: the graders' containers reach it over Docker's bridge
    http.server.ThreadingHTTPServer(("0.0.0.0", int(rest[0])), Relay).serve_forever()
  else:
    sys.exit(__doc__)


if __name__ == "__main__":
  main()
