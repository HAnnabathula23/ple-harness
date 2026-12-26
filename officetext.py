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

"""What the usual libraries leave out of Office files, PDFs and e-mails.

python-docx gives no text for a tracked insertion, a deletion, a content control
or an equation, and no clause numbers: "The slab is [150 -> 200] mm thick" reads
"The slab is mm thick". openpyxl's fast mode has no cell comments and does not
say what is hidden or struck out, and pdfium's text leaves out the markups. In a
project file these are often the newest word on something, so they are read here
from the files' own XML:

- `docx_text`: a whole Word file.
- `sheet_extras`: per worksheet, what stands beside its values.
- `pdf_markups`: a page's annotations.
- `pdf_fields`: what a page's form fields hold, and where they stand.
- `pictures`: the pictures inside an Office file, for `engtools.render`.
"""

from __future__ import annotations

import collections
import io
import posixpath
import re
import zipfile
from typing import Any, Iterator, NamedTuple

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
M = "{http://schemas.openxmlformats.org/officeDocument/2006/math}"
MC = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
C = "{http://schemas.openxmlformats.org/drawingml/2006/chart}"
D = "{http://schemas.openxmlformats.org/drawingml/2006/diagram}"
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
W14 = "{http://schemas.microsoft.com/office/word/2010/wordml}"
W15 = "{http://schemas.microsoft.com/office/word/2012/wordml}"
RASTER = (".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff", ".webp")
CHART_POINTS = 40  # of one series, how many are shown
HEADER_CHARS = 400


class Parts:
  """The XML parts of an Office file and the links between them."""

  def __init__(self, data: bytes):
    self.zip = zipfile.ZipFile(io.BytesIO(data))
    self.names = set(self.zip.namelist())

  def xml(self, name: str) -> Any:
    """The root element of a part, or None if there is no such part."""
    from lxml import etree  # pylint: disable=g-import-not-at-top

    if name not in self.names:
      return None
    parser = etree.XMLParser(resolve_entities=False, huge_tree=True, recover=True)
    return etree.fromstring(self.zip.read(name), parser)

  def links(self, name: str) -> dict[str, tuple[str, str]]:
    """The parts that a part refers to: {id: (last word of the kind, name)}."""
    folder, base = posixpath.split(name)
    root = self.xml(f"{folder}/_rels/{base}.rels")
    out = {}
    for rel in root if root is not None else ():
      if not isinstance(rel.tag, str) or rel.get("TargetMode") == "External":
        continue
      target = rel.get("Target") or ""
      out[rel.get("Id")] = (
          (rel.get("Type") or "").rsplit("/", 1)[-1],
          posixpath.normpath(posixpath.join(folder, target)).lstrip("/")
          if not target.startswith("/") else target.lstrip("/"),
      )
    return out


def pictures(data: bytes) -> list[str]:
  """The pictures in an Office file that can be shown, in their order."""
  names = [
      n for n in zipfile.ZipFile(io.BytesIO(data)).namelist()
      if "/media/" in n and n.lower().endswith(RASTER)
  ]
  return sorted(names, key=lambda n: [
      int(p) if p.isdigit() else p for p in re.split(r"(\d+)", n)])


def chart_text(root: Any) -> str:
  """The title and the values of a chart, as saved with it."""
  if root is None:
    return ""

  def values(node: Any) -> list[str]:
    points = [] if node is None else node.findall(f".//{C}pt")
    return [p.findtext(f"{C}v") or "" for p in points]

  title = "".join(t.text or "" for t in root.iterfind(f".//{C}title//{A}t"))
  out = [f"[chart{': ' + title if title else ''}]"]
  for ser in root.iter(f"{C}ser"):
    name = " ".join(values(ser.find(f"{C}tx"))) or ser.findtext(
        f"{C}tx//{C}v") or ser.findtext(f"{C}tx//{C}f") or "series"
    across = values(ser.find(f"{C}cat")) or values(ser.find(f"{C}xVal"))
    up = values(ser.find(f"{C}val")) or values(ser.find(f"{C}yVal"))
    pairs = [
        f"{across[n]}: {v}" if n < len(across) else v for n, v in enumerate(up)]
    if not pairs:  # a program that does not save the values with the chart
      cells = ser.findtext(f"{C}val//{C}f") or ser.findtext(f"{C}yVal//{C}f")
      pairs = [f"the cells {cells}"] if cells else []
    more = len(pairs) - CHART_POINTS
    out.append(f"  {name}: " + "; ".join(pairs[:CHART_POINTS]) + (
        f"; and {more} more" if more > 0 else ""))
  return "\n".join(out) if len(out) > 1 or title else ""


def diagram_text(root: Any) -> str:
  """The words in the boxes of a SmartArt diagram."""
  boxes = () if root is None else root.iter(f"{D}pt")
  words = [w for b in boxes if (w := " ".join(_words(b).split()))]
  return f"[diagram: {' / '.join(words)}]" if words else ""


def _words(node: Any) -> str:
  """All text in `node`, whatever its namespace."""
  return "".join(
      t.text or "" for t in node.iter()
      if isinstance(t.tag, str) and t.tag.rsplit("}", 1)[-1] == "t")


# --- Word --------------------------------------------------------------------------


def _on(node: Any) -> bool:
  """Whether a switch such as <w:strike/> is there and not turned off."""
  return node is not None and node.get(f"{W}val") not in ("0", "false", "off", "none")


def _letters(n: int) -> str:
  # as Word does it: a ... z, aa, bb, ...
  return chr(97 + (n - 1) % 26) * ((n - 1) // 26 + 1) if n > 0 else ""


def _roman(n: int) -> str:
  out = ""
  for value, sign in (
      (1000, "m"), (900, "cm"), (500, "d"), (400, "cd"), (100, "c"), (90, "xc"),
      (50, "l"), (40, "xl"), (10, "x"), (9, "ix"), (5, "v"), (4, "iv"), (1, "i")):
    while n >= value:
      out, n = out + sign, n - value
  return out


def _numeral(n: int, form: str) -> str:
  if form == "none":
    return ""
  if form in ("lowerLetter", "upperLetter"):
    return _letters(n).upper() if form[0] == "u" else _letters(n)
  if form in ("lowerRoman", "upperRoman"):
    return _roman(n).upper() if form[0] == "u" else _roman(n)
  return f"{n:02d}" if form == "decimalZero" else str(n)


class Numbering:
  """Works out the numbers that Word gives to clauses and lists."""

  def __init__(self, parts: Parts, styles: dict[str, Any]):
    self.styles = styles
    self.lists: dict[str, tuple[str, dict[int, int]]] = {}  # num: (list, starts)
    self.levels: dict[str, dict[int, Any]] = {}  # list: {level: its element}
    self.counts: dict[str, dict[int, int]] = {}
    self.used: set[tuple[str, int]] = set()
    root = parts.xml("word/numbering.xml")
    if root is None:
      return
    links = {}
    for a in root.iterfind(f"{W}abstractNum"):
      key = a.get(f"{W}abstractNumId")
      self.levels[key] = {
          int(v.get(f"{W}ilvl") or 0): v for v in a.iterfind(f"{W}lvl")}
      link = a.find(f"{W}numStyleLink")
      if link is not None:
        links[key] = link.get(f"{W}val")
    for num in root.iterfind(f"{W}num"):
      ref, starts = num.find(f"{W}abstractNumId"), {}
      for o in num.iterfind(f"{W}lvlOverride"):
        begin = o.find(f"{W}startOverride")
        if begin is not None:
          starts[int(o.get(f"{W}ilvl") or 0)] = int(begin.get(f"{W}val") or 1)
      if ref is not None:
        self.lists[num.get(f"{W}numId")] = (ref.get(f"{W}val"), starts)
    for key, style in links.items():  # a list that is defined by a style
      found = self._of_style(style)
      if found and found[0] in self.lists:
        self.levels[key] = self.levels.get(self.lists[found[0]][0], {})

  def _of_style(self, style: str | None) -> tuple[str, int | None] | None:
    for _ in range(12):
      node = self.styles.get(style or "")
      if node is None:
        return None
      num = node.find(f"{W}pPr/{W}numPr")
      if num is not None and num.find(f"{W}numId") is not None:
        level = num.find(f"{W}ilvl")
        return num.find(f"{W}numId").get(f"{W}val"), (
            int(level.get(f"{W}val") or 0) if level is not None else None)
      based = node.find(f"{W}basedOn")
      style = based.get(f"{W}val") if based is not None else None
    return None

  def label(self, paragraph: Any, style: str | None) -> tuple[str, int] | None:
    """The number (or "-") of a paragraph and its level; None if it has none."""
    num, level = None, None
    own = paragraph.find(f"{W}pPr/{W}numPr")
    if own is not None:
      if own.find(f"{W}numId") is not None:
        num = own.find(f"{W}numId").get(f"{W}val")
      if own.find(f"{W}ilvl") is not None:
        level = int(own.find(f"{W}ilvl").get(f"{W}val") or 0)
    if num is None:
      found = self._of_style(style)
      if found is None:
        return None
      num, level = found[0], level if level is not None else found[1]
    if num not in self.lists:  # "0" takes a paragraph out of its style's list
      return None
    key, starts = self.lists[num]
    levels = self.levels.get(key, {})
    if level is None:  # the level that belongs to the style
      level = next((
          n for n, v in levels.items()
          if v.find(f"{W}pStyle") is not None
          and v.find(f"{W}pStyle").get(f"{W}val") == style), 0)
    if level not in levels:
      return None

    def get(n: int, name: str, default: str) -> str:
      node = levels[n].find(f"{W}{name}") if n in levels else None
      return default if node is None else node.get(f"{W}val") or default

    counts = self.counts.setdefault(key, {})
    if level in starts and (num, level) not in self.used:
      counts[level] = starts[level]
    elif level in counts:
      counts[level] += 1
    else:
      counts[level] = int(get(level, "start", "1"))
    self.used.add((num, level))
    for n in [n for n in counts if n > level]:
      if get(n, "lvlRestart", "") != "0":
        del counts[n]
    form = get(level, "numFmt", "decimal")
    if form == "bullet":
      return "-", level
    legal = _on(levels[level].find(f"{W}isLgl"))

    def number(m: re.Match[str]) -> str:
      n = int(m[1]) - 1
      if n not in counts:
        counts[n] = int(get(n, "start", "1"))
      return _numeral(counts[n], "decimal" if legal else get(n, "numFmt", "decimal"))

    return re.sub(r"%(\d)", number, get(level, "lvlText", "")).strip(), level


def _math(node: Any) -> str:
  """An equation on one line, such as (q L^2)/(8)."""
  tag = node.tag if isinstance(node.tag, str) else ""

  def part(name: str) -> str:
    child = node.find(f"{M}{name}")
    return "" if child is None else "".join(_math(c) for c in child)

  def group(text: str) -> str:
    return text if re.fullmatch(r"[\w.,]*", text) else f"({text})"

  if tag == f"{M}t":
    return node.text or ""
  if tag == f"{M}f":
    return f"{group(part('num'))}/{group(part('den'))}"
  if tag == f"{M}sSup":
    return f"{group(part('e'))}^{group(part('sup'))}"
  if tag == f"{M}sSub":
    return f"{group(part('e'))}_{group(part('sub'))}"
  if tag == f"{M}sSubSup":
    return f"{group(part('e'))}_{group(part('sub'))}^{group(part('sup'))}"
  if tag == f"{M}rad":
    root = part("deg")
    return f"root{root}({part('e')})" if root else f"sqrt({part('e')})"
  if tag == f"{M}nary":
    sign = node.find(f"{M}naryPr/{M}chr")
    sign = sign.get(f"{M}val") if sign is not None else "\u222b"
    limits = f"_{group(part('sub'))}^{group(part('sup'))} "
    return f"{sign}{limits if len(limits) > 3 else ' '}{part('e')}"
  if tag == f"{M}d":
    ends = [node.find(f"{M}dPr/{M}{n}") for n in ("begChr", "endChr")]
    left, right = (
        d if e is None else e.get(f"{M}val") or ""
        for e, d in zip(ends, "()"))
    inner = ", ".join(
        "".join(_math(c) for c in e) for e in node.iterfind(f"{M}e"))
    return left + inner + right
  return "".join(_math(c) for c in node)


class Word:
  """Turns a Word file into text."""

  def __init__(self, data: bytes):
    self.parts = Parts(data)
    rel = self.parts.links("")  # of the package: which part is the document
    self.main = next(
        (n for k, n in rel.values() if k == "officeDocument"), "word/document.xml")
    styles = self.parts.xml("word/styles.xml")
    self.styles = {
        s.get(f"{W}styleId"): s
        for s in (() if styles is None else styles.iterfind(f"{W}style"))}
    self.numbering = Numbering(self.parts, self.styles)
    self.links = self.parts.links(self.main)
    self.shown = [n.rsplit("/", 1)[-1] for n in pictures(data)]
    self.open: dict[str, list[str]] = {}  # comment: what it is attached to, so far
    self.anchors: dict[str, str] = {}
    self.changes: dict[str, str] = {}  # author: last date
    self.tables = 0

  def text(self) -> str:
    """The whole document, and what stands outside its body."""
    root = self.parts.xml(self.main)
    if root is None:
      raise ValueError("it has no document part")
    body = [line for part in root.iterfind(f"{W}body")
            for line in self.blocks(part) if line.strip()]
    for number, bits in self.open.items():
      self.anchors.setdefault(number, "".join(bits))
    out = [*self.margins("header"), *self.margins("footer")]
    text = "\n".join(body)
    if self.changes:
      who = ", ".join(f"{a} {d}".strip() for a, d in list(self.changes.items())[:8])
      out.append(
          "[tracked changes, not yet accepted, by " + who + ": {+inserted+},"
          " {-deleted-}]")
    if "~~" in text:
      out.append("[~~text~~ is struck out in the document]")
    out.append(text or "(empty document)")
    for kind in ("footnotes", "endnotes"):
      notes = self.notes(kind)
      if notes:
        out.append(f"[{kind}]\n" + "\n".join(notes))
    comments = self.comments()
    if comments:
      out.append("[comments]\n" + "\n".join(comments))
    return "\n".join(line for line in out if line)

  def margins(self, kind: str) -> list[str]:
    """What stands in the headers or footers, each text once."""
    out = []
    for what, name in self.links.values():
      root = self.parts.xml(name) if what == kind else None
      if root is None:
        continue
      links, self.links = self.links, self.parts.links(name)
      text = " / ".join(" ".join(t.split()) for t in self.blocks(root) if t.strip())
      self.links = links
      # a page number alone says nothing
      if re.search(r"[^\W\d_]{2}", re.sub(r"(?i)\bpage\b|\bof\b", "", text)):
        out.append(f"[{kind}] {text[:HEADER_CHARS]}")
    return list(dict.fromkeys(out))

  def notes(self, kind: str) -> list[str]:
    root, out = self.parts.xml(f"word/{kind}.xml"), []
    mark = "" if kind == "footnotes" else "e"
    for note in () if root is None else root:
      if isinstance(note.tag, str) and not note.get(f"{W}type"):
        text = " ".join(" ".join(self.blocks(note)).split())
        out.append(f"[^{mark}{note.get(f'{W}id')}] {text}")
    return out

  def comments(self) -> list[str]:
    root, extra = self.parts.xml("word/comments.xml"), {}
    ext = self.parts.xml("word/commentsExtended.xml")
    for e in () if ext is None else ext:
      extra[e.get(f"{W15}paraId")] = (e.get(f"{W15}paraIdParent"), e.get(f"{W15}done"))
    out = []
    for c in () if root is None else root.iterfind(f"{W}comment"):
      ids = [p.get(f"{W14}paraId") for p in c.iter(f"{W}p")]
      parent, done = extra.get(ids[-1] if ids else None, (None, None))
      text = " ".join(" ".join(self.blocks(c)).split())
      on = " ".join(self.anchors.get(c.get(f"{W}id"), "").split())
      on = on if len(on) < 160 else on[:100] + " ... " + on[-50:]
      about = "".join((
          f", {c.get(f'{W}date')[:10]}" if c.get(f"{W}date") else "",
          ", a reply" if parent else "",
          ", marked as resolved" if done == "1" else "",
          f', on "{on}"' if on else ""))
      out.append(f"- {c.get(f'{W}author') or '?'}{about}: {text}")
    return out

  def blocks(self, node: Any) -> Iterator[str]:
    """The paragraphs and tables in `node`, one string each."""
    for child in () if node is None else node:
      tag = child.tag
      if tag == f"{W}p":
        yield self.paragraph(child)
      elif tag == f"{W}tbl":
        yield self.table(child)
      elif tag == f"{W}sdt":
        yield from self.blocks(child.find(f"{W}sdtContent"))
      elif tag in (f"{W}ins", f"{W}moveTo", f"{W}customXml"):
        yield from self.blocks(child)

  def paragraph(self, p: Any) -> str:
    style = p.find(f"{W}pPr/{W}pStyle")
    style = style.get(f"{W}val") if style is not None else None
    text = self.inline(p)
    # runs that belong together get one pair of marks
    text = text.replace("~~~~", "").replace("+}{+", "").replace("-}{-", "").strip()
    if not text:
      return ""  # Word numbers it all the same, but such a list item is rare
    found = self.numbering.label(p, style)
    label, level = found or ("", 0)
    heading = self.heading(style)
    if heading:
      return f"{'#' * min(heading, 6)} {label + ' ' if label else ''}{text}"
    if not found:
      name = self.name(style)
      return f"- {text}" if "list" in name and "paragraph" not in name else text
    return "  " * level + (f"{label} {text}" if label else text)

  def name(self, style: str | None) -> str:
    node = self.styles.get(style or "")
    name = None if node is None else node.find(f"{W}name")
    return ((name.get(f"{W}val") if name is not None else style) or "").lower()

  def heading(self, style: str | None) -> int:
    """The level of a heading's style, 0 for other text."""
    for _ in range(12):
      if self.styles.get(style or "") is None:
        return 0
      m = re.fullmatch(r"heading (\d)|(title)", self.name(style))
      if m:
        return int(m[1] or 1)
      based = self.styles[style].find(f"{W}basedOn")
      style = based.get(f"{W}val") if based is not None else None
    return 0

  def inline(self, node: Any) -> str:
    out = []
    for child in node:
      tag = child.tag
      if tag == f"{W}r":
        text = self.run(child)
      elif tag in (f"{W}ins", f"{W}moveTo", f"{W}del", f"{W}moveFrom"):
        text, added = self.inline(child), tag in (f"{W}ins", f"{W}moveTo")
        if text:
          who, day = child.get(f"{W}author") or "?", (child.get(f"{W}date") or "")[:10]
          self.changes[who] = max(self.changes.get(who, ""), day)
          text = "{+" + text + "+}" if added else "{-" + text + "-}"
      elif tag in (f"{M}oMath", f"{M}oMathPara"):
        text = self.said(_math(child))
      elif tag == f"{W}sdt":
        content = child.find(f"{W}sdtContent")
        text = "" if content is None else self.inline(content)
      elif tag in (f"{W}hyperlink", f"{W}smartTag", f"{W}fldSimple", f"{W}customXml",
                   f"{W}dir", f"{W}bdo"):
        text = self.inline(child)
      elif tag == f"{W}commentRangeStart":
        self.open[child.get(f"{W}id")], text = [], ""
      elif tag == f"{W}commentRangeEnd":
        number, text = child.get(f"{W}id"), ""
        self.anchors[number] = "".join(self.open.pop(number, []))
      else:
        text = ""
      out.append(text)
    return "".join(out)

  def said(self, text: str) -> str:
    """Notes `text` for the comments that are attached to it; returns it."""
    for bits in self.open.values():
      bits.append(text)
    return text

  def run(self, r: Any) -> str:
    look, out = r.find(f"{W}rPr"), []
    for child in r:
      tag = child.tag
      if tag in (f"{W}t", f"{W}delText"):
        out.append(child.text or "")
      elif tag == f"{W}tab":
        out.append("\t")
      elif tag in (f"{W}br", f"{W}cr"):
        out.append("\n")
      elif tag == f"{W}noBreakHyphen":
        out.append("-")
      elif tag == f"{W}sym":
        out.append(self.symbol(child.get(f"{W}char") or ""))
      elif tag == f"{W}footnoteReference":
        out.append(f"[^{child.get(f'{W}id')}]")
      elif tag == f"{W}endnoteReference":
        out.append(f"[^e{child.get(f'{W}id')}]")
      elif tag in (f"{W}drawing", f"{W}pict", f"{W}object"):
        out.append(self.drawing(child))
      elif tag == f"{MC}AlternateContent":  # the fallback says the same again
        for d in child.iterfind(f"{MC}Choice/*"):
          out.append(self.drawing(d))
    text = "".join(out)
    if look is not None and text.strip():
      if _on(look.find(f"{W}strike")) or _on(look.find(f"{W}dstrike")):
        text = f"~~{text}~~"
      if _on(look.find(f"{W}vanish")):
        text = f"[hidden text: {text}]"
    return self.said(text)

  @staticmethod
  def symbol(code: str) -> str:
    """A character of the Symbol font, where its place is not that of Unicode."""
    try:
      n = int(code, 16)
    except ValueError:
      return ""
    n = n - 0xF000 if n >= 0xF000 else n
    known = {
        0xA3: "\u2264", 0xB3: "\u2265", 0xB0: "\u00b0", 0xB1: "\u00b1", 0xB4: "\u00d7",
        0xB7: "\u2022", 0xB9: "\u2260", 0xBB: "\u2248", 0xD6: "\u221a", 0x44: "\u0394",
        0x46: "\u03a6", 0x53: "\u03a3", 0x57: "\u03a9", 0x61: "\u03b1", 0x62: "\u03b2",
        0x64: "\u03b4", 0x65: "\u03b5", 0x66: "\u03c6", 0x67: "\u03b3", 0x68: "\u03b7",
        0x6C: "\u03bb", 0x6D: "\u03bc", 0x70: "\u03c0", 0x71: "\u03b8", 0x72: "\u03c1",
        0x73: "\u03c3", 0x74: "\u03c4", 0x77: "\u03c9"}
    return known.get(n, chr(n) if 32 <= n < 127 else "")

  def drawing(self, node: Any) -> str:
    """Text boxes, charts and pictures."""
    out = []
    for box in node.iter(f"{W}txbxContent"):
      if any(a.tag == f"{MC}Fallback" for a in box.iterancestors()):
        continue
      text = " / ".join(" ".join(t.split()) for t in self.blocks(box) if t.strip())
      if text:
        out.append(f" [text box: {text}] ")
    for chart in node.iter(f"{C}chart"):
      _, name = self.links.get(chart.get(f"{R}id"), ("", ""))
      text = chart_text(self.parts.xml(name))
      if text:
        out.append(f"\n{text}\n")
    for graph in node.iter(f"{D}relIds"):
      _, name = self.links.get(graph.get(f"{R}dm"), ("", ""))
      out.append(f" {diagram_text(self.parts.xml(name))} ")
    for blip in node.iter(f"{A}blip"):
      _, name = self.links.get(blip.get(f"{R}embed"), ("", ""))
      base = name.rsplit("/", 1)[-1]
      if base in self.shown:
        out.append(f" [picture {self.shown.index(base) + 1}: {base}] ")
      elif base:
        out.append(f" [picture: {base}] ")
    return "".join(out)

  def table(self, node: Any) -> str:
    self.tables += 1
    out, above = [f"[table {self.tables}]"], {}
    for row in node.iter(f"{W}tr"):
      if next(a for a in row.iterancestors(f"{W}tbl")) is not node:
        continue  # a table in one of the cells: it is shown there
      cells, column = [], 0
      for cell in row.iter(f"{W}tc"):
        if next(a for a in cell.iterancestors(f"{W}tr")) is not row:
          continue
        look = cell.find(f"{W}tcPr")
        span = merge = None
        if look is not None:
          span, merge = look.find(f"{W}gridSpan"), look.find(f"{W}vMerge")
        # lines of a cell often belong to those of the next one
        text = " / ".join(
            " ".join(t.split()) for b in self.blocks(cell)
            for t in b.split("\n") if t.strip())
        if merge is not None and merge.get(f"{W}val") != "restart" and not text:
          text = above.get(column, "")  # it goes on from the row above
        above[column] = text
        column += int(span.get(f"{W}val") or 1) if span is not None else 1
        cells.append(text)
      if any(cells):
        out.append(" | ".join(cells))
    return "\n".join(out)


def docx_text(data: bytes) -> str:
  """A Word file as text; see `Word`."""
  return Word(data).text()


# --- Excel -------------------------------------------------------------------------


def ranges(cells: list[str]) -> str:
  """Shortens a list of cells: B2, B3, B4, D7 becomes B2:B4, D7."""
  columns: dict[str, list[int]] = {}
  for cell in cells:
    m = re.fullmatch(r"([A-Z]+)(\d+)", cell)
    if m:
      columns.setdefault(m[1], []).append(int(m[2]))
  out = []
  for column, rows in columns.items():
    rows.sort()
    start = last = rows[0]
    for row in [*rows[1:], None]:
      if row is not None and row <= last + 1:
        last = row
        continue
      out.append(f"{column}{start}" + (f":{column}{last}" if last > start else ""))
      start = last = row
  return ", ".join(out)


class SheetExtras:
  """What stands beside the values of a worksheet.

  Attributes:
    state: "" or "hidden".
    comments: {cell: ["author: text"]}.
    struck: Cells whose text is struck out.
    rows: Numbers of the hidden rows.
    columns: The hidden columns, such as "F, H:J".
    fills: {colour: cells with a value}.
    below: Text boxes, charts and pictures.
  """

  def __init__(self):
    self.state, self.columns = "", ""
    self.comments: dict[str, list[str]] = {}
    self.struck: set[str] = set()
    self.rows: set[int] = set()
    self.fills: dict[str, list[str]] = {}
    self.below: list[str] = []


def _letter(n: int) -> str:
  out = ""
  while n:
    n, rest = divmod(n - 1, 26)
    out = chr(65 + rest) + out
  return out


def sheet_extras(data: bytes) -> dict[str, SheetExtras]:
  """Reads what openpyxl's fast mode leaves out; {name of the sheet: extras}."""
  parts = Parts(data)
  book, links = parts.xml("xl/workbook.xml"), parts.links("xl/workbook.xml")
  if book is None:
    return {}
  spread = "{*}"
  people = {}
  for kind, name in links.values():
    root = parts.xml(name) if kind == "person" else None
    for p in () if root is None else root:
      people[p.get("id")] = p.get("displayName") or "?"
  struck, colours = _styles(parts, spread)
  shown = [n.rsplit("/", 1)[-1] for n in pictures(data)]
  out = {}
  for sheet in book.iterfind(f"{spread}sheets/{spread}sheet"):
    extras = out[sheet.get("name") or ""] = SheetExtras()
    if (sheet.get("state") or "visible") != "visible":
      extras.state = "hidden"
    _, name = links.get(sheet.get(f"{R}id"), ("", ""))
    if name not in parts.names:
      continue
    _cells(parts.zip.read(name), extras, struck, colours)
    own = parts.links(name)
    threads = {}
    for kind, target in own.values():
      root = parts.xml(target) if "omment" in kind else None
      if root is None:
        continue
      if kind == "threadedComment":
        for c in root:
          threads.setdefault(c.get("ref"), []).append(
              f"{people.get(c.get('personId'), '?')}, {(c.get('dT') or '')[:10]}: "
              + " ".join((c.findtext(f"{spread}text") or "").split()))
        continue
      authors = [a.text or "" for a in root.iterfind(f"{spread}authors/{spread}author")]
      for c in root.iterfind(f"{spread}commentList/{spread}comment"):
        text, who = " ".join(_words(c).split()), int(c.get("authorId") or 0)
        who = authors[who] if who < len(authors) else ""
        # Excel starts a note with its author's name
        if not text.startswith(who + ":") and who and not who.startswith("tc="):
          text = f"{who}: {text}"
        extras.comments.setdefault(c.get("ref"), []).append(text)
    extras.comments |= threads  # the note beside a thread is a copy of it
    for kind, target in own.values():
      if kind == "drawing":
        extras.below += _sheet_drawing(parts, target, shown)
  return out


def _styles(parts: Parts, spread: str) -> tuple[set[str], dict[str, str]]:
  """Which cell styles strike the text out, and which have a colour of their own."""
  root = parts.xml("xl/styles.xml")
  if root is None:
    return set(), {}
  lines = [
      any(_plain_on(s) for s in f.iterfind(f"{spread}strike"))
      for f in root.iterfind(f"{spread}fonts/{spread}font")]
  fills = []
  for f in root.iterfind(f"{spread}fills/{spread}fill"):
    pattern = f.find(f"{spread}patternFill")
    colour = None if pattern is None else pattern.find(f"{spread}fgColor")
    rgb = "" if colour is None else (colour.get("rgb") or "")[-6:].upper()
    solid = pattern is not None and pattern.get("patternType") == "solid"
    fills.append(rgb if solid and rgb not in ("FFFFFF", "000000") else "")
  struck, colours = set(), {}
  for n, xf in enumerate(root.iterfind(f"{spread}cellXfs/{spread}xf")):
    font, fill = int(xf.get("fontId") or 0), int(xf.get("fillId") or 0)
    if font < len(lines) and lines[font]:
      struck.add(str(n))
    if fill < len(fills) and fills[fill]:
      colours[str(n)] = fills[fill]
  return struck, colours


def _plain_on(node: Any) -> bool:
  return node.get("val") not in ("0", "false")


def _cells(
    xml: bytes, extras: SheetExtras, struck: set[str], colours: dict[str, str]
) -> None:
  """Finds hidden rows and columns, struck-out and coloured cells."""
  text = xml.decode("utf-8", "replace")
  for m in re.finditer(r"<(?:\w+:)?row\b[^>]*>", text):
    if re.search(r'\bhidden="(?:1|true)"', m[0]):
      number = re.search(r'\br="(\d+)"', m[0])
      if number:
        extras.rows.add(int(number[1]))
  columns = []
  for m in re.finditer(r"<(?:\w+:)?col\b[^>]*>", text):
    if re.search(r'\bhidden="(?:1|true)"', m[0]):
      ends = [re.search(rf'\b{n}="(\d+)"', m[0]) for n in ("min", "max")]
      if all(ends):
        a, b = _letter(int(ends[0][1])), _letter(int(ends[1][1]))
        columns.append(a if a == b else f"{a}:{b}")
  extras.columns = ", ".join(columns)
  if not struck and not colours:
    return
  # a cell that ends at once has a style but no value
  for m in re.finditer(r"<(?:\w+:)?c\b([^>]*[^>/])>(?!</)", text):
    style, cell = re.search(r'\bs="(\d+)"', m[1]), re.search(r'\br="([A-Z]+\d+)"', m[1])
    if style and cell:
      if style[1] in struck:
        extras.struck.add(cell[1])
      if style[1] in colours:
        extras.fills.setdefault(colours[style[1]], []).append(cell[1])


def _sheet_drawing(parts: Parts, name: str, shown: list[str]) -> list[str]:
  root, links, out = parts.xml(name), parts.links(name), []
  for shape in () if root is None else root.iter():
    tag = shape.tag.rsplit("}", 1)[-1] if isinstance(shape.tag, str) else ""
    if tag == "txBody":
      text = " / ".join(
          t for p in shape.iterfind(f"{A}p") if (t := " ".join(_words(p).split())))
      if text:
        out.append(f"[text box] {text}")
    elif tag == "chart" and shape.get(f"{R}id"):
      out.append(chart_text(parts.xml(links.get(shape.get(f"{R}id"), ("", ""))[1])))
    elif tag == "blip":
      base = links.get(shape.get(f"{R}embed"), ("", ""))[1].rsplit("/", 1)[-1]
      if base in shown:
        out.append(f"[picture {shown.index(base) + 1}: {base}]")
  return [t for t in out if t]


# --- PowerPoint --------------------------------------------------------------------


def shape_extras(shape: Any, shown: list[str]) -> list[str]:
  """Charts, diagrams and pictures in a shape of python-pptx.

  Args:
    shape: The shape; a group's own shapes are not looked at.
    shown: The file's pictures, by the names `pictures` gives.
  """
  from lxml import etree  # pylint: disable=g-import-not-at-top

  if hasattr(shape, "shapes"):
    return []
  node, out = shape._element, []  # pylint: disable=protected-access

  def part(number: str | None) -> Any:
    try:
      return shape.part.related_part(number)
    except KeyError:
      return None

  for tag, key, read in (
      (f"{C}chart", f"{R}id", chart_text), (f"{D}relIds", f"{R}dm", diagram_text)):
    for link in node.iter(tag):
      target = part(link.get(key))
      if target is not None:
        out.append(read(etree.fromstring(target.blob)))
  for blip in node.iter(f"{A}blip"):
    target = part(blip.get(f"{R}embed"))
    base = "" if target is None else posixpath.basename(str(target.partname))
    if base in shown:
      out.append(f"[picture {shown.index(base) + 1}: {base}]")
  return [t for t in out if t]


def slide_comments(part: Any) -> list[str]:
  """The comments on a slide, given its part in python-pptx."""
  from lxml import etree  # pylint: disable=g-import-not-at-top

  def find(owner: Any, *kinds: str) -> list[Any]:
    return [
        etree.fromstring(r.target_part.blob) for r in owner.rels.values()
        if not r.is_external and r.reltype.rsplit("/", 1)[-1] in kinds]

  local = lambda e: e.tag.rsplit("}", 1)[-1] if isinstance(e.tag, str) else ""  # noqa: E731
  names, out = {}, []
  for root in find(part.package.main_document_part, "commentAuthors", "authors"):
    names |= {a.get("id"): a.get("name") or "?" for a in root}
  for root in find(part, "comments"):
    for c in root.iter():
      if local(c) not in ("cm", "reply"):
        continue
      # an older file has one text element, a newer one a body with runs
      bodies = [e for e in c if local(e) in ("text", "txBody")]
      text = " ".join(" ".join((b.text or "") + _words(b) for b in bodies).split())
      day = (c.get("dt") or c.get("created") or "")[:10]
      out.append(
          f"[comment on this slide: {names.get(c.get('authorId'), '?')}"
          f"{', ' + day if day else ''}: {text}]")
  return out


# --- PDF ---------------------------------------------------------------------------

MARKUPS = {
    1: "note", 3: "text", 4: "line", 5: "box", 6: "circle", 7: "cloud or polygon",
    8: "polyline", 9: "highlight", 10: "underline", 11: "squiggle", 12: "strike-out",
    13: "stamp", 14: "insertion mark", 15: "drawing", 17: "attached file", 28: "redaction"}
FIELD = 20
OVER_TEXT = (9, 10, 11, 12, 28)
# notes, links, marks over text and pop-ups: they are not drawn with text
NOT_DRAWN = (1, 2, 9, 10, 11, 12, 16)


class Field(NamedTuple):
  """A field of a form."""

  name: str
  kind: str  # text, box (to tick) or signature
  text: str  # what it holds
  hidden: bool
  left: float
  right: float
  low: float
  high: float


def pdf_fields(pdf: Any, page: Any) -> list[Field]:
  """The form fields of a page of pypdfium2, but for its buttons.

  Args:
    pdf: The document, after its init_forms().
    page: The page.
  """
  import ctypes  # pylint: disable=g-import-not-at-top

  import pypdfium2.raw as c  # pylint: disable=g-import-not-at-top

  if not pdf.formenv:
    return []

  def told(function: Any, annot: Any) -> str:
    size = function(pdf.formenv.raw, annot, None, 0)
    if size <= 2:
      return ""
    buffer = ctypes.create_string_buffer(size)
    function(
        pdf.formenv.raw, annot,
        ctypes.cast(buffer, ctypes.POINTER(c.FPDF_WCHAR)), size)
    text = buffer.raw[: size - 2].decode("utf-16-le", "replace")
    return " ".join(text.replace("\x00", "").split())

  out = []
  for n in range(c.FPDFPage_GetAnnotCount(page.raw)):
    annot = c.FPDFPage_GetAnnot(page.raw, n)
    if not annot:
      continue
    try:
      if c.FPDFAnnot_GetSubtype(annot) != FIELD:
        continue
      sort = c.FPDFAnnot_GetFormFieldType(pdf.formenv.raw, annot)
      kind, text = "text", ""
      if sort in (c.FPDF_FORMFIELD_CHECKBOX, c.FPDF_FORMFIELD_RADIOBUTTON):
        kind = "box"
        text = "[x]" if c.FPDFAnnot_IsChecked(pdf.formenv.raw, annot) else "[ ]"
      elif sort == c.FPDF_FORMFIELD_SIGNATURE:
        kind = "signature"
        text = "[digitally signed]" if c.FPDFAnnot_HasKey(annot, b"V") else ""
      elif sort in (c.FPDF_FORMFIELD_TEXTFIELD, c.FPDF_FORMFIELD_COMBOBOX,
                    c.FPDF_FORMFIELD_LISTBOX):
        text = told(c.FPDFAnnot_GetFormFieldValue, annot)
      else:
        continue
      box = c.FS_RECTF()
      if not c.FPDFAnnot_GetRect(annot, box):
        continue
      out.append(Field(
          told(c.FPDFAnnot_GetFormFieldName, annot), kind, text,
          bool(c.FPDFAnnot_GetFlags(annot) & (2 | 32)),
          min(box.left, box.right), max(box.left, box.right),
          min(box.bottom, box.top), max(box.bottom, box.top)))
    finally:
      c.FPDFPage_CloseAnnot(annot)
  return out


def pdf_drawn(
    pdf: Any, number: int, plain: str, told: list[str], held: list[str] = ()
) -> list[str]:
  """The text in a page's stamps, signature boxes and fields.

  It belongs to the annotations' pictures, which pdfium leaves out of the page's
  text: "VOID" on a drawing, or who signed it and when. Once the annotations are
  made a part of the page, it stands at the end of that text. This changes `pdf`.

  Args:
    pdf: The document, of pypdfium2.
    number: The page, from 0.
    plain: The page's text without it.
    told: What pdf_markups() said about the page, so that nothing comes twice.
    held: What its form fields hold.

  Returns:
    One line, or none.
  """
  import pypdfium2.raw as c  # pylint: disable=g-import-not-at-top

  page = pdf[number]
  drawn = False
  for n in range(c.FPDFPage_GetAnnotCount(page.raw)):
    annot = c.FPDFPage_GetAnnot(page.raw, n)
    if annot:
      drawn = drawn or c.FPDFAnnot_GetSubtype(annot) not in NOT_DRAWN
      c.FPDFPage_CloseAnnot(annot)
  if not drawn or c.FPDFPage_Flatten(page.raw, 0) != c.FLATTEN_SUCCESS:
    return []
  page.close()
  text = pdf[number].get_textpage().get_text_range()
  if text.startswith(plain):
    more = text[len(plain):].splitlines()
  else:
    rest = collections.Counter(plain.splitlines())
    more = []
    for line in text.splitlines():
      if rest[line]:
        rest[line] -= 1
      else:
        more.append(line)
  # where its lines end is not certain
  known = "".join(" ".join([*told, *held]).split())
  more = [" ".join(line.split()) for line in more]
  for text in sorted(filter(None, held), key=len, reverse=True):
    found = rf"(?<!\w){re.escape(text)}(?!\w)"
    more = [re.sub(found, " ", line) for line in more]
  more = [" ".join(line.split()) for line in more]
  # a tick or a cross is one letter of a font of signs
  more = [m for m in more if len(re.findall(r"\w", m)) > 1
          and "".join(m.split()) not in known]
  if not more:
    return []
  return [f"[in stamps, signature boxes or fields: {' | '.join(more)[:1500]}]"]


def pdf_markups(page: Any, textpage: Any) -> list[str]:
  """The markups of a page of pypdfium2.

  Args:
    page: The page.
    textpage: Its text, to say what a highlight or a strike-out covers.

  Returns:
    One line for each, in the order of the file.
  """
  import ctypes  # pylint: disable=g-import-not-at-top

  import pypdfium2.raw as c  # pylint: disable=g-import-not-at-top

  def value(annot: Any, key: bytes) -> str:
    size = c.FPDFAnnot_GetStringValue(annot, key, None, 0)
    if size <= 2:
      return ""
    buffer = ctypes.create_string_buffer(size)
    c.FPDFAnnot_GetStringValue(
        annot, key, ctypes.cast(buffer, ctypes.POINTER(c.FPDF_WCHAR)), size)
    return " ".join(buffer.raw[: size - 2].decode("utf-16-le", "replace").split())

  middles: list[tuple[float, float]] = []  # of each character of the page

  def covered(annot: Any) -> str:
    if not middles:
      for n in range(textpage.count_chars()):
        left, low, right, high = textpage.get_charbox(n)
        middles.append(((left + right) / 2, (low + high) / 2))
    out = []
    for n in range(c.FPDFAnnot_CountAttachmentPoints(annot)):
      q = c.FS_QUADPOINTSF()
      if not c.FPDFAnnot_GetAttachmentPoints(annot, n, q):
        continue
      xs, ys = (q.x1, q.x2, q.x3, q.x4), (q.y1, q.y2, q.y3, q.y4)
      last = -9
      # by its middle, a character belongs to one line only, and a decimal point
      # at the lower edge of the mark is not lost
      for k, (x, y) in enumerate(middles):
        if min(xs) <= x <= max(xs) and min(ys) <= y <= max(ys):
          between = textpage.get_text_range(last + 1, k - last - 1) if last >= 0 and k > last + 1 else ""
          out.append((" " if last < 0 or between else "") + textpage.get_text_range(k, 1))
          last = k
    return " ".join("".join(out).split())

  out, silent = [], 0
  for n in range(c.FPDFPage_GetAnnotCount(page.raw)):
    annot = c.FPDFPage_GetAnnot(page.raw, n)
    if not annot:
      continue
    try:
      kind = c.FPDFAnnot_GetSubtype(annot)
      if kind not in MARKUPS:
        continue
      text, who = value(annot, b"Contents"), value(annot, b"T")
      day = re.match(r"D:(\d{4})(\d\d)(\d\d)", value(annot, b"M"))
      over = covered(annot) if kind in OVER_TEXT else ""
      if kind == 13:
        text = text or value(annot, b"Subj") or value(annot, b"Name")
      if not text and not over:
        silent += 1
        continue
      out.append(
          f"[markup, {MARKUPS[kind]}"
          + (f" by {who}" if who else "")
          + (f", {day[1]}-{day[2]}-{day[3]}" if day else "")
          + (f', on "{over[:300]}"' if over else "")
          + (f": {text}" if text else "")
          + "]")
    finally:
      c.FPDFPage_CloseAnnot(annot)
  if silent:
    out.append(
        f"[{silent} drawn markup(s) without text on this page: look at it with"
        " view_pages]")
  return out
