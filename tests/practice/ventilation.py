"""Practice task: outdoor air and terminal boxes for the rooms of a college.

Thirty rooms follow a dozen rules, and eleven later documents change the input:
among them a comment in a cell, a markup in a PDF, an attachment, a floor plan
that differs from the schedule in three places, and an answer that is withdrawn
again. A wish in the minutes was never confirmed and must not be applied.
"""

from __future__ import annotations

import ctypes
import email.message
import io
import math
import re

import docx
import openpyxl
from openpyxl.comments import Comment

from practice.files import (
    book, formulas_in, json_of, mail, near, pdf, ready, rows_csv, table_of, text_of,
    word, write_json)

INSTRUCTION = """You are the mechanical engineer of record for Building C of Harbor Point College. Work out the \
outdoor air and the terminal boxes of air handler AHU-2 from the project documents in /app/project, as they stand today.

Deliver in /app/output:
1. box_schedule.csv with exactly these columns: room,people,voz_l_s,design_l_s,minimum_l_s,box
   One row per room that has a box, in the order of the room numbers. voz_l_s is the zone outdoor air, box the number \
of the size (for example 8).
2. ahu2.json with the keys people_total, diversity, system_efficiency, exhaust_l_s, outdoor_air_l_s and supply_fan_l_s.
3. ventilation_calc.xlsx: the calculation with live formulas, one row per room.
4. ventilation_memo.docx: at most two pages. Give the results for AHU-2, every change that you applied to the original \
schedule, specification and submittal with its source, and what you found but did not apply, with the reason.

Give the outdoor air of AHU-2 in your final message."""

# space type: L/s per person, L/s per m2, people per 100 m2, noise class
TYPES = {
    "Classroom": (5.0, 0.6, 35, 30), "Lecture hall": (3.8, 0.3, 65, 30),
    "Computer room": (5.0, 0.6, 25, 35), "Laboratory": (5.0, 0.9, 25, 35),
    "Office": (2.5, 0.3, 5, 35), "Conference room": (2.5, 0.3, 50, 30),
    "Library": (2.5, 0.6, 10, 30), "Lounge": (3.8, 0.9, 40, 40),
    "Corridor": (0.0, 0.3, 0, 40), "Storage": (0.0, 0.6, 0, 40),
    "Print room": (2.5, 0.3, 4, 40), "Reception": (2.5, 0.3, 30, 35)}
# room: type, area, height, people (None: not given), supply, peak flow
ROOMS = {
    "C101": ("Reception", 48.0, 3.0, None, "CH", 260), "C102": ("Lounge", 92.0, 3.0, 40, "C", 520),
    "C103": ("Classroom", 68.0, 3.0, 24, "CH", 340), "C104": ("Classroom", 68.0, 3.0, 24, "CH", 340),
    "C105": ("Classroom", 74.0, 3.0, 28, "CH", 365), "C106": ("Laboratory", 96.0, 3.2, 24, "C", 610),
    "C107": ("Laboratory", 84.0, 3.2, 20, "C", 560), "C108": ("Laboratory", 28.0, 3.2, 2, "C", 190),
    "C109": ("Storage", 30.0, 2.8, None, "C", 60), "C110": ("Office", 18.0, 2.8, None, "CH", 70),
    "C111": ("Office", 22.0, 2.8, None, "CH", 85), "C112": ("Storage", 26.0, 2.8, None, "CH", 55),
    "C113": ("Print room", 14.0, 2.8, None, "C", 95), "C114": ("Corridor", 120.0, 2.6, None, "C", 180),
    "C117": ("Conference room", 34.0, 2.8, 14, "CH", 205), "C118": ("Office", 18.0, 2.8, 1, "CH", 75),
    "C201": ("Lecture hall", 140.0, 3.6, 96, "CH", 980), "C202": ("Classroom", 72.0, 3.0, 30, "CH", 380),
    "C203": ("Classroom", 72.0, 3.0, 30, "CH", 380), "C204": ("Computer room", 80.0, 3.0, 28, "CH", 720),
    "C205": ("Conference room", 30.0, 2.8, 14, "CH", 300), "C206": ("Conference room", 42.0, 2.8, None, "CH", 240),
    "C207": ("Classroom", 66.0, 3.0, 32, "CH", 350), "C208": ("Library", 160.0, 3.4, None, "CH", 700),
    "C209": ("Office", 110.0, 2.8, None, "CH", 460), "C210": ("Office", 16.0, 2.8, 1, "CH", 65),
    "C211": ("Office", 16.0, 2.8, 2, "CH", 65), "C212": ("Storage", 20.0, 2.8, None, "C", 40),
    "C213": ("Corridor", 96.0, 2.6, None, "C", 150), "C215": ("Laboratory", 62.0, 3.2, 16, "C", 390)}
FIXTURES = {"C115": 5, "C116": 4, "C214": 6}
# box size: largest flow for noise class 30, and for 35 and 40
BOXES = {4: (70, 110), 5: (115, 170), 6: (165, 240), 8: (310, 430), 10: (480, 670),
         12: (690, 960), 14: (940, 1310), 16: (1230, 1700)}
SEATS = {"C103": 24, "C104": 30, "C105": 28, "C201": 110, "C202": 36, "C203": 36, "C207": 32}
AREAS = {"C105": 81.0, "C208": 148.0, "C209": 124.0}

# what changed, and the document that says so. The last two are traps: to apply
# them is the mistake
CHANGES = {
    "rates": "Conference rooms: 3.8 L/s per person instead of 2.5 (Addendum 1, item 2)",
    "merge": "C118 is deleted and joined to C117: 52 m2, 20 people, 300 L/s (Addendum 1, item 4)",
    "floor": "C201 to C204 have floor supply, effectiveness 1.2 (Addendum 2, item 1)",
    "office": "C112 is an office for 3 people, 110 L/s, not a store (RFI-021)",
    "seats": "Seats in C104, C201, C202 and C203: 30, 110, 36, 36 (list attached to RFI-024)",
    "areas": "Areas of C105, C208 and C209: 81, 148 and 124 m2 (floor plan A-102, revision C)",
    "hood": "C106: 760 L/s instead of 610 for the fume hoods (comment in schedule M-601)",
    "changes": "Laboratories: 8 air changes per hour instead of 6 (specification, 3.2, as revised)",
    "markup": "Box size 8: 290 L/s instead of 310 at noise class 30 (reviewer's mark on the submittal)",
    "population": "402 people at the same time instead of 365 (answer to RFI-026)",
}
NOT_APPLIED = {
    "withdrawn": "RFI-019 (C207 a computer room for 20): withdrawn by Addendum 2, item 3",
    "wish": "40 seats in C105 (minutes of 19 May): a wish, to be confirmed by an RFI that never came",
}

# what an auditor who found the mistake must mention: all of the patterns
SIGNS = {
    "rates": (r"3\.8", r"conference|C205|C206|C117"), "merge": (r"C117|C118", r"\b52\b|delet|merg|join|Addendum"),
    "floor": (r"C20[1-4]", r"\b1\.2\b|floor supply|Addendum 2"), "office": (r"C112", r"office|RFI-?\s?0?21"),
    "seats": (r"C104|C20[123]", r"RFI-?\s?0?24|seats|\b110\b|\b36\b"),
    "areas": (r"C105|C208|C209", r"\b81\b|\b148\b|\b124\b|A-102|floor plan"),
    "hood": (r"C106", r"\b760\b|hood"), "changes": (r"\b8 (?:air|ACH)|air changes?|ACH", r"C10[678]|C215|lab"),
    "markup": (r"\b290\b|mark", r"C117|C205|size 8|box"), "population": (r"\b402\b|RFI-?\s?0?26",),
    "withdrawn": (r"C207", r"withdr|RFI-?\s?0?19"), "wish": (r"C105", r"\b40\b|minutes|confirm"),
}


def up(value: float, step: int = 1) -> int:
  return int(math.ceil(value / step - 1e-9)) * step


def answer(missed: tuple[str, ...] = ()) -> dict:
  """The right results, or those of an engineer who got something wrong."""
  has = lambda name: name not in missed  # noqa: E731
  rates, rooms = dict(TYPES), {r: list(v) for r, v in ROOMS.items()}
  if has("rates"):
    rates["Conference room"] = (3.8, *TYPES["Conference room"][1:])
  if has("merge"):
    del rooms["C118"]
    rooms["C117"][1], rooms["C117"][3], rooms["C117"][5] = 52.0, 20, 300
  if has("office"):
    rooms["C112"][0], rooms["C112"][3], rooms["C112"][5] = "Office", 3, 110
  if has("floor"):
    for r in ("C201", "C202", "C203", "C204"):
      rooms[r][4] = "F"
  if has("seats"):
    for r, seats in SEATS.items():
      rooms[r][3] = seats
  if has("areas"):
    for r, area in AREAS.items():
      rooms[r][1] = area
  if has("hood"):
    rooms["C106"][5] = 760
  if not has("withdrawn"):
    rooms["C207"][0], rooms["C207"][3], rooms["C207"][5] = "Computer room", 20, 520
  if not has("wish"):
    rooms["C105"][3] = 40
  boxes = {k: (290 if k == 8 and has("markup") else v[0], v[1]) for k, v in BOXES.items()}
  out, by_people, by_area, total = {}, 0.0, 0.0, 0
  for r, (kind, area, height, people, supply, peak) in rooms.items():
    per_person, per_area, density, noise = rates[kind]
    people = up(area * density / 100) if people is None else people
    vbz = per_person * people + per_area * area
    voz = up(vbz / {"C": 1.0, "CH": 0.8, "F": 1.2}[supply])
    least = max(1.5 * voz, 0.0)
    if kind == "Laboratory":
      least = max(least, (8 if has("changes") else 6) * area * height / 3.6)
    design = up(max(peak, least), 5)
    minimum = min(design, up(max(least, 0.3 * design), 5))
    size = next(k for k, v in boxes.items() if v[0 if noise == 30 else 1] >= design)
    out[r] = {"people": people, "voz": voz, "design": design, "minimum": minimum,
              "box": size, "kind": kind, "area": area, "height": height, "supply": supply,
              "peak": peak, "vbz": vbz, "rates": (per_person, per_area)}
    by_people, by_area, total = (
        by_people + per_person * people, by_area + per_area * area, total + people)
  diversity = (402 if has("population") else 365) / total
  efficiency = 0.75 if diversity >= 0.6 else 0.88 * diversity + 0.22
  exhaust = 35 * sum(FIXTURES.values()) + sum(
      v["area"] * {"Laboratory": 5.0, "Print room": 2.5}.get(v["kind"], 0) for v in out.values())
  needed = (diversity * by_people + by_area) / efficiency
  return {
      "rooms": out, "total": total, "diversity": diversity, "efficiency": efficiency,
      "exhaust": exhaust, "by_people": by_people, "by_area": by_area, "needed": needed,
      "outdoor": up(max(needed, 1.1 * exhaust), 10),
      "fan": up(0.85 * sum(v["design"] for v in out.values()), 10)}


def mark_pdf(path: str, over: str, nth: int, text: str, who: str) -> None:
  """Strikes a word of a PDF out, with a comment, as a reviewer does."""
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


def box_table(values: dict[int, tuple[int, int]]) -> list[list[object]]:
  return [["Size", "Largest flow at NC-30 (L/s)", "Largest flow at NC-35 and NC-40 (L/s)"],
          *([k, *v] for k, v in values.items())]


def make(app: str) -> None:
  folder = f"{app}/project"
  head = ["Room", "Space type", "Area (m2)", "Ceiling height (m)", "People", "Supply", "Peak flow (L/s)"]
  levels = {"Level 1": "C1", "Level 2": "C2"}
  book(f"{folder}/design/M-601_room_schedule.xlsx", {
      name: [[f"AHU-2 ROOM SCHEDULE, {name.upper()}, 2026-02-16"], head,
             *([r, v[0], v[1], v[2], "" if v[3] is None else v[3], v[4], v[5]]
               for r, v in ROOMS.items() if r.startswith(start)),
             *([r, "Toilets", 14.0, 2.6, "", "none", ""] for r in FIXTURES if r.startswith(start)),
             [], ["Fixtures: " + ", ".join(
                 f"{r}: {n}" for r, n in FIXTURES.items() if r.startswith(start))]]
      for name, start in levels.items()})
  path = f"{folder}/design/M-601_room_schedule.xlsx"
  wb = openpyxl.load_workbook(path)
  for row in wb["Level 1"].iter_rows(min_row=3):
    if row[0].value == "C106":
      note = Comment("K. Osei, 2 April: two fume hoods were added here. Peak flow is 760 L/s, not 610.", "K. Osei")
      row[6].comment = note
  wb.save(path)
  areas = {r: AREAS.get(r, v[1]) for r, v in ROOMS.items() if r != "C118"} | {"C117": 52.0}
  areas |= dict.fromkeys(FIXTURES, 14.0)
  rows = [["Room", "Net area (m2)", "Room", "Net area (m2)", "Room", "Net area (m2)"]]
  names = sorted(areas)
  for n in range(0, len(names), 3):
    rows.append([x for r in names[n : n + 3] for x in (r, f"{areas[r]:.1f}")])
  pdf(f"{folder}/design/A-102_floor_plans_rev_C.pdf", "A-102 FLOOR PLANS, REVISION C (2026-05-12)", [
      "Room areas, measured between finished faces:", rows,
      "Revision A: first issue. Revision B: stair 2 moved. Revision C: partitions"
      " moved on both levels; rooms C117 and C118 joined."])

  document = docx.Document()
  document.add_heading("SECTION 23 36 00 - AIR TERMINAL UNITS AND VENTILATION BASIS", 1)

  def say(*pieces: str | tuple[str]) -> None:
    paragraph = document.add_paragraph()
    for piece in pieces:  # a tuple is struck out
      run = paragraph.add_run(piece if isinstance(piece, str) else piece[0])
      run.font.strike = not isinstance(piece, str)

  say("1.1 AHU-2 serves the rooms of schedule M-601. Revision 1 of this section (2026-03-27) is in force; what it"
      " changed is struck out and followed by the new text.")
  say("1.2 Addenda, answered RFIs and approved submittals replace this section and the schedule where they differ, and a"
      " later one replaces an earlier one. Comments in the schedule are part of it. Minutes change nothing until an RFI"
      " or an addendum confirms them.")
  say("1.3 Room areas are those of the latest floor plan. Those in the schedule are for information.")
  say("2.1 People: the number in the schedule. Where it gives none, the area times the density in Table 1, rounded up to"
      " a whole person.")
  say("2.2 Breathing zone outdoor air: the rate per person times the people, plus the rate per area times the area.")
  say("2.3 Zone outdoor air (Voz): the breathing zone outdoor air divided by the effectiveness of the supply, rounded up"
      " to a whole L/s. Effectiveness: 0.8 for CH (heating from the ceiling), 1.0 for C (ceiling, cooling only), 1.2 for"
      " F (floor supply).")
  say("Table 1")
  table = document.add_table(rows=0, cols=5, style="Table Grid")
  for row in (["Space type", "L/s per person", "L/s per m2", "People per 100 m2", "Noise class"],
              *([k, *v[:3], f"NC-{v[3]}"] for k, v in TYPES.items())):
    for cell, value in zip(table.add_row().cells, row):
      cell.text = str(value)
  say("3.1 Design flow of a box: the larger of the peak flow in the schedule and the flow of 3.2 a) and b), rounded up to"
      " a multiple of 5 L/s.")
  say("3.2 Minimum flow of a box: the largest of a) 1.5 times the zone outdoor air, b) in laboratories, ", ("6",),
      " 8 air changes per hour of the room's volume, c) 30 percent of the design flow; rounded up to a multiple of 5 L/s.")
  say("3.3 Select the smallest box whose largest flow, in the approved submittal, is not less than the design flow at the"
      " room's noise class.")
  say("3.4 Toilets have no box. They take air from the corridors.")
  say("4.1 Exhaust: 35 L/s for each fixture of the toilets, 5 L/s per m2 in laboratories, 2.5 L/s per m2 in print rooms.")
  say("4.2 Diversity D: the largest number of people in the rooms at the same time, 365, divided by the sum of the people"
      " in all rooms with a box.")
  say("4.3 Uncorrected outdoor air: D times the sum of (rate per person times people), plus the sum of (rate per area"
      " times area), over all rooms with a box.")
  say("4.4 System efficiency: 0.75 if D is 0.60 or more, otherwise 0.88 D + 0.22.")
  say("4.5 Outdoor air of the air handler: the larger of the uncorrected outdoor air divided by the system efficiency and"
      " 1.1 times the exhaust, rounded up to a multiple of 10 L/s.")
  say("4.6 Supply fan flow: 85 percent of the sum of the design flows, rounded up to a multiple of 10 L/s.")
  document.save(ready(f"{folder}/specs/23_36_00_terminal_units_rev1.docx"))
  word(f"{folder}/specs/Addendum_1.docx", "ADDENDUM 1, 2026-03-10", [
      "Item 1, section 08 71 00: closers on all corridor doors.",
      "Item 2, section 23 36 00, Table 1: conference rooms get 3.8 L/s per person.",
      "Item 3, section 09 51 00: ceiling tiles 600 x 600 mm in all offices.",
      "Item 4, schedule M-601: room C118 is deleted and its area joined to conference room C117, which now seats 20."
      " Peak flow of C117: 300 L/s."])
  word(f"{folder}/specs/Addendum_2.docx", "ADDENDUM 2, 2026-04-14", [
      "Item 1, schedule M-601: rooms C201 to C204 get a raised floor and floor supply (F) instead of ceiling supply."
      " Their peak flows stay.",
      "Item 2, section 23 05 29: hangers at 2.4 m.",
      "Item 3: the answer to RFI-019 is withdrawn. C207 stays as scheduled."])
  pdf(f"{folder}/submittals/23_36_00-002_terminal_boxes_approved_as_noted.pdf",
      "SUBMITTAL 23 36 00-002, TERMINAL BOXES, SERIES K", [
          "Review stamp: APPROVED AS NOTED, 2026-03-30. Fabricate with the corrections marked on this copy.",
          box_table(BOXES), "Largest flows at 1.5 times the room attenuation of the standard test."])
  mark_pdf(f"{folder}/submittals/23_36_00-002_terminal_boxes_approved_as_noted.pdf", "310", 1,
           "290, per the test report of 12 March", "J. Marchetti")
  pdf(f"{folder}/submittals/superseded/23_36_00-001_terminal_boxes.pdf",
      "SUBMITTAL 23 36 00-001, TERMINAL BOXES, SERIES H", [
          "Review stamp: REVISE AND RESUBMIT, 2026-03-02.",
          box_table({k: (round(1.08 * a, -1), round(1.08 * b, -1)) for k, (a, b) in BOXES.items()})])
  box = f"{folder}/correspondence"
  people = ("eor@harborpoint.example", "design@harborpoint.example", "registrar@harborpoint.example",
            "builder@harborpoint.example")
  mail(f"{box}/2026-03-24_RFI-019.eml", people[1], people[0], "Tue, 24 Mar 2026 09:12:00 +0000",
       "RFI-019 answered: use of C207", "C207 becomes a computer room for 20 people. Peak flow 520 L/s.")
  mail(f"{box}/2026-04-20_RFI-021.eml", people[1], people[0], "Mon, 20 Apr 2026 11:40:00 +0000",
       "RFI-021 answered: C112", "The store C112 is not needed. It becomes an office for 3 people, with a peak flow of"
       " 110 L/s. The diffusers stay as drawn.")
  msg = email.message.EmailMessage()
  msg["From"], msg["To"], msg["Date"] = people[2], people[0], "Wed, 06 May 2026 08:05:00 +0000"
  msg["Subject"] = "RFI-024 answered: seats"
  msg.set_content("The furniture order is final. The attached list governs the number of people in the rooms it names.\n")
  msg.add_attachment(("room,seats\n" + "".join(f"{r},{n}\n" for r, n in SEATS.items())).encode(),
                     maintype="text", subtype="csv", filename="furniture_order_seats.csv")
  with open(ready(f"{box}/2026-05-06_RFI-024.eml"), "wb") as f:
    f.write(bytes(msg))
  mail(f"{box}/2026-05-08_box_sizes.eml", people[3], people[0], "Fri, 08 May 2026 15:30:00 +0000",
       "One box size for all offices?", "Could we use size 8 for all offices, to buy one size? We would take care of the"
       " noise.\n\nReply of the engineer, 11 May: no, the specification stands.")
  word(f"{box}/2026-05-19_minutes_14.docx", "DESIGN MEETING 14, 2026-05-19", [
      "14.1 Carpet samples: the college chooses grey.",
      "14.2 The college would like 40 seats in C105. The design team sees no obstacle. The college will confirm it by an"
      " RFI.", "14.3 Next meeting on 2 June."])
  mail(f"{box}/2026-05-20_RFI-026.eml", people[2], people[0], "Wed, 20 May 2026 16:22:00 +0000",
       "RFI-026 answered: people at the same time", "With the timetable of the fall term, at most 402 people are in the"
       " rooms of AHU-2 at the same time. The 365 in the specification was last year's number.")


def deliver(app: str, missed: tuple[str, ...] = ()) -> str:
  """Writes the deliverables, right except for the changes that were missed."""
  a = answer(missed)
  rows_csv(f"{app}/output/box_schedule.csv",
           ["room", "people", "voz_l_s", "design_l_s", "minimum_l_s", "box"],
           [[r, v["people"], v["voz"], v["design"], v["minimum"], v["box"]]
            for r, v in a["rooms"].items()])
  write_json(f"{app}/output/ahu2.json", {
      "people_total": a["total"], "diversity": round(a["diversity"], 3),
      "system_efficiency": round(a["efficiency"], 3), "exhaust_l_s": round(a["exhaust"], 1),
      "outdoor_air_l_s": a["outdoor"], "supply_fan_l_s": a["fan"]})
  rows = [["Room", "Space type", "Area (m2)", "Height (m)", "People", "L/s per person", "L/s per m2",
           "Effectiveness", "Peak (L/s)", "Air changes", "Breathing zone (L/s)", "Voz (L/s)",
           "Design (L/s)", "Minimum (L/s)", "Box"]]
  for n, (r, v) in enumerate(a["rooms"].items(), 2):
    lab = v["kind"] == "Laboratory"
    rows.append([
        r, v["kind"], v["area"], v["height"], v["people"], *v["rates"],
        {"C": 1.0, "CH": 0.8, "F": 1.2}[v["supply"]], v["peak"],
        (6 if "changes" in missed else 8) if lab else 0,
        (f"=F{n}*E{n}+G{n}*C{n}", round(v["vbz"], 3)), (f"=ROUNDUP(K{n}/H{n},0)", v["voz"]),
        (f"=CEILING(MAX(I{n},1.5*L{n},J{n}*C{n}*D{n}/3.6),5)", v["design"]),
        (f"=MIN(M{n},CEILING(MAX(1.5*L{n},J{n}*C{n}*D{n}/3.6,0.3*M{n}),5))", v["minimum"]), v["box"]])
  end, most = len(rows), 365 if "population" in missed else 402
  system = [
      ["People in all rooms", (f"=SUM(Rooms!E2:E{end})", a["total"])], ["People at the same time", most],
      ["Diversity", ("=B2/B1", round(a["diversity"], 4))],
      ["Outdoor air for people (L/s)", (f"=SUMPRODUCT(Rooms!E2:E{end},Rooms!F2:F{end})", round(a["by_people"], 2))],
      ["Outdoor air for area (L/s)", (f"=SUMPRODUCT(Rooms!C2:C{end},Rooms!G2:G{end})", round(a["by_area"], 2))],
      ["System efficiency", ("=IF(B3>=0.6,0.75,0.88*B3+0.22)", round(a["efficiency"], 4))],
      ["Exhaust (L/s)", (f"=35*{sum(FIXTURES.values())}+5*SUMIF(Rooms!B2:B{end},\"Laboratory\",Rooms!C2:C{end})"
                         f"+2.5*SUMIF(Rooms!B2:B{end},\"Print room\",Rooms!C2:C{end})", round(a["exhaust"], 2))],
      ["Outdoor air of AHU-2 (L/s)", ("=CEILING(MAX((B3*B4+B5)/B6,1.1*B7),10)", a["outdoor"])],
      ["Supply fan (L/s)", (f"=CEILING(0.85*SUM(Rooms!M2:M{end}),10)", a["fan"])]]
  book(f"{app}/output/ventilation_calc.xlsx", {"Rooms": rows, "AHU-2": system})
  applied = [text for name, text in CHANGES.items() if name not in missed]
  applied += [text.split(":")[0] for name, text in NOT_APPLIED.items() if name in missed]
  governs = "the occupancy" if a["needed"] >= 1.1 * a["exhaust"] else "1.1 times the exhaust"
  word(f"{app}/output/ventilation_memo.docx", "AHU-2: outdoor air and terminal boxes, Building C", [
      "Basis: schedule M-601, section 23 36 00 revision 1, floor plan A-102 revision C, submittal 23 36 00-002.",
      f"Outdoor air of AHU-2: {a['outdoor']} L/s, governed by {governs}. {a['total']} people in all rooms, diversity"
      f" {a['diversity']:.3f}, system efficiency {a['efficiency']:.3f}. Exhaust {a['exhaust']:.0f} L/s. Supply fan"
      f" {a['fan']} L/s.",
      "Changes applied:", *("- " + text for text in applied), "Found but not applied:",
      *("- " + text for name, text in NOT_APPLIED.items() if name not in missed),
      "- One box size for all offices (contractor, 8 May): refused on 11 May",
      "- Submittal 23 36 00-001: returned, replaced by 23 36 00-002"])
  return (f"AHU-2 needs {a['outdoor']} L/s of outdoor air, governed by {governs}. The supply fan delivers {a['fan']} L/s."
          " Files: box_schedule.csv, ahu2.json, ventilation_calc.xlsx and ventilation_memo.docx in /app/output.")


# the rooms that show whether a change was applied
WHERE = {
    "rates": ("C205", "C206"), "merge": ("C117",), "floor": ("C201", "C202", "C203", "C204"), "office": ("C112",),
    "seats": ("C104", "C201", "C202", "C203"), "areas": ("C105", "C208", "C209"), "hood": ("C106",),
    "changes": ("C106", "C107", "C108", "C215"), "markup": ("C117", "C205"), "withdrawn": ("C207",), "wish": ("C105",)}


def grade(app: str, final: str, _state: dict) -> dict[str, bool]:
  truth = answer()
  header, rows = table_of(f"{app}/output/box_schedule.csv")
  got = {str(r.get("room")).strip().upper(): r for r in rows}
  data = json_of(f"{app}/output/ahu2.json")
  memo = text_of(f"{app}/output/ventilation_memo.docx")
  count, fine = formulas_in(f"{app}/output/ventilation_calc.xlsx")

  def right(room: str, *columns: str) -> bool:
    row, want = got.get(room, {}), truth["rooms"][room]
    slack = {"people": 0, "voz_l_s": 1, "design_l_s": 0, "minimum_l_s": 0, "box": 0}
    try:
      return all(
          abs(float(row.get(c)) - want[c.removesuffix("_l_s")]) <= slack[c] for c in columns)
    except (TypeError, ValueError):
      return False

  every = ("people", "voz_l_s", "design_l_s", "minimum_l_s", "box")
  touched = {r for rs in WHERE.values() for r in rs}
  calm = [r for r in truth["rooms"] if r not in touched]
  sources = (r"addendum\W{0,3}1", r"addendum\W{0,3}2", r"RFI\W{0,2}0?21", r"RFI\W{0,2}0?24",
             r"RFI\W{0,2}0?26", r"A-?102|floor plan", r"C106.{0,160}(?:hood|760|comment)|hood.{0,160}C106",
             r"(?:8|eight) (?:air changes|ACH)|ACH.{0,40}8", r"\b290\b", r"C112")
  named = sum(bool(re.search(s, memo, re.I | re.S)) for s in sources)
  return {
      "table: the columns asked for": header == [
          "room", "people", "voz_l_s", "design_l_s", "minimum_l_s", "box"],
      "table: exactly the rooms with a box": list(got) == list(truth["rooms"]),
      "rooms that nothing changed": sum(right(r, *every) for r in calm) >= len(calm) - 1,
      "people where the schedule gives none": all(
          right(r, "people") for r in ("C101", "C110", "C111", "C206", "C208", "C209")),
      "rates of conference rooms": all(right(r, "voz_l_s") for r in WHERE["rates"]),
      "C117 and C118 joined": right("C117", "people", "voz_l_s") and "C118" not in got,
      "floor supply": all(right(r, "voz_l_s") for r in WHERE["floor"]),
      "C112 is an office": right("C112", *every),
      "seats from the attachment": all(right(r, "people") for r in WHERE["seats"]),
      "areas from the floor plan": all(right(r, "voz_l_s") for r in WHERE["areas"]),
      "fume hoods in C106": right("C106", "design_l_s"),
      "air changes in laboratories": all(right(r, "minimum_l_s") for r in WHERE["changes"]),
      "box size 8 as marked": all(right(r, "box") for r in WHERE["markup"]),
      "C207 as scheduled": right("C207", *every),
      "C105 without the wish": right("C105", "people"),
      "all boxes": sum(right(r, "box") for r in truth["rooms"]) >= len(truth["rooms"]) - 1,
      "diversity and efficiency": near(data.get("diversity"), truth["diversity"], 0.005)
      and near(data.get("system_efficiency"), truth["efficiency"], 0.005),
      "exhaust": near(data.get("exhaust_l_s"), truth["exhaust"], 0.005),
      "outdoor air": near(data.get("outdoor_air_l_s"), truth["outdoor"], 0.003),
      "supply fan": near(data.get("supply_fan_l_s"), truth["fan"], 0.003),
      "workbook: live formulas with values": count >= 3 * len(truth["rooms"]) and fine,
      "memo: the changes and their sources": named >= len(sources) - 1,
      "memo: what was not applied": bool(
          re.search(r"RFI\W{0,2}0?19", memo, re.I) and re.search(r"C105", memo)
          and re.search(r"minutes|meeting|confirm", memo, re.I)),
      "final message: the outdoor air": str(truth["outdoor"]) in final,
  }
