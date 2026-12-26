"""Round-trip tests for engtools (run: python -m pytest tests or python tests/test_engtools.py)."""

import base64
import io
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import engtools  # noqa: E402


def make_pdf() -> bytes:
  from reportlab.pdfgen import canvas
  buf = io.BytesIO()
  c = canvas.Canvas(buf)
  c.drawString(72, 720, "SHEET S-101 ROOF FRAMING PLAN")
  c.drawString(72, 700, "Deck: 1.5B 20 GA, 36/7 pattern, fy = 33 ksi")
  c.showPage()
  c.drawString(72, 720, "Page two: wind 115 mph, Exposure C")
  c.showPage()
  c.save()
  return buf.getvalue()


def test_pdf():
  pdf = make_pdf()
  text = engtools.to_text("plan.pdf", pdf)
  assert "[PDF, 2 pages" in text and "S-101" in text and "Exposure C" in text
  assert "Exposure C" not in engtools.to_text("plan.pdf", pdf, pages="1")
  urls, note = engtools.render("plan.pdf", pdf, pages="2")
  assert len(urls) == 1 and urls[0].startswith("data:image/png;base64,")
  assert "page(s) 2 of 2" in note
  urls, note = engtools.render("plan.pdf", pdf, pages="1", crop=[0, 0, 0.5, 0.25])
  assert "cropped" in note


def test_a_bad_page_costs_only_that_page():
  pdf = make_pdf()
  kids = re.search(rb"/Kids \[ (\d+) 0 R (\d+) 0 R", pdf)
  first, second = pdf[: kids.start(1)], pdf[kids.end(2):]
  text = engtools.to_text("plan.pdf", first + kids[1] + b" 0 R 99" + second)
  assert "S-101" in text and "page 2 ---\n(this page could not be read" in text, text
  try:
    engtools.to_text("plan.pdf", first + b"98 0 R 99" + second)
  except ValueError as exc:
    assert "no page of it could be read" in str(exc)
  else:
    raise AssertionError("a document without a page that can be read")


def one_page(*lines: str) -> bytes:
  from reportlab.pdfgen import canvas
  buf = io.BytesIO()
  c = canvas.Canvas(buf)
  for n, line in enumerate(lines):
    c.drawString(72, 720 - 14 * n, line)
  c.save()
  return buf.getvalue()


def test_words_that_a_line_end_split():
  text = engtools.to_text("a.pdf", one_page(
      "The walls shall be non-", "combustible and self-", "supporting, cast-in-",
      "place. See the specifi-", "cation, or the Specification for 4-",
      "2. A self-supporting, cast-in-place wall; trans-", "verse"))
  # as the rest of the document has it; if it has neither, by the two halves
  assert "be non-combustible and self-supporting, cast-in-place. See the specification," in text, text
  assert "transverse" in text and "\ufffe" not in text, text
  text = engtools.to_text("a.pdf", one_page(
      "Unit AHU-", "EAST runs effi-", "ciently on a fire-", "rated, steel-", "framed wall of steel;",
      "it is framed. C3 and C3 are pumps; see Figure C-", "3."))
  assert "Unit AHU-EAST runs efficiently on a fire-rated, steel-framed wall" in text, text
  assert re.search(r"see Figure C-\s*3\.", text), text
  # both ways are there: the one that is there more often
  text = engtools.to_text("a.pdf", one_page("A re-", "entry; reentry, re-entry, re-entry"))
  assert "A re-entry; reentry" in text, text


def schedule(turned: bool = False) -> bytes:
  """A pump schedule that is drawn column by column, with an empty cell."""
  from reportlab.pdfgen import canvas
  buf = io.BytesIO()
  c = canvas.Canvas(buf, pagesize=(792, 792))
  if turned:
    c.translate(0, 792)
    c.rotate(-90)
  c.setFont("Helvetica", 10)
  c.drawString(72, 700, "The pumps are selected at 60 F water. Limit: 10")
  c.setFont("Helvetica", 6)
  c.drawString(72 + c.stringWidth("The pumps are selected at 60 F water. Limit: 10", "Helvetica", 10), 705, "-6")
  c.setFont("Helvetica", 10)
  for x, column in [
      (72, ["Pump", "P-1", "P-2", "P-3", "P-4"]),
      (200, ["Flow", "450", "460", "470", "480"]),
      (300, ["Head", "61", "", "63", "64"]),
      (400, ["Power", "10.5", "11.5", "12.5", "13.5"]),
      (500, ["Remarks", "with a spare", "", "standby", ""]),
  ]:
    for n, cell in enumerate(column):
      if cell:
        c.drawString(x, 660 - 30 * n, cell)
  c.drawString(500, 648, "flush")
  c.drawString(500, 618, "seal water unit")
  c.drawString(500, 606, "by the owner")
  c.drawString(72, 480, "Pump P-4 is to be ordered by the owner.")
  c.save()
  return buf.getvalue()


def test_pdf_tables():
  text = engtools.to_text("a.pdf", schedule())
  lines = text.splitlines()
  assert "at 60 F water. Limit: 10^-6" in text, text
  at = lines.index("[table; its columns stand as on the page]")
  head = lines[at + 1]
  assert head.split() == ["Pump", "Flow", "Head", "Power", "Remarks"], text
  rows = {line.split()[0]: line for line in lines[at + 2:] if line.startswith("P-")}
  # the pump without a head: its power does not move into the empty cell
  assert rows["P-2"].split() == ["P-2", "460", "11.5"], text
  for name in ("P-1", "P-2", "P-3"):
    assert abs(rows[name].index({"P-1": "10.5", "P-2": "11.5", "P-3": "12.5"}[name]) - head.index("Power")) <= 2, text
  assert lines[-1] == "Pump P-4 is to be ordered by the owner.", text
  # the same on a sheet that is turned
  assert engtools.to_text("a.pdf", schedule(True)) == text
  # as pdfium has it, once more for the search
  text = engtools.index_text("a.pdf", schedule(), 100)
  assert "--- page 1 again ---" in text and "Head\n61\n63" in text, text
  assert "again" not in engtools.index_text("a.pdf", one_page("Nothing to see"), 100)


def ruled(turned: bool = False) -> bytes:
  """A table with lines: cells over two columns or rows, narrow and empty ones."""
  from reportlab.lib import pagesizes, styles
  from reportlab.platypus import Paragraph, SimpleDocTemplate, Table
  small = styles.ParagraphStyle("s", fontName="Helvetica", fontSize=9, leading=11)
  p = lambda text: Paragraph(text, small)  # noqa: E731
  rows = [
      [p("Point"), p("Loads"), "", p("Remarks")],
      ["", p("Dead"), p("Live"), ""],
      [p("BM-204"), "12.5", "", p("Fixed at the east end of the platform, 1.25 m below the rail")],
      [p("BM-205"), "", "7.5", p("Applies to columns with q<sub>max</sub> of 150 kPa<super>3</super>")],
      [p("Maintenance"), "3", "4", p("first<br/>second")],
      [p("Total of all"), "", "", ""],
  ]
  buf = io.BytesIO()
  size = (500, 500)
  doc = SimpleDocTemplate(buf, pagesize=pagesizes.landscape(size) if turned else size)
  table = Table(rows, colWidths=[36, 50, 50, 130], style=[
      ("GRID", (0, 0), (-1, -1), 0.5, "black"), ("SPAN", (0, 0), (0, 1)),
      ("SPAN", (1, 0), (2, 0)), ("SPAN", (3, 0), (3, 1)), ("SPAN", (1, 5), (3, 5)),
      ("FONTSIZE", (0, 0), (-1, -1), 9)])
  doc.build([p("Before the table."), table, p("After the table. BM-20 is not BM-2.")])
  return buf.getvalue()


def test_pdf_tables_with_lines():
  text = engtools.to_text("a.pdf", ruled())
  assert text.split("--- page 1 ---\n")[1] == """\
Before the table.
[table; \u2190 and \u2191: the cell to the left or above goes on]
| Point | Loads | \u2190 | Remarks |
| \u2191 | Dead | Live | \u2191 |
| BM-204 | 12.5 |  | Fixed at the east end of the platform, 1.25 m below the rail |
| BM-205 |  | 7.5 | Applies to columns with q_max of 150 kPa^3 |
| Maintenance | 3 | 4 | first<br>second |
| Total of all |  |  |  |
After the table. BM-20 is not BM-2.""", text
  # a frame around the page and lines that part no columns make no table
  from reportlab.pdfgen import canvas
  buf = io.BytesIO()
  c = canvas.Canvas(buf)
  c.rect(20, 20, 550, 800)
  for n in range(6):
    c.line(60, 700 - 20 * n, 500, 700 - 20 * n)
    for x, cell in ((70, f"P-{n}"), (200, "" if n % 2 else "450"), (300, "61"), (400, "kPa")):
      c.drawString(x, 685 - 20 * n, cell)
  c.line(60, 580, 60, 700)
  c.line(500, 580, 500, 700)
  c.save()
  text = engtools.to_text("a.pdf", buf.getvalue())
  assert "[table; its columns stand as on the page]" in text and "|" not in text, text


def test_a_font_with_wrong_heights():
  """Its letters' boxes are their own: "y" is no script's neighbour then."""
  import reportlab
  from reportlab.pdfbase import pdfmetrics, ttfonts
  from reportlab.pdfgen import canvas
  fonts = os.path.join(os.path.dirname(reportlab.__file__), "fonts")
  pdfmetrics.registerFont(ttfonts.TTFont("Vera", os.path.join(fonts, "Vera.ttf")))

  def made(turn: int, wrong: bool) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(400, 400), pageCompression=0)
    c.translate(200, 200)
    c.rotate(turn)
    c.translate(-200, -200)
    x = 40
    for text, size, up in (
        ("Your gate: 617-387 (Everett), 10", 11, 0), ("-6", 7, 4), (" m/s at y", 11, 0),
        ("max", 7, -2.5)):
      c.setFont("Vera", size)
      c.drawString(x, 300 + up, text)
      x += pdfmetrics.stringWidth(text, "Vera", size)
    c.save()
    data = buf.getvalue()
    if wrong:  # as some programs do: in points, not in thousandths of the size
      for name, value in ((b"Ascent", b"9"), (b"Descent", b"-2")):
        data, count = re.subn(
            rb"/" + name + rb" (-?[\d.]+)",
            lambda m: m[0][:-len(m[1])] + value.ljust(len(m[1])), data)  # pylint: disable=cell-var-from-loop
        assert count == 1, (name, count)
    return data

  for turn in (0, 90, 180, 270):
    for wrong in (False, True):
      text = engtools.to_text("a.pdf", made(turn, wrong))
      assert "\nYour gate: 617-387 (Everett), 10^-6 m/s at y_max\n" in text, (turn, wrong, text)


def test_a_filled_in_form():
  from PIL import Image
  from reportlab.pdfgen import canvas

  def made(value: str) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(500, 500))
    form = c.acroForm
    c.setFont("Helvetica", 10)
    c.drawString(60, 450, "Pump test record")
    c.grid([60, 180, 400], [340, 360, 380, 400])
    for n, label in enumerate(("Rated flow", "Rated head", "Tested by")):
      c.drawString(64, 386 - 20 * n, label)
      form.textfield(name=f"f{n}", x=182, y=382 - 20 * n, width=200, height=16,
                     value=("450 L/s", value, "")[n], fontSize=9, borderWidth=0)
    c.drawString(60, 300, "Date of test:")
    c.drawString(300, 300, "(day, month, year)")
    form.textfield(name="when", x=130, y=296, width=100, height=14, value="3 May 2027", fontSize=9)
    c.drawString(60, 270, "Remarks")
    form.textfield(name="note", x=60, y=200, width=300, height=60, value="seal leaks at start", fontSize=9)
    for x, label, on in ((60, "Accepted", False), (140, "Rejected", True)):
      form.checkbox(name=label, checked=on, x=x, y=170, size=12)
      c.drawString(x + 16, 172, label)
    c.drawString(60, 140, "Distribution: site office")
    c.save()
    return buf.getvalue()

  text = engtools.to_text("a.pdf", made("61.5 m"))
  assert text.split("--- page 1 ---\n")[1] == """\
Pump test record
[table]
| Rated flow | 450 L/s |
| Rated head | 61.5 m |
| Tested by |  |
Date of test: 3 May 2027 (day, month, year)
Remarks seal leaks at start
[ ] Accepted [x] Rejected
Distribution: site office
[a form: 4 of 5 fields on this page are filled in, see above; empty: f2]""", text
  # and its picture shows what the fields hold
  pictures = [
      Image.open(io.BytesIO(base64.b64decode(
          engtools.render("a.pdf", made(value))[0][0].split(",")[1]))).convert("L")
      for value in ("61.5 m", "18.0 m")]
  assert pictures[0].size == pictures[1].size
  assert pictures[0].tobytes() != pictures[1].tobytes()


def test_what_was_added_to_a_pdf_later():
  from reportlab.pdfgen import canvas
  buf = io.BytesIO()
  c = canvas.Canvas(buf, pagesize=(500, 500))
  c.setFont("Helvetica", 10)
  c.drawString(60, 400, "Date of test:")
  c.drawString(160, 400, "by the maker")
  c.drawString(60, 386, "The pump runs at a head of")
  c.drawString(60, 372, "when both valves are open.")
  c.drawString(60, 350, "Notes")
  c.drawString(60, 322, "2. Grease the bearings.")
  c.drawString(60, 308, "3. Check the seal")
  c.drawString(60, 280, "each month.")
  c.drawString(60, 250, "The flow is")
  c.drawString(60, 236, "in litres per second.")
  for y, label in ((200, "Inspector:"), (186, "Witness:"), (172, "Remarks:")):
    c.drawString(60, y, label)
  c.setFillColorRGB(1, 1, 1)
  for y in (290, 332, 344):  # white, where the new text comes: no table
    c.rect(58, y, 70, 12, stroke=0, fill=1)
    c.rect(128, y, 100, 12, stroke=0, fill=1)
  c.setFillColorRGB(0, 0, 0)
  c.drawString(121, 400, "3 May")
  c.drawString(184, 386, "61.5 m, measured,")
  c.drawString(60, 336, "1. Drain the casing first.")
  c.drawString(60, 294, "and the coupling")
  c.drawString(60, 420, "TEST RECORD")
  for y, value in ((200, "R. Adeyemi"), (186, "J. Moreau"), (172, "none")):
    c.drawString(118, y, value)
  c.save()
  text = engtools.to_text("a.pdf", buf.getvalue())
  assert text.split("--- page 1 ---\n")[1] == """\
TEST RECORD
Date of test: 3 May by the maker
The pump runs at a head of 61.5 m, measured,
when both valves are open.
Notes
1. Drain the casing first.
2. Grease the bearings.
3. Check the seal
and the coupling
each month.
The flow is
in litres per second.
Inspector: R. Adeyemi
Witness: J. Moreau
Remarks: none""", text


def test_words_that_a_cell_broke():
  mark = engtools.pdfgrid.BROKEN
  for broken, whole in [
      (f"BM-20{mark}4", "BM-204"), (f"Founda{mark}tion", "Foundation"),
      (f"Prelimi{mark}nary Cable{mark}Sched{mark}ule", "Preliminary Cable Schedule"),
      (f"08/03/202{mark}7", "08/03/2027"), (f"6,318,4{mark}02.75", "6,318,402.75"),
      (f"12{mark}15", "12 15"), (f"150{mark}kPa", "150 kPa"), (f"W14{mark}x90", "W14x90"), (f"Phase{mark}3", "Phase 3"), (f"with{mark}galvanised", "with galvanised"),
      (f"valve{mark}chambers; valve and chambers", "valve chambers; valve and chambers"),
  ]:
    assert engtools._unbroken(broken) == whole, engtools._unbroken(broken)


def test_formulas():
  from reportlab.lib import styles
  from reportlab.platypus import Paragraph, SimpleDocTemplate
  style = styles.ParagraphStyle("s", fontName="Helvetica", fontSize=10.5, leading=14)
  buf = io.BytesIO()
  SimpleDocTemplate(buf).build([Paragraph(t, style) for t in (
      "d = y<sub>max</sub> \u2013 y<sub>b</sub> = 84.0 \u2013 21.5 = 62.5 mm, and C<sub>1</sub> = 0.35",
      "A<sub>2</sub> = 0.31 at 10<super>-6</super> m/s; the 1<super>st</super> of 3 m<super>2</super>.",
  )])
  text = engtools.to_text("a.pdf", buf.getvalue())
  assert "d = y_max \u2013 y_b = 84.0 \u2013 21.5 = 62.5 mm, and C_1 = 0.35" in text, text
  assert "A_2 = 0.31 at 10^-6 m/s; the 1st of 3 m^2." in text, text


def test_prose_in_two_columns():
  from reportlab.pdfgen import canvas
  buf = io.BytesIO()
  c = canvas.Canvas(buf)
  for x, y in ((60, 700), (320, 700), (60, 400), (320, 393)):
    for n in range(12):
      c.drawString(x, y - 14 * n, f"the {x}-{y} text of line {n} goes on and on")
  c.save()
  text = engtools.to_text("a.pdf", buf.getvalue())
  assert "[table" not in text, text
  assert re.findall(r"line (\d+)", text) == [str(n) for n in range(12)] * 4, text


def test_letters_that_a_font_does_not_tell():
  note = "[this page's text is not reliable"
  assert note not in engtools.to_text("a.pdf", one_page("W14x90 is 90 lb/ft"))
  import pypdfium2 as pdfium
  read = pdfium.PdfTextPage.get_text_range
  pdfium.PdfTextPage.get_text_range = lambda *a, **k: "0SVIQ\x04MTWYQ\x04HSPSV\x04WMX"
  try:
    assert note in engtools.to_text("a.pdf", one_page("Lorem ipsum dolor sit"))
  finally:
    pdfium.PdfTextPage.get_text_range = read


def test_docx_roundtrip():
  md = """# Settlement Verification Memo

Prepared for **Block C**; see `calc.py`.

## Results

| Footing | Load (kip) | Settlement (in) |
|---|---|---|
| F1 | 120 | 0.82 |
| F2 | 95.5 | 0.64 |

- Allowable settlement: 1.0 in
1. Conclusion: **acceptable**
"""
  data = engtools.markdown_to_docx(md)
  text = engtools.to_text("memo.docx", data)
  assert "# Settlement Verification Memo" in text
  assert "## Results" in text
  assert "F1 | 120 | 0.82" in text
  assert "Allowable settlement" in text and "acceptable" in text


def test_docx_keeps_calculations():
  import docx
  md = """Project: Building B
Date: 2026-12-24

Area = 3.0 * 3.0 = 9.0 m2 and M = 2*b*d, *see note*, **q * 1.5 governs**.

```python
A = 3.3 ** 2
  q = P / A  # kPa
```

---

1. First list
2. Second item

Then ``x = 1`` and:

1. New list

- top
  - nested

| Check | Result |
|---|---|
| a \\| b | ok<br>twice |
"""
  doc = docx.Document(io.BytesIO(engtools.markdown_to_docx(md)))
  texts = [p.text for p in doc.paragraphs]
  assert texts[0] == "Project: Building B\nDate: 2026-12-24", texts[0]
  assert texts[1] == ("Area = 3.0 * 3.0 = 9.0 m2 and M = 2*b*d, see note,"
                      " q * 1.5 governs."), texts[1]
  assert texts[2] == "A = 3.3 ** 2\n  q = P / A  # kPa", texts[2]
  assert texts[3:5] == ["1. First list", "2. Second item"], texts[3:5]
  assert texts[5] == "Then x = 1 and:" and texts[6] == "1. New list"
  assert not any("`" in t or t == "---" for t in texts)
  assert "w:br w:type" not in doc.element.xml  # no page breaks
  assert doc.paragraphs[8].style.name == "List Bullet 2"
  assert [c.text for c in doc.tables[0].rows[1].cells] == ["a | b", "ok\ntwice"]


def test_xlsx_roundtrip():
  spec = {"sheets": [{"name": "BOM", "rows": [["Item", "Qty", "Unit", "Total"],
                                               ["Receptacle", "12", 45.5, "=B2*C2"]]}]}
  data = engtools.sheets_to_xlsx(spec)
  text = engtools.to_text("bom.xlsx", data, formulas=True)
  assert "sheet 'BOM'" in text and "=B2*C2" in text and "Receptacle" in text
  csv_data = engtools.sheets_to_xlsx("a,b\n1,2\n")
  assert "1\t" in engtools.to_text("x.xlsx", csv_data) or "2\t1\t2" in engtools.to_text("x.xlsx", csv_data)


def test_a_long_sheet_says_what_is_missing():
  import openpyxl
  wb = openpyxl.Workbook()
  for n in range(12):
    wb.active.append([n, 2 * n])
  buf = io.BytesIO()
  wb.save(buf)
  text = engtools.to_text("a.xlsx", buf.getvalue(), max_rows=5)
  assert "[stopped after 5 rows: rows 6 to 12 are not shown." in text, text
  assert "stopped" not in engtools.to_text("a.xlsx", buf.getvalue(), max_rows=12)


def test_xlsx_from_broken_text():
  # a bracket is missing between the sheets
  text = ('{"sheets": [{"name": "A", "rows": [["a", "=B2/2"], ["b", 2]],'
          ' {"name": "B", "rows": []}]}')
  for spec, reason in [
      (text, "not valid JSON"), ({"sheets": [{"rows": ["ab"]}]}, "list of cells")]:
    try:
      engtools.sheets_to_xlsx(spec)
    except ValueError as exc:
      assert "nothing was written" in str(exc) and reason in str(exc), exc
    else:
      raise AssertionError(f"accepted: {spec}")
  data = engtools.sheets_to_xlsx(
      {"sheets": [{"name": "A", "rows": [["a", 1], ["b", "=B1*2"]]},
                  {"name": "B", "rows": [[1, 2, 3]]}]})
  assert engtools.sheets_summary(data).startswith(
      "sheets: 'A' (2 rows x 2 columns, 1 formulas), 'B' (1 rows x 3 columns, 0"
      " formulas). Its formulas show no results until")


def test_pptx_eml_text():
  import pptx
  pres = pptx.Presentation()
  slide = pres.slides.add_slide(pres.slide_layouts[1])
  slide.shapes.title.text = "Cooling tower LCC"
  buf = io.BytesIO()
  pres.save(buf)
  assert "Cooling tower LCC" in engtools.to_text("deck.pptx", buf.getvalue())
  eml = (b"From: a@example.com\r\nTo: b@example.com\r\nSubject: PTO request\r\n"
         b"Content-Type: text/plain\r\n\r\nPlease confirm the energization date.\r\n")
  text = engtools.to_text("mail.eml", eml)
  assert "Subject: PTO request" in text and "energization date" in text


def test_pages_parse():
  assert engtools.parse_pages("1-3,7", 10, 5) == [0, 1, 2, 6]
  assert engtools.parse_pages(None, 100, 40) == list(range(40))
  assert engtools.parse_pages("8-", 10, 5) == [7, 8, 9]
  assert engtools.parse_pages("99", 10, 5) == []


def test_zoom():
  """A zoomed part is what the whole page shows there, also when rotated."""
  import base64

  from PIL import Image
  from PIL import ImageChops
  from PIL import ImageStat
  import pypdfium2 as pdfium
  from reportlab.pdfgen import canvas

  def picture(urls):
    data = base64.b64decode(urls[0].partition(",")[2])
    return Image.open(io.BytesIO(data)).convert("L")

  out = io.BytesIO()
  c = canvas.Canvas(out, pagesize=(1000, 600))
  for n in range(10):
    c.setFont("Helvetica", 30)
    c.drawString(n * 100 + 5, n * 60 + 10, f"B{n}")
    c.rect(n * 100, 600 - n * 60 - 40, 60 + 3 * n, 30, fill=n % 2)
  c.save()
  box = [0.5, 0.1, 0.9, 0.6]
  for turn in (0, 90, 180, 270):
    pdf = pdfium.PdfDocument(out.getvalue())
    pdf[0].set_rotation(turn)
    turned = io.BytesIO()
    pdf.save(turned)
    whole = picture(engtools.render("a.pdf", turned.getvalue())[0])
    part = picture(engtools.render("a.pdf", turned.getvalue(), "1", box)[0])
    w, h = whole.size
    assert (w > h) == (turn % 180 == 0)
    same = whole.crop([int(v * s) for v, s in zip(box, (w, h, w, h))])
    assert max(part.size) in (engtools.MAX_SIDE, engtools.MAX_SIDE - 1)
    off = ImageChops.difference(part.resize(same.size), same)
    assert ImageStat.Stat(off).mean[0] < 4, (turn, ImageStat.Stat(off).mean)
  # a window with no size, or no window at all, is the whole page
  for bad in ([0.5, 0.5, 0.5, 0.9], "0,0,1,1", [1]):
    assert picture(engtools.render("a.pdf", out.getvalue(), "1", bad)[0]).size[
        0] == engtools.MAX_SIDE


def test_text_encodings():
  text = "90\u00b0 \u00b15"
  for data in (text.encode(), text.encode("utf-8-sig"), text.encode("cp1252"),
               text.encode("utf-16")):
    assert engtools.to_text("a.csv", data) == text, data
  # one damaged byte does not turn the rest into another encoding
  assert engtools.to_text("a.txt", text.encode() + b"\xff").startswith(text)
  mail = "Subject: Rev B\nContent-Type: text/plain{}\n\nUse 90\u00b0.\n"
  for charset in ("", "; charset=foo-8", "; charset=utf-8"):
    data = mail.format(charset).encode("latin-1")
    assert "Use 90\u00b0." in engtools.to_text("m.eml", data), charset


if __name__ == "__main__":
  for name, fn in list(globals().items()):
    if name.startswith("test_"):
      fn()
      print("ok", name)
