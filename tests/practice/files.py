"""Writes and reads the made-up documents of the practice tasks."""

from __future__ import annotations

import csv
import ctypes
import email.message
import io
import json
import os
import re
import sys
import threading
import zipfile
from typing import Any

import docx
import openpyxl

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
import engtools  # noqa: E402

# the PDF library crashes the whole process if two threads use it at once, and
# run_practice.py plays several tasks side by side
ONE_AT_A_TIME = threading.Lock()


def ready(path: str) -> str:
  os.makedirs(os.path.dirname(path), exist_ok=True)
  return path


def pdf(path: str, title: str, blocks: list[Any]) -> None:
  """Writes a PDF. A string is a paragraph, a list of rows a table, None a new page."""
  from reportlab.lib import colors, pagesizes, styles  # noqa: PLC0415
  from reportlab.platypus import (  # noqa: PLC0415
      PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle)
  look = styles.getSampleStyleSheet()
  out: list[Any] = [Paragraph(title, look["Heading2"])]
  for block in blocks:
    if block is None:
      out.append(PageBreak())
    elif isinstance(block, str):
      out += [Paragraph(block, look["BodyText"]), Spacer(1, 4)]
    else:
      grid = Table([[str(c) for c in row] for row in block], repeatRows=1)
      grid.setStyle(TableStyle([
          ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
          ("FONTSIZE", (0, 0), (-1, -1), 8),
          ("BACKGROUND", (0, 0), (-1, 0), colors.lightgrey)]))
      out += [grid, Spacer(1, 8)]
  SimpleDocTemplate(ready(path), pagesize=pagesizes.A4, title=title).build(out)


def mark_pdf(path: str, over: str, nth: int, text: str, who: str) -> None:
  """Strikes a word of a PDF out, with a comment, as a reviewer does."""
  with ONE_AT_A_TIME:
    _mark_pdf(path, over, nth, text, who)


def _mark_pdf(path: str, over: str, nth: int, text: str, who: str) -> None:
  import pypdfium2  # noqa: PLC0415
  import pypdfium2.raw as raw  # noqa: PLC0415
  document = pypdfium2.PdfDocument(path)
  page = document[0]
  words = page.get_textpage()
  search = words.search(over, match_whole_word=True)
  index, count = [search.get_next() for _ in range(nth)][-1]
  boxes = [words.get_charbox(n) for n in range(index, index + count)]
  left, low, right, high = (f(b[n] for b in boxes) for n, f in enumerate((min, min, max, max)))
  annot = raw.FPDFPage_CreateAnnot(page.raw, raw.FPDF_ANNOT_STRIKEOUT)
  raw.FPDFAnnot_SetRect(annot, raw.FS_RECTF(left, high, right, low))
  raw.FPDFAnnot_AppendAttachmentPoints(
      annot, raw.FS_QUADPOINTSF(left, high, right, high, left, low, right, low))
  for key, value in ((b"Contents", text), (b"T", who), (b"M", "D:20260330091500Z")):
    data = ctypes.create_string_buffer((value + "\0").encode("utf-16-le"))
    raw.FPDFAnnot_SetStringValue(annot, key, ctypes.cast(data, ctypes.POINTER(raw.FPDF_WCHAR)))
  raw.FPDFPage_CloseAnnot(annot)
  out = io.BytesIO()
  document.save(out)
  document.close()
  with open(path, "wb") as f:
    f.write(out.getvalue())


def word(path: str, title: str, blocks: list[Any]) -> None:
  """Writes a Word file from paragraphs and tables, as pdf() does."""
  doc = docx.Document()
  doc.add_heading(title, 1)
  for block in blocks:
    if isinstance(block, str):
      doc.add_paragraph(block)
      continue
    grid = doc.add_table(rows=0, cols=len(block[0]), style="Table Grid")
    for row in block:
      for cell, value in zip(grid.add_row().cells, row):
        cell.text = str(value)
  doc.save(ready(path))


def book(path: str, sheets: dict[str, list[list[Any]]]) -> None:
  """Writes a workbook. A pair (formula, value) is a formula with its result."""
  wb, results = openpyxl.Workbook(), []
  wb.remove(wb.active)
  for name, rows in sheets.items():
    sheet, found = wb.create_sheet(name), {}
    for r, row in enumerate(rows, 1):
      sheet.append([c[0] if isinstance(c, tuple) else c for c in row])
      found |= {sheet.cell(r, n).coordinate: c[1]
                for n, c in enumerate(row, 1) if isinstance(c, tuple)}
    results.append(found)
  wb.save(ready(path))
  # openpyxl leaves the results out: add them, as a spreadsheet program would
  with zipfile.ZipFile(path) as z:
    parts = {n: z.read(n).decode() if n.endswith(".xml") else z.read(n)
             for n in z.namelist()}
  for n, found in enumerate(results, 1):
    part = f"xl/worksheets/sheet{n}.xml"
    for cell, value in found.items():
      kind = ' t="str"' if isinstance(value, str) else ""
      parts[part], done = re.subn(
          rf'<c r="{cell}"([^>]*?)><f>(.*?)</f><v\s*(?:/>|></v>)',
          lambda m, k=kind, v=value, c=cell: f'<c r="{c}"{m[1]}{k}><f>{m[2]}</f><v>{v}</v>',
          parts[part])
      if done != 1:
        raise ValueError(f"{cell} was not found in {part}")
  with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
    for name, data in parts.items():
      z.writestr(name, data)


def rows_csv(path: str, header: list[str], rows: list[list[Any]]) -> None:
  with open(ready(path), "w", encoding="utf-8", newline="") as f:
    csv.writer(f).writerows([header, *rows])


def write_json(path: str, data: Any) -> None:
  with open(ready(path), "w", encoding="utf-8") as f:
    json.dump(data, f, indent=1)


def mail(path: str, sender: str, to: str, date: str, subject: str, text: str) -> None:
  msg = email.message.EmailMessage()
  msg["From"], msg["To"], msg["Date"], msg["Subject"] = sender, to, date, subject
  msg.set_content(text + "\n")
  with open(ready(path), "wb") as f:
    f.write(bytes(msg))


# --- what the graders use ----------------------------------------------------------


def text_of(path: str) -> str:
  """The text of a delivered file, or "" if it is missing or does not open."""
  try:
    with open(path, "rb") as f, ONE_AT_A_TIME:
      return engtools.to_text(path, f.read())
  except Exception:  # pylint: disable=broad-exception-caught
    return ""


def table_of(path: str) -> tuple[list[str], list[dict[str, str]]]:
  """The header and rows of a CSV file; ([], []) if it cannot be read."""
  try:
    with open(path, encoding="utf-8-sig", newline="") as f:
      rows = csv.DictReader(f)
      return list(rows.fieldnames or []), list(rows)
  except (OSError, UnicodeDecodeError, csv.Error):
    return [], []


def json_of(path: str) -> dict[str, Any]:
  try:
    with open(path, encoding="utf-8") as f:
      data = json.load(f)
    return data if isinstance(data, dict) else {}
  except (OSError, ValueError):
    return {}


def formulas_in(path: str) -> tuple[int, bool]:
  """How many formulas a workbook has, and whether all show a usable value."""
  try:
    live = openpyxl.load_workbook(path)
    seen = openpyxl.load_workbook(path, data_only=True)
  except Exception:  # pylint: disable=broad-exception-caught
    return 0, False
  count, fine = 0, True
  for sheet in live:
    for row in sheet.iter_rows():
      for cell in row:
        if isinstance(cell.value, str) and cell.value.startswith("="):
          count += 1
          value = seen[sheet.title][cell.coordinate].value
          # a result of "" reads as None
          fine &= (value is not None or '""' in cell.value) and not str(value).startswith("#")
  return count, fine


def near(value: Any, truth: float, share: float = 0.01) -> bool:
  """Whether a delivered number is the right one, to within `share` of it."""
  try:
    return abs(float(value) - truth) <= abs(truth) * share + 1e-9
  except (TypeError, ValueError):
    return False
