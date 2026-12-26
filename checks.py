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

"""Format-generic checks of produced files, and a search over the documents.

Nothing here knows any task: a check only asks whether a file of a given type
opens, is complete and is consistent with the files next to it.

- `check_file(name, data)`: whether the file opens as what its name says
  (`broken`), and signs that it is unfinished (`warnings`).
- `zip_drift(path, data, crcs)`: files inside an archive that differ from the
  file of the same name on disk (an archive built before the last edit).
- `DocIndex`: regular-expression search over the text of many documents, with
  the page or sheet of each hit.
- `python checks.py --ifc FILE`: opens an IFC model and lists solids of building
  services that intersect other elements, as JSON. It runs in its own process,
  so that a heavy model can be stopped.
"""

from __future__ import annotations

import ast
import contextlib
import csv
import io
import json
import posixpath
import re
import signal
import sys
import threading
import warnings
import zipfile
import zlib
from typing import Any

import cadtools
import engtools

OFFICE_EXT = {".docx", ".xlsx", ".xlsm", ".pptx"}
# text worth scanning for leftovers; code and data files use such words freely
PROSE_EXT = {".docx", ".pptx", ".pdf", ".md", ".txt", ".html", ".xlsx"}
PLACEHOLDER = re.compile(
    r"\bTODO\b|\bFIXME\b|\bTBC\b|\bTBD\b|lorem ipsum|\bplaceholder\b"
    r"|\[(?:insert|enter|fill|your|add)\b[^\]]*\]|<(?:insert|enter|fill)\b[^>]*>",
    re.I,
)
XL_ERROR = re.compile(r"^#(REF!|DIV/0!|VALUE!|NAME\?|N/A|NUM!|NULL!)")
# Words by which one document changes what another requires.
CHANGE = re.compile(
    r"\bsupersed\w*|\bin lieu of\b|\baddend(?:um|a)\b|\breplaces\b"
    r"|\bis (?:hereby )?(?:void|withdrawn|revoked|rescinded)\b"
    r"|\bno longer (?:valid|applies|applicable|required|acceptable)\b"
    r"|\b(?:revised|changed|increased|reduced|amended) (?:to|from)\b"
    r"|\bdo not use\b|\bnot for construction\b"
    # a stamp or a watermark
    r"|^\W*(?:void|cancelled|obsolete)\W*$|^\[in stamps.*\b(?:void|cancelled"
    r"|obsolete|preliminary|draft|rejected|resubmit|revise|on hold|only)\b"
    # how engtools.to_text shows comments, markups and tracked changes
    r"|^\[(?:markup|comment on)\b|^- [^:]{1,60}, \d{4}-\d\d-\d\d\b|\{[+-]|~~",
    re.I,
)
# longest search with one pattern, in seconds
SEARCH_SEC = 20
# formats whose lines end with the page's width and not with the sentence
WRAPPED = (".pdf", ".txt", ".eml", ".md")
# how engtools.to_text marks where a page, slide or sheet starts
AGAIN = " again"
SEGMENT = re.compile(
    r"^(?:--- ((?:page|slide) \d+(?: again)?) ---|=== (sheet '.*') \(.*\) ==="
    r"|=== (.+) ===)$"  # a file in an archive or a mail
)


CELL_REF = re.compile(r"(?:^|!|:)\$?[A-Z]{1,3}\$?[1-9]\d*$")
NUMBER_TEXT = re.compile(r"-?(?:[1-9]\d*|0)(?:\.\d+)?")


def bad_formula(text: Any) -> bool:
  """Returns True if a cell's formula could not be one ("=9.0 m^2", "== A ==").

  It only judges the order of operands and operators; anything it does not
  understand counts as valid.
  """
  from openpyxl.formula import tokenizer  # pylint: disable=g-import-not-at-top

  if not isinstance(text, str):
    return False  # an array or data-table formula
  tk = tokenizer.Token
  try:
    items = tokenizer.Tokenizer(text).items
  except tokenizer.TokenizerError:
    return True
  except Exception:  # pylint: disable=broad-exception-caught
    return False
  want, last = True, None  # want: an operand must come next
  for t in items:
    if t.type == tk.WSPACE:
      continue
    if t.type == tk.OPERAND or t.subtype == tk.OPEN:
      # two operands in a row are only valid as ranges: "A1:B2 B2:C3" (an
      # intersection) or "INDEX(...):A5"
      if not want and not (
          t.value.startswith(":")
          or CELL_REF.search(last.value) and CELL_REF.search(t.value)
      ):
        return True
      want = t.type != tk.OPERAND
    elif t.subtype == tk.CLOSE:
      if want and last is not None and last.type == tk.OP_IN:
        return True
      want = False
    elif t.type == tk.OP_IN:
      if want:
        return True
      want = True
    elif t.type == tk.OP_POST:
      if want:
        return True
    elif t.type == tk.SEP:
      want = True
    elif t.type != tk.OP_PRE:
      return False
    last = t
  return want


def _saved_values(
    data: bytes, held: dict[str, list[Any]]
) -> dict[tuple[str, int, int], Any]:
  """Reads the results that a workbook has saved for its formula cells."""
  import openpyxl  # pylint: disable=g-import-not-at-top

  out: dict[tuple[str, int, int], Any] = {}
  book = None
  for title, group in held.items():
    want = {(c.row, c.column) for c in group if c.data_type == "f"}
    if not want:
      continue
    book = book or openpyxl.load_workbook(
        io.BytesIO(data), data_only=True, read_only=True
    )
    rows = {r for r, _ in want}
    for r, row in engtools.sheet_rows(book[title]):
      if r in rows:
        for c, value in enumerate(row, start=1):
          if (r, c) in want:
            out[title, r, c] = value
  if book:
    book.close()
  return out


def _uneven(data: bytes, tabs: bool) -> list[str]:
  """Finds rows of a CSV file that do not fit the header above them.

  Blank lines separate tables. A table whose first line has one field starts
  with a title and is left alone.
  """
  text = engtools.plain(data)
  head = text.lstrip("\r\n").split("\n", 1)[0]
  comma = "\t" if tabs else max(",;\t|", key=head.count)
  reader = csv.reader(io.StringIO(text), delimiter=comma)
  width, wrong, quoted = 0, [], []
  try:
    for row in reader:
      if not any(cell.strip() for cell in row):
        width = 0
        continue
      quoted += [
          (reader.line_num, cell)
          for cell in row
          if re.fullmatch(r'\s+".*"\s*', cell, re.S)
      ]
      if not width:
        width = len(row)
      elif width > 1 and len(row) != width:
        wrong.append((reader.line_num, len(row), width))
  except csv.Error as exc:
    return [f"a CSV reader stops at line {reader.line_num}: {exc}"]
  out = []
  if wrong:
    line, count, width = wrong[0]
    out.append(
        f"{len(wrong)} row(s) do not have as many fields as the header, e.g."
        f" line {line} has {count} instead of {width}: put quotation marks"
        f" around values that hold a {comma!r}"
    )
  if quoted:
    line, cell = quoted[0]
    out.append(
        f"{len(quoted)} value(s) keep their quotation marks, e.g."
        f" {cell[:40]!r} in line {line}: no space may stand before the opening"
        " mark"
    )
  return out


def _open_office(kind: str, data: bytes, formulas: bool = False) -> list[str]:
  """Opens an Office file with its library; returns warnings.

  Args:
    kind: Its extension.
    data: The file's bytes.
    formulas: Whether the task speaks of formulas, so that a workbook without
      any deserves a warning.
  """
  if kind == ".docx":
    import docx  # pylint: disable=g-import-not-at-top

    doc = docx.Document(io.BytesIO(data))
    if not doc.tables and not any(p.text.strip() for p in doc.paragraphs):
      return ["the document has no text"]
    return []
  if kind == ".pptx":
    import pptx  # pylint: disable=g-import-not-at-top

    deck = pptx.Presentation(io.BytesIO(data))
    return [] if len(deck.slides) else ["the presentation has no slides"]
  import openpyxl  # pylint: disable=g-import-not-at-top

  with zipfile.ZipFile(io.BytesIO(data)) as z:
    size = sum(i.file_size for i in z.infolist() if "worksheets" in i.filename)
  if size > 40_000_000:  # too much memory cell by cell: only open it
    openpyxl.load_workbook(io.BytesIO(data), read_only=True).close()
    return []
  book = openpyxl.load_workbook(io.BytesIO(data))
  # the cells the file holds: iter_rows() would make all others too, up to the
  # last row and column
  held = {
      sheet.title: list(sheet._cells.values())  # pylint: disable=protected-access
      for sheet in book.worksheets
  }
  saved = _saved_values(data, held)
  cells = unsaved = live = numbers = 0
  errors: list[str] = []
  texts: list[str] = []
  invalid: list[str] = []
  for title, group in held.items():
    for cell in group:
      if cell.value is None:
        continue
      cells += 1
      formula = cell.data_type == "f"
      live += formula
      numbers += cell.data_type == "n"
      value = (
          saved.get((title, cell.row, cell.column)) if formula else cell.value
      )
      if formula and bad_formula(cell.value):
        invalid.append(f"{title}!{cell.coordinate} {cell.value!r:.60}")
      elif formula and value is None:
        # a result of "" is saved as no value
        unsaved += '""' not in str(cell.value)
      elif isinstance(value, str) and NUMBER_TEXT.fullmatch(value.strip()):
        texts.append(f"{title}!{cell.coordinate}")
      elif isinstance(value, str) and XL_ERROR.match(value):
        errors.append(f"{title}!{cell.coordinate} {value}")
  out = []
  if invalid:
    # not "broken": libraries still read the file, and restoring an older copy
    # would lose more than this
    out.append(
        f"{len(invalid)} cells start with '=' but are not valid formulas, so"
        " Excel reports the file as damaged: " + "; ".join(invalid[:5]) + ". Write"
        " a real formula, or the plain number with its unit in another cell"
    )
  if not cells:
    out.append("the workbook has no data")
  if len(texts) > 2:
    out.append(
        f"{len(texts)} cells hold numbers as text ({', '.join(texts[:3])}...):"
        " write them as numbers"
    )
  if unsaved:
    out.append(
        f"{unsaved} formula cells have no saved value, so a reader that does"
        " not recalculate sees them empty: keep the formulas, and recalculate"
        " and save the workbook (soffice --headless --convert-to xlsx --outdir"
        " DIR FILE), or write each result with its formula (XlsxWriter:"
        " write_formula(cell, formula, format, value))"
    )
  if formulas and numbers and not live:
    out.append(
        "the workbook has no formulas, only values; the task speaks of formulas,"
        " so check whether it needs them here"
    )
  if errors:
    out.append("formula errors: " + ", ".join(errors[:5]))
  return out


# files of an archive that are checked too, and their size together
ZIP_FILES = 40
ZIP_BYTES = 60_000_000


def _check_members(
    archive: zipfile.ZipFile, formulas: bool
) -> tuple[list[str], list[str]]:
  """Checks the files inside an archive like files on disk."""
  broken: list[str] = []
  notes: list[str] = []
  room = ZIP_BYTES
  for info in [i for i in archive.infolist() if not i.is_dir()][:ZIP_FILES]:
    room -= info.file_size
    if room < 0:
      break
    bad, more = check_file(
        info.filename, archive.read(info), members=False, formulas=formulas
    )
    broken += [f"its {info.filename} {text}" for text in bad]
    notes += [f"in its {info.filename}: {text}" for text in more]
  return broken, notes


def check_file(
    name: str, data: bytes, members: bool = True, formulas: bool = False
) -> tuple[list[str], list[str]]:
  """Checks one produced file.

  Args:
    name: The file's path; its extension says what it should be.
    data: The file's bytes.
    members: Whether to check the files inside a zip archive as well.
    formulas: Whether the task speaks of formulas in a workbook.

  Returns:
    (broken, warnings): reasons it cannot be used as a file of its type, and
    signs that it is unfinished.
  """
  kind = engtools.ext(name)
  if not data.strip():
    # an empty package marker is normal
    return ([], []) if name.endswith("__init__.py") else (["is empty"], [])
  broken: list[str] = []
  notes: list[str] = []
  try:
    if kind == ".json":
      json.loads(data.decode("utf-8-sig"))
    elif kind in (".jsonl", ".ndjson"):
      for line in data.decode("utf-8-sig").splitlines():
        if line.strip():
          json.loads(line)
    elif kind == ".py":
      with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        ast.parse(data)
    elif kind == ".zip":
      with zipfile.ZipFile(io.BytesIO(data)) as z:
        bad = z.testzip()
        if bad:
          broken.append(f"its entry {bad} is corrupt")
        if not any(not i.is_dir() for i in z.infolist()):
          broken.append("holds no files")
        if members and not broken:
          broken, notes = _check_members(z, formulas)
    elif kind == ".dxf":
      broken, notes = cadtools.dxf_problems(data)
    elif kind in OFFICE_EXT:
      notes += _open_office(kind, data, formulas)
    elif kind in (".csv", ".tsv"):
      notes += _uneven(data, kind == ".tsv")
    elif kind == ".pdf":
      import pypdfium2 as pdfium  # pylint: disable=g-import-not-at-top

      pdf = pdfium.PdfDocument(data)
      try:
        if not len(pdf):  # pylint: disable=g-explicit-length-test
          broken.append("has no pages")
      finally:
        pdf.close()
    elif kind in engtools.IMAGE_EXT:
      from PIL import Image  # pylint: disable=g-import-not-at-top

      Image.open(io.BytesIO(data)).verify()
    elif kind in (".xml", ".svg"):
      from lxml import etree  # pylint: disable=g-import-not-at-top

      etree.fromstring(
          data, etree.XMLParser(resolve_entities=False, no_network=True)
      )
    elif kind == ".ifc" and b"END-ISO-10303-21" not in data[-4096:]:
      broken.append("the IFC file is cut off (no END-ISO-10303-21)")
  except MemoryError:  # says nothing about the file
    raise
  except Exception as exc:  # pylint: disable=broad-exception-caught
    broken.append(
        f"does not open as {kind}: {type(exc).__name__}: {exc}"[:300]
    )
  if not broken and kind in PROSE_EXT and len(data) < 20_000_000:
    try:
      text = engtools.to_text(name, data, pages="all")
    except Exception:  # pylint: disable=broad-exception-caught
      text = ""
    left = [
        line.strip()[:120]
        for line in text.splitlines()
        if PLACEHOLDER.search(line)
    ]
    if left:
      notes.append(
          f"{len(left)} line(s) look like leftovers, e.g. {left[0]!r}"
      )
  return broken, notes


def zip_names(data: bytes) -> set[str]:
  """Returns the names, in lower case, of the files in an archive."""
  with zipfile.ZipFile(io.BytesIO(data)) as z:
    return {
        posixpath.basename(i.filename).lower()
        for i in z.infolist()
        if not i.is_dir()
    }


def zip_drift(path: str, data: bytes, crcs: dict[str, int]) -> list[str]:
  """Finds archive entries that differ from the file on disk.

  Args:
    path: The archive's path.
    data: The archive's bytes.
    crcs: CRC-32 of the files on disk, by absolute path.

  Returns:
    One message per entry whose file on disk now has other content.
  """
  folder = posixpath.dirname(path)
  out = []
  try:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
      entries = [i for i in z.infolist() if not i.is_dir()]
  except (zipfile.BadZipFile, ValueError):
    return []
  for info in entries:
    names = [info.filename]
    if "/" in info.filename:  # an archive made of a folder next to it
      names.append(info.filename.split("/", 1)[1])
    for name in names:
      disk = posixpath.normpath(posixpath.join(folder, name))
      if disk in crcs:
        if crcs[disk] != info.CRC:
          out.append(
              f"its {info.filename} differs from {disk} on disk: rebuild the"
              " archive if the file on disk is the final one"
          )
        break
  return out


def crc(data: bytes) -> int:
  return zlib.crc32(data)


@contextlib.contextmanager
def stopped_after(seconds: float):
  """Raises TimeoutError in the block once `seconds` have passed.

  An unlucky pattern can take hours on a single line, and nothing else runs
  meanwhile, not even the task's clock. Only the main thread can be stopped.
  """
  if threading.current_thread() is not threading.main_thread():
    yield
    return

  def stop(*_):
    raise TimeoutError("the search took too long: use a simpler pattern")

  before = signal.signal(signal.SIGALRM, stop)
  signal.setitimer(signal.ITIMER_REAL, seconds)
  try:
    yield
  finally:
    signal.setitimer(signal.ITIMER_REAL, 0)
    signal.signal(signal.SIGALRM, before)


class DocIndex:
  """Searches the text of many documents by regular expression."""

  def __init__(self):
    self.docs: dict[str, list[tuple[str, str]]] = {}  # path: (place, line)

  def add(self, path: str, text: str) -> None:
    """Adds a document's text as engtools.to_text gives it."""
    place, part, lines = "", "", []
    for line in text.splitlines():
      m = SEGMENT.match(line.strip())
      if m and m.group(3):
        place = part = m.group(3)
      elif m:
        place = (part and part + ", ") + (m.group(1) or m.group(2))
      elif line.strip():
        lines.append((place, " ".join(line.split())))
    self.docs[path] = lines

  def hits(
      self, path: str, query: re.Pattern[str]
  ) -> list[tuple[str, str, re.Match[str]]]:
    """One document's lines that match, and matches that run into the next line.

    In a 200-page standard, one line at a time missed one in ten "in lieu of" and
    one in five "seismic design category". A page that is there twice (see
    engtools.pdf_text) tells the second time only what the first time did not have:
    a phrase over two lines of a table's cell, or "ft2" that also reads "ft^2".
    """
    lines, out = self.docs[path], []
    wrapped = path.lower().endswith(WRAPPED)
    for n, (place, text) in enumerate(lines):
      m = query.search(text)
      if not m and wrapped and n + 1 < len(lines) and lines[n + 1][0] == place:
        both = f"{text} {lines[n + 1][1]}"
        m = query.search(both)
        if m and not m.start() < len(text) < m.end() - 1:
          m = None  # all of it is in the next line, whose turn comes
        text = both
      if m:
        out.append((place, text, m))
    told = {(place, " ".join(m[0].lower().split())) for place, _, m in out}
    first = []
    for place, text, m in out:
      page = place.removesuffix(AGAIN)
      if page == place or (page, " ".join(m[0].lower().split())) not in told:
        first.append((page, text, m))
    return first

  def search(
      self, query: Any, limit: int = 60, per_file: int = 12, width: int = 300
  ) -> str:
    """Finds the lines that match.

    Args:
      query: A regular expression (or its source), matched ignoring case.
      limit: Most lines to show in all.
      per_file: Most lines to show of one document.
      width: Characters shown of a line.

    Returns:
      One line per hit, "path [page N]: text", then what was left out.

    Raises:
      TimeoutError: If the pattern takes too long.
    """
    if isinstance(query, str):
      try:
        query = re.compile(query, re.I)
      except re.error:
        query = re.compile(re.escape(query), re.I)
    out, more = [], []
    with stopped_after(SEARCH_SEC):
      found = {path: self.hits(path, query) for path in self.docs}
    # with hits in many documents, fewer lines of each, so that more are shown
    per_file = min(
        per_file, max(2, limit // max(1, sum(map(bool, found.values()))))
    )
    for path, hits in found.items():
      room = min(per_file, limit - len(out))
      for place, text, m in hits[: max(0, room)]:
        start = max(0, min(m.start() - width // 3, len(text) - width))
        shown = text[start : start + width]
        out.append(f"{path}{f' [{place}]' if place else ''}: {shown}")
      if len(hits) > max(0, room):
        more.append(f"{path} ({len(hits) - max(0, room)} more)")
    if more:
      out.append("[not shown: " + "; ".join(more[:20]) + "]")
    return "\n".join(out)


def ifc_report(path: str, limit: int = 20) -> dict[str, Any]:
  """Opens an IFC model and looks for building services that cut through things.

  Args:
    path: The .ifc file.
    limit: Most intersections to list.

  Returns:
    {"schema", "elements", "services", "clashes": [text], "clash_count"} or
    {"error"}.
  """
  import ifcopenshell  # pylint: disable=g-import-not-at-top
  import ifcopenshell.geom  # pylint: disable=g-import-not-at-top

  try:
    model = ifcopenshell.open(path)
  except Exception as exc:  # pylint: disable=broad-exception-caught
    return {"error": f"does not open: {exc}"[:300]}
  elements = [
      e
      for e in model.by_type("IfcElement")
      if e.Representation and not e.is_a("IfcFeatureElement")
  ]
  services = [e for e in elements if e.is_a("IfcDistributionElement")]
  report = {
      "schema": model.schema,
      "elements": len(elements),
      "services": len(services),
      "clashes": [],
      "clash_count": 0,
  }
  if not services or len(elements) > 20_000:
    return report
  linked = set()
  for rel in model.by_type("IfcRelConnectsPorts"):
    ends = [_port_owner(p) for p in (rel.RelatingPort, rel.RelatedPort)]
    if all(ends):
      linked.add(frozenset(ends))
  for rel in model.by_type("IfcRelConnectsElements"):
    if rel.RelatingElement and rel.RelatedElement:
      linked.add(
          frozenset((rel.RelatingElement.id(), rel.RelatedElement.id()))
      )
  settings = ifcopenshell.geom.settings()
  tree = ifcopenshell.geom.tree()
  shapes = ifcopenshell.geom.iterator(settings, model, 1, include=elements)
  if not shapes.initialize():
    return report
  while True:
    tree.add_element(shapes.get())
    if not shapes.next():
      break
  seen = set()
  # deeper than 2 mm, so that faces that only touch are left out
  for clash in tree.clash_intersection_many(
      services, elements, tolerance=0.002, check_all=False
  ):
    a, b = model.by_id(clash.a.id()), model.by_id(clash.b.id())
    pair = frozenset((a.id(), b.id()))
    if len(pair) < 2 or pair in seen or pair in linked:
      continue
    seen.add(pair)
    if len(report["clashes"]) < limit:
      at = ", ".join(f"{v:.2f}" for v in clash.p1)
      report["clashes"].append(
          f"{a.is_a()} {a.Name or a.GlobalId} and {b.is_a()}"
          f" {b.Name or b.GlobalId}, {abs(clash.distance) * 1000:.0f} mm deep"
          f" near ({at})"
      )
  report["clash_count"] = len(seen)
  return report


def _port_owner(port: Any) -> int | None:
  for rel in getattr(port, "ContainedIn", None) or ():
    return rel.RelatedElement.id()
  for rel in getattr(port, "Nests", None) or ():
    return rel.RelatingObject.id()
  return None


if __name__ == "__main__":
  if len(sys.argv) == 3 and sys.argv[1] == "--ifc":
    if sys.platform == "linux":
      import resource

      # stay well inside the serve container's 4 GB
      resource.setrlimit(resource.RLIMIT_AS, (2_500_000_000, 2_500_000_000))
    print("IFC_REPORT " + json.dumps(ifc_report(sys.argv[2])))
