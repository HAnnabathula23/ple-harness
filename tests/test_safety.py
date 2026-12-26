"""Tests that nothing unexpected ends a task early or loses its work.

Run: python tests/test_safety.py (or python -m pytest tests).
"""

import asyncio
import base64
import json
import os
import re
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import checks  # noqa: E402
import harness  # noqa: E402
import taskbridge  # noqa: E402


class Session:
  """Stands in for the evaluator's session, with a real shell in a folder."""

  mcp_servers, final_message, limits = [], "", {}

  def __init__(self, folder: str, instruction: str = "Write output/a.json."):
    self.workdir, self.instruction, self.logs = folder, instruction, []
    self.before = ""  # shell code put before every command

  def time_left(self):
    return None

  async def log(self, text):
    self.logs.append(text)

  async def usage(self, *args):
    pass

  async def exec(self, command, timeout=120):
    done = subprocess.run(
        ["bash", "-c", self.before + command], cwd=self.workdir, text=True,
        capture_output=True, timeout=timeout, check=False)
    return {"exit_code": done.returncode, "output": done.stdout + done.stderr}

  async def read_result(self, path):
    try:
      with open(path, "rb") as f:
        data = f.read()
    except OSError as exc:
      return {"ok": False, "error": str(exc)}
    return {"ok": True, "size": len(data), "truncated": False,
            "content_b64": base64.b64encode(data).decode()}


def in_folder(test):
  """Runs an async test in a folder of its own, with the harness's in it."""
  def run():
    names = ("KEEP_DIR", "AUDIT_KEEP", "AUDIT_DIR", "AUDIT_KEEP_BYTES")
    old = {n: getattr(harness, n) for n in names}
    with tempfile.TemporaryDirectory() as d:
      d = os.path.realpath(d)
      for n in names[:3]:
        setattr(harness, n, f"{d}/{n.lower()}")
      try:
        asyncio.run(test(d))
      finally:
        for n, value in old.items():
          setattr(harness, n, value)
  run.__name__ = test.__name__
  return run


def write(path: str, text: str) -> str:
  os.makedirs(os.path.dirname(path), exist_ok=True)
  with open(path, "w", encoding="utf-8") as f:
    f.write(text)
  return path


def read(path: str) -> str:
  with open(path, encoding="utf-8") as f:
    return f.read()


def reply(text: str = "", *calls) -> harness.Reply:
  r = harness.Reply()
  r.text, r.finish = text, "stop"
  for n, (name, args) in enumerate(calls):
    r.calls[n] = {"id": f"c{n}", "name": name, "arguments": json.dumps(args),
                  "extra": {}, "function_extra": {}}
  return r


def broken(agent, name: str, error: type[Exception] = KeyError) -> None:
  """Makes one of the agent's methods raise."""
  async def fail(*_args, **_kwargs):
    raise error(name)
  fail.__name__ = name
  setattr(agent, name, fail)


@in_folder
async def test_unexpected_errors(d):
  session = Session(d)
  agent = harness.Agent(session)
  answers = [reply("", ("bash", {"command": "true"})), reply("All done.")]

  async def complete(**_):
    return answers.pop(0)

  agent.complete = complete
  agent.compact_at = lambda: 0  # so that it trims after the first turn
  steps = ("connect_mcp", "probe", "sweep", "mark_start", "pace", "compact",
           "verify_prompt", "gate", "restore")
  for name in steps:
    broken(agent, name)
  broken(agent, "bash", OSError)
  assert await agent.run() == "All done."
  for name in steps:
    assert any(line.startswith(f"{name} failed: ") for line in session.logs), (
        name, session.logs)
  results = [m["content"] for m in agent.messages if m["role"] == "tool"]
  assert results == ["error: OSError: bash"], results


@in_folder
async def test_cancelled_task_stops(d):
  for step in ("probe", "bash", "gate"):
    agent = harness.Agent(Session(d))
    answers = [reply("", ("bash", {"command": "true"})), reply("Done.")]

    async def complete(answers=answers, **_):
      return answers.pop(0)

    agent.complete = complete
    broken(agent, "verify_prompt")
    broken(agent, step, taskbridge.Cancelled)
    try:
      await agent.run()
    except taskbridge.Cancelled:
      continue
    raise AssertionError(f"cancelled in {step}, but the agent went on")


@in_folder
async def test_long_document_is_read_whole(d):
  path = write(f"{d}/files/a.txt", "".join(f"{n:06d} " for n in range(12000)))
  agent = harness.Agent(Session(d))
  got, offset = "", 0
  while True:
    part = await agent.run_tool(
        "read_document", {"path": path, "offset": offset})
    got += part
    more = re.search(r"call again with offset=(\d+)", part)
    if not more:
      break
    offset = int(more.group(1))
  got = re.sub(r"\n\[\.\.\. \d+ more characters: [^\]]*\]", "", got)
  assert got == read(path), "a page of a long document lost characters"


@in_folder
async def test_endless_search_is_stopped(d):
  agent = harness.Agent(Session(d))
  agent.index = checks.DocIndex()
  agent.index.add("/a.csv", "part no. " + "0" * 60 + "\nbeam depth 310 mm")
  old, checks.SEARCH_SEC = checks.SEARCH_SEC, 0.5
  try:
    started = time.monotonic()
    said = await agent.run_tool("search_documents", {"query": r"(\d+\.?)+mm"})
    assert "took too long" in said and said.startswith("error"), said
    assert time.monotonic() - started < 5
    said = await agent.run_tool("search_documents", {"query": r"depth \d+"})
    assert said == "/a.csv: beam depth 310 mm", said
    await asyncio.sleep(0.6)  # no alarm is left over
  finally:
    checks.SEARCH_SEC = old


@in_folder
async def test_audit_copies(d):
  session = Session(d)
  agent = harness.Agent(session)
  files = [write(f"{d}/output/sub/a.json", "{}"), write(f"{d}/b.txt", "bb")]
  keep = harness.AUDIT_KEEP
  assert await agent.guarded(files, True) and os.path.isdir(keep)
  # the auditor removes a whole folder
  await session.exec(f"rm -rf {d}/output; echo x > {d}/b.txt")
  assert await agent.guarded(files, False)
  assert (read(files[0]), read(files[1])) == ("{}", "bb")
  assert not os.path.exists(keep)
  # no shell for it when the copies are too large, or the disk is full
  harness.AUDIT_KEEP_BYTES = 3
  assert not await agent.guarded(files, True) and not os.path.exists(keep)
  harness.AUDIT_KEEP_BYTES = 10**6
  session.before = 'cp() { echo half > "${@: -1}"; return 1; }; '
  assert not await agent.guarded(files, True) and not os.path.exists(keep)
  # and then nothing is put back
  assert await agent.guarded(files, False)
  assert (read(files[0]), read(files[1])) == ("{}", "bb")


@in_folder
async def test_good_copies(d):
  session = Session(d, "One script at `output/run.py` writes output/a.json.")
  agent = harness.Agent(session)
  path = write(f"{d}/output/a.json", '{"v": 1}')
  assert agent.wanted(path) and not agent.wanted(f"{d}/output/b.json")
  await agent.check_outputs([path])
  # the disk fills up while the next version is copied: the first copy stays
  write(path, '{"v": 2}')
  session.before = 'cp() { echo half > "${@: -1}"; return 1; }; '
  await agent.check_outputs([path])
  session.before = ""
  await session.exec(f"rm -rf {d}/output")
  await agent.restore()
  assert read(path) == '{"v": 1}'


@in_folder
async def test_auditor_always_answers(d):
  agent = harness.Agent(Session(d))
  asked = []

  def model(*steps):
    steps = list(steps)

    async def stream(messages, tool_choice, reserve, head=None, tools=None):
      del reserve, head, tools
      asked.append((tool_choice, json.loads(json.dumps(messages))))
      step = steps.pop(0)
      if isinstance(step, Exception):
        raise step
      return step

    agent.stream = stream

  first = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]
  # its context runs over: it answers from the start of each result
  model(reply("", ("bash", {"command": "seq 9000"})),
        harness.StreamBadRequest("the request exceeds the context size"),
        reply("1. The memo is missing."))
  assert await agent.audit(list(first), True) == "1. The memo is missing."
  choice, messages = asked[-1]
  results = [m["content"] for m in messages if m["role"] == "tool"]
  assert choice == "none" and len(results) == 1 and len(results[0]) < 1400
  assert messages[-1]["content"].startswith("Answer now")
  # its whole output goes to hidden reasoning: it is asked once more
  asked.clear()
  model(reply(""), reply("No defects found."))
  assert await agent.audit(list(first), True) == "No defects found."
  assert [choice for choice, _ in asked] == ["auto", "none"]
  # the endpoint never takes the prompt: no findings, and no endless loop
  model(*[harness.StreamBadRequest("context size exceeded")] * 9)
  waits, harness.RETRY_WAITS = harness.RETRY_WAITS, (0, 0, 0, 0, 0)
  try:
    assert await agent.audit(list(first), True) == ""
  finally:
    harness.RETRY_WAITS = waits


if __name__ == "__main__":
  for key, fn in list(globals().items()):
    if key.startswith("test_"):
      fn()
      print("ok", key)
