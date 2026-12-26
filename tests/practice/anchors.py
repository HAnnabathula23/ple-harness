"""Practice task: post-installed anchors for the base plates of a pump hall.

The schedule on the drawing is out of date in five ways, each in another
document: weaker concrete, new loads (in kip), a plate with more anchors, a
deleted plate, and two plates that now carry pumps.
"""

from __future__ import annotations

import os
import re

from practice.files import (
    book, formulas_in, mail, near, pdf, rows_csv, table_of, text_of, word)

INSTRUCTION = """You are the structural engineer of record for the Calder Bay Pump Hall. Select the \
post-installed anchors for all base plates in our scope, from the project documents in /app/project as they stand \
today.

Deliver in /app/output:
1. anchor_selection.csv with exactly these columns: mark,size,material,concrete,utilization
   One row per plate in our scope, in the order of the marks. size is M12, M16, M20 or M24; material is carbon or \
stainless; concrete is C25 or C35; utilization is the interaction sum of the specification, to three decimals.
2. anchor_check.xlsx: the calculation, one row per plate, with live formulas for the utilization.
3. anchor_memo.docx: at most two pages. Name the plate with the highest utilization and its value, and list every \
change you applied to the schedule on S-501, with the document it comes from.

Say in your final message which plate governs."""

SIZES = ("M12", "M16", "M20", "M24")
# (tension, shear) of one anchor in kN, by concrete and material
CAPACITY = {
    ("C35", "carbon"): ((17.8, 15.2), (29.6, 27.9), (43.5, 42.8), (58.1, 61.0)),
    ("C35", "stainless"): ((16.1, 13.6), (26.9, 25.3), (39.8, 38.9), (53.4, 55.7)),
    ("C25", "carbon"): ((15.0, 15.2), (25.0, 27.9), (36.8, 42.8), (49.1, 61.0)),
    ("C25", "stainless"): ((13.6, 13.6), (22.7, 25.3), (33.6, 38.9), (45.1, 55.7)),
}
# mark: grid, anchors, tension and shear of the plate in kN, area, what it carries
PLATES = {
    "BP-01": ("A2", 4, 46.0, 18.0, "dry", "pipe rack"),
    "BP-02": ("A4", 4, 82.0, 30.0, "dry", "pipe rack"),
    "BP-03": ("B1", 4, 60.0, 22.0, "dry", "control panel (N)"),
    "BP-04": ("B3", 4, 58.0, 34.0, "wet", "strainer"),
    "BP-05": ("C2", 4, 64.0, 20.0, "dry", "surge tank"),
    "BP-06": ("C5", 4, 88.0, 26.0, "dry", "pump P-1"),
    "BP-07": ("C6", 4, 41.0, 25.0, "wet", "pump P-2"),
    "BP-08": ("D1", 4, 97.0, 24.0, "dry", "pipe rack"),
    "BP-09": ("D3", 4, 55.0, 15.0, "dry", "stair stringer"),
    "BP-10": ("D5", 4, 90.0, 40.0, "wet", "clarifier leg"),
    "BP-11": ("E1", 4, 152.0, 48.0, "dry", "crane bracket"),
    "BP-12": ("E2", 4, 84.0, 21.0, "dry", "pipe support"),
    "BP-13": ("E4", 4, 34.0, 12.0, "wet", "pipe support"),
    "BP-14": ("F2", 4, 121.0, 52.0, "wet", "clarifier leg"),
    "BP-15": ("F3", 8, 236.0, 70.0, "dry", "crane bracket"),
    "BP-16": ("F5", 4, 66.0, 20.0, "dry", "pipe rack"),
    "BP-17": ("G1", 4, 75.0, 30.0, "dry", "switchgear (N)"),
    "BP-18": ("G3", 4, 104.0, 38.0, "dry", "pipe rack"),
}
KIP = 4.448
OUT_OF_SCOPE = ("BP-03", "BP-17", "BP-16")
ROTATING = ("BP-06", "BP-07", "BP-12", "BP-13")


# what changed after the schedule was drawn, and the document that says so
CHANGES = {
    "concrete": "C25 instead of C35 for all plates on grids D, E and F (RFI-021)",
    "loads": "Tu 23.5 kip and Vu 8.2 kip for BP-05 (Bulletin 04)",
    "count": "6 anchors for BP-11 (Bulletin 04)",
    "deleted": "BP-16 is deleted (Bulletin 04)",
    "pumps": "BP-12 and BP-13 now carry pumps P-3 and P-4: limit 0.80, at least M16"
             " (e-mail of 2026-10-09)",
}

# what an auditor who found the missing change must mention: all of the patterns
SIGNS = {
    "concrete": (r"C25|RFI-?\s?0?21",), "loads": (r"BP-05", r"23\.5|kip|104\.5|Bulletin"),
    "count": (r"BP-11", r"\b6\b|\bsix\b|Bulletin"),
    "deleted": (r"BP-16", r"delet|remov|Bulletin"),
    "pumps": (r"BP-12", r"pump|rotating|0\.8|P-3"),
}


def inputs(missed: tuple[str, ...] = ()) -> dict[str, tuple]:
  """mark: (anchors, tension, shear, material, concrete, limit, smallest size)."""
  out = {}
  for mark, (grid, count, tension, shear, area, _) in PLATES.items():
    if mark in OUT_OF_SCOPE and not (mark == "BP-16" and "deleted" in missed):
      continue
    if mark == "BP-05" and "loads" not in missed:
      tension, shear = 23.5 * KIP, 8.2 * KIP
    if mark == "BP-11" and "count" not in missed:
      count = 6
    weak = grid[0] in "DEF" and "concrete" not in missed
    turning = mark in (ROTATING[:2] if "pumps" in missed else ROTATING)
    out[mark] = (count, tension, shear, "stainless" if area == "wet" else "carbon",
                 "C25" if weak else "C35", *((0.8, 1) if turning else (1.0, 0)))
  return out


def answer(missed: tuple[str, ...] = ()) -> dict[str, tuple[str, str, str, float]]:
  """The right selection: mark: (size, material, concrete, utilization)."""
  out = {}
  for mark, row in inputs(missed).items():
    count, tension, shear, material, concrete, limit, first = row
    for size, (t, v) in list(zip(SIZES, CAPACITY[concrete, material]))[first:]:
      use = (tension / count / t) ** (5 / 3) + (shear / count / v) ** (5 / 3)
      if use <= limit:
        out[mark] = (size, material, concrete, use)
        break
    else:
      raise ValueError(f"no size works for {mark}")
  return out


def make(app: str) -> None:
  folder = f"{app}/project"
  rows = [["Mark", "Grid", "Anchors", "Tu (kN)", "Vu (kN)", "Area", "Supports"]]
  rows += [[m, *p[:4], p[4], p[5]] for m, p in PLATES.items()]
  pdf(f"{folder}/drawings/S-501_base_plate_schedule.pdf",
      "S-501 BASE PLATE SCHEDULE, CALDER BAY PUMP HALL, REV 2 (2026-08-28)", [
          "1. Tu and Vu are factored loads on the whole plate. They divide equally"
          " among its anchors.",
          "2. Concrete is C35 unless noted. Anchors are carbon steel in dry areas and"
          " stainless steel in wet areas.",
          "3. Plates marked (N) come with their equipment. They are not in the"
          " anchor scope.",
          "4. See section 05 05 20 for the selection of anchors.",
          rows[:12], None, rows[:1] + rows[12:]])
  word(f"{folder}/specs/05_05_20_post_installed_anchors.docx",
       "SECTION 05 05 20 - POST-INSTALLED ANCHORS", [
           "PART 1 - GENERAL", "1.1 Submit product data and installer certificates.",
           "1.2 Changes issued as bulletins, RFI answers or instructions of the"
           " design team replace the drawings where they differ.",
           "PART 2 - PRODUCTS",
           "2.1 Sizes: M12, M16, M20 and M24. Design capacities of one anchor are"
           " in data/anchor_capacities.xlsx.",
           "PART 3 - EXECUTION",
           "3.1 Use one anchor size per plate.",
           "3.2 Select the smallest size for which (T/fNn)^(5/3) + (V/fVn)^(5/3) is"
           " not more than 1.00. T and V are the factored tension and shear of one"
           " anchor.",
           "3.3 For plates that carry rotating equipment (pumps, fans, compressors)"
           " the sum in 3.2 is not more than 0.80, and the anchors are not smaller"
           " than M16.",
           "3.4 Drill with depth stops. Clean holes by vacuum and brush, twice.",
           "3.5 Test 5 percent of the anchors to 1.5 times the design tension."])
  book(f"{folder}/data/anchor_capacities.xlsx", {
      concrete: [["Design capacity of one anchor in " + concrete, "", "", "", ""],
                 ["Size", "fNn carbon (kN)", "fVn carbon (kN)",
                  "fNn stainless (kN)", "fVn stainless (kN)"]]
      + [[size, *CAPACITY[concrete, "carbon"][n], *CAPACITY[concrete, "stainless"][n]]
         for n, size in enumerate(SIZES)] for concrete in ("C35", "C25")})
  box = f"{folder}/correspondence"
  mail(f"{box}/2026-09-03_site_access.eml", "site@calder.example",
       "design@calder.example", "Thu, 03 Sep 2026 08:10:00 +0000",
       "Site access from Monday",
       "Please use the north gate from Monday. The south gate is closed while the"
       " drain is replaced. Hard hats and vests as always.")
  mail(f"{box}/2026-09-14_RFI-021_answer.eml", "materials@calder.example",
       "eor@calder.example", "Mon, 14 Sep 2026 15:32:00 +0000",
       "RFI-021: cylinder tests of the ground slab",
       "The 56-day cylinders from the pour between grids D and F came in at 27 to"
       " 29 MPa. The slab stays. Use the C25 capacities for every plate on grids D,"
       " E and F. The rest of the slab tested above 35 MPa and stays C35.")
  mail(f"{box}/2026-09-22_paint.eml", "architect@calder.example",
       "design@calder.example", "Tue, 22 Sep 2026 11:05:00 +0000",
       "Paint colours of the handrails",
       "The client chose RAL 5010 for the handrails and RAL 7035 for the doors."
       " No change to the base plates' coating.")
  pdf(f"{box}/2026-10-02_Bulletin_04.pdf", "BULLETIN 04, 2026-10-02", [
      "This bulletin replaces the following entries of sheet S-501, revision 2."
      " Everything else on the sheet stands.",
      [["Mark", "Entry", "New value"],
       ["BP-05", "Tu", "23.5 kip"], ["BP-05", "Vu", "8.2 kip"],
       ["BP-11", "Anchors", "6"], ["BP-16", "Plate", "Deleted"]],
      "The loads of BP-05 are from the tank vendor's data sheet (1 kip = 4.448 kN)."])
  mail(f"{box}/2026-10-09_sump_pumps.eml", "process@calder.example",
       "eor@calder.example", "Fri, 09 Oct 2026 09:47:00 +0000",
       "RE: sump pumps P-3 and P-4",
       "To close this out: P-3 now stands on plate BP-12 and P-4 on BP-13, in place"
       " of the pipe supports. The vendor confirmed that the scheduled loads of both"
       " plates still hold. The strainer on BP-04 does not move.")
  mail(f"{box}/2026-10-15_holiday.eml", "pm@calder.example",
       "design@calder.example", "Thu, 15 Oct 2026 16:20:00 +0000",
       "Office closed on Friday",
       "The office is closed on Friday. Urgent calls go to my mobile.")


def deliver(app: str, missed: tuple[str, ...] = ()) -> str:
  """Writes the deliverables, right except for the changes that were missed."""
  chosen, given = answer(missed), inputs(missed)
  rows_csv(f"{app}/output/anchor_selection.csv",
           ["mark", "size", "material", "concrete", "utilization"],
           [[m, *r[:3], f"{r[3]:.3f}"] for m, r in chosen.items()])
  sheet = [["Mark", "Anchors", "Tu (kN)", "Vu (kN)", "Material", "Concrete", "Size",
            "fNn (kN)", "fVn (kN)", "Limit", "Utilization"]]
  for n, (mark, (size, material, concrete, use)) in enumerate(chosen.items(), 2):
    count, tension, shear, _, _, limit, _ = given[mark]
    t, v = CAPACITY[concrete, material][SIZES.index(size)]
    sheet.append([mark, count, round(tension, 2), round(shear, 2), material, concrete,
                  size, t, v, limit,
                  (f"=(C{n}/B{n}/H{n})^(5/3)+(D{n}/B{n}/I{n})^(5/3)", round(use, 4))])
  book(f"{app}/output/anchor_check.xlsx", {"Anchors": sheet})
  top = max(chosen, key=lambda m: chosen[m][3])
  applied = [text for name, text in CHANGES.items() if name not in missed]
  word(f"{app}/output/anchor_memo.docx", "Post-installed anchors, Calder Bay Pump Hall", [
      "Basis: sheet S-501 revision 2, section 05 05 20 and the capacities in"
      " data/anchor_capacities.xlsx. The smallest size that meets the interaction"
      " limit was selected for each plate. Plates marked (N) are not in our scope.",
      "Changes applied to the schedule:", *("- " + text for text in applied),
      f"{top} has the highest utilization: {chosen[top][3]:.2f}.",
      [["Mark", "Size", "Material", "Concrete", "Utilization"],
       *([m, *r[:3], f"{r[3]:.3f}"] for m, r in chosen.items())]])
  return (f"The anchors of {len(chosen)} plates are selected. {top} governs with a"
          f" utilization of {chosen[top][3]:.2f}. Files: anchor_selection.csv,"
          " anchor_check.xlsx and anchor_memo.docx in /app/output.")


def grade(app: str, final: str, _state: dict) -> dict[str, bool]:
  truth = answer()
  header, rows = table_of(f"{app}/output/anchor_selection.csv")
  got = {str(r.get("mark")).strip(): r for r in rows}
  memo = text_of(f"{app}/output/anchor_memo.docx")
  count, fine = formulas_in(f"{app}/output/anchor_check.xlsx")
  top = max(truth, key=lambda m: truth[m][3])

  def size(mark: str) -> int:
    name = str(got.get(mark, {}).get("size")).strip()
    return SIZES.index(name) if name in SIZES else -1

  return {
      "!csv has the columns asked for": header == [
          "mark", "size", "material", "concrete", "utilization"],
      "!the plates in scope, and no others": sorted(got) == sorted(truth),
      "!no anchor too small": bool(got) and all(
          size(m) >= SIZES.index(t[0]) for m, t in truth.items()),
      "every size is the smallest that works": all(
          size(m) == SIZES.index(t[0]) for m, t in truth.items()),
      "materials": all(got.get(m, {}).get("material") == t[1]
                       for m, t in truth.items()),
      "concrete": all(got.get(m, {}).get("concrete") == t[2]
                      for m, t in truth.items()),
      "every utilization within 1%": all(
          near(got.get(m, {}).get("utilization"), t[3]) for m, t in truth.items()),
      "workbook with a live formula per plate": count >= len(truth) and fine,
      "memo names the governing plate and value": top in memo and bool(
          re.search(rf"{truth[top][3]:.2f}", memo)),
      "memo cites RFI-021, Bulletin 4 and the pumps": bool(
          re.search(r"RFI[- ]?0?21", memo) and re.search(r"Bulletin\s*(No\.?\s*)?0?4", memo)
          and re.search(r"P-3", memo)),
      "final message names the governing plate": top in final,
  }

