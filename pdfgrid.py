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

"""The tables of a PDF page that are drawn with lines, read cell by cell.

A cell's text may run over several lines, and a narrow column breaks a word
wherever it is full, without a hyphen: "BM-20" and below it "4". Nobody finds
BM-204 then. Where the page has the lines of a table, this module puts each
cell's text together and writes a line per row:

  | BM-204 | 6,318,402.75 | Brass disc in the north kerb |
"""

from __future__ import annotations

import bisect
import collections
import ctypes
from typing import Any, NamedTuple

NOTE = "[table]"
NOTE_SPANS = "[table; \u2190 and \u2191: the cell to the left or above goes on]"
GOES_ON = ("\u2190", "\u2191")
# stands between the halves of what may be one broken word; engtools decides
BROKEN = "\ue0ff"

# in points: lines this close are one, and an end this close touches
NEAR = 2.0
TOUCH = 3.0
# shorter ones belong to letters and symbols
SHORT = 5.0
# a column that is less wide has no text
NARROW = 8.0
# most path segments of a page, and most lines in each direction
SEGMENTS = 60_000
LINES = 2_500


class Word(NamedTuple):
  token: int  # its place in the page's text
  text: str
  left: float
  right: float
  low: float
  high: float


class Line(NamedTuple):
  """A line of a table: at one place across, from here to there along."""

  at: float
  start: float
  end: float


class Row(NamedTuple):
  """A line of text in a cell."""

  text: str
  words: tuple[Word, ...]
  middle: float


def strokes(page: Any) -> list[tuple[float, float, float, float]]:
  """The straight lines and the sides of the rectangles on a page.

  Args:
    page: pypdfium2's page.

  Returns:
    (left, right, low, high) of each; [] if there are too many.
  """
  import pypdfium2.raw as c  # pylint: disable=g-import-not-at-top

  out, seen = [], 0
  x, y = ctypes.c_float(), ctypes.c_float()
  fill, stroke, own = ctypes.c_int(), c.FPDF_BOOL(), c.FS_MATRIX()
  todo = [(page.raw, c.FPDFPage_CountObjects, c.FPDFPage_GetObject,
           (1.0, 0.0, 0.0, 1.0, 0.0, 0.0), 0)]
  while todo:
    holder, count, get, outer, depth = todo.pop()
    for n in range(count(holder)):
      item = get(holder, n)
      kind = c.FPDFPageObj_GetType(item)
      if kind not in (c.FPDF_PAGEOBJ_PATH, c.FPDF_PAGEOBJ_FORM):
        continue
      if not c.FPDFPageObj_GetMatrix(item, own):
        continue
      a, b, d, e, f, g = outer
      m = (
          own.a * a + own.b * d, own.a * b + own.b * e,
          own.c * a + own.d * d, own.c * b + own.d * e,
          own.e * a + own.f * d + f, own.e * b + own.f * e + g)
      if kind == c.FPDF_PAGEOBJ_FORM:
        if depth < 6:
          todo.append((item, c.FPDFFormObj_CountObjects,
                       c.FPDFFormObj_GetObject, m, depth + 1))
        continue
      if not c.FPDFPath_GetDrawMode(item, fill, stroke) or not (
          fill.value and _colored(item, c.FPDFPageObj_GetFillColor)
          or stroke.value and _colored(item, c.FPDFPageObj_GetStrokeColor)):
        continue
      size = c.FPDFPath_CountSegments(item)
      seen += size
      if seen > SEGMENTS:
        return []
      path: list[tuple[float, float]] = []
      for k in range(size):
        segment = c.FPDFPath_GetPathSegment(item, k)
        c.FPDFPathSegment_GetPoint(segment, x, y)
        kind = c.FPDFPathSegment_GetType(segment)
        if kind == c.FPDF_SEGMENT_MOVETO:
          out += _sides(path)
          path = []
        elif kind == c.FPDF_SEGMENT_BEZIERTO:
          path = []  # a round corner parts the sides beside it
        path.append((m[0] * x.value + m[2] * y.value + m[4],
                     m[1] * x.value + m[3] * y.value + m[5]))
        if c.FPDFPathSegment_GetClose(segment) and path[0] != path[-1]:
          path.append(path[0])
      out += _sides(path)
  return out


def _colored(item: Any, color: Any) -> bool:
  """Whether a shape is seen: who edits a PDF covers the old text with white."""
  parts = [ctypes.c_uint() for _ in range(4)]
  return not color(item, *parts) or (
      min(p.value for p in parts[:3]) < 250 and parts[3].value > 0)


def _sides(path: list[tuple[float, float]]) -> list[tuple[float, float, float, float]]:
  """The upright and level parts of a path; of a thin rectangle, its middle."""
  if len(path) in (4, 5):
    xs, ys = [p[0] for p in path], [p[1] for p in path]
    left, right, low, high = min(xs), max(xs), min(ys), max(ys)
    thin, long = sorted((right - left, high - low))
    if thin <= NEAR < long and all(
        min(abs(px - left), abs(px - right), abs(py - low), abs(py - high)) < 0.1
        for px, py in path
    ):
      if right - left == long:
        return [(left, right, (low + high) / 2, (low + high) / 2)]
      return [((left + right) / 2, (left + right) / 2, low, high)]
  out = []
  for (ax, ay), (bx, by) in zip(path, path[1:]):
    across, up = abs(ax - bx), abs(ay - by)
    if min(across, up) < 0.7 and max(across, up) >= SHORT:
      out.append((min(ax, bx), max(ax, bx), min(ay, by), max(ay, by)))
  return out


def tables(
    lines: list[tuple[float, float, float, float]],
    words: list[Word],
    aside: list[Word],
    fields: set[int] | None = None,
) -> list[tuple[str, set[int]]]:
  """Reads the tables that the lines of a page make.

  Args:
    lines: What `strokes` gives, turned as the words are.
    words: The page's words that run to the right.
    aside: Its other words.
    fields: The numbers of those that are a form's fields.

  Returns:
    (text, the numbers of the words in it) of each table.
  """
  level = [Line((s[2] + s[3]) / 2, s[0], s[1]) for s in lines if s[1] - s[0] >= SHORT]
  upright = [Line((s[0] + s[1]) / 2, s[2], s[3]) for s in lines if s[3] - s[2] >= SHORT]
  if not 2 <= len(level) or not 2 <= len(upright):
    return []
  level, upright = _joined(level), _joined(upright)
  if max(len(level), len(upright)) > LINES:
    return []
  found = []
  taken: set[int] = set()
  groups = _groups(_cells(level, upright))
  # what stands in a small table within another one's cell belongs to the small one
  groups.sort(key=lambda g: (max(c[1] for c in g) - min(c[0] for c in g))
              * (max(c[3] for c in g) - min(c[2] for c in g)))
  for cells in groups:
    table = _table(
        cells, [w for w in words if w.token not in taken],
        [w for w in aside if w.token not in taken], fields or set())
    if table:
      found.append(table)
      taken |= table[1]
  return found


def _joined(lines: list[Line]) -> list[Line]:
  """Lines that go on in each other as one, those side by side at one place."""
  lines = sorted(lines)
  out: list[Line] = []
  n = 0
  while n < len(lines):
    end = n + 1
    while end < len(lines) and lines[end].at - lines[end - 1].at <= NEAR and (
        lines[end].at - lines[n].at <= 2 * NEAR):
      end += 1
    at = sum(line.at for line in lines[n:end]) / (end - n)
    parts = sorted((line.start, line.end) for line in lines[n:end])
    start, stop = parts[0]
    for a, b in parts[1:]:
      if a <= stop + TOUCH:
        stop = max(stop, b)
      else:
        out.append(Line(at, start, stop))
        start, stop = a, b
    out.append(Line(at, start, stop))
    n = end
  return out


def _cells(
    level: list[Line], upright: list[Line]
) -> list[tuple[float, float, float, float]]:
  """The smallest rectangles that have lines on all sides."""
  heights = [line.at for line in level]
  corners: dict[tuple[float, float], tuple[int, int]] = {}
  on_upright = collections.defaultdict(list)  # line: the heights of its corners
  on_level = collections.defaultdict(list)
  for u, line in enumerate(upright):
    first = bisect.bisect_left(heights, line.start - TOUCH)
    for n in range(first, len(level)):
      other = level[n]
      if other.at > line.end + TOUCH:
        break
      if other.start - TOUCH <= line.at <= other.end + TOUCH:
        corners[line.at, other.at] = u, n
        on_upright[u].append(other.at)
        on_level[n].append(line.at)
  cells = []
  for (left, high), (u, n) in corners.items():
    below = [y for y in reversed(on_upright[u]) if y < high][:30]
    right = [x for x in on_level[n] if x > left][:30]
    done = False
    for low in below:
      bottom = corners[left, low][1]
      for side in right:
        corner = corners.get((side, low))
        if corner and corner[1] == bottom and corners[side, high][0] == corner[0]:
          cells.append((left, side, low, high))
          done = True
          break
      if done:
        break
  return cells


def _groups(
    cells: list[tuple[float, float, float, float]]
) -> list[list[tuple[float, float, float, float]]]:
  """The cells of each table: those that share corners."""
  first: dict[tuple[float, float], int] = {}
  parent = list(range(len(cells)))

  def root(n: int) -> int:
    while parent[n] != n:
      parent[n] = parent[parent[n]]
      n = parent[n]
    return n

  for n, (left, right, low, high) in enumerate(cells):
    for corner in ((left, low), (left, high), (right, low), (right, high)):
      parent[root(n)] = root(first.setdefault(corner, n))
  groups = collections.defaultdict(list)
  for n, cell in enumerate(cells):
    groups[root(n)].append(cell)
  return [g for g in groups.values() if 3 <= len(g) <= 6_000]


def _table(
    cells: list[tuple[float, float, float, float]],
    words: list[Word],
    aside: list[Word],
    fields: set[int],
) -> tuple[str, set[int]] | None:
  """A table's text, or None if these cells do not look like one."""
  xs = sorted({x for c in cells for x in c[:2]})
  ys = sorted({y for c in cells for y in c[2:]})
  columns, rows = len(xs) - 1, len(ys) - 1
  if columns < 2 or rows < 2:
    return None
  owner = {}
  for n, (left, right, low, high) in enumerate(cells):
    for row in range(ys.index(low), ys.index(high)):
      for column in range(xs.index(left), xs.index(right)):
        owner[row, column] = n

  def held(some: list[Word]) -> dict[int, list[Word]]:
    out = collections.defaultdict(list)
    for w in some:
      x, y = (w.left + w.right) / 2, (w.low + w.high) / 2
      if xs[0] < x < xs[-1] and ys[0] < y < ys[-1]:
        n = owner.get((bisect.bisect(ys, y) - 1, bisect.bisect(xs, x) - 1))
        if n is not None:
          out[n].append(w)
    return out

  texts = held(words)
  for n in list(texts):
    left, right, low, high = cells[n]
    size = sum((w.right - w.left) * (w.high - w.low) for w in texts[n])
    if len(texts[n]) > 25 and size < 0.08 * (right - left) * (high - low):
      del texts[n]  # a drawing beside its title block
  turned = {n: some for n, some in held(aside).items() if len(some) <= 25}
  full = len({*texts, *turned})
  if full < 3 or full < 0.1 * len(cells) and full < columns:
    return None
  if columns * rows > 60 and full < 0.25 * columns * rows and full < 0.5 * len(cells):
    return None  # the lines of a drawing
  lines = {n: _lines(some) for n, some in texts.items()}
  # lines that do not part the columns
  gaps = sum(
      any(b.left - a.right > 2.5 * (b.high - b.low) and b.token not in fields
          for line in some for a, b in zip(line.words, line.words[1:]))
      for some in lines.values())
  if gaps > 0.3 * full:
    return None
  pad = min(max(1.0, min(
      (w.left - cells[n][0] for n, some in texts.items() for w in some),
      default=3.0)), 8.0)
  # the gaps between double lines and around a cell's shading are no columns
  narrow = {k for k in range(columns) if xs[k + 1] - xs[k] < NARROW}
  low = {k for k in range(rows) if ys[k + 1] - ys[k] < NARROW / 2}
  held_in = collections.defaultdict(set)
  for (row, column), n in owner.items():
    held_in[n].add((row, column))
  for n in {*lines, *turned}:
    if all(k in narrow for _, k in held_in[n]):
      narrow -= {k for _, k in held_in[n]}
    if all(k in low for k, _ in held_in[n]):
      low -= {k for k, _ in held_in[n]}
  across = [k for k in range(columns) if k not in narrow]
  down = [k for k in reversed(range(rows)) if k not in low]
  out, empty = [], 0
  for r, row in enumerate(down):
    own = [owner.get((row, k)) for k in across]
    above = [owner.get((down[r - 1], k)) if r else None for k in across]
    parts: list[list[Row] | str] = []
    for k, n in enumerate(own):
      if n is None or n not in lines and n not in turned:
        parts.append("")
      elif k and own[k - 1] == n:
        parts.append(GOES_ON[0])
      elif above[k] == n:
        parts.append(GOES_ON[1])
      elif n in turned:
        text = " ".join(w.text for w in sorted(turned[n]))
        parts.append(f"{_text(lines.get(n, []), cells[n], pad)} {text}".strip())
      else:
        parts.append(lines[n])
    if not any(parts):
      empty += 1
    elif any(p not in ("", *GOES_ON) for p in parts):
      if empty and out:
        out.append([f"({empty} empty rows)" if empty > 1 else ""])
      empty = 0
      out += _apart(parts, [None if n is None else cells[n] for n in own], pad)
  if empty > 1:
    out.append([f"({empty} empty rows)"])
  used = [k for k in range(len(across)) if any(  # it has a text of its own
      len(line) > 1 and line[k] not in ("", *GOES_ON) for line in out)]
  if len(used) < 2:
    return None
  out = [line if len(line) == 1 else [line[k] for k in used] for line in out]
  note = NOTE_SPANS if any(set(GOES_ON) & set(line) for line in out) else NOTE
  tokens = {w.token for some in (*texts.values(), *turned.values()) for w in some}
  return "\n".join([note] + [
      line[0] or "|" + " |" * len(used) if len(line) == 1
      else "| " + " | ".join(line) + " |" for line in out]), tokens


def _lines(words: list[Word]) -> list[Row]:
  """A cell's lines of text from the top."""
  rows: list[list[Word]] = []
  for w in sorted(words, key=lambda w: -(w.low + w.high)):
    if rows:
      first = rows[-1][0]
      shared = min(first.high, w.high) - max(first.low, w.low)
      if shared > 0.5 * min(first.high - first.low, w.high - w.low):
        rows[-1].append(w)
        continue
    rows.append([w])
  out = []
  for row in rows:
    row.sort(key=lambda w: w.left)
    out.append(Row(
        " ".join(w.text for w in row), tuple(row),
        sum(w.low + w.high for w in row) / 2 / len(row)))
  return out


def _between(one: Row, two: Row, room: float) -> str:
  """What stands between two lines of a cell: a space, or nothing in a word."""
  last, first = one.words[-1], two.words[0]
  if last.text.endswith(("-", "\ufffe")):
    return ""
  left = room - (one.words[-1].right - one.words[0].left)
  size = first.right - first.left
  if size + 0.3 * (first.high - first.low) + 6 < left:
    return "<br>"  # it had room in the line above
  letter = size / len(first.text)
  if (
      left < letter + 1.5 and last.right - last.left + size > room
      and last.text[-1].isalnum() and first.text[0].isalnum()
  ):
    return BROKEN
  return " "


def _text(
    lines: list[Row], cell: tuple[float, float, float, float], pad: float
) -> str:
  """A cell's lines as one."""
  if not lines:
    return ""
  room = cell[1] - cell[0] - 2 * pad
  out = lines[0].text
  for one, two in zip(lines, lines[1:]):
    out += _between(one, two, room) + two.text
  return out.replace("|", "/")


def _apart(
    parts: list[list[Row] | str],
    sizes: list[tuple[float, float, float, float] | None],
    pad: float,
) -> list[list[str]]:
  """A row's texts; one for each line of text if no lines are drawn between them."""
  long = [
      (lines, cell) for lines, cell in zip(parts, sizes)
      if isinstance(lines, list) and len(lines) >= 3 and cell]
  breaks = [
      _between(one, two, cell[1] - cell[0] - 2 * pad)
      for lines, cell in long for one, two in zip(lines, lines[1:])]
  if len(long) >= 2 and breaks.count("<br>") > 0.6 * len(breaks):
    places: list[float] = []
    high = long[0][0][0].words[0]
    near = 0.4 * (high.high - high.low)
    for middle in sorted(
        (line.middle for lines in parts if isinstance(lines, list) for line in lines),
        reverse=True):
      if not places or places[-1] - middle > near:
        places.append(middle)
    if len(places) <= 1.3 * max(len(lines) for lines, _ in long):
      out = [[""] * len(parts) for _ in places]
      for k, lines in enumerate(parts):
        if isinstance(lines, str):
          out[0][k] = lines
          continue
        for line in lines:
          at = min(range(len(places)), key=lambda p: abs(places[p] - line.middle))
          out[at][k] = f"{out[at][k]} {line.text}".strip().replace("|", "/")
      return out
  return [[
      p if isinstance(p, str) else _text(p, cell, pad) if cell else ""
      for p, cell in zip(parts, sizes)]]
