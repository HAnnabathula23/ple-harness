"""Tests the tables made of drawings, models and archives, on made-up files.

Run: python tests/test_cadtools.py (or python -m pytest tests).
"""

import asyncio
import io
import os
import subprocess
import sys
import tempfile
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cadtools  # noqa: E402
import checks  # noqa: E402
import engtools  # noqa: E402
import harness  # noqa: E402
from test_checks import FakeSession, archive  # noqa: E402


def make_dxf(lines: int = 4) -> bytes:
  """A small framing plan: grid, slab outline, a unit, dimensions and notes."""
  import ezdxf

  doc = ezdxf.new("R2010", setup=True)
  doc.header["$INSUNITS"] = 2
  msp = doc.modelspace()
  for n in range(lines):
    msp.add_line((n * 30, 0), (n * 30, 60), dxfattribs={"layer": "GRID"})
    msp.add_circle((n * 30, 64), 2, dxfattribs={"layer": "GRID"})
    msp.add_text(str(n + 1), dxfattribs={"layer": "GRID"}).set_placement(
        (n * 30, 64), align=ezdxf.enums.TextEntityAlignment.MIDDLE_CENTER)
  msp.add_lwpolyline([(0, 0), (90, 0), (90, 60), (0, 60)], close=True,
                     dxfattribs={"layer": "DECK"})
  msp.add_mtext("ZONE A:\\P1.5B22, 36/7 PATTERN",
                dxfattribs={"layer": "NOTES", "insert": (10, 30)})
  msp.add_linear_dim((0, -5), (0, 0), (30, 0),
                     dxfattribs={"layer": "DIMS"}).render()
  msp.add_linear_dim((0, -9), (0, 0), (90, 0), text="90 FT CLR",
                     dxfattribs={"layer": "DIMS"}).render()
  block = doc.blocks.new("RTU")
  block.add_lwpolyline([(0, 0), (8, 0), (8, 5), (0, 5)], close=True)
  block.add_text("CURB")
  block.add_attdef("TAG", (0, 0))
  msp.add_blockref("RTU", (40, 20), dxfattribs={
      "layer": "MECH", "rotation": 90}).add_auto_attribs(
          {"TAG": "RTU-1 9,200 LB"})
  doc.layout("Layout1").add_text("SHEET S-101 REV B")
  out = io.StringIO()
  doc.write(out)
  return out.getvalue().encode()


def test_dxf_tables():
  text = cadtools.dxf_text(make_dxf())
  for row in (
      "units: feet",
      "layer GRID: 4 LINE, 4 CIRCLE, 4 TEXT",
      "GRID | 60, 64 | 3",
      "NOTES | 10, 30 | ZONE A: / 1.5B22, 36/7 PATTERN",
      "DIMS | 30 | 0, 0 -> 30, 0",
      'DIMS | 90 (text "90 FT CLR") | 0, 0 -> 90, 0',
      "MECH | RTU | 40, 20 | turned 90 deg | TAG=RTU-1 9,200 LB",
      "DECK | area 5400 | 90 x 60 | (0, 0) (90, 0) (90, 60) (0, 60)",
      "GRID | radius 2 | centre 30, 64",
      "GRID | length 60 | (30, 0) (30, 60)",
      "--- layout Layout1 ---",
      "SHEET S-101 REV B",
      "RTU | CURB",
  ):
    assert row in text, (row, text)
  assert "could not be read" not in text


def test_dxf_encodings():
  """Special characters survive a file that states another encoding."""
  import ezdxf

  for version in ("R12", "R2010"):
    doc = ezdxf.new(version)
    doc.modelspace().add_text(
        "\u00d812 @ 90\u00b0", dxfattribs={"layer": "CAF\u00c9"})
    out = io.StringIO()
    doc.write(out)
    for encoding in ("utf-8", "cp1252"):
      data = out.getvalue().encode(encoding)
      for only in (None, "caf\u00e9"):
        text = cadtools.dxf_text(data, only)
        assert "CAF\u00c9 | 0, 0 | \u00d812 @ 90\u00b0" in text, ascii(text)


def test_dxf_one_layer_and_limits():
  data = make_dxf(300)
  text = cadtools.dxf_text(data)
  assert "== lines (layer | length | points): 300" in text
  assert "[... 180 more: read one layer" in text
  text = cadtools.dxf_text(data, "grid")  # layer names ignore case
  assert "(8970, 0) (8970, 60)" in text and "DECK" not in text
  assert "layers in use: DECK, DIMS, GRID, MECH, NOTES" in cadtools.dxf_text(
      data, "WALLS")
  words = cadtools.dxf_text(data, words=True)
  assert "ZONE A" in words and "== lines" not in words


def test_dxf_problems():
  import ezdxf

  data = make_dxf()
  assert cadtools.dxf_problems(data) == ([], [])
  windows = data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
  assert cadtools.dxf_problems(windows) == ([], [])
  assert cadtools.dxf_problems(data[: len(data) // 2])[0]
  assert cadtools.dxf_problems(b"a drawing")[0]
  out = io.StringIO()
  ezdxf.new().write(out)
  bad, notes = cadtools.dxf_problems(out.getvalue().encode())
  assert not bad and "empty" in notes[0]
  # hand-written, without the tables a CAD program expects
  plain = b"0\nSECTION\n2\nENTITIES\n0\nLINE\n8\n0\n10\n0\n20\n0\n11\n5\n21\n0\n0\nENDSEC\n0\nEOF\n"
  bad, _ = cadtools.dxf_problems(plain)
  assert not bad and "length 5" in cadtools.dxf_text(plain)


def make_building(path: str) -> None:
  """A storey with a grid, two steel beams of one type and a sloped one."""
  import ifcopenshell.api as api
  import numpy as np

  f = api.run("project.create_file", version="IFC4")
  project = api.run("root.create_entity", f, ifc_class="IfcProject", name="Hall")
  api.run("unit.assign_unit", f, length={"is_metric": True, "raw": "MILLIMETERS"})
  model = api.run("context.add_context", f, context_type="Model")
  body = api.run("context.add_context", f, context_type="Model",
                 context_identifier="Body", target_view="MODEL_VIEW",
                 parent=model)
  parent = project
  for kind, name in (("IfcSite", "Site"), ("IfcBuilding", "B1"),
                     ("IfcBuildingStorey", "Roof")):
    e = api.run("root.create_entity", f, ifc_class=kind, name=name)
    api.run("aggregate.assign_object", f, products=[e], relating_object=parent)
    parent = e
  parent.Elevation = 6000.0

  def point(*xyz):
    return f.createIfcCartesianPoint([float(v) for v in xyz])

  def axis(tag, a, b):
    return f.createIfcGridAxis(tag, f.createIfcPolyline([point(*a), point(*b)]),
                               True)

  grid = api.run("root.create_entity", f, ifc_class="IfcGrid", name="Grid")
  grid.UAxes = [axis("1", (0, 0), (0, 9000)), axis("2", (8000, 0), (8000, 9000))]
  grid.VAxes = [axis("A", (0, 0), (8000, 0))]
  api.run("geometry.edit_object_placement", f, product=grid, matrix=np.eye(4))

  steel = api.run("material.add_material", f, name="A992")
  shape = f.createIfcIShapeProfileDef(
      "AREA", "W310x39", None, 165.0, 310.0, 5.8, 9.7)
  kind = api.run("root.create_entity", f, ifc_class="IfcBeamType", name="B-1")
  way = f.createIfcAxis2Placement3D(
      point(0, 0, 0), f.createIfcDirection((1.0, 0.0, 0.0)),
      f.createIfcDirection((0.0, 1.0, 0.0)))
  up = f.createIfcDirection((0.0, 0.0, 1.0))
  solid = f.createIfcExtrudedAreaSolid(shape, way, up, 8000.0)
  whole = f.createIfcRepresentationMap(
      f.createIfcAxis2Placement3D(point(0, 0, 0)),
      f.createIfcShapeRepresentation(body, "Body", "SweptSolid", [solid]))
  move = f.createIfcCartesianTransformationOperator3D(
      None, None, point(0, 0, 0), 1.0, None)
  for n, y in enumerate((0.0, 4500.0)):
    beam = api.run("root.create_entity", f, ifc_class="IfcBeam", name=f"BM{n}")
    beam.Tag = f"10{n}"
    api.run("type.assign_type", f, related_objects=[beam], relating_type=kind)
    api.run("geometry.assign_representation", f, product=beam,
            representation=f.createIfcShapeRepresentation(
                body, "Body", "MappedRepresentation",
                [f.createIfcMappedItem(whole, move)]))
    m = np.eye(4)
    m[:3, 3] = (0, y, 6000)
    api.run("geometry.edit_object_placement", f, product=beam, matrix=m,
            is_si=False)
    api.run("spatial.assign_container", f, products=[beam],
            relating_structure=parent)
    api.run("material.assign_material", f, products=[beam], material=steel)
    pset = api.run("pset.add_pset", f, product=beam, name="Pset_BeamCommon")
    api.run("pset.edit_pset", f, pset=pset,
            properties={"LoadBearing": True, "Span": 8000.0})
  slope = api.run("root.create_entity", f, ifc_class="IfcMember", name="Brace")
  api.run("geometry.assign_representation", f, product=slope,
          representation=f.createIfcShapeRepresentation(
              body, "Body", "SweptSolid", [f.createIfcExtrudedAreaSolid(
                  f.createIfcCircleProfileDef("AREA", "R50", None, 50.0),
                  None, f.createIfcDirection((3.0, 0.0, 4.0)), 5000.0)]))
  api.run("geometry.edit_object_placement", f, product=slope, matrix=np.eye(4))
  f.write(path)


def test_ifc_tables():
  with tempfile.TemporaryDirectory() as d:
    path = os.path.join(d, "m.ifc")
    make_building(path)
    text = cadtools.ifc_text(path)
    for row in (
        "[IFC model, IFC4, lengths in millimetres; 3 elements]",
        "project: Hall",
        "Roof | 6000",
        "2 | (8000, 0) -> (8000, 9000)",
        "A | (0, 0) -> (8000, 0)",
        "BM1 [101] | type B-1 | section W310x39",
        "(0, 4500, 6000) -> (8000, 4500, 6000), length 8000",
        "x 0 to 8000, y 4417.5 to 4582.5, z 5845 to 6155 | A992 | on Roof",
        "Pset_BeamCommon: LoadBearing=True, Span=8000",
        "Brace | section R50 Radius=50",
        "(0, 0, 0) -> (3000, 0, 4000), length 5000",
    ):
      assert row in text, (row, text)
    beams = cadtools.ifc_text(path, "ifcbeam")
    assert "BM0" in beams and "Brace" not in beams and "Roof | 6000" not in beams
    assert "IfcBeam (2), IfcMember (1)" in cadtools.ifc_text(path, "IfcWall")
    # a parent type stands for the types below it
    assert "3 elements" in cadtools.ifc_text(path, "IfcBuiltElement") or (
        "3 elements" in cadtools.ifc_text(path, "IfcBuildingElement"))
    # data it cannot handle leaves a gap, not an error
    def odd(*_):
      raise ValueError("odd data")
    names = ("_material", "_properties", "_ends", "_grids", "_ifc_unit")
    kept = {n: getattr(cadtools, n) for n in names}
    try:
      for n in names:
        setattr(cadtools, n, odd)
      text = cadtools.ifc_text(path)
    finally:
      for n, fn in kept.items():
        setattr(cadtools, n, fn)
    assert "BM1 [101] | type B-1 | section W310x39" in text, text
    assert "Brace | section R50 Radius=50" in text and "Roof | 6000" in text
    out = subprocess.run(
        [sys.executable, cadtools.__file__, "--ifc", path, "400", "IfcMember"],
        capture_output=True, text=True, check=True).stdout
    assert "Brace" in out and "BM0" not in out


def test_zip_text():
  data = archive(calc_dot_json=b'{"a": 1}', d__plan_dot_dxf=make_dxf(),
                 notes_dot_md=b"word " * 3000)
  text = engtools.to_text("submission.zip", data)
  assert "[zip archive, 3 files]" in text and "=== calc.json ===" in text
  assert "TAG=RTU-1" in text and 'read it with sheet="notes.md"' in text
  text = engtools.to_text("submission.zip", data, sheet="notes.md")
  assert text.count("word") == 3000 and "RTU-1" not in text
  assert "it holds: calc.json" in engtools.to_text("s.zip", data, sheet="x.csv")
  seen = {checks.crc(b'{"a": 1}')}
  assert "=== calc.json ===" not in engtools.zip_text(data, skip=seen)


def test_check_archive_members():
  good = archive(calc_dot_json=b'{"a": 1}', plan_dot_dxf=make_dxf())
  assert checks.check_file("s.zip", good) == ([], [])
  bad = archive(calc_dot_json=b'{"a": 1', plan_dot_dxf=b"not a drawing")
  broken, _ = checks.check_file("s.zip", bad)
  assert len(broken) == 2 and broken[0].startswith("its calc.json does not open")
  assert checks.check_file("s.zip", bad, members=False) == ([], [])
  _, notes = checks.check_file(
      "s.zip", archive(memo_dot_md=b"Drift ratio: TBD"))
  assert "in its memo.md: 1 line(s) look like leftovers" in notes[0], notes


def test_agent_reads_cad_and_archives():
  async def run():
    plan, zipped = "/app/files/plan.dxf", "/app/output/submission.zip"
    memo, model = "/app/output/memo.md", "/app/files/m.ifc"
    with tempfile.TemporaryDirectory() as d:
      make_building(os.path.join(d, "m.ifc"))
      with open(os.path.join(d, "m.ifc"), "rb") as f:
        ifc = f.read()
    bad = archive(memo_dot_md=b"Pressure 120 kPa.", table_dot_csv=b"F1,3.3",
                  r_dot_json=b"{")
    session = FakeSession({plan: make_dxf(), model: ifc, zipped: bad,
                           memo: b"Pressure 120 kPa."})
    agent = harness.Agent(session)
    text = await agent.read_document(plan, sheet="MECH")
    assert "RTU-1" in text and "GRID" not in text
    text = await agent.read_document(model, sheet="IfcMember", max_rows=5)
    assert "Brace" in text and "BM0" not in text
    session.files["/app/files/x.ifc"] = b"not a model"
    try:
      await agent.read_document("/app/files/x.ifc")
    except ValueError as exc:
      assert "could not list the file" in str(exc)
    else:
      raise AssertionError("a broken model must be an error")
    agent.inventory = [(len(session.files[plan]), plan)]
    assert plan in await agent.search_documents("36/7 pattern")
    # the reviewer sees each file once, the archive's own files included
    asked = []

    async def audit(messages, code, *_):
      assert not code, "no shell for the auditor when the copies failed"
      asked.append(messages[1]["content"])
      return "fine"

    agent.audit = audit
    scratch = [f"/app/output/a{n}.txt" for n in range(20)]
    session.files.update({f: b"scratch" for f in scratch})
    agent.named = [memo]
    await agent.review(scratch + [memo, zipped], "Done.")
    assert asked[0].count("Pressure 120 kPa.") == 1 and "F1,3.3" in asked[0]
    assert "memo.md (17 bytes), same as the file on disk" in asked[0]
    order = [asked[0].index(f'path="{p}"') for p in (zipped, memo, scratch[0])]
    assert order == sorted(order), "archives, then the named files"
    # one bad file inside sends the agent back, but the archive stays
    broken, _ = await agent.check_outputs([zipped])
    assert "its r.json does not open" in broken[zipped][0]
    agent.kept = {zipped: "/tmp/kept"}
    session.files["/tmp/kept"] = archive(old_dot_txt=b"old")
    await agent.restore()
    assert session.files[zipped] == bad
    session.files[zipped] = bad[:-30]
    await agent.restore()
    assert session.files[zipped] == session.files["/tmp/kept"]
    await harness.READER.close()
  asyncio.run(run())


if __name__ == "__main__":
  for name, fn in list(globals().items()):
    if name.startswith("test_") and callable(fn):
      fn()
      print("ok", name)
