"""Tests that nothing unexpected ends a task early or loses its work.

Run: python tests/test_safety.py (or python -m pytest tests).
"""

import asyncio
import base64
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import checks  # noqa: E402
import engtools  # noqa: E402
import harness  # noqa: E402
import pptx  # noqa: E402
import reader  # noqa: E402
import taskbridge  # noqa: E402
from PIL import Image  # noqa: E402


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
    # test files that run at the same time must not share the marker of the start
    command = command.replace("/tmp/.harness_t", f"/tmp/.harness_{os.getpid()}_t")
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

  async def read_file(self, path):
    with open(path, "rb") as f:
      return f.read()

  async def write_file(self, path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
      return f.write(data)


async def closing(test):
  try:
    await test
  finally:
    await harness.READER.close()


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
        asyncio.run(closing(test(d)))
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
async def test_missing_archive_is_packed(d):
  """Files that were never zipped are not lost, and a zip is never replaced."""
  task = "Write output/submission.zip with loads.csv and calc/check.md in it."
  write = ("mkdir -p output/pack/calc; echo 1 > output/pack/loads.csv;"
           " echo ok > output/pack/calc/check.md")
  agent = harness.Agent(Session(d, task))
  scripted(agent, [reply("", ("bash", {"command": write}))] + [reply("Done.")] * 4)
  assert await agent.run() == "Done."
  with zipfile.ZipFile(f"{d}/output/submission.zip") as made:
    assert sorted(made.namelist()) == ["calc/check.md", "loads.csv"], made.namelist()
  assert any(line.startswith("packed 2 file(s)") for line in agent.session.logs)
  with open(f"{d}/output/submission.zip", "wb") as f:
    f.write(b"the agent's own")
  await agent.pack()
  with open(f"{d}/output/submission.zip", "rb") as f:
    assert f.read() == b"the agent's own"
  # nothing was written beside it: no empty archive
  os.makedirs(f"{d}/two")
  agent = harness.Agent(Session(f"{d}/two", task))
  scripted(agent, [reply("", ("bash", {"command": "ls"}))] + [reply("Done.")] * 4)
  assert await agent.run() == "Done." and not os.path.exists(f"{d}/two/output")


@in_folder
async def test_auditor_sees_pictures(d):
  from PIL import Image  # pylint: disable=g-import-not-at-top
  Image.new("RGB", (40, 30), "white").save(f"{d}/plan.png")
  agent = harness.Agent(Session(d))
  agent.tools = [*agent.tools, harness.VIEW_TOOL]
  asked = []
  steps = [reply("", ("view_pages", {"path": f"{d}/plan.png"})),
           harness.StreamBadRequest("image input is not supported"),
           reply("1. The door is on the other side.")]

  async def stream(messages, tool_choice, reserve, head=None, tools=None,
                   brief=False):
    del tool_choice, reserve, head, brief
    asked.append((sum(harness.image_parts(m["content"]) for m in messages),
                  {t["function"]["name"] for t in tools}))
    step = steps.pop(0)
    if isinstance(step, Exception):
      raise step
    return step

  agent.stream = stream
  kept, harness.VISION = harness.VISION, True
  try:
    said = await agent.audit([{"role": "system", "content": "s"},
                              {"role": "user", "content": "u"}])
  finally:
    harness.VISION = kept
  assert said == "1. The door is on the other side."
  assert [n for n, _ in asked] == [0, 1, 0], asked
  assert ["view_pages" in t for _, t in asked] == [True, True, False]
  assert not agent.pending_images
  # it is told where a text was cut
  with open(f"{d}/long.txt", "w") as f:
    f.write("x" * 15_100)
  names = [f"{d}/{n}.txt" for n in range(15)]
  for name in names:
    with open(name, "w") as f:
      f.write("short")
  text = await agent.texts([f"{d}/long.txt", *names])
  assert "[the file goes on: 100 more characters" in text
  assert "[4 more files, not shown here: " in text


@in_folder
async def test_auditor_always_answers(d):
  agent = harness.Agent(Session(d))
  asked, thought = [], []

  def model(*steps):
    steps = list(steps)

    async def stream(messages, tool_choice, reserve, head=None, tools=None,
                     brief=False):
      del reserve, head, tools
      thought.append(brief)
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
  thought.clear()
  assert await agent.audit(list(first), True) == "No defects found."
  assert [choice for choice, _ in asked] == ["auto", "none"]
  assert thought == [False, True]
  # an answer that the output limit cut off is no list of findings yet
  asked.clear()
  thought.clear()
  half = reply("I will check the loads and")
  half.finish = "length"
  model(half, reply("", ("bash", {"command": "echo 60"})), reply("1. 60 A."))
  assert await agent.audit(list(first), True) == "1. 60 A."
  assert thought == [False, True, False]
  said, more = asked[1][1][-2:]
  assert said["content"] == "I will check the loads and" and more[
      "content"].startswith("Your last reply was cut off"), more
  asked.clear()
  model(reply("", ("bash", {"command": "echo 60"})), half, reply("1. 60 A."))
  assert await agent.audit(list(first), True, 1) == "1. 60 A."
  assert [choice for choice, _ in asked] == ["auto", "none", "none"]
  now = [m["content"] for m in asked[-1][1] if "Answer now" in str(m["content"])]
  assert len(now) == 1 and now[0].startswith("Your last reply was cut off"), now
  # the same at its last turn, and with results of its own first: both answers
  # are asked for once more, and the last message asks for it only once
  asked.clear()
  model(reply(""), reply("50 A."), reply(""), reply("1. The breaker is 60 A."))
  said = await agent.audit(list(first), True, 4, "Compare.")
  assert said == "1. The breaker is 60 A.", said
  assert [choice for choice, _ in asked] == ["auto", "none", "none", "none"]
  ends = [m["content"] for m in asked[-1][1] if m["role"] == "user"]
  assert [e[:16] for e in ends] == [
      "u", "Answer now with ", "Compare.", "Answer now with "], ends
  # the endpoint never takes the prompt: no findings, and no endless loop
  model(*[harness.StreamBadRequest("context size exceeded")] * 9)
  waits, harness.RETRY_WAITS = harness.RETRY_WAITS, (0, 0, 0, 0, 0)
  try:
    assert await agent.audit(list(first), True) == ""
  finally:
    harness.RETRY_WAITS = waits


def scripted(agent, steps: list, up: bool = False) -> list:
  """Makes the agent's model calls take `steps`; returns what each was sent.

  `up` is whether the endpoint answers a short question meanwhile.
  """
  sent = []

  async def stream(messages, tool_choice, reserve, head=None, tools=None,
                   brief=False):
    del tool_choice, reserve, head, tools, brief
    if messages and messages[0]["content"] == "Reply with the word ready.":
      if up:
        return reply("ready")
      raise harness.StreamCut("overloaded")
    sent.append(json.loads(json.dumps(messages)))
    step = steps.pop(0)
    if isinstance(step, Exception):
      raise step
    return step

  agent.stream = stream
  agent.verified = harness.VERIFY_ROUNDS  # the check round has its own tests
  return sent


@in_folder
async def test_refused_conversation_goes_on(d):
  session = Session(d)
  agent = harness.Agent(session)
  agent.note("add", "- governing load: 4.2 kPa")
  refused = harness.StreamBadRequest("invalid function response turn")
  sent = scripted(agent, [
      reply("", ("bash", {"command": "sleep 1; mkdir -p output;"
                                     " echo '{}' > output/a.json; echo wrote"})),
      refused,
      reply("Going on.", ("bash", {"command": "ls output"})),
      refused,
      reply("Done: output/a.json."),
  ])
  assert await agent.run() == "Done: output/a.json."
  assert agent.restarts == 2 and [len(m) for m in sent] == [2, 4, 3, 5, 3]
  first, second = sent[2][2]["content"], sent[4][2]["content"]
  for text in (first, second):
    assert f"{d}/output/a.json" in text and "4.2 kPa" in text, text
  assert "[called bash with" in first and "wrote" in first, first
  assert "called bash" not in second
  # a third refusal, or one before any answer, is an error for the evaluator
  scripted(agent, [refused])
  for turns, restarts in ((1, 2), (0, 0)):
    agent.turns, agent.restarts = turns, restarts
    scripted(agent, [refused])
    try:
      await agent.loop()
    except harness.StreamBadRequest:
      continue
    raise AssertionError("the refusal was hidden")


@in_folder
async def test_first_version_is_forced(d):
  """A model that only looks around is given nothing but its notes to go on."""
  session = Session(d)
  session.left = 1000
  session.time_left = lambda: session.left
  agent = harness.Agent(session)
  look = ("bash", {"command": "sleep 1; echo looking"})
  sent = scripted(agent, [
      reply("", look), reply("", look), reply("", look), reply("", look),
      reply("The load is 4.2 kPa. Next: output/a.json."),
      reply("", ("bash", {"command": "mkdir output; echo 4.2 > output/a.json"})),
      reply("Done: output/a.json."),
  ])
  stream = agent.stream

  async def timed(*args, **kwargs):  # every model call takes a tenth of the time
    session.left -= 100
    return await stream(*args, **kwargs)

  agent.stream = timed
  agent.verified, rounds = 0, harness.VERIFY_ROUNDS
  harness.VERIFY_ROUNDS = 0
  try:
    assert await agent.run() == "Done: output/a.json."
  finally:
    harness.VERIFY_ROUNDS = rounds
  # the third turn brings a reminder, the fourth the request for notes
  assert [len(m) for m in sent] == [2, 4, 6, 9, 12, 3, 6], [len(m) for m in sent]
  assert "output/a.json" in sent[3][-1]["content"]
  assert "The investigation ends here" in sent[4][-1]["content"]
  order = sent[5][-1]["content"]
  assert "4.2 kPa" in order and "Write the first version now" in order, order
  assert "looking" not in json.dumps(sent[5]), sent[5]
  assert "A first version exists now" in sent[6][-1]["content"], sent[6][-1]
  assert read(f"{d}/output/a.json") == "4.2\n"


@in_folder
async def test_outages_are_waited_out(d):
  waits = []

  async def sleep(seconds):
    waits.append(seconds)

  real, asyncio.sleep = asyncio.sleep, sleep
  try:
    agent = harness.Agent(Session(d))
    down = [harness.StreamCut("overloaded")] * 60
    scripted(agent, down + [reply("Here again.")])
    agent.turns = 1
    assert (await agent.complete()).text == "Here again."
    assert sum(waits) > 2 * 3600 - 600, sum(waits)
    # before the first answer an error lets the evaluator run the task again
    waits.clear()
    scripted(agent, down[:])
    agent.turns = 0
    try:
      await agent.complete()
    except harness.StreamCut:
      assert 1800 <= sum(waits) < 2100, sum(waits)
    else:
      raise AssertionError("it never gave up")
  finally:
    asyncio.sleep = real


@in_folder
async def test_stuck_conversation_goes_on(d):
  waits = []

  async def sleep(seconds):
    waits.append(seconds)

  real, asyncio.sleep = asyncio.sleep, sleep
  try:
    agent = harness.Agent(Session(d))
    # the endpoint is up, but fails on this conversation again and again
    failing = [harness.StreamCut("internal error")] * 11
    work = reply("", ("bash", {"command": "sleep 1; mkdir -p output;"
                               " echo '{}' > output/a.json; echo looked"}))
    sent = scripted(agent, [work, *failing, reply("Done.")], True)
    assert await agent.run() == "Done." and agent.restarts == 1
    assert "looked" in sent[-1][2]["content"] and len(sent[-1]) == 3
    assert 600 <= sum(waits) < 1000, sum(waits)
    # when every call hangs, the clock counts, not only the waits
    clock = [0]

    class Clock:
      monotonic = staticmethod(lambda: clock[0])

    waits.clear()
    agent = harness.Agent(Session(d))
    sent = scripted(agent, [work, *failing[:4], reply("Done.")], True)
    take = agent.stream

    async def slow(*args, **kwargs):
      clock[0] += 900
      return await take(*args, **kwargs)

    agent.stream = slow
    harness.time, kept = Clock, harness.time
    try:
      assert await agent.run() == "Done." and agent.restarts == 1
    finally:
      harness.time = kept
    assert sum(waits) == 20, waits
    # one that gets through in the end stays as it is
    waits.clear()
    agent = harness.Agent(Session(d))
    sent = scripted(agent, [work, *failing[:-1], reply("Done.")], True)
    assert await agent.run() == "Done." and agent.restarts == 0
  finally:
    asyncio.sleep = real


@in_folder
async def test_side_calls_are_repeated(d):
  waits = []

  async def sleep(seconds):
    waits.append(seconds)

  real, asyncio.sleep = asyncio.sleep, sleep
  try:
    agent = harness.Agent(Session(d))
    question = [{"role": "user", "content": "Any defects?"}]
    busy = harness.StreamCut("overloaded")
    scripted(agent, [busy] * 8 + [reply("1. The memo is missing.")])
    assert (await agent.ask(question, "none", 0)).text.startswith("1.")
    assert sum(waits) == 230 + 3 * 120, waits
    for failures, error, most in (
        ([busy] * 99, harness.StreamCut, 1800),
        ([harness.StreamBadRequest("no")] * 2, harness.StreamBadRequest, 0)):
      waits.clear()
      scripted(agent, failures)
      try:
        await agent.ask(question, "none", 0)
      except error:
        assert sum(waits) <= most, waits
      else:
        raise AssertionError("the failure was hidden")
  finally:
    asyncio.sleep = real


@in_folder
async def test_second_check(d):
  names = ("REVIEWER", "VERIFY_ROUNDS", "AUDIT_TURNS")
  old = {n: getattr(harness, n) for n in names}
  for n, value in zip(names, (True, 2, 4)):
    setattr(harness, n, value)
  fix = reply("", ("bash", {"command": "sleep 1; mkdir -p output;"
                                       " echo '{}' > output/a.json"}))
  first = "1. output/a.json: the wind load is 1.2 kPa, not 2.1 (S-501)."
  try:
    for second, more in (
        ("No defects found.", []),
        ("1. output/a.json: the unit is missing.", [reply("Fixed twice.")]),
    ):
      agent = harness.Agent(Session(d))
      sent = scripted(agent, [
          fix, reply("Done."), reply(first), fix, reply("Fixed once."),
          reply(second), *more])
      agent.verified = 0
      assert await agent.run() == ("Fixed twice." if more else "Fixed once.")
      assert "<first_check>" not in sent[2][1]["content"]
      assert first in sent[3][-1]["content"]  # the agent gets the findings
      again = sent[5][1]["content"]
      assert "<first_check>\n" + first in again and "Fixed once." in again
      if more:
        assert second in sent[6][-1]["content"]
      assert len(sent) == 6 + len(more), len(sent)
    # nothing found the first time: no second look
    agent = harness.Agent(Session(d))
    sent = scripted(agent, [
        fix, reply("Done."), reply("No defects found."), reply("Checked.")])
    agent.verified = 0
    assert await agent.run() == "Checked." and len(sent) == 4
  finally:
    for n, value in old.items():
      setattr(harness, n, value)
  text = "No defects in the tables, but: 1. The memo is missing. " + "x" * 300
  assert harness.findings(text) == text
  assert harness.findings("**No defects found.**") == ""
  # clean work, with a summary before or after: nothing for a second round
  fine = "The totals in both files agree with the sources. " * 10
  assert not harness.findings("No defects found.\n\n" + fine)
  assert not harness.findings(fine + "\n\nNo defects found. All limits hold.")
  for text in (
      "No defects found. " + fine + "However, the drawing did not open.",
      "1. a.csv: the total is 1290, correct is 1291.\nNo other defects found.",
      "1. a.csv: the total is 1290, correct is 1291.\n\nNo defects found.",
      "The total in a.csv is 1290, not 1291. No defects found in b.csv.",
  ):
    assert harness.findings(text) == text, text


@in_folder
async def test_named_files_outside_the_project(d):
  session = Session(d, f"Write {d}/away/a.json and /tmp/plan/b.json.")
  agent = harness.Agent(session)
  os.makedirs(f"{d}/project")
  session.workdir = f"{d}/project"
  await agent.mark_start()
  time.sleep(1.1)
  path = write(f"{d}/away/a.json", "{}")
  _, files = await agent.inspect_outputs()
  assert files == [path], files
  session.workdir = "/app"
  assert agent.delivered(["/tmp/plan/b.json", "/tmp/x.py", "/app/c.csv"]) == [
      "/tmp/plan/b.json", "/app/c.csv"]


@in_folder
async def test_unchecked_files(d):
  """A file that takes too long to check is neither broken nor good."""
  agent = harness.Agent(Session(d, "Write output/a.json."))
  path = write(f"{d}/output/a.json", '{"v": 1}')
  await agent.check_outputs([path])
  write(path, '{"v": 2}')
  limit, reader.LIMIT_SEC = reader.LIMIT_SEC, 0
  try:
    broken_files, notes = await agent.check_outputs([path])
    assert not broken_files
    assert notes[path][0].startswith("could not be checked: it took more")
    await agent.restore()  # so its older copy does not replace it
  finally:
    reader.LIMIT_SEC = limit
  assert read(path) == '{"v": 2}'


def running(pid):
  """Says whether a process runs. An ended one may still wait to be collected."""
  try:
    os.kill(pid, 0)
    with open(f"/proc/{pid}/stat", encoding="utf-8") as stat:
      return stat.read().rpartition(")")[2].split()[0] != "Z"
  except ProcessLookupError:
    return False
  except FileNotFoundError:  # no /proc, or it ended just now
    return not os.path.exists("/proc/self")


def test_reader_process():
  """What a document does to its reader never reaches the harness."""
  async def fails(why, fn, *args):
    try:
      await harness.convert(fn, *args)
    except ValueError as exc:
      assert why in str(exc), exc
    else:
      raise AssertionError(f"no error: {why}")

  async def run():
    read = lambda: harness.convert(engtools.to_text, "a.csv", b"4.2 kPa")
    assert await read() == "4.2 kPa"
    first = harness.READER.proc.pid
    await fails("BadZipFile", engtools.to_text, "a.docx", b"junk")
    # what a library prints does not get between the answers
    assert await harness.convert(print, "a warning") is None
    assert await read() == "4.2 kPa" and harness.READER.proc.pid == first
    await fails("crashed", os._exit, 3)
    assert await read() == "4.2 kPa" and harness.READER.proc.pid != first
    if sys.platform == "linux":
      await fails("MemoryError", bytes, 3 * 10**9)
    limit, reader.LIMIT_SEC = reader.LIMIT_SEC, 0.5
    try:
      await fails("was stopped", time.sleep, 60)
    finally:
      reader.LIMIT_SEC = limit
    assert await read() == "4.2 kPa"
    # two at once wait for each other
    assert await asyncio.gather(read(), read()) == ["4.2 kPa"] * 2
    # large answers arrive whole
    assert len(await harness.convert(bytes, 300_000_000)) == 300_000_000
    # one that needed much memory makes way for a new process
    size = await harness.convert(eval, "len(bytearray(1_100_000_000))")
    assert size == 1_100_000_000 and harness.READER.proc is None
    assert await read() == "4.2 kPa"

  async def same():
    """Every library works within the limits of that process."""
    canvas = Image.new("RGB", (300, 200), "white")
    pdf, deck = io.BytesIO(), io.BytesIO()
    canvas.save(pdf, "PDF")
    pptx.Presentation().save(deck)
    rows = [["Tag", "=1+2"], ["W12", 4.2]]
    book = engtools.sheets_to_xlsx({"sheets": [{"name": "S", "rows": rows}]})
    page = pdf.getvalue()
    for fn, *args in (
        (engtools.to_text, "a.docx", engtools.markdown_to_docx("# A\n\n4.2")),
        (engtools.to_text, "a.xlsx", book),
        (engtools.to_text, "a.pptx", deck.getvalue()),
        (engtools.to_text, "a.pdf", page),
        (engtools.render, "a.pdf", page),
        (engtools.render, "a.pdf", page, "1", [0, 0, 0.5, 0.5]),
        (checks.check_file, "a.xlsx", book),
        (checks.check_file, "a.pptx", deck.getvalue()),
        (checks.check_file, "a.pdf", page),
    ):
      assert await harness.convert(fn, *args) == fn(*args), (fn, args[0])
    assert (await harness.convert(engtools.markdown_to_docx, "# A"))[:2] == b"PK"

  async def start():
    await harness.convert(engtools.to_text, "a.csv", b"4.2 kPa")
    return harness.READER.proc.pid

  last = asyncio.run(start())
  asyncio.run(closing(run()))  # and it works in another event loop
  for _ in range(100):  # which ends the first one's process
    if not running(last):
      break
    time.sleep(0.05)
  else:
    raise AssertionError("the process of a closed event loop still runs")
  asyncio.run(closing(same()))

  async def no_process():
    call, harness.READER.call = harness.READER.call, refuse
    try:
      assert await harness.convert(engtools.to_text, "a.csv", b"x") == "x"
      await fails("BadZipFile", engtools.to_text, "a.docx", b"junk")
    finally:
      harness.READER.call = call

  async def refuse(*_):
    raise OSError("no more processes")

  asyncio.run(no_process())


def test_garbled_answers():
  """Text that cannot be sent is repaired; a broken answer is asked again."""
  def chunk(text, finish=None):
    return b"data: " + json.dumps({
        "id": "1", "object": "chat.completion.chunk", "created": 1,
        "model": "m", "choices": [{
            "index": 0, "delta": {"content": text}, "finish_reason": finish}],
    }).encode() + b"\n\n"

  bad = [
      b"",
      chunk("half"),
      chunk("half") + b'data: {"id": "1", "choi\n\n',
      chunk("half") + b"data: null\n\n",
      chunk("half") + b'data: {"id": "caf\xe9"}\n\n',
      b"<html>Bad gateway</html>",
  ]
  answers, bodies = [], []

  async def serve(reader, writer):
    head = (await reader.readuntil(b"\r\n\r\n")).lower()
    size = int(re.search(rb"content-length: *(\d+)", head).group(1))
    bodies.append(json.loads(await reader.readexactly(size)))
    writer.write(b"HTTP/1.1 200 OK\r\nconnection: close\r\n"
                 b"content-type: text/event-stream\r\n\r\n" + answers.pop(0))
    await writer.drain()
    writer.close()

  async def run():
    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    harness.client = harness.openai.AsyncOpenAI(
        base_url=f"http://127.0.0.1:{port}/v1", api_key="x", max_retries=0)
    for data in bad:
      answers[:] = [data, chunk("90\u00b0 \ud83d") + chunk("\ude00", "stop")]
      agent = harness.Agent(Session("/"))
      agent.messages = [
          {"role": "user", "content": "caf\udce9"},
          {"role": "user", "content": [{"type": "text", "text": "\ud800"}]}]
      answer = await agent.complete()
      assert answer.text == "90\u00b0 \U0001f600" and not answers, data
      for sent in (agent.messages, bodies[-1]["messages"]):
        assert sent[0]["content"] == "caf\ufffd"
        assert sent[1]["content"][0]["text"] == "\ufffd"
    server.close()

  kept = harness.client, harness.RETRY_WAITS
  harness.RETRY_WAITS = (0,)
  try:
    asyncio.run(run())
  finally:
    harness.client, harness.RETRY_WAITS = kept


def test_less_thinking():
  """The level is sent for that call only, and dropped if it is refused."""
  bodies, refuse = [], [False]

  async def serve(reader, writer):
    head = (await reader.readuntil(b"\r\n\r\n")).lower()
    size = int(re.search(rb"content-length: *(\d+)", head).group(1))
    bodies.append(json.loads(await reader.readexactly(size)))
    if refuse[0] and "reasoning_effort" in bodies[-1]:
      said = b'{"error": {"message": "Unknown parameter: reasoning_effort"}}'
      writer.write(b"HTTP/1.1 400 Bad Request\r\nconnection: close\r\n"
                   b"content-type: application/json\r\n\r\n" + said)
    else:
      writer.write(b"HTTP/1.1 200 OK\r\nconnection: close\r\n"
                   b"content-type: text/event-stream\r\n\r\ndata: " + json.dumps({
                       "id": "1", "object": "chat.completion.chunk", "created": 1,
                       "model": "m", "choices": [{
                           "index": 0, "delta": {"content": "ok"},
                           "finish_reason": "stop"}]}).encode() + b"\n\n")
    await writer.drain()
    writer.close()

  async def run():
    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    harness.client = harness.openai.AsyncOpenAI(
        base_url=f"http://127.0.0.1:{port}/v1", api_key="x", max_retries=0)
    agent = harness.Agent(Session("/"))
    agent.effort = {}
    agent.messages = [{"role": "user", "content": "go"}]
    levels = lambda: [b.get("reasoning_effort") for b in bodies]  # noqa: E731
    agent.brief = 1
    assert (await agent.complete()).text == "ok"
    agent.brief = 0
    assert (await agent.complete()).text == "ok" and levels() == ["low", None]
    bodies.clear()
    refuse[0], agent.brief = True, 2
    assert (await agent.complete()).text == "ok"
    assert (await agent.complete()).text == "ok" and not agent.can_brief
    assert levels() == ["low", None, None], levels()
    server.close()

  kept = harness.client
  try:
    asyncio.run(run())
  finally:
    harness.client = kept


@in_folder
async def test_empty_replies(d):
  agent = harness.Agent(Session(d))
  sent = scripted(agent, [reply("")] * 5 + [
      reply("", ("bash", {"command": "mkdir output; echo '{}' > output/a.json"})),
      reply("Done.")])
  assert await agent.run() == "Done."
  assert sent[1][-1]["content"].startswith("Your last reply was empty")
  # replies that were all thinking: as many calls after one of them think less
  agent = harness.Agent(Session(d))
  lost = reply("")
  lost.finish, lost.reasoning = "length", "x" * 9000 + "so the beam is 3.2 m."
  look = reply("", ("bash", {"command": "echo '{}' > output/a.json"}))
  sent = scripted(agent, [lost, look, look, lost, lost, look, look, look, look,
                          reply("Done.")])
  briefs, take = [], agent.stream

  async def stream(messages, tool_choice, reserve, head=None, **how):
    briefs.append(how.get("brief"))
    return await take(messages, tool_choice, reserve, head)

  agent.stream = stream
  assert await agent.run() == "Done."
  assert briefs == [False, True, False, False, True, True, True, True, False, False], briefs
  told = sent[1][-1]["content"]
  assert "32000 output tokens for thinking" in told and "beam is 3.2 m" in told
  assert len(told) < 7000
  # with an answer in hand it does not wait as long
  agent.answered, agent.session.final_message = True, "Done."
  sent = scripted(agent, [reply("")] * 9)
  assert await agent.loop() == "Done." and len(sent) == 3


if __name__ == "__main__":
  for key, fn in list(globals().items()):
    if key.startswith("test_"):
      fn()
      print("ok", key)
