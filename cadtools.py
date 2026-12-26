# Copyright 2026 The ple-harness authors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""CAD drawings (DXF) and building models (IFC) as tables of text.

Their source text is useless to a language model: coordinates come as chains of
references or as numbered codes, one per line. These functions list what an
engineer reads off a drawing or a model: labels, dimensions, outlines with
their areas, members with their section and end points, in the file's own units.

- `dxf_text(data, only, max_rows)`: a drawing's layers, texts, dimensions,
  blocks, outlines, lines and circles.
- `ifc_text(path, only, max_rows)`: a model's storeys, grids and elements.
- `dxf_problems(data)`: whether a drawing opens, and signs that it is empty.

`python cadtools.py --dxf|--dxf-words|--ifc FILE ROWS [LAYER or TYPE]` prints
the tables from a process of its own, so that a heavy file can be stopped.
"""

from __future__ import annotations

import collections
import io
import math
import re
import sys
import time
import zipfile
from typing import Any, Iterable

DXF_UNITS = {
    1: "inches", 2: "feet", 4: "millimetres", 5: "centimetres", 6: "metres",
    8: "microinches", 10: "yards", 14: "decimetres",
}
# rows of lines, outlines and circles shown unless one layer or type is asked
SHAPE_ROWS = 120
MAX_DXF_BYTES = 60_000_000
MAX_CORNERS = 24
# seconds the shapes of an IFC model may take
GEOMETRY_SEC = 60
MAX_SHAPES = 5000


def _n(value: float) -> str:
  """Formats a coordinate or length: at most four decimals, no trailing 0s."""
  text = f"{value:.4f}".rstrip("0").rstrip(".")
  return "0" if text in ("-0", "") else text


def _xy(p: Any) -> str:
  """Formats a point; the height only when it is not 0."""
  x, y, z = (*p, 0.0)[:3]
  return ", ".join(_n(v) for v in ((x, y, z) if abs(z) > 1e-6 else (x, y)))


def _table(title: str, rows: Iterable[str], most: int, hint: str) -> list[str]:
  """A heading and its rows, cut at `most` with a note on how to see more."""
  rows = list(rows)
  if not rows:
    return []
  out = ["", f"== {title}: {len(rows)}"] + rows[:most]
  if len(rows) > most:
    out.append(f"[... {len(rows) - most} more: {hint}]")
  return out


def _quiet(fn: Any, *args: Any) -> Any:
  """Returns fn(*args), or None for data it cannot handle.

  One odd element must not keep the agent from the rest of a model.
  """
  try:
    return fn(*args)
  except Exception:  # pylint: disable=broad-exception-caught
    return None


def _mend(text: str) -> str:
  """Repairs labels of a drawing saved in another encoding than it states."""
  text = re.sub(
      "[\udc80-\udcff]+",
      lambda m: m.group()
      .encode("ascii", "surrogateescape")
      .decode("cp1252", "replace"),
      text,
  )

  def cell(value: str) -> str:
    try:
      return value.encode("cp1252").decode("utf-8")
    except UnicodeError:
      return value

  return "\n".join(
      row if row.isascii() else " | ".join(map(cell, row.split(" | ")))
      for row in text.split("\n")
  )


# --- DXF ----------------------------------------------------------------------


def _open_dxf(data: bytes) -> tuple[Any, Any]:
  """Opens a drawing, repairing what can be repaired; returns (doc, auditor)."""
  from ezdxf import recover  # pylint: disable=g-import-not-at-top

  return recover.read(io.BytesIO(data))


def _dxf_label(e: Any) -> tuple[Any, str]:
  """Returns (position, text) of a text-like entity, or (None, "")."""
  kind = e.dxftype()
  if kind in ("TEXT", "ATTRIB", "ATTDEF"):
    text = e.plain_text() if hasattr(e, "plain_text") else e.dxf.text
    at = e.dxf.insert
    if e.dxf.get("halign", 0) or e.dxf.get("valign", 0):
      at = e.dxf.get("align_point", at)
    return at, text
  if kind == "MTEXT":
    return e.dxf.insert, e.plain_text()
  if kind in ("MULTILEADER", "MLEADER"):
    tips = [
        line.vertices[0]
        for leader in e.context.leaders
        for line in leader.lines
        if line.vertices
    ]
    text = e.get_mtext_content() if e.has_mtext_content else ""
    return (tips[0] if tips else e.context.base_point), text
  return None, ""


def _corners(e: Any) -> tuple[list[Any], bool]:
  """Returns a polyline's points in world coordinates and whether it closes."""
  if e.dxftype() == "LWPOLYLINE":
    points = list(e.vertices_in_wcs())
    closed = bool(e.closed)
  else:
    if not (e.is_2d_polyline or e.is_3d_polyline):
      return [], False
    points = list(e.points_in_wcs()) if e.is_2d_polyline else list(e.points())
    closed = bool(e.is_closed)
  if len(points) > 3 and points[0].isclose(points[-1]):
    points, closed = points[:-1], True
  return points, closed


def _area(points: list[Any]) -> float:
  return abs(sum(
      a[0] * b[1] - b[0] * a[1]
      for a, b in zip(points, points[1:] + points[:1])
  )) / 2


def _dimension(e: Any) -> str:
  """Describes a dimension: its value, its text if typed over, its points."""
  try:
    value = e.get_measurement()
    value = _n(value) if isinstance(value, (int, float)) else _xy(value)
  except Exception:  # pylint: disable=broad-exception-caught
    value = "?"
  text = (e.dxf.get("text", "") or "").strip()
  out = f"{value}"
  if text not in ("", "<>"):
    out += f' (text "{" ".join(text.split())}")'
  a, b = e.dxf.get("defpoint2"), e.dxf.get("defpoint3")
  if a is not None and b is not None:
    out += f" | {_xy(a)} -> {_xy(b)}"
  return out


class _Layout:
  """The entities of one layout, sorted into tables."""

  def __init__(self, layout: Any, only: str | None):
    self.counts: dict[str, collections.Counter[str]] = {}
    self.texts: list[tuple[float, float, str]] = []
    self.tables: list[str] = []
    self.dims: list[str] = []
    self.blocks: list[str] = []
    self.closed: list[str] = []
    self.lines: list[str] = []
    self.rounds: list[str] = []
    self.fills: list[str] = []
    self.used: set[str] = set()
    self.damaged = 0  # entities that could not be read
    for e in layout:
      layer = _mend(e.dxf.get("layer", "0"))
      self.counts.setdefault(layer, collections.Counter())[e.dxftype()] += 1
      if only and layer.lower() != only.lower():
        continue
      try:
        self.add(e, layer)
      except Exception:  # pylint: disable=broad-exception-caught
        self.damaged += 1

  def add(self, e: Any, layer: str) -> None:
    """Puts one entity into its table."""
    kind = e.dxftype()
    at, text = _dxf_label(e)
    if at is not None:
      self.label(layer, at, text)
    elif kind == "DIMENSION":
      self.dims.append(f"{layer} | {_dimension(e)}")
    elif kind == "INSERT":
      self.used.add(e.dxf.name)
      row = f"{layer} | {e.dxf.name} | {_xy(e.ocs().to_wcs(e.dxf.insert))}"
      if abs(e.dxf.get("rotation", 0)) > 1e-6:
        row += f" | turned {_n(e.dxf.rotation)} deg"
      tags = [f"{a.dxf.tag}={' '.join(a.dxf.text.split())}" for a in e.attribs]
      self.blocks.append(row + (" | " + ", ".join(tags) if tags else ""))
    elif kind in ("LWPOLYLINE", "POLYLINE"):
      points, closed = _corners(e)
      if not points:
        return
      shown = " ".join(f"({_xy(p)})" for p in points[:MAX_CORNERS])
      if len(points) > MAX_CORNERS:
        shown += f" ... {len(points)} corners"
      if closed:
        xs, ys = [p[0] for p in points], [p[1] for p in points]
        self.closed.append(
            f"{layer} | area {_n(_area(points))} |"
            f" {_n(max(xs) - min(xs))} x {_n(max(ys) - min(ys))} | {shown}"
        )
      else:
        length = sum(math.dist(a, b) for a, b in zip(points, points[1:]))
        self.lines.append(f"{layer} | length {_n(length)} | {shown}")
    elif kind == "LINE":
      a, b = e.dxf.start, e.dxf.end
      self.lines.append(
          f"{layer} | length {_n(math.dist(a, b))} | ({_xy(a)}) ({_xy(b)})"
      )
    elif kind in ("CIRCLE", "ARC"):
      row = f"{layer} | radius {_n(e.dxf.radius)} | centre"
      row += f" {_xy(e.ocs().to_wcs(e.dxf.center))}"
      if kind == "ARC":
        row += f" | {_n(e.dxf.start_angle)} to {_n(e.dxf.end_angle)} deg"
      self.rounds.append(row)
    elif kind == "HATCH":
      points = [
          v
          for path in e.paths
          for v in (getattr(path, "vertices", None) or ())
      ]
      row = f"{layer} | {'solid' if e.dxf.solid_fill else e.dxf.pattern_name}"
      if points:
        xs, ys = [p[0] for p in points], [p[1] for p in points]
        row += (
            f" | x {_n(min(xs))} to {_n(max(xs))},"
            f" y {_n(min(ys))} to {_n(max(ys))}"
        )
      self.fills.append(row)
    elif kind == "ACAD_TABLE":
      from ezdxf.entities import acad_table  # pylint: disable=g-import-not-at-top

      self.tables += [
          " | ".join(" ".join(str(c).split()) for c in row)
          for row in acad_table.read_acad_table_content(e)
      ]

  def label(self, layer: str, at: Any, text: str) -> None:
    text = " / ".join(t.strip() for t in str(text).splitlines() if t.strip())
    if text:
      self.texts.append((-at[1], at[0], f"{layer} | {_xy(at)} | {text}"))

  def rows(self, max_rows: int, only: str | None, words: bool) -> list[str]:
    """The layout's tables, texts first; `words` leaves the shapes out."""
    most = max_rows if only else min(max_rows, SHAPE_ROWS)
    hint = (
        "raise max_rows" if only else 'read one layer with sheet="<its name>"'
    )
    # as one reads a drawing: from the top down, then from left to right
    texts = [row for *_, row in sorted(self.texts)]
    out = _table("texts (layer | x, y | text)", texts, max_rows, hint)
    out += _table("tables, row by row", self.tables, max_rows, hint)
    out += _table(
        "dimensions (layer | value | from -> to)", self.dims, max_rows, hint
    )
    out += _table(
        "blocks (layer | name | x, y | attributes)", self.blocks, max_rows, hint
    )
    if words:
      return out
    out += _table(
        "closed outlines (layer | area | width x height | corners)",
        self.closed, most, hint,
    )
    out += _table(
        "circles and arcs (layer | radius | centre)", self.rounds, most, hint
    )
    out += _table("lines (layer | length | points)", self.lines, most, hint)
    out += _table("hatches (layer | pattern | extent)", self.fills, most, hint)
    return out


def dxf_text(
    data: bytes,
    only: str | None = None,
    max_rows: int = 400,
    words: bool = False,
) -> str:
  """Lists what a DXF drawing shows.

  Args:
    data: The file's bytes.
    only: One layer to show, with every shape on it; default all layers, with
      at most `SHAPE_ROWS` rows for each kind of shape.
    max_rows: Most rows of a table.
    words: Whether to leave the shapes out (for a text index).

  Returns:
    The drawing's units, extents and layers, then its tables.
  """
  if len(data) > MAX_DXF_BYTES:
    return (
        f"the drawing has {len(data)} bytes, too many for this tool: read it"
        " in the container with ezdxf"
    )
  from ezdxf import bbox  # pylint: disable=g-import-not-at-top

  doc, _ = _open_dxf(data)
  model = _Layout(doc.modelspace(), only)
  sheets = [
      (name, _Layout(doc.layout(name), only))
      for name in doc.layout_names_in_taborder()
      if name != "Model"
  ]
  if only and not any(
      layer.lower() == only.lower()
      for part in [model] + [s for _, s in sheets]
      for layer in part.counts
  ):
    return _mend(
        f"nothing is drawn on a layer named {only}; layers in use: "
        + ", ".join(sorted(model.counts))
    )
  units = DXF_UNITS.get(doc.header.get("$INSUNITS", 0), "not stated")
  total = sum(sum(c.values()) for c in model.counts.values())
  out = [f"[DXF drawing, {doc.acad_release}, units: {units}; {total} entities]"]
  try:
    box = bbox.extents(doc.modelspace(), fast=True)
    if box.has_data:
      low, high = box.extmin, box.extmax
      out.append(
          f"extents: x {_n(low[0])} to {_n(high[0])},"
          f" y {_n(low[1])} to {_n(high[1])}"
      )
  except Exception:  # pylint: disable=broad-exception-caught
    pass  # a damaged entity
  if only:
    out.append(f"only layer {only}")
  else:
    out += [
        f"layer {layer}: " + ", ".join(f"{n} {k}" for k, n in c.most_common())
        for layer, c in sorted(model.counts.items())
    ]
  for block in doc.blocks:
    if block.block and block.block.is_xref:
      out.append(
          f"external drawing {block.name}: {block.block.dxf.get('xref_path')}"
      )
  if model.damaged:
    out.append(f"[{model.damaged} of these entities could not be read]")
  out += model.rows(max_rows, only, words)
  used = set(model.used)
  for name, sheet in sheets:
    rows = sheet.rows(max_rows, only, words)
    if rows:
      out += ["", f"--- layout {name} ---"] + rows
    used |= sheet.used
  inside = []
  for name in sorted(used):
    block = doc.blocks.get(name)
    for e in block if block is not None and not name.startswith("*") else ():
      if e.dxftype() in ("TEXT", "MTEXT"):
        text = " ".join(_dxf_label(e)[1].split())
        if text:
          inside.append(f"{name} | {text}")
  if not only:
    out += _table("texts inside blocks (block | text)", inside, max_rows, "")
  return _mend("\n".join(out))


def dxf_problems(data: bytes) -> tuple[list[str], list[str]]:
  """Checks a drawing the agent wrote.

  Args:
    data: The file's bytes.

  Returns:
    (broken, notes): why CAD software would refuse it, and signs that it is
    unfinished.
  """
  import ezdxf  # pylint: disable=g-import-not-at-top

  if len(data) > MAX_DXF_BYTES:
    return [], []
  if data.startswith(b"AutoCAD Binary DXF"):
    doc, auditor = _open_dxf(data)
  else:
    # not in repair mode: whoever opens the file may not have one
    try:
      # as a text file, which may have Windows line ends
      doc = ezdxf.read(
          io.TextIOWrapper(io.BytesIO(data), "utf-8", "surrogateescape")
      )
      auditor = doc.audit()
    except Exception as exc:  # pylint: disable=broad-exception-caught
      return [f"does not open as a DXF drawing: {exc or type(exc)}"[:300]], []
  errors, notes = [e.message for e in auditor.errors], []
  if errors:
    notes.append(
        f"{len(errors)} error(s) in the drawing's structure, e.g."
        f" {errors[0][:160]!r}: write it with a library such as ezdxf"
    )
  if not len(doc.modelspace()):  # pylint: disable=g-explicit-length-test
    notes.append("the drawing's model space is empty")
  return [], notes


# --- IFC ----------------------------------------------------------------------


def _ifc_unit(model: Any) -> str:
  """Names the model's length unit."""
  import ifcopenshell.util.unit as units  # pylint: disable=g-import-not-at-top

  unit = units.get_project_unit(model, "LENGTHUNIT")
  if unit is None:
    return "metres"
  prefix = getattr(unit, "Prefix", None) or ""
  name = f"{prefix}{unit.Name}".lower()
  return {"foot": "feet", "inch": "inches"}.get(name, name + "s")


def _solid(element: Any) -> Any:
  """Returns the element's extruded solid, if its body is a single one."""
  shape = element.Representation
  for rep in shape.Representations if shape else ():
    if rep.RepresentationIdentifier != "Body":
      continue
    items = list(rep.Items)
    while len(items) == 1 and items[0].is_a("IfcMappedItem"):
      items = list(items[0].MappingSource.MappedRepresentation.Items)
    while len(items) == 1 and items[0].is_a("IfcBooleanResult"):
      items = [items[0].FirstOperand]
    if len(items) == 1 and items[0].is_a("IfcExtrudedAreaSolid"):
      return items[0]
  return None


def _profile(profile: Any) -> str:
  """Names a cross-section with its dimensions."""
  name = profile.ProfileName or ""
  sizes = [
      f"{k}={_n(v)}"
      for k, v in profile.get_info(recursive=False).items()
      if isinstance(v, float) and k not in ("FilletRadius", "EdgeRadius")
  ]
  return " ".join(filter(None, [name, " ".join(sizes[:6])])).strip()


def _ends(element: Any, solid: Any) -> str:
  """Returns where a member's extrusion starts and ends, in world axes."""
  import ifcopenshell.util.placement as place  # pylint: disable=g-import-not-at-top
  import numpy as np  # pylint: disable=g-import-not-at-top

  frame = place.get_local_placement(element.ObjectPlacement)
  if solid.Position:
    frame = frame @ place.get_axis2placement(solid.Position)
  way = np.array([*solid.ExtrudedDirection.DirectionRatios, 0.0], dtype=float)
  way /= np.linalg.norm(way) or 1.0
  start = np.array([0.0, 0.0, 0.0, 1.0])
  a, b = frame @ start, frame @ (start + way * solid.Depth)
  return " -> ".join(f"({', '.join(_n(v) for v in p[:3])})" for p in (a, b))


def _boxes(model: Any, products: list[Any]) -> dict[int, str]:
  """Computes the products' extents in world axes and the file's units."""
  import ifcopenshell.geom as geom  # pylint: disable=g-import-not-at-top

  out: dict[int, str] = {}
  settings = geom.settings()
  settings.set("use-world-coords", True)
  settings.set("convert-back-units", True)
  shapes = geom.iterator(settings, model, 1, include=products[:MAX_SHAPES])
  if not products or not shapes.initialize():
    return out
  end = time.monotonic() + GEOMETRY_SEC
  while True:
    shape = shapes.get()
    v = shape.geometry.verts
    if v:
      out[shape.id] = ", ".join(
          f"{axis} {_n(min(v[i::3]))} to {_n(max(v[i::3]))}"
          for i, axis in enumerate("xyz")
      )
    if time.monotonic() > end or not shapes.next():
      return out


def _grids(model: Any) -> list[str]:
  """Lists the axes of the model's grids with their end points."""
  import ifcopenshell.util.placement as place  # pylint: disable=g-import-not-at-top

  rows = []
  for grid in model.by_type("IfcGrid"):
    frame = place.get_local_placement(grid.ObjectPlacement)
    for axis in [
        axis
        for side in ("UAxes", "VAxes", "WAxes")
        for axis in getattr(grid, side, None) or ()
    ]:
      curve = axis.AxisCurve
      if curve.is_a("IfcPolyline"):
        points = [p.Coordinates for p in curve.Points]
      elif curve.is_a("IfcIndexedPolyCurve"):
        points = list(curve.Points.CoordList)
      else:
        rows.append(f"{axis.AxisTag} | {curve.is_a()}")
        continue
      ends = [
          frame @ [*p[:2], (p[2] if len(p) > 2 else 0.0), 1.0]
          for p in (points[0], points[-1])
      ]
      rows.append(
          f"{axis.AxisTag} | "
          + " -> ".join(f"({_xy([float(v) for v in e[:3]])})" for e in ends)
      )
  return rows


def _properties(element: Any) -> str:
  """Writes an element's property and quantity sets on one line."""
  import ifcopenshell.util.element as util  # pylint: disable=g-import-not-at-top

  sets = []
  for name, values in util.get_psets(element).items():
    shown = [
        f"{k}={_n(v) if isinstance(v, float) else v}"
        for k, v in values.items()
        if k != "id" and v not in (None, "")
    ]
    if shown:
      sets.append(f"{name}: " + ", ".join(shown))
  return "; ".join(sets)


def _material(element: Any) -> str:
  """Names an element's materials, layers with their thickness."""
  import ifcopenshell.util.element as util  # pylint: disable=g-import-not-at-top

  found = util.get_material(element, should_skip_usage=True)
  if found is None:
    return ""
  if found.is_a("IfcMaterial"):
    return found.Name or ""
  if found.is_a("IfcMaterialLayerSet"):
    return " + ".join(
        f"{layer.Material.Name if layer.Material else 'air'}"
        f" {_n(layer.LayerThickness)}"
        for layer in found.MaterialLayers
    )
  if found.is_a("IfcMaterialProfileSet"):
    return " + ".join(
        " ".join(filter(None, [
            p.Profile.ProfileName if p.Profile else "",
            p.Material.Name if p.Material else "",
        ]))
        for p in found.MaterialProfiles
    )
  return ", ".join(m.Name or "" for m in util.get_materials(element))


def ifc_text(path: str, only: str | None = None, max_rows: int = 400) -> str:
  """Lists what an IFC building model holds.

  Args:
    path: The .ifc file.
    only: One element type (e.g. "IfcBeam") to show with its property sets;
      default all types, with the property sets of the rare ones only.
    max_rows: Most rows of a table.

  Returns:
    The model's units, storeys and grids, then one table per element type.
  """
  import ifcopenshell  # pylint: disable=g-import-not-at-top
  import ifcopenshell.util.element as util  # pylint: disable=g-import-not-at-top

  model = ifcopenshell.open(path)
  skip = ("IfcGrid", "IfcPort", "IfcSite", "IfcBuilding", "IfcBuildingStorey")
  products: dict[str, list[Any]] = {}
  for p in model.by_type("IfcProduct"):
    if not any(p.is_a(s) for s in skip):
      products.setdefault(p.is_a(), []).append(p)
  if only:
    wanted = {k: v for k, v in products.items() if k.lower() == only.lower()}
    if not wanted:
      try:  # a parent type, such as IfcFlowSegment
        for p in model.by_type(only):
          if p.is_a("IfcProduct"):
            wanted.setdefault(p.is_a(), []).append(p)
      except RuntimeError:
        pass
    if not wanted:
      return (
          f"the model has no {only}; types in use: "
          + ", ".join(f"{k} ({len(v)})" for k, v in sorted(products.items()))
      )
    products = wanted
  total = sum(len(v) for v in products.values())
  out = [
      f"[IFC model, {model.schema}, lengths in"
      f" {_quiet(_ifc_unit, model) or 'a unit it does not state'};"
      f" {total} elements{f', only {only}' if only else ''}]"
  ]
  if not only:
    for kind in ("IfcProject", "IfcSite", "IfcBuilding"):
      names = [e.Name or "(no name)" for e in model.by_type(kind)]
      if names:
        out.append(f"{kind[3:].lower()}: " + ", ".join(names[:5]))
    out += _table(
        "storeys (name | elevation)",
        [
            f"{s.Name} | {_n(s.Elevation) if s.Elevation is not None else '?'}"
            for s in model.by_type("IfcBuildingStorey")
        ],
        max_rows, "",
    )
    out += _table(
        "grid axes (tag | from -> to)", _quiet(_grids, model) or (), max_rows, ""
    )
  shown = [
      p for group in products.values() for p in group[:max_rows]
      if p.Representation
  ]
  try:
    boxes = _boxes(model, shown)
  except Exception as exc:  # pylint: disable=broad-exception-caught
    boxes = {}
    out.append(f"[no extents: {type(exc).__name__}: {exc}]"[:200])
  for kind, group in sorted(products.items()):
    detail = bool(only) or len(group) <= 12
    rows = []
    for p in group[:max_rows]:
      name = p.Name or p.GlobalId
      tag = getattr(p, "Tag", None)
      kind_of = _quiet(util.get_type, p)
      place = _quiet(util.get_container, p)
      solid = _quiet(_solid, p)
      parts = [f"{name}" + (f" [{tag}]" if tag and tag != name else "")]
      if kind_of is not None and kind_of is not p and kind_of.Name:
        parts.append(f"type {kind_of.Name}")
      if solid is not None:
        section = _quiet(_profile, solid.SweptArea)
        if section:
          parts.append(f"section {section}")
        ends = _quiet(_ends, p, solid)
        if ends:
          parts.append(f"{ends}, length {_n(solid.Depth)}")
      if boxes.get(p.id()):
        parts.append(boxes[p.id()])
      material = _quiet(_material, p)
      if material:
        parts.append(material)
      if place is not None and place.Name:
        parts.append(f"on {place.Name}")
      rows.append(" | ".join(parts))
      properties = _quiet(_properties, p) if detail else ""
      if properties:
        rows[-1] += "\n    " + properties
    out += ["", f"== {kind}: {len(group)}"] + rows
    if len(group) > max_rows:
      out.append(f"[... {len(group) - max_rows} more: raise max_rows]")
    if not detail:
      out.append(f'[property sets: read again with sheet="{kind}"]')
  return "\n".join(out)


# properties of FreeCAD objects that say how they look, not what they are
FREECAD_VIEW = re.compile(
    r"^(Label2?|Visibility|ShowInTree|_.*|Map.*|Attach.*|.*Path|.*Tolerance|Shape"
    r"|Refine|Proxy|.*Closed|MakerMode|Placement|Id|Uid|License.*|Company)$")


def fcstd_text(data: bytes) -> str:
  """Lists the objects of a FreeCAD file with their dimensions and tables."""
  from lxml import etree  # pylint: disable=g-import-not-at-top

  with zipfile.ZipFile(io.BytesIO(data)) as z:
    root = etree.fromstring(z.read("Document.xml"))
  kinds = {
      o.get("name"): o.get("type") for o in root.iterfind("Objects/Object")}
  out = [f"[FreeCAD document, {len(kinds)} objects; lengths in mm]"]
  for item in root.iterfind("ObjectData/Object"):
    name, facts, label, rows = item.get("name"), [], "", []
    for p in item.iterfind("Properties/Property"):
      key, value = p.get("name"), next(
          (v for v in p if isinstance(v.tag, str)), None)
      if value is None:
        continue
      text = value.get("value") or ""
      if key == "Label":
        label = text
      elif key == "Placement":
        at = [float(value.get(k) or 0) for k in ("Px", "Py", "Pz")]
        turn = [float(value.get(k) or 0) for k in ("Q0", "Q1", "Q2", "Q3")]
        if any(at):
          facts.append("at (" + ", ".join(_n(v) for v in at) + ")")
        if any(abs(v) > 1e-9 for v in turn[:3]):
          facts.append("turned by the quaternion ("
                       + ", ".join(_n(v) for v in turn) + ")")
      elif value.tag == "Cells":
        rows += [
            f"  {c.get('address')}: {c.get('content')}"
            + (f" (named {c.get('alias')})" if c.get("alias") else "")
            for c in value.iterfind("Cell") if c.get("content")]
      elif value.tag == "ExpressionEngine":
        rows += [f"  {e.get('path')} = {e.get('expression')}"
                 for e in value.iterfind("Expression")]
      elif value.tag == "ConstraintList":
        rows += [
            f"  constraint {c.get('Name') or c.get('Type')}: {c.get('Value')}"
            for c in value.iterfind("Constrain") if float(c.get("Value") or 0)]
      elif value.tag == "LinkList":
        facts.append(f"{key}: " + ", ".join(
            v.get("value") or "" for v in value.iterfind("Link")))
      elif value.tag in ("Float", "Integer", "String", "Link") and text and (
          not FREECAD_VIEW.match(key)):
        facts.append(f"{key} {_n(float(text)) if value.tag == 'Float' else text}")
    out.append(
        f"{label or name} [{name}, {kinds.get(name, '?')}]: " + "; ".join(facts))
    out += rows[:200]
  return "\n".join(out)


def main(kind: str, path: str, rows: str, only: str | None = None) -> None:
  """Prints the tables of one file, or exits with the reason it cannot."""
  if sys.platform == "linux":
    import resource  # pylint: disable=g-import-not-at-top

    # stay well inside the serve container's 4 GB
    resource.setrlimit(resource.RLIMIT_AS, (2_500_000_000, 2_500_000_000))
  try:
    if kind == "--ifc":
      text = ifc_text(path, only, int(rows))
    else:
      with open(path, "rb") as f:
        text = dxf_text(f.read(), only, int(rows), kind == "--dxf-words")
  except Exception as exc:  # pylint: disable=broad-exception-caught
    sys.exit(re.sub(r"\s+", " ", f"{type(exc).__name__}: {exc}")[:300])
  sys.stdout.reconfigure(encoding="utf-8", errors="replace")
  print(text)


if __name__ == "__main__":
  main(*sys.argv[1:])
