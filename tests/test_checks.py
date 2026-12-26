"""Tests for checks.py and the harness features built on it, without a model.

Run: python tests/test_checks.py (or python -m pytest tests).
"""

import asyncio
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import openpyxl  # noqa: E402

import checks  # noqa: E402
import engtools  # noqa: E402
import harness  # noqa: E402
import taskbridge  # noqa: E402
from test_engtools import make_pdf  # noqa: E402
from test_safety import Session, in_folder, write  # noqa: E402


def archive(**files) -> bytes:
  buf = io.BytesIO()
  with zipfile.ZipFile(buf, "w") as z:
    for name, data in files.items():
      z.writestr(name.replace("__", "/").replace("_dot_", "."), data)
  return buf.getvalue()


def test_check_file_broken():
  good_docx = engtools.markdown_to_docx("# Memo\n\nCapacity 12 kN, passes.")
  for name, data, broken in [
      ("a.json", b'{"a": 1}', False),
      ("a.json", b'{"a": 1,}', True),
      ("a.json", b"  \n", True),
      ("a.py", b"x = 1\n", False),
      ("a.py", b"def f(:\n", True),
      ("pkg/__init__.py", b"", False),
      ("a.zip", archive(a_dot_txt=b"x"), False),
      ("a.zip", archive(a_dot_txt=b"x")[:-10], True),
      ("a.docx", good_docx, False),
      ("a.docx", b"# a Markdown file named docx", True),
      ("a.pdf", make_pdf(), False),
      ("a.pdf", b"not a pdf", True),
      ("a.xml", b"<a><b/></a>", False),
      ("a.xml", b"<a><b></a>", True),
      ("a.ifc", b"ISO-10303-21;\nDATA;\n", True),
      ("a.csv", b"a,b\n1,2\n", False),
      ("a.bin", b"\0\1\2", False),
  ]:
    bad, _ = checks.check_file(name, data)
    assert bool(bad) == broken, (name, data[:30], bad)


def test_check_file_notes():
  data = engtools.markdown_to_docx("# Memo\n\nDrift ratio: TBD")
  bad, notes = checks.check_file("m.docx", data)
  assert not bad and "leftovers" in notes[0]
  book = engtools.sheets_to_xlsx(
      {"sheets": [{"name": "S", "rows": [["a", "b"], [2, "=A2*2"]]}]})
  bad, notes = checks.check_file("s.xlsx", book)
  assert not bad and "1 formula cells have no saved value" in notes[0], notes
  book = engtools.sheets_to_xlsx({"sheets": [{"name": "S", "rows": [[1]]}]})
  assert checks.check_file("s.xlsx", book) == ([], [])
  # one formatted cell in the far corner does not make it read them all
  far = openpyxl.Workbook()
  far.active.append(["Tag", 4.2])
  far.active["C1"] = "=B1*2"
  far.active["XFD1048576"].fill = openpyxl.styles.PatternFill(
      "solid", fgColor="FFFF00")
  out = io.BytesIO()
  far.save(out)
  started = time.monotonic()
  bad, notes = checks.check_file("s.xlsx", out.getvalue())
  assert not bad and len(notes) == 1 and notes[0].startswith("1 formula cell")
  text = engtools.to_text("s.xlsx", out.getvalue(), formulas=True)
  assert text.endswith("1\tTag\t4.2\t=B1*2"), text
  assert time.monotonic() - started < 20


def test_bad_formula():
  good = [
      "=A1*2", "=SUM(A1:B2)", "=-B1+3", "=A1%", '=IF(A1>=2,"x y","")',
      "=NOW()", "=(A1+B1)/2", "=A1:B2 B2:C3", "='My Sheet'!A1+1",
      "=IF(A1,,2)", "=INDEX(A1:A3,1):A5", "=1.5E+3*A1",
      '=TEXT(A1,"0.0")&" kPa"', "=SUM((A1,B1))", "=A1^-2", "={1,2,3}",
      "=PI()*D2^2/4", "=+A1", "=$C$3/1000", "=LOAD", "=A1=B1",
      "=IF(AND(A1>1,B1<2),TRUE,FALSE)",
  ]
  bad = [
      "=9.0 m^2", "=129.6 kN", "== Summary ==", "=1250/9.0 kPa", "=A1*",
      "=3.0 x 3.0", "=", "=136.47 < 140 OK", "=(A1+)", "=see note 4",
  ]
  assert [f for f in good if checks.bad_formula(f)] == []
  assert [f for f in bad if not checks.bad_formula(f)] == []


def test_workbook_notes():
  wb = openpyxl.Workbook()
  wb.active.append(["Area", "=9.0 m^2", "9.0", "10.24", "129.6"])
  buf = io.BytesIO()
  wb.save(buf)
  broken, notes = checks.check_file("/a/b.xlsx", buf.getvalue())
  assert not broken  # a warning: an older copy must not replace the file
  assert any("not valid formulas" in n and "B1" in n for n in notes), notes
  assert any("numbers as text" in n for n in notes), notes


def test_workbook_without_formulas():
  values = engtools.sheets_to_xlsx([["Head", 21.2], ["Flow", 52]])
  live = engtools.sheets_to_xlsx([["Head", 21.2], ["Twice", "=B1*2"]])
  words = engtools.sheets_to_xlsx([["Item", "Note"], ["Pump", "ok"]])
  for data, asked, expected in [
      (values, True, True), (values, False, False), (live, True, False),
      (words, True, False)]:
    _, notes = checks.check_file("/o/calc.xlsx", data, True, asked)
    assert any("has no formulas" in n for n in notes) == expected, notes
  _, notes = checks.check_file(
      "/o/s.zip", archive(calc_dot_xlsx=values), True, True)
  assert len(notes) == 1 and "has no formulas" in notes[0], notes


def test_uneven_csv():
  rows, marks = "as many fields as the header", "keep their quotation marks"
  for text, *expected in [
      ("no,b,c\n1,x, y,z\n2,\"a, b\",c\n", rows),
      ("no;b;c\n1;x,y;z\n",),
      ("a,b,c\n1,2\n", rows),
      ("a,b\n\"x\ny\",2\n3,4,5\n", rows),
      ('a,b,c\n1,"x", "y"\n', marks),
      ("Title\nno,b\n1,2,3\n",),  # a title above the table
      ("a,b\n1,2\n\nc,d,e\n1,2,3\n",),  # two tables
      ("a\n1\n2\n",),
      ("point,level_m\r\nMH-1,18.25\r\n",),
  ]:
    broken, notes = checks.check_file("/o/log.csv", text.encode())
    assert not broken and len(notes) == len(expected), (text, notes)
    assert all(e in n for e, n in zip(expected, notes)), (text, notes)
  _, notes = checks.check_file("/o/log.tsv", b"a\tb\n1\t2\t3\n")
  assert len(notes) == 1 and rows in notes[0], notes


def test_zip_drift():
  data = archive(calc_dot_py=b"old", out__r_dot_json=b"{}")
  crcs = {"/o/calc.py": checks.crc(b"new"), "/o/r.json": checks.crc(b"{}")}
  drift = checks.zip_drift("/o/submission.zip", data, crcs)
  assert len(drift) == 1 and "calc.py" in drift[0]


def test_index():
  index = checks.DocIndex()
  index.add("/d/plan.pdf", engtools.to_text("plan.pdf", make_pdf()))
  index.add("/d/a.txt", "Use 150 kPa.\nAddendum 1 supersedes: 140 kPa.\n" * 20)
  hits = index.search("exposure c")
  assert hits.startswith("/d/plan.pdf [page 2]: Page two"), hits
  assert "[not shown: /d/a.txt (8 more)]" in index.search("kpa", per_file=32)
  assert index.search("kPa. (") == ""  # an invalid pattern is plain text
  assert "supersedes" in index.search(checks.CHANGE)
  assert "Use 150" not in index.search(checks.CHANGE)
  book = engtools.sheets_to_xlsx(
      {"sheets": [{"name": "Loads", "rows": [["P", 1250]]}]})
  index.add("/d/l.xlsx", engtools.to_text("l.xlsx", book))
  assert "/d/l.xlsx [sheet 'Loads']" in index.search("1250")


def test_phrases_over_a_line_end():
  text = ("--- page 1 ---\nUse Type V cement in\nlieu of Type II. The allowable\n"
          "bearing pressure is 150 kPa. Bearing pressure\n"
          "--- page 2 ---\nis given in Table 2. In lieu\n")
  index = checks.DocIndex()
  index.add("/d/spec.pdf", text)
  assert index.search(checks.CHANGE) == (
      "/d/spec.pdf [page 1]: Use Type V cement in lieu of Type II. The allowable")
  assert index.search("allowable bearing pressure") == (
      "/d/spec.pdf [page 1]: lieu of Type II. The allowable bearing pressure is 150 kPa."
      " Bearing pressure")
  # a line that has all of it comes once, and nothing runs over the end of a page
  assert index.search("bearing pressure") == (
      "/d/spec.pdf [page 1]: bearing pressure is 150 kPa. Bearing pressure")
  assert not index.search("bearing pressure is given")
  # a line of a Word file or a sheet is a paragraph or a row of its own
  index = checks.DocIndex()
  index.add("/d/spec.docx", text)
  assert not index.search("allowable bearing") and not index.search(checks.CHANGE)
  # stamps, and a watermark on a line of its own
  index.add("/d/a.pdf", "Pump P-2\nVOID\n[in stamps, signature boxes or fields: FOR INFORMATION ONLY]\n"
            "The void ratio is 0.6\n[in stamps, signature boxes or fields: J. Hall, PE]\n")
  assert index.search(checks.CHANGE).splitlines() == [
      "/d/a.pdf: VOID", "/d/a.pdf: [in stamps, signature boxes or fields: FOR INFORMATION ONLY]"]


def test_a_page_that_is_there_twice():
  index = checks.DocIndex()
  index.add("/d/a.pdf", "--- page 1 ---\nTag     Service    Remark\n"
            "P-1     chilled    in lieu\n        water      of P-9, 3 ft^2\n"
            "--- page 1 again ---\nTag Service Remark\nP-1\nchilled\nwater\nin lieu\nof P-9, 3 ft2\n"
            "--- page 2 ---\nP-1 is chilled water\n")
  # over two lines of a cell, which only the second look has side by side
  assert index.search("chilled water") == (
      "/d/a.pdf [page 1]: chilled water\n/d/a.pdf [page 2]: P-1 is chilled water")
  assert index.search(checks.CHANGE) == "/d/a.pdf [page 1]: in lieu of P-9, 3 ft2"
  assert index.search("ft2") == "/d/a.pdf [page 1]: of P-9, 3 ft2"
  # once is enough
  assert index.search("p-1") == (
      "/d/a.pdf [page 1]: P-1 chilled in lieu\n/d/a.pdf [page 2]: P-1 is chilled water")


def make_ifc(path: str) -> None:
  """A pipe through a wall, and two pipes that only touch it or each other."""
  import ifcopenshell.api as api
  import numpy as np

  f = api.run("project.create_file", version="IFC4")
  api.run("root.create_entity", f, ifc_class="IfcProject", name="T")
  api.run("unit.assign_unit", f, length={"is_metric": True, "raw": "METERS"})
  model = api.run("context.add_context", f, context_type="Model")
  body = api.run("context.add_context", f, context_type="Model",
                 context_identifier="Body", target_view="MODEL_VIEW",
                 parent=model)
  for cls, name, at, (x, y, z) in [
      ("IfcWall", "W1", (5.0, 0.0, 0.0), (0.2, 4.0, 3.0)),
      ("IfcPipeSegment", "P-clear", (0.0, 1.0, 2.0), (4.0, 0.1, 0.1)),
      ("IfcPipeSegment", "P-touch", (4.0, 1.0, 2.0), (1.0, 0.1, 0.1)),
      ("IfcPipeSegment", "P-through", (4.0, 2.0, 1.0), (3.0, 0.1, 0.1)),
  ]:
    e = api.run("root.create_entity", f, ifc_class=cls, name=name)
    corner = f.createIfcAxis2Placement2D(
        f.createIfcCartesianPoint((x / 2, y / 2)))
    solid = f.createIfcExtrudedAreaSolid(
        f.createIfcRectangleProfileDef("AREA", None, corner, x, y),
        f.createIfcAxis2Placement3D(
            f.createIfcCartesianPoint((0.0, 0.0, 0.0))),
        f.createIfcDirection((0.0, 0.0, 1.0)), z)
    api.run("geometry.assign_representation", f, product=e,
            representation=f.createIfcShapeRepresentation(
                body, "Body", "SweptSolid", [solid]))
    m = np.eye(4)
    m[:3, 3] = at
    api.run("geometry.edit_object_placement", f, product=e, matrix=m)
  f.write(path)


def test_ifc():
  with tempfile.TemporaryDirectory() as d:
    path = os.path.join(d, "m.ifc")
    make_ifc(path)
    out = subprocess.run([sys.executable, checks.__file__, "--ifc", path],
                         capture_output=True, text=True, check=True).stdout
    report = json.loads(out.split("IFC_REPORT ")[1])
    assert report["clash_count"] == 1, report
    assert "P-through" in report["clashes"][0] and "W1" in report["clashes"][0]


class FakeSession:
  """Just enough of taskbridge.Session: files in a dict, cp and nothing else."""

  def __init__(self, files):
    self.files = dict(files)
    self.instruction = "Write /app/output/r.json and /app/output/m.docx."
    self.workdir = "/app"
    self.limits = {}
    self.logs = []

  def time_left(self):
    return 3600.0

  async def log(self, text):
    self.logs.append(text)

  async def read_result(self, path):
    if path not in self.files:
      return {"ok": False, "error": f"No such file or directory: {path}"}
    data = self.files[path]
    return {"ok": True, "size": len(data), "truncated": False,
            "content_b64": __import__("base64").b64encode(data).decode()}

  async def exec(self, command, timeout=0):
    del timeout
    for part in command.replace(";", " &&").split(" && "):
      words = part.split()
      if words[0] in ("cp", "mv"):
        if words[2] not in self.files:
          return {"exit_code": 1, "output": ""}
        self.files[words[3]] = self.files[words[2]]
    return {"exit_code": 0, "output": ""}


def test_keep_and_restore():
  async def run():
    r, m, s = "/app/output/r.json", "/app/output/m.docx", "/app/output/s.txt"
    docx = engtools.markdown_to_docx("# Memo\n\nDone.")
    session = FakeSession({r: b'{"ok": 1}', m: docx, s: b"scratch"})
    agent = harness.Agent(session)
    broken, _ = await agent.check_outputs([r, m, s])
    assert not broken and set(agent.kept) == {r, m, s}
    # one deliverable breaks, one disappears, and a scratch file is removed
    session.files[r] = b'{"ok": '
    del session.files[m], session.files[s]
    broken, _ = await agent.check_outputs([r])
    assert list(broken) == [r]
    await agent.restore()
    assert session.files[r] == b'{"ok": 1}' and session.files[m] == docx
    assert s not in session.files, "a removed scratch file stays removed"
    # a later good version replaces the copy, and restore leaves it alone
    session.files[r] = b'{"ok": 2}'
    await agent.check_outputs([r])
    await agent.restore()
    assert session.files[r] == b'{"ok": 2}'
    await harness.READER.close()
  asyncio.run(run())


def test_file_arguments():
  async def run():
    agent = harness.Agent(FakeSession({"/app/a.txt": b"hi"}))
    args = {"a": ["@file_base64:/app/a.txt"], "b": {"c": "@file_text:/app/a.txt"},
            "d": "mail @file_text:/app/a.txt", "e": 3}
    assert await agent.file_args(args) == {
        "a": ["aGk="], "b": {"c": "hi"}, "d": "mail @file_text:/app/a.txt",
        "e": 3}
    try:
      await agent.file_args("@file_text:/app/none.txt")
    except taskbridge.TaskError:
      pass
    else:
      raise AssertionError("a missing file must be an error")
  asyncio.run(run())


def test_coverage_and_token_cap():
  agent = harness.Agent(FakeSession({}))
  agent.inventory = [(9, "/app/files/a.pdf"), (9, "/app/files/b.pdf"),
                     (9, "/app/files/c.docx"), (9, "/app/files/d.xlsx"),
                     (9, "/app/run.py")]
  agent.touched = json.dumps({"path": "/app/files/a.pdf"}) + json.dumps(
      {"command": "for f in files/*.docx; do cat $f; done"})
  missed = agent.coverage(["/app/files/d.xlsx"])
  assert missed == "- /app/files/b.pdf", missed
  assert not agent.over_budget()
  agent.totals["input"] = harness.TASK_TOKEN_CAP
  assert agent.over_budget()


def test_what_counts_as_reading():
  """A list of the files is not a look into them, but a script is."""
  names = "- plan.pdf\n- memo.docx"
  for name, args, read_it in [
      ("write_file", {"path": "/tmp/files.md", "content": names}, False),
      ("write_file", {"path": "/tmp/r.py", "content": "open('plan.pdf')"}, True),
      ("write_office", {"path": "/o/a.docx", "content": names}, False),
      ("notes", {"action": "add", "text": names}, False),
      ("bash", {"command": f"cat > /tmp/n.md << 'EOF'\n{names}\nEOF\nls"}, False),
      ("bash", {"command": f"cat << EOF >> /tmp/n.txt\n{names}\nEOF"}, False),
      ("bash", {"command": "cat > r.py << 'EOF'\nopen('plan.pdf')\nEOF"}, True),
      ("bash", {"command": "python3 << 'EOF'\nopen('plan.pdf')\nEOF"}, True),
      ("bash", {"command": "cat > n.md << EOF\nx\nEOF\npdftotext plan.pdf"}, True),
      ("read_document", {"path": "in/plan.pdf"}, True),
  ]:
    assert ("plan.pdf" in json.dumps(harness.reads(name, args))) == read_it, args


def test_near_names():
  async def run():
    agent = harness.Agent(FakeSession({}))
    agent.inventory = [(9, "/app/survey/2025-10_first_survey.csv"),
                       (9, "/app/basis/old/criteria_rev2.docx"),
                       (9, "/app/basis/criteria_rev3.docx")]
    for path, found in [
        ("/app/survey/2025-10-first_survey.csv",
         "/app/survey/2025-10_first_survey.csv"),
        ("/app/basis/criteria_rev2.docx",
         "/app/basis/old/criteria_rev2.docx, /app/basis/criteria_rev3.docx"),
        ("/app/other.txt", ""),
    ]:
      text = await agent.run_tool("read_document", {"path": path})
      assert text.startswith("error: ") and "No such file" in text, text
      assert text.endswith(f" (similar: {found})" if found else path), text
    await harness.READER.close()
  asyncio.run(run())


def test_absent_names():
  async def run():
    out = "/app/output/submission.zip"
    session = FakeSession({out: archive(deck__calc_dot_xlsx=b"x")})
    session.instruction = (
        "Deliver `output/submission.zip` with Calc.xlsx, s-101.dxf and one"
        " *.csv per floor. The loads are in files/spec.pdf (v1.2, see"
        " https://example.com/).")
    agent = harness.Agent(session)
    agent.inventory = [(9, "/app/files/spec.pdf")]
    await agent.check_outputs([out])
    assert agent.absent([out]) == "s-101.dxf", agent.absent([out])
    await harness.READER.close()
  asyncio.run(run())


def test_audit_guard():
  """The script that undoes the auditor's changes, in a real shell."""
  with tempfile.TemporaryDirectory() as d:
    harness.AUDIT_KEEP, harness.AUDIT_DIR = d + "/keep", d + "/audit"
    names = ["a.txt", "b 'quoted'.txt", "gone.txt", "same.txt"]
    files = [os.path.join(d, n) for n in names]
    for f in files:
      with open(f, "w", encoding="utf-8") as h:
        h.write("good " + os.path.basename(f))
    sh = lambda text: subprocess.run(
        ["bash", "-c", text], capture_output=True, text=True, check=True).stdout
    sh(harness.Agent.guard(files + [d + "/never.txt"], True))
    with open(files[0], "w", encoding="utf-8") as h:
      h.write("changed")
    with open(files[1], "a", encoding="utf-8") as h:
      h.write("!")
    os.remove(files[2])
    undone = sh(harness.Agent.guard(files + [d + "/never.txt"], False))
    assert undone.splitlines() == files[:3], undone
    for f in files:
      with open(f, encoding="utf-8") as h:
        assert h.read() == "good " + os.path.basename(f)
    assert not os.path.exists(d + "/keep")
    assert sh(harness.Agent.guard([], True) + "\n"
              + harness.Agent.guard([], False)) == ""


@in_folder
async def test_every_file_is_known(d):
  for n in range(360):
    write(f"{d}/in/{n:03d}.txt", "The limit is 480 A.\n" * (n == 359))
  agent = harness.Agent(Session(d))
  shown = await agent.probe()
  assert "/in/349.txt" in shown and "/in/350.txt" not in shown, shown[-300:]
  assert "(10 more; list them" in shown
  paths = [path for _, path in agent.inventory]
  assert len(paths) == len(set(paths)) == 360 and f"{d}/in/359.txt" in paths
  files, harness.INDEX_FILES = harness.INDEX_FILES, 400
  try:
    assert "359.txt" in await agent.search_documents("480 A")
  finally:
    harness.INDEX_FILES = files


if __name__ == "__main__":
  for name, fn in list(globals().items()):
    if name.startswith("test_"):
      fn()
      print("ok", name)
