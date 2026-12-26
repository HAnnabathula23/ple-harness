"""Plays the evaluator for serve.py on this machine, without Docker.

A Box is a folder that stands in for a task's container. Commands run in it
through bubblewrap (Linux) or sandbox-exec (macOS), with no network and no
writes outside the folder. With bubblewrap and an /app folder to mount on, they
see its app and tmp folders as the real /app and /tmp; elsewhere these two paths
are rewritten in every command and script.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from typing import Any, Callable

import websockets

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MAP = re.compile(r"(?<![\w./-])/(app|tmp)(?=/|\b)")
KEYS = ("MODEL_API_KEY", "LIVE_API_KEY", "PROXY_KEY", "OPENAI_API_KEY",
        "RESULTS_PASSPHRASE")
MOST_BYTES, AT_ONCE = 100_000, 8
# a script that wants more memory than a small task container has fails, and is the
# first to go if the machine runs out: GitHub gives up on a runner that does
GUARD = ("echo 1000 > /proc/self/oom_score_adj; ulimit -v 4000000;"
         ' exec nice -n 5 "$@"')


def free_port() -> int:
  with socket.socket() as s:
    s.bind(("127.0.0.1", 0))
    return s.getsockname()[1]


class Box:
  """A sandbox folder with the app, tmp and home folders of a container."""

  def __init__(self) -> None:
    self.root = os.path.realpath(tempfile.mkdtemp(prefix="ple-mock-"))
    for name in ("app/files", "app/output", "tmp", "home"):
      os.makedirs(f"{self.root}/{name}")
    self.wrapper = next(
        (w for w in ("sandbox-exec", "bwrap") if shutil.which(w)), "")
    # mounted as the real folders: nothing has to be rewritten
    self.mounted = self.wrapper == "bwrap" and os.path.isdir("/app")
    home, temp = ("/tmp/home", "/tmp") if self.mounted else (
        self.root + "/home", self.root + "/tmp")
    os.makedirs(self.root + "/tmp/home", exist_ok=True)
    self.env = {
        # XDG_CONFIG_HOME would send LibreOffice to a folder it cannot write to
        **{k: v for k, v in os.environ.items()
           if k not in KEYS and not k.startswith("XDG_")},
        "HOME": home, "TMPDIR": temp, "MPLCONFIGDIR": temp,
        "PYTHONDONTWRITEBYTECODE": "1",
        "PATH": os.path.dirname(sys.executable) + os.pathsep + os.environ["PATH"]}

  def local(self, path: str) -> str:
    """Maps a container path into the sandbox; never resolves outside it."""
    return self.root + os.path.normpath(os.path.join("/app", path))

  def into(self, text: str) -> str:
    """Points the /app and /tmp paths of a command or script into the sandbox."""
    return text if self.mounted else MAP.sub(lambda m: self.root + m.group(0), text)

  def wrapped(self, command: str) -> list[str]:
    """The command, unable to write outside the sandbox or to use the network."""
    if self.wrapper == "sandbox-exec":
      profile = ("(version 1)(allow default)(deny network*)(deny file-write*)"
                 f'(allow file-write* (subpath "{self.root}") (subpath "/dev"))')
      return ["sandbox-exec", "-p", profile, "bash", "-c", command]
    if self.wrapper == "bwrap":
      places = (["--bind", f"{self.root}/app", "/app", "--bind", f"{self.root}/tmp",
                 "/tmp", "--chdir", "/app"] if self.mounted
                else ["--bind", self.root, self.root])
      return ["bash", "-c", GUARD, "guard", "bwrap", "--ro-bind", "/", "/", *places,
              "--dev", "/dev", "--proc", "/proc", "--unshare-net", "--unshare-pid",
              "--die-with-parent", "bash", "-c", command]
    return ["bash", "-c", command]

  # --- one request each ------------------------------------------------------------

  def exec(self, msg: dict[str, Any]) -> dict[str, Any]:
    try:
      p = subprocess.run(
          self.wrapped(self.into(msg["command"])), cwd=self.local("/app"),
          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
          env=self.env, timeout=msg.get("timeout_sec") or 120, check=False)
      code, data, late = p.returncode, p.stdout, False
    except subprocess.TimeoutExpired as exc:
      code, data, late = 124, exc.stdout or b"", True
    text = data.decode("utf-8", "replace").replace(self.root, "")
    return {"exit_code": code, "output": text[:MOST_BYTES],
            "truncated": len(text) > MOST_BYTES, "timed_out": late}

  def read_file(self, msg: dict[str, Any]) -> dict[str, Any]:
    try:
      with open(self.local(msg["path"]), "rb") as f:
        data = f.read()
    except OSError as exc:
      return {"ok": False, "error": str(exc).replace(self.root, "")}
    if msg["path"].endswith((".py", ".sh")):
      data = data.replace(self.root.encode(), b"")
    return {"ok": True, "size": len(data), "truncated": False,
            "content_b64": base64.b64encode(data).decode()}

  def write_file(self, msg: dict[str, Any]) -> dict[str, Any]:
    path, data = self.local(msg["path"]), base64.b64decode(msg["content_b64"])
    if path.endswith((".py", ".sh")):
      data = self.into(data.decode("utf-8", "surrogateescape")).encode(
          "utf-8", "surrogateescape")
    try:
      os.makedirs(os.path.dirname(path), exist_ok=True)
      with open(path, "ab" if msg.get("append") else "wb") as f:
        f.write(data)
    except OSError as exc:
      return {"ok": False, "error": str(exc).replace(self.root, "")}
    return {"ok": True, "size": os.path.getsize(path)}

  def http(self, msg: dict[str, Any]) -> dict[str, Any]:
    ask = urllib.request.Request(
        msg["url"], base64.b64decode(msg.get("body_b64") or "") or None,
        msg.get("headers") or {}, method=msg.get("method") or "POST")
    try:
      answer = urllib.request.urlopen(ask, timeout=msg.get("timeout_sec") or 120)
    except urllib.error.HTTPError as exc:
      answer = exc
    except OSError as exc:
      return {"ok": False, "error": str(exc)}
    with answer:
      return {"ok": True, "status": answer.status, "truncated": False,
              "headers": dict(answer.headers.items()),
              "body_b64": base64.b64encode(answer.read()).decode()}

  # --- a whole task ----------------------------------------------------------------

  async def play(self, port: int, instruction: str, limit: int,
                 servers: list[dict[str, Any]],
                 seen: Callable[[str, Any, float], None]) -> dict[str, Any]:
    log, usage, slots, running = [], [], asyncio.Semaphore(AT_ONCE), set()
    async with websockets.connect(
        f"ws://127.0.0.1:{port}", max_size=2**25, ping_timeout=None) as ws:

      async def serve(msg: dict[str, Any]) -> None:
        kind, began = msg["type"], time.time()
        async with slots:
          answer = await asyncio.to_thread(getattr(self, kind), msg)
        seen(kind, {"asked": msg, "answer": answer}, time.time() - began)
        await ws.send(json.dumps({"type": "result", "id": msg["id"], **answer}))

      await ws.send(json.dumps({
          "type": "task", "protocol": 1, "session": "mock",
          "instruction": instruction, "workdir": "/app",
          "limits": {"agent_timeout_sec": limit, "exec_timeout_sec": 600,
                     "max_output_bytes": MOST_BYTES, "max_write_bytes": 10_000_000},
          "mcp_servers": servers}))
      async for frame in ws:
        msg = json.loads(frame)
        kind = msg.get("type")
        if kind == "log":
          log.append(msg["text"])
          seen("log", msg["text"], 0)
        elif kind == "usage":
          usage.append(msg)
        elif kind in ("done", "error"):
          return {"end": msg, "log": log, "usage": usage}
        elif kind in ("exec", "read_file", "write_file", "http"):
          job = asyncio.create_task(serve(msg))
          running.add(job)
          job.add_done_callback(running.discard)
        else:
          await ws.send(json.dumps({"type": "result", "id": msg["id"], "ok": False,
                                    "error": f"unsupported request {kind}"}))
    return {"end": None, "log": log, "usage": usage}

  def run(self, env: dict[str, str], instruction: str, limit: int,
          servers: list[dict[str, Any]] | None = None,
          seen: Callable[[str, Any, float], None] = lambda *_: None,
          errors: Any = None) -> dict[str, Any]:
    """Starts the harness, has it do one task, and stops it.

    `seen` is told of every request and log line; `errors` is a file for what the
    harness prints.
    """
    port = free_port()
    harness = subprocess.Popen([sys.executable, os.path.join(ROOT, "serve.py")],
                               env={**env, "PORT": str(port)}, cwd=ROOT,
                               stdout=errors, stderr=errors)
    try:
      for _ in range(100):
        try:
          socket.create_connection(("127.0.0.1", port), 0.2).close()
          break
        except OSError:
          time.sleep(0.1)
      return asyncio.run(self.play(port, instruction, limit, servers or [], seen))
    finally:
      harness.terminate()

  def remove(self) -> None:
    shutil.rmtree(self.root, ignore_errors=True)
