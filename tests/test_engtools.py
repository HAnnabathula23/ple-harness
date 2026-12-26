"""Round-trip tests for engtools (run: python -m pytest tests or python tests/test_engtools.py)."""

import io
import os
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
