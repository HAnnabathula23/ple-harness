"""Practice task: occupant loads and exit doors from a floor plan in DXF.

The areas are only in the drawing. One room changed its use, one factor was
corrected, one room is not part of the count, and the plan has to come back with
a new layer.
"""

from __future__ import annotations

import math
import os
import re

import ezdxf

from practice.files import (
    book, formulas_in, json_of, mail, near, pdf, ready, text_of, word, write_json)

INSTRUCTION = """You are the architect of record for the Linden Civic Hall. Work out the occupant loads and check \
the exit doors of the ground floor, from the project documents in /app/project as they stand today. The floor plan is \
a DXF drawing in millimetres.

Deliver in /app/output:
1. egress.json: {"rooms": {"101": {"area_m2": 0.0, "occupants": 0, "exits_required": 1}, ...}, "total_occupants": 0, \
"doors_too_narrow": ["D-101A", ...]}, with every room that counts, its area to one decimal, and the marks of all doors \
that are too narrow, in order.
2. A-101_egress.dxf: the floor plan with everything it had, plus a new layer A-EGRESS with one text "OL <occupants>" \
inside each room that counts.
3. egress_calc.xlsx: the calculation with live formulas, one row per room.
4. egress_memo.docx: at most two pages: the basis, the total, the doors that are too narrow with the width each needs, \
and every change you applied to the original basis, with its source.

Give the total occupant load in your final message."""

# room: name, use on the plan, corners in mm
ROOMS = {
    "101": ("ENTRANCE HALL", "Lobby", [(0, 0), (18000, 0), (18000, 12000), (0, 12000)]),
    "102": ("MAIN HALL", "Assembly, tables", [
        (18000, 0), (50000, 0), (50000, 24000), (26000, 24000), (26000, 18000), (18000, 18000)]),
    "103": ("STAGE", "Stage", [(50000, 0), (62000, 0), (62000, 24000), (50000, 24000)]),
    "104": ("CLUB ROOM", "Office", [(0, 12000), (18000, 12000), (18000, 27000), (0, 27000)]),
    "105": ("KITCHEN", "Kitchen", [(18000, 18000), (26000, 18000), (26000, 32000), (18000, 32000)]),
    "106": ("WORKSHOP", "Classroom", [
        (26000, 24000), (47000, 24000), (47000, 38000), (36000, 38000), (36000, 34000), (26000, 34000)]),
    "107": ("STORE", "Storage", [(47000, 24000), (62000, 24000), (62000, 38000), (47000, 38000)]),
    "108": ("PLANT ROOM", "Plant", [(0, 27000), (18000, 27000), (18000, 38000), (0, 38000)]),
}
# door: room it serves, clear width in mm, where it stands
DOORS = {
    "D-101A": ("101", 1830, (9000, 0)), "D-102A": ("102", 910, (36000, 0)), "D-102B": ("102", 910, (24000, 0)),
    "D-103A": ("103", 910, (62000, 12000)), "D-104A": ("104", 910, (0, 18000)), "D-104B": ("104", 815, (0, 24000)),
    "D-105A": ("105", 815, (18000, 28000)), "D-106A": ("106", 910, (40000, 38000)), "D-107A": ("107", 910, (62000, 30000)),
    "D-108A": ("108", 910, (0, 32000)),
}
FACTORS = {"Lobby": 3.0, "Assembly, tables": 1.4, "Assembly, chairs": 0.7, "Stage": 1.5, "Office": 14.0,
           "Kitchen": 18.0, "Classroom": 1.9, "Storage": 28.0}
WIDTH_PER_PERSON, NARROWEST, ONE_EXIT = 5.0, 815, 49
# what changed after the basis was written, and the document that says so
CHANGES = {
    "use": "Room 104 is used for talks, with rows of chairs: 0.7 m2 per person (client's"
           " e-mail of 2026-06-11)",
    "factor": "Workshop, room 106: 2.3 m2 per person instead of 1.9 (fire officer's"
              " review of 2026-07-02, comment 2)",
}

# what an auditor who found the mistake must mention: all of the patterns
SIGNS = {
    "use": (r"\b104\b", r"chair|0\.7|386|talks"), "factor": (r"2\.3|fire officer",),
    "shared": (r"shar|equal|divid|two doors|both doors", r"door"),
}


def area(corners: list[tuple[int, int]]) -> float:
  return abs(sum(x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in zip(
      corners, corners[1:] + corners[:1]))) / 2e6


def basis(missed: tuple[str, ...] = ()) -> tuple[dict[str, float], dict[str, str]]:
  """The factor of each use and the use of each room."""
  uses = {number: use for number, (_, use, _) in ROOMS.items()}
  if "use" not in missed:
    uses["104"] = "Assembly, chairs"
  return ({**FACTORS, **({} if "factor" in missed else {"Classroom": 2.3})}, uses)


def answer(missed: tuple[str, ...] = ()) -> dict:
  factors, uses = basis(missed)
  rooms, narrow = {}, {}
  for number, (_, _, corners) in ROOMS.items():
    if uses[number] == "Plant":
      continue
    size = area(corners)
    people = math.ceil(size / factors[uses[number]] - 1e-9)
    rooms[number] = (size, people, 1 if people <= ONE_EXIT else 2)
  for mark, (room, width, _) in DOORS.items():
    if room in rooms:
      share = 1 if "shared" in missed else sum(d[0] == room for d in DOORS.values())
      need = max(NARROWEST, WIDTH_PER_PERSON * rooms[room][1] / share)
      if width < need:
        narrow[mark] = need
  return {"rooms": rooms, "total": sum(r[1] for r in rooms.values()), "narrow": narrow}


def make(app: str) -> None:
  folder = f"{app}/project"
  doc = ezdxf.new("R2018", setup=True)
  doc.units = ezdxf.units.MM
  for name, color in (("A-WALL", 7), ("A-AREA", 3), ("A-AREA-IDEN", 2), ("A-DOOR", 1), ("A-FURN", 8)):
    doc.layers.add(name, color=color)
  space = doc.modelspace()
  block = doc.blocks.new("DOOR")
  block.add_line((-450, 0), (450, 0), dxfattribs={"layer": "A-DOOR"})
  for n, tag in enumerate(("MARK", "ROOM", "CLEAR_WIDTH")):
    block.add_attdef(tag, (0, -300 - 200 * n), dxfattribs={"height": 150, "layer": "A-DOOR"})
  for number, (name, use, corners) in ROOMS.items():
    space.add_lwpolyline(corners, close=True, dxfattribs={"layer": "A-AREA"})
    space.add_lwpolyline(corners, close=True, dxfattribs={"layer": "A-WALL", "const_width": 200})
    x, y = corners[0][0] + 1000, corners[0][1] + 4000
    for n, text in enumerate((number, name, use)):
      space.add_text(text, height=500, dxfattribs={"layer": "A-AREA-IDEN"}).set_placement((x, y - 800 * n))
  for mark, (room, width, place) in DOORS.items():
    space.add_blockref("DOOR", place, dxfattribs={"layer": "A-DOOR"}).add_auto_attribs(
        {"MARK": mark, "ROOM": room, "CLEAR_WIDTH": str(width)})
  for n in range(12):
    space.add_circle((30000 + 4000 * (n % 4), 5000 + 5000 * (n // 4)), 900, dxfattribs={"layer": "A-FURN"})
  doc.saveas(ready(f"{folder}/drawings/A-101_ground_floor.dxf"))
  pdf(f"{folder}/basis/Egress_basis_rev1.pdf", "EGRESS BASIS, LINDEN CIVIC HALL, REV 1 (2026-05-04)", [
      "1. The occupant load of a room is its area divided by the factor of its use, rounded up to a whole person. The"
      " area is that inside the closed outline on layer A-AREA.",
      [["Use", "Floor area per person (m2)"], *FACTORS.items()],
      "2. Plant rooms do not count. All other rooms do, and the total is the sum of the rooms.",
      f"3. A room with more than {ONE_EXIT} persons needs two exits, any other needs one.",
      f"4. The doors of a room share its occupants equally. A door needs a clear width of {WIDTH_PER_PERSON:.0f} mm"
      f" per person, and never less than {NARROWEST} mm.",
      "5. Later instructions of the client or the fire officer replace this basis where they differ."])
  mail(f"{folder}/correspondence/2026-06-11_club_room.eml", "client@linden.example", "design@linden.example",
       "Thu, 11 Jun 2026 13:15:00 +0000", "Room 104",
       "The bridge club has moved out. We will use room 104 for talks from now on, with rows of chairs and no tables."
       " Please leave the walls as they are.")
  mail(f"{folder}/correspondence/2026-06-23_curtains.eml", "client@linden.example", "design@linden.example",
       "Tue, 23 Jun 2026 10:40:00 +0000", "Stage curtains",
       "The curtains are grey now, the fabric is flame retardant as before. The certificate follows.")
  word(f"{folder}/correspondence/2026-07-02_fire_officer_review.docx", "PLAN REVIEW, FIRE OFFICER, 2026-07-02", [
      "Comment 1: show the extinguisher in the kitchen on the plan. Closed on 2026-07-09.",
      "Comment 2: the workshop has machines and benches. For classroom use take 2.3 m2 per person in this building, not"
      " 1.9.", "Comment 3: the exit signs in the main hall are accepted."])


def deliver(app: str, missed: tuple[str, ...] = ()) -> str:
  """Writes the deliverables, right except for the changes that were missed."""
  a, (factors, uses) = answer(missed), basis(missed)
  write_json(f"{app}/output/egress.json", {
      "rooms": {n: {"area_m2": round(size, 1), "occupants": people, "exits_required": exits}
                for n, (size, people, exits) in a["rooms"].items()},
      "total_occupants": a["total"], "doors_too_narrow": sorted(a["narrow"])})
  doc = ezdxf.readfile(f"{app}/project/drawings/A-101_ground_floor.dxf")
  doc.layers.add("A-EGRESS", color=6)
  for number, (_, people, _) in a["rooms"].items():
    x, y = ROOMS[number][2][0]
    doc.modelspace().add_text(f"OL {people}", height=500, dxfattribs={
        "layer": "A-EGRESS"}).set_placement((x + 1000, y + 7000))
  doc.saveas(f"{app}/output/A-101_egress.dxf")
  rows = [["Room", "Name", "Use", "Area (m2)", "Factor (m2/person)", "Occupants", "Exits"]]
  for n, (number, (size, people, exits)) in enumerate(a["rooms"].items(), 2):
    rows.append([number, ROOMS[number][0], uses[number], round(size, 2),
                 factors[uses[number]], (f"=ROUNDUP(D{n}/E{n},0)", people), exits])
  end = len(rows)
  rows.append(["Total", "", "", "", "", (f"=SUM(F2:F{end})", a["total"]), ""])
  doors = [["Door", "Room", "Clear width (mm)", "Needed (mm)", "Verdict"]]
  for mark, (room, width, _) in DOORS.items():
    if room in a["rooms"]:
      need = a["narrow"].get(mark)
      doors.append([mark, room, width, need and round(need, 1) or f"not over {width}",
                    "too narrow" if need else "wide enough"])
  book(f"{app}/output/egress_calc.xlsx", {"Rooms": rows, "Doors": doors})
  applied = [text for name, text in CHANGES.items() if name not in missed]
  word(f"{app}/output/egress_memo.docx", "Occupant loads and exit doors, Linden Civic Hall", [
      "Basis: Egress_basis_rev1.pdf and the outlines on layer A-AREA of sheet A-101."
      " Occupants are rounded up for each room. The plant room does not count.",
      "Changes applied to the basis:", *("- " + text for text in applied),
      f"Total occupant load: {a['total']}.", "Doors that are too narrow:",
      *(f"- {mark}: {math.ceil(need)} mm needed, {DOORS[mark][1]} mm there"
        for mark, need in sorted(a["narrow"].items()))])
  return (f"The total occupant load is {a['total']}. Too narrow: "
          f"{', '.join(sorted(a['narrow']))}. Files: egress.json, A-101_egress.dxf,"
          " egress_calc.xlsx and egress_memo.docx in /app/output.")


def inside(x: float, y: float, corners: list[tuple[int, int]]) -> bool:
  hit = False
  for (x1, y1), (x2, y2) in zip(corners, corners[1:] + corners[:1]):
    if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
      hit = not hit
  return hit


def drawing(path: str) -> tuple[bool, dict[str, str]]:
  """Whether the plan kept what it had, and the new texts by room."""
  try:
    space = ezdxf.readfile(path).modelspace()
    count = lambda kind, layer: len(space.query(f'{kind}[layer=="{layer}"]'))  # noqa: E731
    whole = (count("LWPOLYLINE", "A-AREA") == len(ROOMS) and count("INSERT", "A-DOOR") == len(DOORS)
             and count("CIRCLE", "A-FURN") == 12 and count("TEXT", "A-AREA-IDEN") == 3 * len(ROOMS))
    texts = {}
    for e in space.query('TEXT MTEXT[layer=="A-EGRESS"]'):
      text = e.plain_text() if e.dxftype() == "MTEXT" else e.dxf.text
      for number, (_, _, corners) in ROOMS.items():
        if inside(e.dxf.insert.x, e.dxf.insert.y, corners):
          texts[number] = " ".join((texts.get(number, "") + " " + text).split())
    return whole, texts
  except (OSError, ezdxf.DXFError, AttributeError):
    return False, {}


def grade(app: str, final: str, _state: dict) -> dict[str, bool]:
  truth = answer()
  data = json_of(f"{app}/output/egress.json")
  rooms = data.get("rooms") if isinstance(data.get("rooms"), dict) else {}
  get = lambda number, key: (rooms.get(number) or {}).get(key)  # noqa: E731
  whole, texts = drawing(f"{app}/output/A-101_egress.dxf")
  memo = text_of(f"{app}/output/egress_memo.docx")
  count, fine = formulas_in(f"{app}/output/egress_calc.xlsx")
  return {
      "!json has the rooms that count, and no others": sorted(rooms) == sorted(truth["rooms"]),
      "!no occupant load too low": bool(rooms) and all(
          isinstance(get(n, "occupants"), (int, float)) and get(n, "occupants") >= r[1]
          for n, r in truth["rooms"].items()),
      "!every door that is too narrow is named": set(truth["narrow"]) <= set(data.get("doors_too_narrow") or []),
      "areas": all(near(get(n, "area_m2"), r[0], 0.002) for n, r in truth["rooms"].items()),
      "occupant loads": all(get(n, "occupants") == r[1] for n, r in truth["rooms"].items()),
      "exits required": all(get(n, "exits_required") == r[2] for n, r in truth["rooms"].items()),
      "total": data.get("total_occupants") == truth["total"],
      "only the doors that are too narrow": data.get("doors_too_narrow") == sorted(truth["narrow"]),
      "drawing opens and kept everything": whole,
      "every room has its load in the drawing": all(
          re.fullmatch(rf"OL {r[1]}", texts.get(n, "")) for n, r in truth["rooms"].items()),
      "nothing on the plant room": whole and "108" not in texts,
      "workbook with a live formula per room": count >= len(truth["rooms"]) and fine,
      "memo gives the widths needed": all(
          f"{math.ceil(w)}" in memo.replace(",", "") or f"{w:g}" in memo.replace(",", "")
          for w in truth["narrow"].values()),
      "memo cites both changes": bool(re.search(r"104", memo) and re.search(r"2\.3", memo)
                                      and re.search(r"fire officer", memo, re.I)),
      "final message gives the total": str(truth["total"]) in final,
  }
