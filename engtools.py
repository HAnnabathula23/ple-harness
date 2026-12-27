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

"""Document tools that run in the harness container, not the task container.

The task container may not have PDF, Office or image libraries, so the harness
reads a file's bytes over the serve protocol and converts them here:

- `to_text(name, data, ...)`: PDF, Word, Excel, PowerPoint, e-mail and plain
  text files as text, page by page or sheet by sheet, with comments, markups and
  tracked changes (officetext.py); DXF drawings as tables (cadtools.py); zip
  archives and attachments file by file.
- `render(name, data, ...)`: PDF pages or images as PNG data URLs for a vision
  model, with an optional crop to zoom into part of a drawing.
- `markdown_to_docx(text)` and `sheets_to_xlsx(spec)`: real Office files from
  plain content, for task containers without python-docx or openpyxl.

Every function takes and returns plain values so it can be tested on its own.
"""

from __future__ import annotations

import base64
import collections
import csv
import datetime
import email
import email.policy
import html as html_escapes
import io
import json
import posixpath
import re
import zipfile
from typing import Any, Iterator

import cadtools
import officetext
import pdfgrid
import pdflayout

TEXT_EXT = {
    ".txt", ".md", ".csv", ".tsv", ".json", ".yaml", ".yml", ".py", ".xml",
    ".html", ".htm", ".ifc", ".log", ".ini", ".cfg", ".toml", ".sql",
    ".tex", ".js", ".ts", ".sh", ".inp", ".out", ".dat", ".fds", ".csv~",
}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff", ".webp"}
OFFICE_EXT = {".docx", ".docm", ".dotx", ".xlsx", ".xlsm", ".xltx", ".pptx", ".pptm"}
# A rendered image's longest side, in pixels: enough to read drawing text
# without sending more than a vision model downsamples to anyway.
MAX_SIDE = 1568
PNG_BYTES = 1_000_000  # a larger picture may be sent as JPEG


def ext(name: str) -> str:
  m = re.search(r"(\.[A-Za-z0-9~]+)$", name)
  return m.group(1).lower() if m else ""


def parse_pages(spec: Any, count: int, default_max: int) -> list[int]:
  """Turns "1-3,7" (1-based) into 0-based page indexes within `count`.

  Args:
    spec: A string such as "2", "1-5" or "1-3,8", an integer, or None/"" for
      the first `default_max` pages.
    count: Number of pages in the document.
    default_max: How many pages an empty spec selects.

  Returns:
    Sorted unique 0-based page indexes.
  """
  if spec in (None, "", "all"):
    return list(range(min(count, default_max if spec != "all" else count)))
  out: set[int] = set()
  for part in str(spec).replace(" ", "").split(","):
    if not part:
      continue
    if "-" in part:
      a, b = part.split("-", 1)
      lo = int(a) if a else 1
      hi = int(b) if b else count
      out.update(range(max(lo, 1) - 1, min(hi, count)))
    else:
      n = int(part)
      if 1 <= n <= count:
        out.add(n - 1)
  return sorted(out)


def _cell(value: Any) -> str:
  if value is None:
    return ""
  if isinstance(value, float):
    return f"{value:.10g}"
  if isinstance(value, (datetime.datetime, datetime.date)):
    return value.isoformat().removesuffix("T00:00:00")
  return str(value).replace("\t", " ").replace("\n", " ")


def pdf_text(data: bytes, pages: Any = None, again: bool = False) -> str:
  """Returns a PDF's text, page by page.

  Args:
    data: The file's bytes.
    pages: As in `to_text`.
    again: Whether a page of which `pdflayout` made something else than pdfium
      follows once more as pdfium gives it ("--- page 3 again ---"), for a search.
  """
  pdf = _opened(data)
  try:
    count = len(pdf)
    chosen = parse_pages(pages, count, 40)
    parts = [f"[PDF, {count} pages; showing {len(chosen)}]"]
    parts += _pdf_contents(pdf) if len(chosen) < count and not pages else []
    attached = []
    for n in range(pdf.count_attachments()):
      try:
        attached.append(pdf.get_attachment(n).get_name())
      except Exception:  # pylint: disable=broad-exception-caught
        attached.append("(name not readable)")
    if attached:
      parts.append(f"[files attached to the PDF: {', '.join(attached)}]")
    sparse, failed = 0, []
    for i in chosen:
      # a page that cannot be read costs that page, not the document
      try:
        page = pdf[i]
        textpage = page.get_textpage()
        try:
          text = textpage.get_text_range()
        except Exception:  # pylint: disable=broad-exception-caught
          text = textpage.get_text_bounded()
      except Exception as exc:  # pylint: disable=broad-exception-caught
        failed.append(exc)
        parts.append(
            f"--- page {i + 1} ---\n(this page could not be read:"
            f" {type(exc).__name__}: {str(exc)[:100]})")
        continue
      plain, fields = text, []
      try:
        fields = officetext.pdf_fields(pdf, page)
      except Exception:  # pylint: disable=broad-exception-caught
        pass  # then they are in the list of stamps
      try:
        text = pdflayout.page_text(textpage, plain, fields)
      except Exception:  # pylint: disable=broad-exception-caught
        # better its plain text than none
        text = "\n".join([plain, *(pdflayout.listed(f) for f in fields if f.text)])
      text = _tidy(text)
      if len(text) < 80:
        sparse += 1
      parts.append(f"--- page {i + 1} ---\n{text or '(no text layer)'}")
      codes = sum(ch == "\ufffd" or ch < " " and ch not in "\n\t" for ch in text)
      if codes > max(2, 0.03 * len(text)):
        parts.append(
            "[this page's text is not reliable: a font of it does not say which"
            " letters it has; look at the page with view_pages]")
      to_fill = [f for f in fields if f.kind == "text"]
      if to_fill:
        empty = [f.name or "(no name)" for f in to_fill if not f.text]
        parts.append(
            f"[a form: {len(to_fill) - len(empty)} of {len(to_fill)} fields on this"
            " page are filled in, see above"
            + (f"; empty: {', '.join(empty)[:300]}" if empty else "") + "]")
      try:
        told = officetext.pdf_markups(page, textpage)
        parts += told
        parts += officetext.pdf_drawn(
            pdf, i, plain, told, [f.text for f in fields if f.kind == "text"])
      except Exception as exc:  # pylint: disable=broad-exception-caught
        parts.append(f"[markups not read: {type(exc).__name__}]")
      if again and text != _tidy(plain):
        parts.append(f"--- page {i + 1} again ---\n{_tidy(plain)}")
    if failed and len(failed) == len(chosen):
      raise ValueError(f"no page of it could be read: {failed[0]}")
    if chosen and sparse >= max(1, len(chosen) // 2):
      parts.append(
          "[little or no text on some pages: they may be drawings or scans;"
          " look at them with view_pages]"
      )
    if len(chosen) < count:
      parts.append(
          f"[pages not shown: ask for them with pages=, e.g. pages='"
          f"{chosen[-1] + 2 if chosen else 1}-{count}']"
      )
    return _mended(_unbroken("\n".join(parts)))
  finally:
    pdf.close()


def _opened(data: bytes) -> Any:
  """A PDF, of pypdfium2; its form fields are in its pictures, too."""
  import pypdfium2 as pdfium  # pylint: disable=g-import-not-at-top

  pdf = pdfium.PdfDocument(data)
  try:
    pdf.init_forms()
  except Exception:  # pylint: disable=broad-exception-caught
    pass
  return pdf


def _tidy(text: str) -> str:
  return re.sub(r"[ \t]+\n", "\n", text.replace("\r\n", "\n")).strip()


# what a hyphen follows in the words of engineers
COMPOUND = set(
    "non self cross high low long short one two three four half full well cast"
    " built post pre semi multi co fire water air load wide hot cold".split())


def _mended(text: str) -> str:
  """Joins the words that a line end split.

  pdfium writes U+FFFE for the hyphen, so that nobody finds "non-combustible" or
  "specification". Whether the hyphen belongs to the word, the rest of the
  document may tell. If not, it stays in a tag ("AHU-EAST") and between two words
  ("fire-rated"), and goes where one side is no word ("effi-ciently"). Beside a
  digit it always stays: "Section C-3" is not "C3".
  """
  if "\ufffe" not in text:
    return text
  whole_words = re.sub(r"[\w-]*\ufffe[\w\ufffe-]*", " ", text.lower())
  known = collections.Counter(re.findall(r"\w+(?:-\w+)*", whole_words))
  parts = {p for word in known for p in word.split("-")} | COMPOUND

  def joined(m: re.Match[str]) -> str:
    whole, parted = m[1] + m[2], f"{m[1]}-{m[2]}"
    one, two = known[whole.lower()], known[parted.lower()]
    left, right = m[1].rpartition("-")[2], m[2].partition("-")[0]
    if left[-1].isdigit() or right[0].isdigit():
      return parted
    if one or two:
      return whole if one > two else parted
    if left[-1].isupper() or right[0].isupper():
      return parted
    if left.lower() in COMPOUND or {left.lower(), right.lower()} <= parts:
      return parted
    return whole

  for _ in range(3):  # a long word may be split more than once
    text = re.sub(r"(\w+(?:-\w+)*)\ufffe(\w+(?:-\w+)*)", joined, text)
  return text.replace("\ufffe", "-")


# words that begin a line of a narrow cell rather than end a broken word
LITTLE = set(
    "a an and are as at be by for from if in is it no not of off on or per"
    " see than that the to up via was with".split())


# a number or a date that is all there
WHOLE = re.compile(
    r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|\d{1,2}/\d{1,2}/\d{4}|\d{4}-\d\d-\d\d")


def _unbroken(text: str) -> str:
  """Joins the words that a narrow cell of a table broke without a hyphen.

  "Founda" and "tion" are one; "Cable" and "Trench" are two, though the
  column was as full. Two numbers are never made one.
  """
  mark = pdfgrid.BROKEN
  if mark not in text:
    return text
  word = r"\w+(?:[-.,/]\w+)*"
  around = re.sub(rf"(?:{word})?{mark}(?:(?:{word})?{mark})*(?:{word})?", " ", text)
  known = collections.Counter(re.findall(word, around.lower()))

  def joined(m: re.Match[str]) -> str:
    left, right = m[1], m[2]
    one, two = known[left.lower()], known[right.lower()]
    if known[(left + right).lower()] or (
        WHOLE.fullmatch(left + right) and not WHOLE.fullmatch(left)
    ):
      return left + right
    if (
        left[-1].islower() and not right[0].islower()
        or left[-1].isdigit() and re.match(r"[a-wyz]|x\D", right)
        or not re.search(r"[^\W\d_]", left + right)
        or {left.lower(), right.lower()} & LITTLE
        or two and (one or len(right) > 3)
    ):
      return f"{left} {right}"
    return left + right

  while mark in text:
    text, count = re.subn(rf"({word}){mark}({word})", joined, text)
    if not count:
      break
  return text.replace(mark, " ")


def _pdf_contents(pdf: Any) -> list[str]:
  """The bookmarks of a long document, to find the pages to read."""
  lines = []
  try:
    for mark in pdf.get_toc(max_depth=3):
      target = mark.get_dest()
      page = None if target is None else target.get_index()
      lines.append(
          f"{'  ' * mark.level}{mark.get_title()}"
          + (f", page {page + 1}" if page is not None else ""))
      if len(lines) >= 120:
        break
  except Exception:  # pylint: disable=broad-exception-caught
    return []
  return ["[bookmarks]", *lines] if lines else []


def docx_text(data: bytes) -> str:
  """A Word file as text, with everything that officetext.py can find in it."""
  try:
    return officetext.docx_text(data)
  except Exception:  # pylint: disable=broad-exception-caught
    return _docx_simple(data)  # an unusual file; better its plain text than none


def _docx_simple(data: bytes) -> str:
  import docx  # pylint: disable=g-import-not-at-top
  from docx.table import Table  # pylint: disable=g-import-not-at-top
  from docx.text.paragraph import Paragraph  # pylint: disable=g-import-not-at-top

  doc = docx.Document(io.BytesIO(data))
  out = []
  for section in doc.sections[:1]:
    header = "\n".join(p.text for p in section.header.paragraphs if p.text)
    if header.strip():
      out.append(f"[header] {header.strip()}")
  body = doc.element.body
  tables = 0
  for child in body.iterchildren():
    tag = child.tag.rsplit("}", 1)[-1]
    if tag == "p":
      p = Paragraph(child, doc)
      text = p.text.strip()
      if not text:
        continue
      style = (p.style.name if p.style is not None else "") or ""
      if style.lower().startswith("heading"):
        level = re.sub(r"\D", "", style) or "1"
        out.append(f"{'#' * min(int(level), 6)} {text}")
      elif "list" in style.lower():
        out.append(f"- {text}")
      else:
        out.append(text)
    elif tag == "tbl":
      tables += 1
      table = Table(child, doc)
      out.append(f"[table {tables}]")
      for row in table.rows:
        cells = []
        for cell in row.cells:
          t = cell.text.strip().replace("\n", " ")
          if not cells or cells[-1] != t:  # merged cells repeat their text
            cells.append(t)
        out.append(" | ".join(cells))
  comments = _docx_comments(data)
  if comments:
    out.append("[comments]\n" + comments)
  return "\n".join(out) or "(empty document)"


def _docx_comments(data: bytes) -> str:
  import zipfile  # pylint: disable=g-import-not-at-top

  try:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
      if "word/comments.xml" not in z.namelist():
        return ""
      xml = z.read("word/comments.xml").decode("utf-8", "replace")
  except (zipfile.BadZipFile, KeyError):
    return ""
  items = re.findall(r"<w:comment\b([^>]*)>(.*?)</w:comment>", xml, re.S)
  lines = []
  for attrs, body in items:
    author = re.search(r'w:author="([^"]*)"', attrs)
    text = " ".join(re.findall(r"<w:t[^>]*>([^<]*)</w:t>", body))
    lines.append(f"- {author.group(1) if author else '?'}: {text}")
  return "\n".join(lines)


def _plain_styles(data: bytes) -> bytes:
  """Takes all styles but the number formats out of a workbook."""
  out = io.BytesIO()
  with zipfile.ZipFile(io.BytesIO(data)) as old, zipfile.ZipFile(out, "w") as z:
    for name in old.namelist():
      part = old.read(name)
      if name == "xl/styles.xml":
        text = part.decode("utf-8", "replace")
        formats = re.search(r"<numFmts\b.*?</numFmts>", text, re.S)
        cells = re.search(r"<cellXfs\b.*?</cellXfs>", text, re.S)
        ids = re.findall(
            r'<xf\b[^>]*?\bnumFmtId="(\d+)"', cells[0] if cells else "") or ["0"]
        part = (
            '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/'
            f'2006/main">{formats[0] if formats else ""}<fonts><font/></fonts>'
            "<fills><fill><patternFill/></fill></fills><borders><border/></borders>"
            "<cellStyleXfs><xf/>"
            "</cellStyleXfs><cellXfs>"
            + "".join(f'<xf numFmtId="{n}"/>' for n in ids)
            + '</cellXfs><cellStyles><cellStyle name="Normal" xfId="0"'
            ' builtinId="0"/></cellStyles></styleSheet>')
      z.writestr(name, part)
  return out.getvalue()


def sheet_rows(ws: Any) -> Iterator[tuple[int, tuple[Any, ...]]]:
  """The rows of a sheet with their numbers; none if the sheet is a chart."""
  if hasattr(ws, "reset_dimensions"):
    # else every row is filled up to the last column, for a stray cell in the
    # far corner billions of cells
    ws.reset_dimensions()
    yield from enumerate(ws.iter_rows(values_only=True), start=1)


def xlsx_text(
    data: bytes, sheet: str | None = None, max_rows: int = 400,
    formulas: bool = False,
) -> str:
  import openpyxl  # pylint: disable=g-import-not-at-top

  try:
    extras = officetext.sheet_extras(data)
  except Exception:  # pylint: disable=broad-exception-caught
    extras = {}  # the values are worth more than what stands beside them
  options = {"data_only": not formulas, "read_only": True}
  try:
    wb = openpyxl.load_workbook(io.BytesIO(data), **options)
  except TypeError:  # it does not accept the styles that some programs write
    wb = openpyxl.load_workbook(io.BytesIO(_plain_styles(data)), **options)
  try:
    names = wb.sheetnames
    chosen = [s for s in names if sheet in (None, "", s)] or names
    out = [f"[workbook sheets: {', '.join(names)}]"]
    if sheet and sheet not in names:
      out.append(f"[no sheet named {sheet!r}; showing all]")
    for name in chosen:
      out += _sheet_text(
          wb[name], name, extras.get(name) or officetext.SheetExtras(), max_rows
      )
    if not formulas:
      out.append(
          "[values as last saved; pass formulas=true to see the formulas]"
      )
    return "\n".join(out)
  finally:
    wb.close()


def _sheet_text(
    ws: Any, name: str, extras: officetext.SheetExtras, max_rows: int
) -> list[str]:
  """One worksheet: its rows, with comments under the row they belong to."""
  try:
    dims = ws.calculate_dimension()
  except (ValueError, AttributeError):
    dims = "unknown size"
  out = [f"=== sheet {name!r} ({dims}{extras.state and ', hidden sheet'}) ==="]
  if extras.columns:
    out.append(f"[hidden columns: {extras.columns}]")
  comments: dict[int, list[str]] = {}
  for cell, texts in extras.comments.items():
    number = re.sub(r"\D", "", cell or "")
    if number:
      comments.setdefault(int(number), []).extend(
          f"[comment on {cell}: {text}]" for text in texts)
  struck: dict[int, list[int]] = {}
  for cell in extras.struck:
    letters, number = re.fullmatch(r"([A-Z]+)(\d+)", cell).groups()
    column = 0
    for c in letters:
      column = 26 * column + ord(c) - 64
    struck.setdefault(int(number), []).append(column - 1)
  shown, head = 0, None
  for r, row in sheet_rows(ws):
    if all(v is None for v in row):
      continue
    cells = [_cell(v) for v in row]
    for n in struck.get(r, ()):
      if n < len(cells) and cells[n]:
        cells[n] = f"~~{cells[n]}~~"
    while cells and cells[-1] == "":
      cells.pop()
    hidden = " (hidden)" if r in extras.rows else ""
    out.append(f"{r}{hidden}\t" + "\t".join(cells))
    out += comments.pop(r, [])
    head = head or r
    shown += 1
    if shown >= max_rows:
      last = int(re.sub(r"\D", "", dims.rsplit(":", 1)[-1]) or 0)
      if last > r or not last:
        rest = f"rows {r + 1} to {last}" if last else "the rows after this one"
        out.append(
            f"[stopped after {max_rows} rows: {rest} are not shown. To calculate"
            " with all of them, load the sheet in Python; to read them, pass"
            " max_rows]")
      break
  for _, texts in sorted(comments.items()):
    out += texts
  if struck:
    out.append("[~~text~~ is struck out in the sheet]")
  # the colour of a header row says nothing
  fills = [
      f"#{colour}: {officetext.ranges(cells)[:160]}"
      for colour, cells in extras.fills.items()
      if any(re.sub(r"\D", "", c) != str(head) for c in cells)]
  if fills:
    out.append(f"[cells with a fill colour: {'; '.join(fills[:6])}]")
  return out + extras.below


def pptx_text(data: bytes) -> str:
  import pptx  # pylint: disable=g-import-not-at-top

  pres = pptx.Presentation(io.BytesIO(data))
  shown = [n.rsplit("/", 1)[-1] for n in officetext.pictures(data)]
  out = []

  def shapes(group: Any) -> None:
    for shape in group:
      if hasattr(shape, "shapes"):
        shapes(shape.shapes)
      if shape.has_text_frame and shape.text_frame.text.strip():
        out.append(shape.text_frame.text.strip())
      if getattr(shape, "has_table", False) and shape.has_table:
        for row in shape.table.rows:
          out.append(" | ".join(c.text.strip() for c in row.cells))
      for text in officetext.shape_extras(shape, shown):
        out.append(text)

  for n, slide in enumerate(pres.slides, start=1):
    out.append(f"--- slide {n} ---")
    if slide._element.get("show") == "0":  # pylint: disable=protected-access
      out.append("[a hidden slide]")
    shapes(slide.shapes)
    if slide.has_notes_slide:
      notes = slide.notes_slide.notes_text_frame
      if notes is not None and notes.text.strip():
        out.append(f"[notes] {notes.text.strip()}")
    out += officetext.slide_comments(slide.part)
  return "\n".join(out) or "(empty presentation)"


def plain(data: bytes) -> str:
  """Decodes a text file: UTF-8, UTF-16 with its mark, or else Windows-1252."""
  if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
    return data.decode("utf-16", "replace")
  text = data.decode("utf-8-sig", "replace")
  bad = text.count("\ufffd")
  # one damaged byte in a UTF-8 file does not make it another encoding
  if bad and bad >= sum(c > "\x7f" for c in text) - bad:
    return data.decode("cp1252", "replace")
  return text


def _mail_body(part: Any) -> str:
  """Decodes one text part of an e-mail, whatever it says its charset is."""
  raw = part.get_payload(decode=True) or b""
  try:
    return raw.decode(part.get_content_charset() or "ascii")
  except (LookupError, UnicodeDecodeError):
    return plain(raw)


def html_text(html: str) -> str:
  """The text of a web page or an HTML e-mail, with its tables as rows."""
  html = re.sub(r"(?is)<!--.*?-->|<(script|style|head)\b.*?</\1\s*>", " ", html)
  html = re.sub(r"\s+", " ", html)
  html = re.sub(r"(?i)</t[dh]\s*>", " | ", html)
  html = re.sub(r"(?i)<br\b[^>]*>|</(p|div|tr|li|h\d|table)\s*>", "\n", html)
  html = html_escapes.unescape(re.sub(r"<[^>]+>", " ", html))
  lines = [" ".join(line.split()).removesuffix(" |") for line in html.split("\n")]
  return "\n".join(line for line in lines if line)


def eml_text(data: bytes, only: str | None = None, max_rows: int = 400) -> str:
  """An e-mail as text, with its attachments and the messages attached to it.

  Args:
    data: The message.
    only: One attachment to show in full; default the start of each.
    max_rows: For workbooks among the attachments.
  """
  msg = email.message_from_bytes(data, policy=email.policy.default)
  if only:
    names = []
    for part in msg.walk():
      name = part.get_filename()
      if name == only:
        return to_text(only, part.get_payload(decode=True) or b"", max_rows=max_rows)
      names += [name] if name else []
    return f"the message has no attachment {only}; it has: {', '.join(names)}"
  return _message(msg, max_rows)


def _message(msg: Any, max_rows: int, depth: int = 0) -> str:
  bodies, attached = [], []

  def walk(part: Any, html: bool = True) -> None:
    kind = part.get_content_type()
    if kind == "message/rfc822" and part.is_multipart():
      attached.append((None, part.get_payload(0)))
    elif part.is_multipart():
      options = part.get_payload()
      # the same text twice: the plain one will do, if it says anything
      if kind == "multipart/alternative" and any(
          p.get_content_type() == "text/plain" and _mail_body(p).strip()
          for p in options if not p.is_multipart()):
        html = False
      for p in options:
        walk(p, html)
    elif part.get_filename() or kind not in ("text/plain", "text/html"):
      attached.append((part.get_filename() or f"({kind})",
                       part.get_payload(decode=True) or b""))
    elif kind == "text/plain":
      bodies.append(_mail_body(part))
    elif html:
      bodies.append(html_text(_mail_body(part)))

  walk(msg)
  out = [
      f"{h}: {msg[h]}"
      for h in ("From", "To", "Cc", "Date", "Subject")
      if msg[h]
  ]
  body = "\n".join(b.strip() for b in bodies if b.strip())
  out += ["", body or "(no text body)"]
  files = [(n, d) for n, d in attached if n]
  if files:
    out.append("\n[attachments: " + "; ".join(
        f"{n} ({len(d)} bytes)" for n, d in files) + "]")
  for name, content in attached[:ZIP_MEMBERS]:
    if name is None:
      if depth < 5:
        out += ["", "=== attached message ===", _message(content, max_rows, depth + 1)]
      continue
    if ext(name) in (*IMAGE_EXT, ".zip", ".ifc") or name.startswith("("):
      continue
    try:
      text = to_text(name, content, max_rows=max_rows)
    except Exception as exc:  # pylint: disable=broad-exception-caught
      text = f"(unreadable: {type(exc).__name__}: {exc})"
    if len(text) > ZIP_MEMBER_CHARS:
      text = text[:ZIP_MEMBER_CHARS] + (
          f'\n[... {len(text) - ZIP_MEMBER_CHARS} more characters: read it with'
          f' sheet="{name}"]')
    out += ["", f"=== {name} ===", text]
  return "\n".join(out)


# characters shown of each file in an archive, unless one is asked for
ZIP_MEMBER_CHARS = 6000
ZIP_MEMBERS = 40
ZIP_MEMBER_BYTES = 30_000_000


def zip_text(
    data: bytes,
    only: str | None = None,
    max_rows: int = 400,
    skip: frozenset[int] | set[int] = frozenset(),
) -> str:
  """Lists an archive's files and shows the text of each.

  Args:
    data: The archive's bytes.
    only: One file of the archive to show in full; default the start of each.
    max_rows: For workbooks and drawings inside it.
    skip: CRC-32 of files on disk, which the reader gets separately.

  Returns:
    The list of files, then their texts.
  """
  with zipfile.ZipFile(io.BytesIO(data)) as z:
    files = [i for i in z.infolist() if not i.is_dir()]
    if only:
      files = [i for i in files if only in (i.filename, i.filename.split("/")[-1])]
      if not files:
        names = ", ".join(z.namelist()[:100])
        return f"the archive has no file {only}; it holds: {names}"
    out = [f"[zip archive, {len(files)} files]"] + [
        f"{i.filename} ({i.file_size} bytes)"
        + (", same as the file on disk" if i.CRC in skip else "")
        for i in files[:300]
    ]
    for i in files[:ZIP_MEMBERS]:
      kind = ext(i.filename)
      if i.CRC in skip or kind in IMAGE_EXT or i.file_size > ZIP_MEMBER_BYTES:
        continue
      if kind in (".zip", ".ifc"):
        text = "(unpack it to read it)"
      else:
        try:
          text = to_text(i.filename, z.read(i), max_rows=max_rows)
        except Exception as exc:  # pylint: disable=broad-exception-caught
          text = f"(unreadable: {type(exc).__name__}: {exc})"
      if not only and len(text) > ZIP_MEMBER_CHARS:
        text = text[:ZIP_MEMBER_CHARS] + (
            f'\n[... {len(text) - ZIP_MEMBER_CHARS} more characters: read it with'
            f' sheet="{i.filename}"]'
        )
      out += ["", f"=== {i.filename} ===", text]
  return "\n".join(out)


def to_text(
    name: str,
    data: bytes,
    pages: Any = None,
    sheet: str | None = None,
    max_rows: int = 400,
    formulas: bool = False,
) -> str:
  """Converts a document's bytes to text according to its file extension.

  Args:
    name: File name or path (its extension picks the converter).
    data: The file's bytes.
    pages: For PDFs, which pages ("1-5,9"); default the first 40.
    sheet: For workbooks, one sheet's name; for drawings, one layer's name;
      for archives and e-mails, one file's name; default all.
    max_rows: For workbooks, rows shown per sheet; for drawings, per table.
    formulas: For workbooks, show formulas instead of saved values.

  Returns:
    The document's text, or a note saying why it could not be read.
  """
  kind = ext(name)
  if data[:5] == b"%PDF-" or kind == ".pdf":
    return pdf_text(data, pages)
  if kind in (".docx", ".docm", ".dotx"):
    return docx_text(data)
  if kind in (".xlsx", ".xlsm", ".xltx"):
    return xlsx_text(data, sheet, max_rows, formulas)
  if kind in (".pptx", ".pptm"):
    return pptx_text(data)
  if kind == ".eml":
    return eml_text(data, sheet, max_rows)
  if kind == ".dxf":
    return cadtools.dxf_text(data, sheet, max_rows)
  if kind == ".zip":
    return zip_text(data, sheet, max_rows)
  if kind in IMAGE_EXT:
    return f"{name} is an image ({len(data)} bytes): look at it with view_pages"
  if kind in (".xls", ".doc", ".ppt", ".odt", ".ods", ".odp", ".dwg"):
    return (
        f"{name} is a legacy or binary format this tool does not read; try"
        " converting it in the container (e.g. soffice --headless --convert-to"
        " pdf) if a converter is installed"
    )
  if kind == ".fcstd":
    return cadtools.fcstd_text(data)
  if kind in (".tsv", ".csv") or kind in TEXT_EXT or b"\0" not in data[:8192]:
    text = plain(data)
    if kind == ".json":
      try:
        text = json.dumps(json.loads(text), indent=1)[: len(text) * 2]
      except ValueError:
        pass
    return text or "(empty file)"
  return (
      f"{name} is a binary file ({len(data)} bytes) of a type this tool does"
      " not read; inspect it with bash"
  )


def index_text(name: str, data: bytes, max_rows: int) -> str:
  """A whole document's text for `checks.DocIndex`."""
  if data[:5] == b"%PDF-" or ext(name) == ".pdf":
    return pdf_text(data, "all", again=True)
  return to_text(name, data, "all", None, max_rows)


def _data_url(image: Any) -> str:
  """Encodes an image for a model: as PNG, or as JPEG if that is far smaller.

  Drawings are sharper and smaller as PNG. Photos and noisy scans take several
  megabytes, and a dozen of them can be more than an endpoint accepts at once.
  """
  from PIL import Image  # pylint: disable=g-import-not-at-top

  if image.mode not in ("RGB", "L"):
    if "A" in image.getbands() or "transparency" in image.info:
      # a see-through drawing has its black lines on what would become black
      image = image.convert("RGBA")
      image = Image.alpha_composite(
          Image.new("RGBA", image.size, "white"), image
      )
    image = image.convert("RGB")
  w, h = image.size
  scale = min(1.0, MAX_SIDE / max(w, h))
  if scale < 1.0:
    image = image.resize((max(1, int(w * scale)), max(1, int(h * scale))))
  buf, kind = io.BytesIO(), "png"
  image.save(buf, format="PNG", optimize=True)
  if buf.tell() > PNG_BYTES:
    small = io.BytesIO()
    image.save(small, format="JPEG", quality=90, subsampling=0)
    if small.tell() < buf.tell() / 2:
      buf, kind = small, "jpeg"
  return (
      f"data:image/{kind};base64," + base64.b64encode(buf.getvalue()).decode()
  )


def _window(crop: Any) -> tuple[float, float, float, float]:
  """Reads [x0, y0, x1, y1], fractions of a page; anything else is all of it."""
  try:
    x0, y0, x1, y1 = (min(1.0, max(0.0, float(v))) for v in crop)
  except (TypeError, ValueError):
    return 0.0, 0.0, 1.0, 1.0
  if min(x1 - x0, y1 - y0) < 0.005:
    return 0.0, 0.0, 1.0, 1.0
  return x0, y0, x1, y1


def render(
    name: str, data: bytes, pages: Any = None, crop: Any = None,
    max_images: int = 4,
) -> tuple[list[str], str]:
  """Renders PDF pages or an image as PNG data URLs for a vision model.

  A crop renders the page at a higher resolution first, so zooming into a
  quarter of a drawing sheet shows its small text legibly.

  Args:
    name: File name (its extension and magic bytes pick the renderer).
    data: The file's bytes.
    pages: For PDFs, which pages ("1-2"); default the first. For Office files,
      which of the pictures in them.
    crop: Optional [x0, y0, x1, y1] fractions of the page to keep.
    max_images: The most images to return.

  Returns:
    (data URLs, a text note describing what was rendered).
  """
  from PIL import Image, ImageOps  # pylint: disable=g-import-not-at-top

  x0, y0, x1, y1 = _window(crop)
  if data[:5] == b"%PDF-" or ext(name) == ".pdf":
    pdf = _opened(data)
    try:
      count = len(pdf)
      chosen = parse_pages(pages or "1", count, 1)[:max_images]
      urls = []
      for i in chosen:
        page = pdf[i]
        w, h = page.get_size()
        # only the kept region, with its longest side at about MAX_SIDE px: the
        # whole of a large sheet at that scale could take gigabytes
        image = page.render(
            scale=min(8.0, MAX_SIDE / max((x1 - x0) * w, (y1 - y0) * h)),
            crop=(x0 * w, (1 - y1) * h, (1 - x1) * w, y0 * h),
        ).to_pil()
        urls.append(_data_url(image))
      note = (
          f"rendered page(s) {', '.join(str(i + 1) for i in chosen)} of"
          f" {count}" + (f", cropped to {list(crop)}" if crop else "")
      )
      return urls, note
    finally:
      pdf.close()

  def cut(content: bytes) -> tuple[str, str]:
    # photos may be stored sideways
    image = ImageOps.exif_transpose(Image.open(io.BytesIO(content)))
    w, h = image.size
    part = image.crop((int(x0 * w), int(y0 * h), int(x1 * w), int(y1 * h)))
    return _data_url(part), f"{w}x{h}"

  cropped = f", cropped to {list(crop)}" if crop else ""
  if ext(name) in OFFICE_EXT:
    names = officetext.pictures(data)
    if not names:
      raise ValueError("it holds no pictures; read it with read_document")
    chosen = parse_pages(pages or "1", len(names), 1)[:max_images]
    with zipfile.ZipFile(io.BytesIO(data)) as z:
      made = [cut(z.read(names[i])) for i in chosen]
    return [url for url, _ in made], (
        f"of {len(names)} picture(s) in the file, "
        + ", ".join(
            f"{i + 1} ({posixpath.basename(names[i])}, {size})"
            for i, (_, size) in zip(chosen, made))
        + cropped
    )
  url, size = cut(data)
  return [url], f"image {size}{cropped}"


# --- writing Office files -----------------------------------------------------

# **bold**, *italic*, `code` and ``code``. The markers must hug the text and
# stand apart from words, so that "3.0 * 3.0 * 0.6" and "2*b*d" keep their signs
_INLINE = re.compile(
    r"(``.+?``|`[^`]+`|(?<![\w*])\*\*(?=\S).+?(?<=\S)\*\*(?!\*)"
    r"|(?<![\w*])\*(?=[^\s*])[^*]*(?<=[^\s*])\*(?![\w*]))"
)
MONO = "Consolas"


def _runs(paragraph: Any, text: str) -> None:
  for piece in _INLINE.split(text):
    if not piece:
      continue
    if len(piece) > 4 and piece.startswith("``") and piece.endswith("``"):
      paragraph.add_run(piece[2:-2].strip()).font.name = MONO
    elif piece.startswith("**") and piece.endswith("**") and len(piece) > 4:
      paragraph.add_run(piece[2:-2]).bold = True
    elif piece.startswith("*") and piece.endswith("*") and len(piece) > 2:
      paragraph.add_run(piece[1:-1]).italic = True
    elif piece.startswith("`") and piece.endswith("`") and len(piece) > 2:
      paragraph.add_run(piece[1:-1]).font.name = MONO
    else:
      paragraph.add_run(piece)


def markdown_to_docx(text: str) -> bytes:
  """Builds a .docx from simple Markdown.

  Supports `#` headings, paragraphs, `-`/`*` (two levels) and `1.` lists, pipe
  tables, fenced code blocks, `\\pagebreak`, and **bold**, *italic* and `code`
  inline. `---` only separates sections. Short lines keep their line breaks.

  Args:
    text: Markdown source.

  Returns:
    The .docx file's bytes.
  """
  import docx  # pylint: disable=g-import-not-at-top
  from docx.enum.text import WD_BREAK  # pylint: disable=g-import-not-at-top
  from docx.shared import Pt  # pylint: disable=g-import-not-at-top

  doc = docx.Document()
  lines = text.replace("\r\n", "\n").split("\n")
  i = 0
  para: list[str] = []

  def flush():
    if para:
      # a short line ("Date: ...") was meant to end there; a long one is wrapped
      joined = "".join(
          s.strip() + ("\n" if len(s) < 60 or s.endswith("  ") else " ")
          for s in para[:-1]
      )
      _runs(doc.add_paragraph(), joined + para[-1].strip())
      para.clear()

  while i < len(lines):
    line = lines[i]
    stripped = line.strip()
    fence = re.match(r"^(`{3,}|~{3,})", stripped)
    if not stripped:
      flush()
    elif fence:
      flush()
      code = []
      i += 1
      while i < len(lines) and not lines[i].strip().startswith(fence.group(1)):
        code.append(lines[i].expandtabs(4))
        i += 1
      if code:
        run = doc.add_paragraph().add_run("\n".join(code))
        run.font.name, run.font.size = MONO, Pt(9)
    elif re.match(r"^#{1,6}\s", stripped):
      flush()
      level = len(stripped) - len(stripped.lstrip("#"))
      doc.add_heading(stripped[level:].strip(), level=min(level, 4))
    elif stripped in ("---", "***", "___"):
      flush()
    elif stripped == "\\pagebreak":
      flush()
      doc.add_paragraph().add_run().add_break(WD_BREAK.PAGE)
    elif stripped.startswith("|"):
      flush()
      rows = []
      while i < len(lines) and lines[i].strip().startswith("|"):
        row = re.sub(r"^\||(?<!\\)\|$", "", lines[i].strip())
        cells = [
            re.sub(r"<br\s*/?>", "\n", c.replace("\\|", "|")).strip()
            for c in re.split(r"(?<!\\)\|", row)
        ]
        if not all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
          rows.append(cells)
        i += 1
      if rows:
        width = max(len(r) for r in rows)
        table = doc.add_table(rows=len(rows), cols=width)
        table.style = "Table Grid"
        for r, row in enumerate(rows):
          for c in range(width):
            cell = table.cell(r, c)
            cell.text = ""
            _runs(cell.paragraphs[0], row[c] if c < len(row) else "")
            if r == 0:
              for run in cell.paragraphs[0].runs:
                run.bold = True
      continue
    elif re.match(r"^[-*+]\s", stripped):
      flush()
      nested = len(line) - len(line.lstrip()) >= 2
      style = "List Bullet 2" if nested else "List Bullet"
      _runs(doc.add_paragraph(style=style), stripped[2:].strip())
    elif re.match(r"^\d+[.)]\s", stripped):
      flush()
      # the number as written: Word's own list style would count on from the
      # previous list
      item = doc.add_paragraph()
      item.paragraph_format.left_indent = Pt(18)
      _runs(item, stripped)
    else:
      para.append(line)
    i += 1
  flush()
  buf = io.BytesIO()
  doc.save(buf)
  return buf.getvalue()


def sheets_to_xlsx(spec: Any) -> bytes:
  """Builds a .xlsx workbook.

  Args:
    spec: {"sheets": [{"name": str, "rows": [[cell, ...], ...],
      "widths": [number, ...] (optional), "bold_header": bool}]}, or a single
      sheet's rows as a list of lists. A cell that is a string starting with
      "=" is written as a formula. A CSV string is also accepted as one sheet.

  Returns:
    The .xlsx file's bytes.
  """
  import openpyxl  # pylint: disable=g-import-not-at-top
  from openpyxl.styles import Font  # pylint: disable=g-import-not-at-top

  if isinstance(spec, str) and spec.lstrip()[:1] in ("{", "["):
    try:
      spec = json.loads(spec)
    except json.JSONDecodeError as exc:
      # read as CSV it would make one long row of brackets and quotes
      raise ValueError(
          f"nothing was written: the content is not valid JSON ({exc.msg} at"
          f" character {exc.pos}, after"
          f" {spec[max(0, exc.pos - 60):exc.pos]!r})"
      ) from exc
  if isinstance(spec, str):
    spec = {"sheets": [{"name": "Sheet1",
                        "rows": list(csv.reader(io.StringIO(spec)))}]}
  if isinstance(spec, list):
    spec = {"sheets": [{"name": "Sheet1", "rows": spec}]}
  sheets = spec.get("sheets") if isinstance(spec, dict) else None
  if not sheets:
    raise ValueError('expected {"sheets": [{"name": ..., "rows": [[...]]}]}')
  wb = openpyxl.Workbook()
  wb.remove(wb.active)
  for n, sheet in enumerate(sheets, start=1):
    ws = wb.create_sheet(str(sheet.get("name") or f"Sheet{n}")[:31])
    for row in sheet.get("rows") or []:
      if not isinstance(row, (list, tuple)):
        raise ValueError(
            "nothing was written: each row must be a list of cells, not"
            f" {str(row)[:60]!r}"
        )
      ws.append([_xl_value(v) for v in row])
    if sheet.get("bold_header", True) and ws.max_row >= 1:
      for cell in ws[1]:
        cell.font = Font(bold=True)
    for c, width in enumerate(sheet.get("widths") or [], start=1):
      ws.column_dimensions[openpyxl.utils.get_column_letter(c)].width = width
  buf = io.BytesIO()
  wb.save(buf)
  return buf.getvalue()


def sheets_summary(data: bytes) -> str:
  """Says how large each sheet of a workbook is and how many formulas it has."""
  import openpyxl  # pylint: disable=g-import-not-at-top

  book = openpyxl.load_workbook(io.BytesIO(data))
  parts, total = [], 0
  for sheet in book.worksheets:
    count = sum(c.data_type == "f" for row in sheet.iter_rows() for c in row)
    total += count
    parts.append(
        f"'{sheet.title}' ({sheet.max_row} rows x {sheet.max_column} columns,"
        f" {count} formulas)"
    )
  text = "sheets: " + ", ".join(parts)
  if total:
    text += ". Its formulas show no results until it is recalculated and saved"
  return text


def _xl_value(value: Any) -> Any:
  if isinstance(value, str):
    s = value.strip()
    if re.fullmatch(r"-?\d+", s) and len(s) < 16 and not s.startswith("0"):
      return int(s)
    if re.fullmatch(r"-?\d*\.\d+(e-?\d+)?", s, re.I):
      return float(s)
  return value
