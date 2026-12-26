"""Tests of the second engineer (ENGINEERS=2).

Run: python tests/test_second.py (or python -m pytest tests).
"""

import asyncio
import json
import os
import re
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.dirname(HERE)]

import harness  # noqa: E402
from test_apps import Gateway, tool  # noqa: E402
from test_safety import Session as Shell  # noqa: E402
from test_safety import closing, read, reply, write  # noqa: E402

SETTINGS = {"ENGINEERS": 2, "REVIEWER": True, "VERIFY_ROUNDS": 2, "AUDIT_TURNS": 4}


class Session(Shell):
  write_file = Gateway.write_file  # takes text too, and can append


def office(test):
  """Runs an async test in a folder with a project and a place for the copy."""
  def run():
    folders = ("SECOND_DIR", "KEEP_DIR", "AUDIT_KEEP", "AUDIT_DIR", "APP_RECORDS")
    old = {n: getattr(harness, n) for n in (*folders, *SETTINGS)}
    stream = harness.Agent.stream
    with tempfile.TemporaryDirectory() as d:
      d = os.path.realpath(d)
      for n in folders:
        setattr(harness, n, f"{d}/{n.lower()}")
      for n, value in SETTINGS.items():
        setattr(harness, n, value)
      write(f"{d}/project/spec.txt", "The wind load of the canopy is 1.2 kPa.\n")
      write(f"{d}/project/old/spec.txt", "The wind load of the canopy is 0.9 kPa.\n")
      try:
        asyncio.run(closing(test(d)))
      finally:
        harness.Agent.stream = stream
        for n, value in old.items():
          setattr(harness, n, value)
  run.__name__ = test.__name__
  return run


def model(first: list, second: list, checker: list) -> list:
  """Makes each conversation take steps of its own; returns what each was sent.

  A step may be a function, which gets the messages and returns the reply.
  """
  sent = []

  async def stream(self, messages, tool_choice, reserve, head=None, tools=None,
                   brief=False):
    del tool_choice, reserve, head, brief
    await asyncio.sleep(0.01)
    who, steps = "first", first
    if "independent checking engineer" in messages[0]["content"]:
      who, steps = "checker", checker
    elif self.home:
      who, steps = "second", second
    offered = [t["function"]["name"] for t in (self.tools if tools is None else tools)]
    sent.append((who, json.loads(json.dumps(messages)), offered))
    if not steps:
      raise AssertionError(f"one call too many: {who}: {messages[-1]}")
    step = steps.pop(0)
    if isinstance(step, Exception):
      raise step
    return step(messages) if callable(step) else step

  harness.Agent.stream = stream
  return sent


def bash(command: str):
  return reply("", ("bash", {"command": command}))


def last(sent: list, who: str, n: int = -1) -> str:
  """The last message of the nth call of one conversation."""
  content = [m for w, m, _ in sent if w == who][n][-1]["content"]
  return content if isinstance(content, str) else json.dumps(content)


@office
async def test_two_engineers(d):
  project, copy = f"{d}/project", f"{d}/second_dir{d}/project"
  session = Session(project, f"Write output/a.json and {project}/memo.txt.")
  agent = harness.Agent(session)

  def write_all(value):
    # the shell's folder is the project, or the copy of it
    return bash(f"sleep 1; pwd; ls; mkdir -p output; echo '{value}' > output/a.json;"
                f" echo 'Load: {value} kPa' > {project}/memo.txt")

  sent = model(
      [write_all(0.9), reply("The load is 0.9 kPa."),
       lambda m: bash(f"sleep 1; cp {copy}/output/a.json output/a.json"),
       reply("Fixed: 1.2 kPa.")],
      [write_all(1.2), reply("I get 1.2 kPa, from spec.txt.")],
      [reply("1. output/a.json: 0.9 is from the old folder; spec.txt says 1.2."),
       reply("No defects found.")])
  assert await agent.run() == "Fixed: 1.2 kPa."
  assert [w for w, _, _ in sent] == [
      "first", "first", "second", "second", "checker", "first", "first", "checker"]
  # the copy is the project as it was at the start, and the paths point there
  opening = sent[2][1]
  assert f"Write output/a.json and {copy}/memo.txt." in opening[1]["content"]
  assert f"{copy}/spec.txt" in opening[1]["content"], opening[1]["content"][:900]
  assert not re.search(rf"(?<!second_dir){re.escape(project)}", opening[1]["content"])
  assert f"what the project's documents call {project} is under" in opening[0]["content"]
  assert f"files in {d}/second_dir/work, not" in opening[0]["content"]
  seen = last(sent, "second", 1)
  assert f"\n{copy}\nold\nspec.txt\n" in seen, seen
  # its files are its own
  assert read(f"{copy}/memo.txt") == "Load: 1.2 kPa\n"
  assert read(f"{project}/memo.txt") == "Load: 0.9 kPa\n"
  assert read(f"{project}/output/a.json") == "1.2\n"
  # the auditor sees both, the first engineer the findings and the paths
  check = last(sent, "checker", 0)
  for text in ("Load: 0.9 kPa", "Load: 1.2 kPa", "The load is 0.9 kPa.",
               "I get 1.2 kPa, from spec.txt.", f'<file path="{copy}/memo.txt">'):
    assert text in check, text
  assert check.index("Load: 0.9") < check.index("A second engineer") < check.index(
      "Load: 1.2")
  told = last(sent, "first", 2)
  assert "is from the old folder" in told and f"\n{copy}/output/a.json" in told
  assert f"\n{project}/output/a.json" in told
  # in the second check there is nothing more to compare
  assert "A second engineer" not in last(sent, "checker", 1)
  assert not [x for x in session.logs if "failed" in x], session.logs


@office
async def test_second_engineer_that_fails(d):
  """Whatever happens to the second engineer, the first one's work goes on."""
  project = f"{d}/project"

  async def alone(prepare=lambda agent: None, instead=None):
    """Runs a task in which the second engineer does `instead`, or never starts."""
    session = Session(project)
    agent = harness.Agent(session)
    prepare(agent)
    loop = harness.Agent.loop
    harness.Agent.loop = lambda self: instead(self) if self.home else loop(self)
    try:
      sent = model(
          [bash("sleep 1; mkdir -p output; echo 1 > output/a.json"),
           reply("Done."), reply("Checked.")], [],
          [reply("1. No unit."), reply("No defects found.")])
      assert await agent.run() == "Checked.", session.logs
    finally:
      harness.Agent.loop = loop
    assert "A second engineer" not in last(sent, "checker", 0)
    assert agent.second_task is None
    return "\n".join(session.logs)

  async def fail(_):
    raise KeyError("bug")

  async def never(_):
    await asyncio.sleep(60)

  assert "second engineer failed: KeyError" in await alone(instead=fail)
  start, times = time.monotonic(), ("SECOND_GRACE", "SECOND_SEC", "VERIFY_MIN_SEC")
  old = {n: getattr(harness, n) for n in times}
  for n in times:
    setattr(harness, n, 0.5)
  try:
    assert "second engineer: 0 files" in await alone(instead=never)
  finally:
    for n, value in old.items():
      setattr(harness, n, value)
  assert time.monotonic() - start < 30
  # no copy, no second engineer: too large, or a file that is named elsewhere
  away = "/srv/x/b.json"
  assert f"{away} not copied" in await alone(lambda a: a.named.append(away))
  size, harness.SECOND_BYTES = harness.SECOND_BYTES, 1
  try:
    assert "bytes to copy" in await alone()
  finally:
    harness.SECOND_BYTES = size


@office
async def test_first_engineer_breaks_off(d):
  """The second one gets the time it needs, and its files are delivered."""
  project, copy = f"{d}/project", f"{d}/second_dir{d}/project"
  script = f"open('{project}/output/a.json', 'w').write('from {project}/spec.txt')"
  for at in (harness.SECOND_AT, 0):  # beside the first one, or after it
    session = Session(project)
    session.left = 3000
    session.time_left = lambda s=session: s.left
    agent = harness.Agent(session)
    ends = []

    def look(_, session=session):
      session.left -= 1000
      return bash("true")

    def refuse(_):
      ends.append("first")
      raise harness.StreamBadRequest("no")

    kept, harness.SECOND_AT = harness.SECOND_AT, at
    try:
      model([look, refuse, refuse, refuse],
            [bash("sleep 1; mkdir output"),
             reply("", ("write_file", {"path": f"{project}/make.py", "content": script})),
             reply("", ("edit_file", {"path": "make.py", "old_text": f"from {project}",
                                      "new_text": f"see {project}"})),
             bash(f"python3 {project}/make.py; echo 1 > notes.txt"),
             lambda _: ends.append("second") or reply("Done.")], [])
      await agent.run()
    except harness.StreamBadRequest:
      pass
    else:
      raise AssertionError("the refusal was hidden")
    finally:
      harness.SECOND_AT = kept
    assert ends[-1] == "second", (ends, session.logs)
    assert os.path.exists(f"{copy}/make.py"), session.logs
    assert read(f"{copy}/output/a.json") == f"from {copy}/spec.txt".replace("from", "see")
    # nothing else was there, so all of it is delivered, with the paths put right
    assert read(f"{project}/output/a.json").strip() == f"see {project}/spec.txt"
    assert read(f"{project}/notes.txt") == "1\n", session.logs
    for name in ("output/a.json", "notes.txt", "make.py"):
      os.remove(f"{project}/{name}")


@office
async def test_first_engineer_without_files(d):
  """What the second engineer has is delivered where the first left nothing."""
  project = f"{d}/project"
  session = Session(project, "Write output/a.json and output/b.csv.")
  agent = harness.Agent(session)
  both = "sleep 1; mkdir -p output; echo 1.2 > output/a.json; echo x > output/b.csv"
  down = harness.StreamBadRequest("the endpoint has had enough")
  sent = model(
      [bash("sleep 1; mkdir -p output; echo 0.9 > output/a.json"), reply("Done."),
       down, down, down],
      [bash(both), reply("Both files are there.")], [reply("1. b.csv is missing.")])
  try:
    await agent.run()
  except harness.StreamBadRequest:
    pass
  assert read(f"{project}/output/a.json") == "0.9\n"  # its own stays
  assert read(f"{project}/output/b.csv") == "x\n", session.logs
  assert sent[0][0] == "first"


@office
async def test_second_engineer_starts_on_time(d):
  """A slow first engineer has one beside it; without time there is none."""
  project = f"{d}/project"
  session = Session(project)
  session.left = 3000
  session.time_left = lambda: session.left
  agent = harness.Agent(session)

  def step(command, used=300):
    def go(_):
      session.left -= used
      return bash(command)
    return go

  sent = model(
      [step("true"), step("true"), step("true"), step("true", 0), step("true", 0),
       step("true", 0), step("mkdir -p output; echo 1 > output/a.json", 0),
       reply("Done."), reply("Checked.")],
      [bash("sleep 1; mkdir -p output; echo 2 > output/a.json"), reply("It is 2.")],
      [reply("1. output/a.json: it is 2."), reply("No defects found.")])
  assert await agent.run() == "Checked.", session.logs
  order = [w for w, _, _ in sent]
  assert order.index("second") < order.index("checker") - 2, order
  assert order[:3] == ["first"] * 3, order
  assert "It is 2." in last(sent, "checker", 0), session.logs
  began = next(x for x in session.logs if x.startswith("second engineer: starts"))
  assert "with 1260 s" in began, began  # until 72% of the time
  # at the end of its work, the first engineer has left too little
  session = Session(project)
  session.left = 1000
  session.time_left = lambda: session.left
  agent = harness.Agent(session)
  at, harness.SECOND_AT = harness.SECOND_AT, 0
  minimum, harness.VERIFY_MIN_SEC = harness.VERIFY_MIN_SEC, 60
  try:
    model([step("sleep 1; mkdir -p output; echo 1 > output/a.json", 690),
           reply("Done."), reply("Checked.")], [],
          [reply("1. No unit."), reply("No defects found.")])
    assert await agent.run() == "Checked.", session.logs
  finally:
    harness.SECOND_AT, harness.VERIFY_MIN_SEC = at, minimum
  assert any(x.startswith("no second engineer: 30 s") for x in session.logs)


@office
async def test_second_engineer_only_reads_the_applications(d):
  session = Gateway(f"{d}/project")
  session.tools = [
      tool("mail_list_emails", limit={"type": "integer"}),
      tool("mail_send_email", ("to", "body"), to={"type": "string"},
           body={"type": "string"}),
  ]
  session.answers = {
      name: {"content": [{"type": "text", "text": json.dumps(data)}]}
      for name, data in (
          ("mail_list_emails",
           {"emails": [{"id": 7, "subject": "Load of the canopy"}]}),
          ("mail_send_email", {"success": True}))
  }
  agent = harness.Agent(session)
  send = ("apps__mail_send_email", {"to": "pm@site.example", "body": "1.2 kPa"})
  sent = model(
      [reply("", ("bash", {"command": "sleep 1; mkdir -p output;"
                                      " echo 1 > output/a.json"}), send),
       reply("Sent."), reply("Checked.")],
      [reply("", send, ("apps__mail_list_emails", {})),
       reply("I would write to pm@site.example: 1.2 kPa.")],
      [reply("1. No unit."), reply("No defects found.")])
  assert await agent.run() == "Checked.", session.logs
  assert [n for n, _ in session.called].count("mail_send_email") == 1
  _, messages, offered = next(x for x in sent if x[0] == "second")
  assert "apps__mail_list_emails" in offered and send[0] not in offered, offered
  assert "write in your final report exactly what you would do" in messages[0]["content"]
  results = [m["content"] for w, ms, _ in sent if w == "second" for m in ms
             if m["role"] == "tool"]
  assert results and results[0].startswith("error:") and "Load of" in results[1], results
  assert "I would write to pm@site.example" in last(sent, "checker", 0)


def test_paths_of_the_copy():
  roots = ["/app/files/a", "/app", "/filesystem"]
  for text, want in (
      ("Save to /app/output/x.docx.", "Save to {}/app/output/x.docx."),
      ("`/filesystem`, (/app/files/a/b)", "`{}/filesystem`, ({}/app/files/a/b)"),
      ("cd /app&&ls>/filesystem/l", "cd {}/app&&ls>{}/filesystem/l"),
      ("http://host/app/x ./app/x /application/x my/app /app-2", None),
      ("/tmp/second/app/x", None),
      ("/app/tools/x /app/tools2", "/app/tools/x {}/app/tools2"),
      ("open('/app/x')\n/app", "open('{}/app/x')\n{}/app"),
  ):
    want = (want or text).replace("{}", "/tmp/second")
    assert harness.moved(text, roots) == want, harness.moved(text, roots)
  assert harness.moved("/app/x", []) == "/app/x"


if __name__ == "__main__":
  for key, fn in list(globals().items()):
    if key.startswith("test_"):
      fn()
      print("ok", key)
