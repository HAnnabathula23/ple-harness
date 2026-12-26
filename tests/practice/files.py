"""Writes and reads the made-up documents of the practice tasks."""

from __future__ import annotations

import csv
import email.message
import json
import os
import sys
from typing import Any

import docx
import openpyxl

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
import engtools  # noqa: E402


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
  wb = openpyxl.Workbook()
  wb.remove(wb.active)
  for name, rows in sheets.items():
    sheet = wb.create_sheet(name)
    for row in rows:
      sheet.append(row)
  wb.save(ready(path))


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
    with open(path, "rb") as f:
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
          fine &= value is not None and not str(value).startswith("#")
  return count, fine


def near(value: Any, truth: float, share: float = 0.01) -> bool:
  """Whether a delivered number is the right one, to within `share` of it."""
  try:
    return abs(float(value) - truth) <= abs(truth) * share + 1e-9
  except (TypeError, ValueError):
    return False
