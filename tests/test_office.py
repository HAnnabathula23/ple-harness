"""Tests of what officetext.py finds beside the plain text of a file.

Run: python tests/test_office.py (or python -m pytest tests).
"""

import ctypes
import datetime
import email.message
import io
import os
import re
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import checks  # noqa: E402
import docx  # noqa: E402
import engtools  # noqa: E402
import openpyxl  # noqa: E402
import pptx.chart.data  # noqa: E402
import pptx.enum.chart  # noqa: E402
import pypdfium2 as pdfium  # noqa: E402
import pypdfium2.raw as raw  # noqa: E402
from docx.oxml import parse_xml  # noqa: E402
from openpyxl.comments import Comment  # noqa: E402
from openpyxl.styles import Font, PatternFill  # noqa: E402
from PIL import Image  # noqa: E402

NS = " ".join(f'xmlns:{k}="{v}"' for k, v in {
    "w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
    "m": "http://schemas.openxmlformats.org/officeDocument/2006/math",
    "mc": "http://schemas.openxmlformats.org/markup-compatibility/2006",
    "wps": "http://schemas.microsoft.com/office/word/2010/wordprocessingShape",
    "w14": "http://schemas.microsoft.com/office/word/2010/wordml",
    "w15": "http://schemas.microsoft.com/office/word/2012/wordml"}.items())


def picture(size=(60, 40)) -> io.BytesIO:
  out = io.BytesIO()
  Image.new("RGB", size, "red").save(out, "PNG")
  out.seek(0)
  return out


def saved(thing) -> bytes:
  out = io.BytesIO()
  thing.save(out)
  return out.getvalue()


def with_parts(data: bytes, new: dict[str, str], links: dict[str, str]) -> bytes:
  """Adds parts to an Office file; `links` are relations: {owner: xml}."""
  out = io.BytesIO()
  with zipfile.ZipFile(io.BytesIO(data)) as old, zipfile.ZipFile(out, "w") as z:
    for name in old.namelist():
      text = old.read(name)
      if name in links:
        text = text.replace(b"</Relationships>",
                            links.pop(name).encode() + b"</Relationships>")
      if name not in new:
        z.writestr(name, text)
    for name, text in new.items():
      z.writestr(name, text)
    for name, text in links.items():
      z.writestr(name, "<Relationships xmlns=\"http://schemas.openxmlformats.org/"
                 f"package/2006/relationships\">{text}</Relationships>")
  return out.getvalue()


def rel(number: str, kind: str, target: str) -> str:
  return (f'<Relationship Id="{number}" Type="http://schemas.openxmlformats.org/'
          f'officeDocument/2006/relationships/{kind}" Target="{target}"/>')


def word(body: str, more: dict[str, str] | None = None, links: str = "") -> bytes:
  """A Word file with this XML as its body, and with other parts."""
  doc = docx.Document()
  for child in list(doc.element.body)[:-1]:
    doc.element.body.remove(child)
  for n, child in enumerate(parse_xml(f"<w:body {NS}>{body}</w:body>")):
    doc.element.body.insert(n, child)
  owner = "word/_rels/document.xml.rels"
  return with_parts(
      saved(doc), {f"word/{k}": v for k, v in (more or {}).items()},
      {owner: links} if links else {})


def p(text: str, props: str = "") -> str:
  runs = text if text.startswith("<") else f"<w:r><w:t>{text}</w:t></w:r>"
  return f"<w:p><w:pPr>{props}</w:pPr>{runs}</w:p>"


def r(text: str, props: str = "") -> str:
  return (f'<w:r><w:rPr>{props}</w:rPr><w:t xml:space="preserve">{text}</w:t></w:r>')


def lines(data: bytes, name: str = "a.docx", **options) -> list[str]:
  return engtools.to_text(name, data, **options).split("\n")


def test_word_changes_and_comments():
  change = 'w:id="1" w:author="Rae" w:date="2026-09-03T10:00:00Z"'
  body = (
      p(r("The slab is ")
        + f'<w:del {change}><w:r><w:delText xml:space="preserve">150 </w:delText></w:r></w:del>'
        + f'<w:ins {change}>{r("20")}</w:ins><w:ins {change}>{r("0 ")}</w:ins>' + r("mm thick."))
      + p(r("Use ") + r("C25", "<w:strike/>") + r("/30", "<w:strike/>")
          + r(" C32/40", '<w:strike w:val="0"/>') + r(" note to self", "<w:vanish/>"))
      + p('<w:commentRangeStart w:id="4"/>' + r("Cover is 40 mm") + '<w:commentRangeEnd w:id="4"/>'
          + r(" at the base."))
      + p('<w:sdt><w:sdtContent>' + r("REV 4") + "</w:sdtContent></w:sdt>")
      + "<w:sdt><w:sdtContent>" + p("Issued for construction") + "</w:sdtContent></w:sdt>"
      + p(r("See note") + '<w:r><w:footnoteReference w:id="2"/></w:r>'))
  comment = (
      f"<w:comments {NS}>"
      '<w:comment w:id="4" w:author="Dean" w:date="2026-09-04T08:00:00Z">'
      '<w:p w14:paraId="AA"><w:r><w:t>50 mm, it is in the ground.</w:t></w:r></w:p></w:comment>'
      '<w:comment w:id="5" w:author="Rae"><w:p w14:paraId="BB"><w:r><w:t>Agreed.</w:t></w:r></w:p>'
      "</w:comment></w:comments>")
  data = word(body, {
      "comments.xml": comment,
      "commentsExtended.xml": f'<w15:commentsEx {NS}><w15:commentEx w15:paraId="AA" w15:done="1"/>'
                              '<w15:commentEx w15:paraId="BB" w15:paraIdParent="AA" w15:done="0"/>'
                              "</w15:commentsEx>",
      "footnotes.xml": f'<w:footnotes {NS}><w:footnote w:type="separator" w:id="0"/>'
                       '<w:footnote w:id="2">' + p("Only in zone B.") + "</w:footnote></w:footnotes>"})
  text = lines(data)
  assert "The slab is {-150 -}{+200 +}mm thick." in text, text
  assert "Use ~~C25/30~~ C32/40[hidden text:  note to self]" in text, text
  assert "REV 4" in text and "Issued for construction" in text, text
  assert "See note[^2]" in text and "[^2] Only in zone B." in text, text
  assert any("tracked changes, not yet accepted, by Rae 2026-09-03" in x for x in text)
  assert ('- Dean, 2026-09-04, marked as resolved, on "Cover is 40 mm": 50 mm, it is in'
          " the ground.") in text, text
  assert "- Rae, a reply: Agreed." in text, text
  # they are among the lines that say what has changed
  index = checks.DocIndex()
  index.add("/p/a.docx", "\n".join(text))
  found = index.search(checks.CHANGE)
  for part in ("150", "C25/30", "Dean, 2026"):
    assert part in found, found


def level(n: int, form: str, text: str, more: str = "") -> str:
  return (f'<w:lvl w:ilvl="{n}"><w:start w:val="1"/><w:numFmt w:val="{form}"/>{more}'
          f'<w:lvlText w:val="{text}"/></w:lvl>')


def test_word_clause_numbers():
  spec = (
      '<w:abstractNum w:abstractNumId="1">'
      + level(0, "decimal", "PART %1", '<w:pStyle w:val="Heading1"/>')
      + level(1, "decimalZero", "%1.%2", '<w:pStyle w:val="Heading2"/>')
      + level(2, "upperLetter", "%3.") + level(3, "lowerRoman", "%4)")
      + "</w:abstractNum>"
      '<w:abstractNum w:abstractNumId="2">' + level(0, "bullet", "\u2022") + "</w:abstractNum>"
      '<w:abstractNum w:abstractNumId="3">' + level(0, "lowerLetter", "(%1)") + "</w:abstractNum>")
  nums = "".join(
      f'<w:num w:numId="{n}"><w:abstractNumId w:val="{a}"/>{more}</w:num>'
      for n, a, more in (
          (1, 1, ""), (2, 2, ""), (3, 3, ""),
          (4, 3, '<w:lvlOverride w:ilvl="0"><w:startOverride w:val="1"/></w:lvlOverride>')))

  def item(num: int, n: int) -> str:
    return f'<w:numPr><w:ilvl w:val="{n}"/><w:numId w:val="{num}"/></w:numPr>'

  head = [f'<w:pStyle w:val="Heading{n}"/>' for n in (1, 2)]
  body = (
      p("GENERAL", head[0] + item(1, 0)) + p("SUMMARY", head[1] + item(1, 1))
      + p("Section includes piping.", item(1, 2)) + p("Section excludes ducts.", item(1, 2))
      + p("except in shafts", item(1, 3)) + p("and in plant rooms", item(1, 3))
      + p("REFERENCES", head[1] + item(1, 1)) + p("Codes apply.", item(1, 2))
      + p("PRODUCTS", head[0] + item(1, 0)) + p("PIPE", head[1] + item(1, 1))
      + p("Not a clause.", item(0, 0)) + p("a bullet", item(2, 0))
      + p("first", item(3, 0)) + p("second", item(3, 0))
      + p("starts anew", item(4, 0)) + p("goes on", item(4, 0)))
  data = word(body, {"numbering.xml": f"<w:numbering {NS}>{spec}{nums}</w:numbering>"})
  text = [x for x in lines(data) if not x.startswith("[")]
  assert text == [
      "# PART 1 GENERAL", "## 1.01 SUMMARY", "    A. Section includes piping.",
      "    B. Section excludes ducts.", "      i) except in shafts", "      ii) and in plant rooms",
      "## 1.02 REFERENCES", "    A. Codes apply.", "# PART 2 PRODUCTS", "## 2.01 PIPE",
      "Not a clause.", "- a bullet", "(a) first", "(b) second", "(a) starts anew",
      "(b) goes on"], text


def test_word_tables_equations_and_boxes():
  box = ("<w:r><mc:AlternateContent><mc:Choice Requires=\"wps\"><w:drawing><wps:txbx><w:txbxContent>"
         + p("HOLD: verify on site") + "</w:txbxContent></wps:txbx></w:drawing></mc:Choice>"
         "<mc:Fallback><w:pict><w:txbxContent>" + p("HOLD: verify on site")
         + "</w:txbxContent></w:pict></mc:Fallback></mc:AlternateContent></w:r>")
  t = lambda s: f"<m:r><m:t>{s}</m:t></m:r>"  # noqa: E731
  math = ("<m:oMath>" + t("M=") + "<m:f><m:num>" + t("w") + "<m:sSup><m:e>" + t("L")
          + "</m:e><m:sup>" + t("2") + "</m:sup></m:sSup></m:num><m:den>" + t("8")
          + "</m:den></m:f><m:rad><m:deg/><m:e>" + t("fc") + "</m:e></m:rad></m:oMath>")
  cell = lambda s, props="": f"<w:tc><w:tcPr>{props}</w:tcPr>{s}</w:tc>"  # noqa: E731
  inner = "<w:tbl><w:tr>" + cell(p("a")) + cell(p("b")) + "</w:tr></w:tbl>"
  body = (
      p(r("Before ") + box + r("after")) + p(math)
      + "<w:tbl><w:tr>" + cell(p("Zone"), '<w:vMerge w:val="restart"/>') + cell(p("Load"))
      + "</w:tr><w:tr>" + cell(p("<w:r/>"), "<w:vMerge/>") + cell(p("2.4") + p("kPa"))
      + "</w:tr><w:tr>" + cell(p("wide"), '<w:gridSpan w:val="2"/>')
      + "</w:tr><w:tr>" + cell(inner + p("c")) + cell(p("d")) + "</w:tr></w:tbl>")
  data = word(body)
  text = lines(data)
  assert "Before  [text box: HOLD: verify on site] after" in text, text
  assert "M=(wL^2)/8sqrt(fc)" in text, text
  at = text.index("[table 1]")
  assert text[at + 1 : at + 5] == [
      "Zone | Load", "Zone | 2.4 / kPa", "wide", "[table 2] / a | b / c | d"], text
  # headers, footers and pictures, as python-docx writes them
  doc = docx.Document()
  doc.sections[0].header.paragraphs[0].text = "Section 23 21 13"
  doc.sections[0].footer.paragraphs[0].text = "Page 3 of 9"
  doc.add_paragraph("Photo:")
  doc.add_picture(picture())
  data = saved(doc)
  text = lines(data)
  assert text[0] == "[header] Section 23 21 13" and "Page 3" not in "\n".join(text), text
  assert "[picture 1: image1.png]" in text, text
  urls, note = engtools.render("a.docx", data)
  assert len(urls) == 1 and "of 1 picture(s) in the file, 1 (image1.png, 60x40)" == note, note
  try:
    engtools.render("b.docx", word(p("x")))
  except ValueError as exc:
    assert "no pictures" in str(exc)
  else:
    raise AssertionError("no picture was shown, without a word")


def test_word_files_that_are_odd():
  # numbers where none should be, and parts that are missing or damaged
  data = word(p("Text stays", '<w:numPr><w:ilvl w:val="x"/><w:numId w:val="7"/></w:numPr>'))
  assert "Text stays" in engtools.to_text("a.docx", data)
  data = word(p("Text stays"), {"comments.xml": "<w:comments", "numbering.xml": "x"})
  assert "Text stays" in engtools.to_text("a.docx", data)


def test_workbook_extras():
  wb = openpyxl.Workbook()
  ws = wb.active
  ws.title = "Rooms"
  for row in (["Room", "People", "Area"], ["214", 24, 60], ["215", 10, 30], ["216", 12, 31]):
    ws.append(row)
  ws["B2"].comment = Comment("36, not 24", "Dean")
  ws["C9"].comment = Comment("Area to be checked", "Rae")
  ws["A3"].font = Font(strike=True)
  ws["C1"].fill = ws["C3"].fill = ws["C4"].fill = PatternFill("solid", fgColor="FFFFFF00")
  ws["A1"].fill = PatternFill("solid", fgColor="FF00FF00")
  ws.row_dimensions[4].hidden = True
  ws.column_dimensions["F"].hidden = True
  chart = openpyxl.chart.BarChart()
  chart.add_data(openpyxl.chart.Reference(ws, min_col=2, min_row=1, max_row=3), titles_from_data=True)
  ws.add_chart(chart, "H2")
  ws.add_image(openpyxl.drawing.image.Image(picture()), "H20")
  wb.create_sheet("Old").append(["x"])
  wb["Old"].sheet_state = "hidden"
  picture_of = openpyxl.chart.LineChart()
  picture_of.title = "Load per hour"
  picture_of.add_data(openpyxl.chart.Reference(ws, min_col=3, min_row=1, max_row=3),
                      titles_from_data=True)
  wb.create_chartsheet("Diagram").add_chart(picture_of)
  data = saved(wb)
  text = lines(data, "a.xlsx")
  for line in ("2\t214\t24\t60", "[comment on B2: Dean: 36, not 24]", "3\t~~215~~\t10\t30",
               "4 (hidden)\t216\t12\t31", "[comment on C9: Rae: Area to be checked]",
               "[hidden columns: F]", "[~~text~~ is struck out in the sheet]",
               "[cells with a fill colour: #FFFF00: C1, C3:C4]", "[picture 1: image1.png]",
               "=== sheet 'Old' (A1:A1, hidden sheet) ==="):
    assert line in text, (line, text)
  assert text.index("[comment on B2: Dean: 36, not 24]") == text.index("2\t214\t24\t60") + 1
  assert text[text.index("=== sheet 'Diagram' (unknown size) ===") + 1] == (
      "[chart: Load per hour]"), text
  assert "  'Rooms'!C1: the cells 'Rooms'!$C$2:$C$3" in text, text
  # comments of today's Excel: a thread, and a note that repeats it
  people = ('<personList xmlns="http://schemas.microsoft.com/office/spreadsheetml/2018/'
            'threadedcomments"><person displayName="Ana" id="{P1}"/></personList>')
  thread = ('<ThreadedComments xmlns="http://schemas.microsoft.com/office/spreadsheetml/2018/'
            'threadedcomments"><threadedComment ref="B2" dT="2026-09-01T10:00:00" personId="{P1}"'
            ' id="{T}"><text>Is it 36?</text></threadedComment><threadedComment ref="B2"'
            ' dT="2026-09-02T10:00:00" personId="{P1}" id="{U}" parentId="{T}"><text>Yes.</text>'
            "</threadedComment></ThreadedComments>")
  kind = 'http://schemas.microsoft.com/office/2017/10/relationships/'
  link = lambda n, k, t: f'<Relationship Id="{n}" Type="{kind}{k}" Target="{t}"/>'  # noqa: E731
  data = with_parts(
      data, {"xl/persons/person.xml": people, "xl/threadedComments/threadedComment1.xml": thread},
      {"xl/_rels/workbook.xml.rels": link("rP", "person", "persons/person.xml"),
       "xl/worksheets/_rels/sheet1.xml.rels": link(
           "rT", "threadedComment", "../threadedComments/threadedComment1.xml")})
  text = lines(data, "a.xlsx")
  at = text.index("2\t214\t24\t60")
  assert text[at + 1 : at + 3] == ["[comment on B2: Ana, 2026-09-01: Is it 36?]",
                                   "[comment on B2: Ana, 2026-09-02: Yes.]"], text


def test_workbook_with_odd_styles():
  book = openpyxl.Workbook()
  book.active.append(["Due", datetime.date(2026, 9, 3), 4.5])
  out = io.BytesIO()
  with zipfile.ZipFile(io.BytesIO(saved(book))) as old, zipfile.ZipFile(out, "w") as z:
    for name in old.namelist():
      text = old.read(name)
      if name == "xl/styles.xml":  # as some exports have it
        text, count = re.subn(rb"<fill>.*?</fill>", b"<fill/>", text, flags=re.S)
        assert count, text
      z.writestr(name, text)
  try:
    openpyxl.load_workbook(io.BytesIO(out.getvalue()))
  except TypeError:
    pass
  else:
    raise AssertionError("openpyxl opens it now: the workaround can go")
  assert "1\tDue\t2026-09-03\t4.5" in engtools.to_text("a.xlsx", out.getvalue())


def add_markup(pdf, page, kind: int, text: str = "", over: str = "", **more: str) -> None:
  annot = raw.FPDFPage_CreateAnnot(page.raw, kind)
  textpage = page.get_textpage()
  box = (50, 50, 100, 80)
  if over:
    index, count = textpage.search(over).get_next()
    boxes = [textpage.get_charbox(n) for n in range(index, index + count)]
    box = (min(b[0] for b in boxes), min(b[1] for b in boxes),
           max(b[2] for b in boxes), max(b[3] for b in boxes))
    quad = raw.FS_QUADPOINTSF(box[0], box[3], box[2], box[3], box[0], box[1], box[2], box[1])
    assert raw.FPDFAnnot_AppendAttachmentPoints(annot, quad)
  raw.FPDFAnnot_SetRect(annot, raw.FS_RECTF(box[0], box[3], box[2], box[1]))
  for key, value in {"Contents": text, **more}.items():
    if value:
      data = ctypes.create_string_buffer((value + "\0").encode("utf-16-le"))
      raw.FPDFAnnot_SetStringValue(
          annot, key.encode(), ctypes.cast(data, ctypes.POINTER(raw.FPDF_WCHAR)))
  raw.FPDFPage_CloseAnnot(annot)
  del pdf


def test_pdf_markups():
  from reportlab.lib.pagesizes import A4
  from reportlab.pdfgen import canvas
  out = io.BytesIO()
  c = canvas.Canvas(out, pagesize=A4)
  for n in range(1, 43):
    c.bookmarkPage(f"p{n}")
    if n in (1, 42):
      c.addOutlineEntry(f"Chapter {n}", f"p{n}", 0)
    c.drawString(100, 700, f"Page {n}: the beam is W14x90 and the plate is 20.5 mm thick.")
    c.drawString(100, 686, "The line below it says something else.")
    if n == 2:
      c.acroForm.textfield(name="Inspector", value="R. Adeyemi", x=100, y=500)
      c.acroForm.textfield(name="Empty", x=100, y=460)
      c.linkURL("https://example.org", (100, 700, 200, 710))
    c.showPage()
  c.save()
  pdf = pdfium.PdfDocument(out.getvalue())
  page = pdf[0]
  add_markup(pdf, page, raw.FPDF_ANNOT_STRIKEOUT, "W14x109", "W14x90", T="Dean",
             M="D:20260903101500Z")
  add_markup(pdf, page, raw.FPDF_ANNOT_HIGHLIGHT, "", "is 20.5 mm")
  add_markup(pdf, page, raw.FPDF_ANNOT_FREETEXT, "See RFI 14\nbefore ordering")
  add_markup(pdf, page, raw.FPDF_ANNOT_SQUARE)
  add_markup(pdf, page, raw.FPDF_ANNOT_POPUP, "See RFI 14")
  data = saved(pdf)
  text = lines(data, "a.pdf")
  first = text[text.index("--- page 1 ---") : text.index("--- page 2 ---")]
  assert first[3:] == [
      '[markup, strike-out by Dean, 2026-09-03, on "W14x90": W14x109]',
      '[markup, highlight, on "is 20.5 mm"]', "[markup, text: See RFI 14 before ordering]",
      "[1 drawn markup(s) without text on this page: look at it with view_pages]"], first
  second = text[text.index("--- page 2 ---") : text.index("--- page 3 ---")]
  assert second[-2:] == [
      "[form field Inspector: R. Adeyemi]",
      "[a form: 1 of 2 fields on this page are filled in, see above; empty: Empty]"], second
  assert text[1:4] == ["[bookmarks]", "Chapter 1, page 1", "Chapter 42, page 42"], text[:5]
  assert "[bookmarks]" not in lines(data, "a.pdf", pages="1-2")
  index = checks.DocIndex()
  index.add("/p/a.pdf", "\n".join(text))
  assert "W14x109" in index.search(checks.CHANGE)


def test_pdf_stamps():
  from reportlab.pdfgen import canvas
  out = io.BytesIO()
  c = canvas.Canvas(out)
  c.drawString(100, 700, "FOOTING SCHEDULE, Rev B")
  c.acroForm.textfield(name="Inspector", value="R. Adeyemi", x=100, y=500)
  c.save()
  pdf = pdfium.PdfDocument(out.getvalue())
  page = pdf[0]
  annot = raw.FPDFPage_CreateAnnot(page.raw, raw.FPDF_ANNOT_STAMP)
  raw.FPDFAnnot_SetRect(annot, raw.FS_RECTF(100, 330, 400, 290))
  for n, line in enumerate(("VOID", "Superseded by Rev C, 2026-09-03")):
    words = raw.FPDFPageObj_NewTextObj(pdf.raw, b"Helvetica", 12)
    data = ctypes.create_string_buffer(line.encode("utf-16-le") + b"\0\0")
    assert raw.FPDFText_SetText(words, ctypes.cast(data, ctypes.POINTER(raw.FPDF_WCHAR)))
    raw.FPDFPageObj_Transform(words, 1, 0, 0, 1, 110, 316 - 14 * n)
    assert raw.FPDFAnnot_AppendObject(annot, words)
  raw.FPDFPage_CloseAnnot(annot)
  data = saved(pdf)
  assert "VOID" not in pdfium.PdfDocument(data)[0].get_textpage().get_text_range()
  drawn = "[in stamps, signature boxes or fields: VOID | Superseded by Rev C, 2026-09-03]"
  text = lines(data, "a.pdf")
  # what the field holds is not said twice
  assert drawn in text and sum("Adeyemi" in line for line in text) == 1, text
  # also where the page's own text then stands in another order
  pdf = pdfium.PdfDocument(data)
  read = engtools.officetext.pdf_drawn
  assert read(pdf, 0, "Rev B\r\nFOOTING SCHEDULE, Rev B", [], ["R. Adeyemi"]) == [drawn]
  known = ["FOOTING SCHEDULE, Rev B, R. Adeyemi"]
  assert not read(pdfium.PdfDocument(out.getvalue()), 0, "", known)


def test_slides():
  pres = pptx.Presentation()
  slide = pres.slides.add_slide(pres.slide_layouts[6])
  group = slide.shapes.add_group_shape()
  group.shapes.add_textbox(0, 0, 99, 99).text_frame.text = "In a group"
  group.shapes.add_picture(picture(), 0, 0)
  numbers = pptx.chart.data.CategoryChartData()
  numbers.categories = ["Jan", "Feb"]
  numbers.add_series("Energy (MWh)", (120, 95.5))
  slide.shapes.add_chart(pptx.enum.chart.XL_CHART_TYPE.LINE, 0, 0, 9999, 9999, numbers)
  slide._element.set("show", "0")
  p_ns = 'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"'
  data = with_parts(
      saved(pres),
      {"ppt/comments/comment1.xml": f'<p:cmLst {p_ns}><p:cm authorId="1" dt="2026-09-05T09:00:00">'
                                    "<p:text>Use the 2025 meter data.</p:text></p:cm></p:cmLst>",
       "ppt/commentAuthors.xml": f'<p:cmAuthorLst {p_ns}><p:cmAuthor id="1" name="Rae"/>'
                                 "</p:cmAuthorLst>"},
      {"ppt/slides/_rels/slide1.xml.rels": rel("rC", "comments", "../comments/comment1.xml"),
       "ppt/_rels/presentation.xml.rels": rel("rA", "commentAuthors", "commentAuthors.xml")})
  text = lines(data, "a.pptx")
  for line in ("[a hidden slide]", "In a group", "[picture 1: image1.png]",
               "  Energy (MWh): Jan: 120; Feb: 95.5",
               "[comment on this slide: Rae, 2026-09-05: Use the 2025 meter data.]"):
    assert line in text, (line, text)


def test_mail_with_everything():
  inner = email.message.EmailMessage()
  inner["Subject"], inner["From"] = "Coil load", "vendor@x.example"
  inner.set_content("The coil needs 41 kW.")
  msg = email.message.EmailMessage()
  msg["Subject"], msg["From"] = "Fwd: Coil load", "pm@x.example"
  msg.set_content(" \n")
  msg.add_alternative(
      "<html><head><style>p {color: red}</style></head><body><p>Loads &amp; flows:</p>"
      "<table><tr><th>Tag</th><th>kW</th></tr><tr><td>CC-3</td><td>41</td></tr></table>"
      "Regards<br>Ana</body></html>", subtype="html")
  msg.add_attachment(inner)
  book = openpyxl.Workbook()
  for n in range(900):
    book.active.append([f"P-{n}", n, "plant room, level 1"])
  sheet = saved(book)
  msg.add_attachment(sheet, maintype="application", subtype="octet-stream", filename="pumps.xlsx")
  msg.add_attachment(picture().read(), maintype="image", subtype="png", filename="site.png")
  data = bytes(msg)
  text = engtools.to_text("a.eml", data)
  assert "Loads & flows:\nTag | kW\nCC-3 | 41\nRegards\nAna" in text, text[:600]
  assert "color" not in text
  assert "=== attached message ===\nFrom: vendor@x.example\nSubject: Coil load" in text
  assert "The coil needs 41 kW." in text and "site.png (" in text
  assert 'read it with sheet="pumps.xlsx"]' in text, text[-300:]
  assert "P-10\t10" in text and "P-800" not in text
  whole = engtools.to_text("a.eml", data, sheet="pumps.xlsx", max_rows=1000)
  assert "P-899\t899" in whole and "coil" not in whole
  assert "it has: pumps.xlsx, site.png" in engtools.to_text("a.eml", data, sheet="x.pdf")
  # with two versions of the text, the plain one is enough
  msg = email.message.EmailMessage()
  msg.set_content("Plain words.")
  msg.add_alternative("<p>Plain words.</p>", subtype="html")
  assert engtools.to_text("b.eml", bytes(msg)).count("Plain words.") == 1
  # hits name the file in the mail
  index = checks.DocIndex()
  index.add("/p/a.eml", text)
  assert "/p/a.eml [pumps.xlsx, sheet 'Sheet']: 11 P-10 10 plant room" in index.search(r"P-10\b")


def test_freecad_files():
  xml = """<Document><Objects Count="2"><Object type="Part::Box" name="Box"/>
<Object type="Spreadsheet::Sheet" name="Sheet"/></Objects><ObjectData Count="2">
<Object name="Box"><Properties>
<Property name="Label" type="App::PropertyString"><String value="Fire room"/></Property>
<Property name="Length" type="App::PropertyLength"><Float value="4800.0000000000"/></Property>
<Property name="Visibility" type="App::PropertyBool"><Bool value="true"/></Property>
<Property name="Placement" type="App::PropertyPlacement"><PropertyPlacement Px="0" Py="250" Pz="0"
 Q0="0" Q1="0" Q2="0" Q3="1"/></Property></Properties></Object>
<Object name="Sheet"><Properties><Property name="cells" type="Spreadsheet::PropertySheet">
<Cells Count="1"><Cell address="B2" content="=2 * 1200 mm" alias="door"/></Cells></Property>
</Properties></Object></ObjectData></Document>"""
  out = io.BytesIO()
  with zipfile.ZipFile(out, "w") as z:
    z.writestr("Document.xml", xml)
  text = lines(out.getvalue(), "room.FCStd")
  assert text == ["[FreeCAD document, 2 objects; lengths in mm]",
                  "Fire room [Box, Part::Box]: Length 4800; at (0, 250, 0)",
                  "Sheet [Sheet, Spreadsheet::Sheet]: ", "  B2: =2 * 1200 mm (named door)"], text


if __name__ == "__main__":
  for key, fn in list(globals().items()):
    if key.startswith("test_"):
      fn()
      print("ok", key)
