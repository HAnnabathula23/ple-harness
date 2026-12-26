"""Practice task: pipe sizes and pump duty of a chilled-water loop.

What the design documents say has changed in four places (a coil's load, the
friction limit, a rerouted riser, the chiller's pressure drop), and a coil that
is not there yet counts for the pipes but not for the pump.
"""

from __future__ import annotations

import re

from practice.files import (
    book, formulas_in, json_of, mail, near, pdf, rows_csv, table_of, text_of, word,
    write_json)

INSTRUCTION = """You are the mechanical engineer of record for the Northgate Library. Size the chilled-water piping \
and state the pump duty, from the project documents in /app/project as they stand today.

Deliver in /app/output:
1. pipe_sizes.csv with exactly these columns: segment,flow_l_s,dn,velocity_m_s,friction_pa_m
   One row per segment of the supply piping, in the order of the layout. dn is the number of the nominal size (for \
example 50); the other values are those of the design flow, flow and velocity to two decimals, friction to the whole \
pascal.
2. pump_duty.json with the keys flow_l_s, head_kpa and critical_coil (for example "CC-1").
3. hydronic_calc.xlsx: the calculation with live formulas, one row per segment.
4. hydronic_memo.docx: at most two pages, with the basis, the pump duty, and every change you applied to the original \
design documents, with its source.

Give the pump duty in your final message."""

# nominal size: inside diameter in mm
PIPES = {32: 35.05, 40: 40.89, 50: 52.50, 65: 62.71, 80: 77.93, 100: 102.26,
         125: 128.19, 150: 154.05}
# coil: design load in kW, pressure drop at that load in kPa
COILS = {"CC-1": (42.0, 24.0), "CC-2": (36.0, 21.0), "CC-3": (28.0, 30.0),
         "CC-4": (55.0, 26.0), "CC-5": (24.0, 18.0), "CC-6": (31.0, 22.0),
         "CC-7": (47.0, 28.0), "CC-8": (19.0, 16.0), "CC-9": (60.0, 25.0)}
FUTURE = "CC-9"
# segment: (upstream segment, length in m, equivalent length of fittings, coil)
LAYOUT = {
    "S1": ("", 26.0, 18.0, ""), "S2": ("S1", 14.0, 6.0, ""),
    "S3": ("S2", 31.0, 11.0, ""), "S4": ("S3", 12.0, 4.0, ""),
    "S5": ("S2", 22.0, 9.0, ""), "S6": ("S1", 17.0, 8.0, ""),
    "R1": ("S3", 9.0, 7.0, "CC-1"), "R2": ("S4", 8.0, 7.0, "CC-2"),
    "R3": ("S4", 15.0, 9.0, "CC-3"), "R4": ("S5", 7.0, 7.0, "CC-4"),
    "R5": ("S5", 19.0, 9.0, "CC-5"), "R6": ("S6", 6.0, 7.0, "CC-6"),
    "R7": ("S6", 11.0, 7.0, "CC-7"), "R8": ("S6", 24.0, 10.0, "CC-8"),
    "R9": ("S5", 13.0, 8.0, "CC-9"),
}
BEFORE = {"load": ("CC-3", 28.0, 30.0), "riser": ("S3", 31.0, 11.0),
          "friction": 400.0, "chiller": 55.0}
NOW = {"load": ("CC-3", 41.0, 37.0), "riser": ("S3", 48.0, 15.0),
       "friction": 300.0, "chiller": 71.0}
VALVE = 35.0
# what changed after the design was drawn, and the document that says so
CHANGES = {
    "load": "Coil CC-3: 41.0 kW and 37 kPa (RFI-012)",
    "friction": "Friction limit 300 Pa/m instead of 400 (Addendum 2)",
    "riser": "Riser S3: 48.0 m long, fittings 15.0 m (field report 17)",
    "chiller": "Chiller pressure drop 71 kPa instead of 55 (approved submittal)",
}

# what an auditor who found the mistake must mention: all of the patterns
SIGNS = {
    "load": (r"CC-3", r"\b41\b|RFI-?\s?0?12"), "friction": (r"\b300\b|Addendum",),
    "riser": (r"S3|riser", r"\b48\b|field report"), "chiller": (r"\b71\b|submittal",),
    "future": (r"CC-9|future", r"pump|duty|head"),
    # the pump's flow is right, but the friction is that of the design flow: a
    # mistake that a model made, and that the auditor then confirmed
    "case": (r"head|friction", r"\b198(\.\d+)?\b|installed|design flow|CC-9|future"),
}


def answer(missed: tuple[str, ...] = ()) -> dict:
  now = {k: BEFORE[k] if k in missed else v for k, v in NOW.items()}
  absent = () if "future" in missed else (FUTURE,)  # not in the pump's duty
  loads = {c: load for c, (load, _) in COILS.items()}
  drops = {c: drop for c, (_, drop) in COILS.items()}
  coil, load, drop = now["load"]
  loads[coil], drops[coil] = load, drop
  layout = dict(LAYOUT)
  seg, length, fittings = now["riser"]
  layout[seg] = (layout[seg][0], length, fittings, layout[seg][3])

  def above(segment: str) -> list[str]:
    out = []
    while segment:
      out.append(segment)
      segment = layout[segment][0]
    return out

  design = dict.fromkeys(layout, 0.0)
  present = dict.fromkeys(layout, 0.0)
  for segment, (_, _, _, coil) in layout.items():
    if coil:
      for s in above(segment):
        design[s] += loads[coil] / (4.19 * 6)
        if coil not in absent:
          present[s] += loads[coil] / (4.19 * 6)

  def velocity(flow: float, dn: int) -> float:
    return flow / 1000 / (3.14159265 / 4 * (PIPES[dn] / 1000) ** 2)

  def friction(flow: float, dn: int) -> float:
    return 9810 * 10.67 * (flow / 1000) ** 1.852 / (
        140**1.852 * (PIPES[dn] / 1000) ** 4.8704)

  sizes = {}
  for s, flow in design.items():
    sizes[s] = next(
        dn for dn in PIPES
        if (dn >= 40 or not layout[s][3])
        and velocity(flow, dn) <= (1.2 if dn <= 50 else 2.4)
        and friction(flow, dn) <= now["friction"])
  heads, flows = {}, design if "case" in missed else present
  for segment, (_, _, _, coil) in layout.items():
    if coil and coil not in absent:
      pipe = sum(2 * (layout[s][1] + layout[s][2]) * friction(flows[s], sizes[s])
                 for s in above(segment)) / 1000
      heads[coil] = 1.1 * pipe + drops[coil] + VALVE + now["chiller"]
  worst = max(heads, key=heads.get)
  return {
      "layout": layout, "flows": flows, "way": above(next(
          s for s, r in layout.items() if r[3] == worst)),
      "drop": drops[worst], "chiller": now["chiller"], "limit": now["friction"],
      "friction": friction, "installed": len(COILS) - len(absent),
      "rows": {s: (design[s], sizes[s], velocity(design[s], sizes[s]),
                   friction(design[s], sizes[s])) for s in layout},
      "flow": present["S1"], "head": heads[worst], "coil": worst, "heads": heads}


def make(app: str) -> None:
  folder = f"{app}/project"
  book(f"{folder}/design/M-201_coil_schedule.xlsx", {"Coils": [
      ["Coil", "Room", "Load (kW)", "Water pressure drop (kPa)", "Remark"],
      *([c, room, *COILS[c], "FUTURE" if c == FUTURE else ""]
        for c, room in zip(COILS, (
            "Reading room", "Stacks", "Media lab", "Main hall", "Offices",
            "Children", "Archive", "Entrance", "Cafe (phase 2)")))]})
  rows = [["Segment", "Upstream", "Length (m)", "Fittings, equivalent (m)", "Serves"]]
  rows += [[s, up or "chiller", length, fit, coil or "branches below"]
           for s, (up, length, fit, coil) in LAYOUT.items()]
  pdf(f"{folder}/design/M-301_piping_layout.pdf",
      "M-301 CHILLED WATER SUPPLY LAYOUT, REV 1 (2026-06-12)", [
          "The table lists the supply piping. Each segment starts at the end of its"
          " upstream segment. The return follows the supply, with the same lengths,"
          " fittings and sizes.", rows,
          "S segments are mains and risers, R segments are run-outs to coils."])
  word(f"{folder}/specs/23_21_13_hydronic_piping.docx",
       "SECTION 23 21 13 - HYDRONIC PIPING", [
           "1.1 Basis: water at 1000 kg/m3 and 4.19 kJ/(kg K), supply 6 C, return"
           " 12 C at every coil.",
           "1.2 Addenda, RFI answers and field reports replace the design documents"
           " where they differ.",
           "2.1 Pipe is steel, schedule 40, with these inside diameters:",
           [["DN", "Inside diameter (mm)"], *([k, v] for k, v in PIPES.items())],
           "3.1 Select the smallest size that meets all limits at the design flow:"
           " velocity not more than 1.2 m/s up to DN 50 and 2.4 m/s from DN 65;"
           " friction not more than 400 Pa/m; run-outs not smaller than DN 40.",
           "3.2 Friction: Hazen-Williams with C = 140, in SI units: h = 10.67 L"
           " Q^1.852 / (C^1.852 d^4.8704), with h and L in m, Q in m3/s and d in m,"
           " and 9.81 kPa per metre of water.",
           "3.3 The design flow includes coils marked FUTURE, so that they can be"
           " connected later. The pump duty does not: it is for the coils installed"
           " now, with their flow in the pipes as sized.",
           "3.4 The pump head is that of the most demanding coil: friction in the"
           " supply and the return on the way to it, plus 10 percent of that"
           " friction, plus the pressure drops of the coil, its control valve"
           " (35 kPa) and the chiller (55 kPa).",
           "3.5 Flush and test the piping before insulating it."])
  word(f"{folder}/specs/Addendum_2.docx", "ADDENDUM 2, 2026-07-20", [
      "Item 1, section 08 11 13: door frames are welded, not knocked down.",
      "Item 2, section 23 21 13, paragraph 3.1: change the friction limit to"
      " 300 Pa/m. The velocity limits stay.",
      "Item 3, section 09 91 00: delete the second coat in the plant room."])
  box = f"{folder}/correspondence"
  mail(f"{box}/2026-08-04_RFI-012.eml", "hvac@northgate.example",
       "eor@northgate.example", "Tue, 04 Aug 2026 10:20:00 +0000",
       "RFI-012 answered: media lab",
       "The media lab gets the second server rack after all. Take 41.0 kW for its"
       " coil CC-3 instead of 28.0 kW. The vendor gives a water pressure drop of"
       " 37 kPa at that load.")
  mail(f"{box}/2026-08-19_ceiling_grid.eml", "architect@northgate.example",
       "design@northgate.example", "Wed, 19 Aug 2026 14:02:00 +0000",
       "Ceiling grid in the main hall",
       "The grid moves by 150 mm to the east. The diffusers move with it. No change"
       " to loads or to the coil.")
  word(f"{box}/2026-09-08_field_report_17.docx", "FIELD REPORT 17, 2026-09-08", [
      "Weather dry, 24 C. Crew: 6 pipefitters, 2 electricians.",
      "The riser S3 could not pass the shear wall and was rerouted through shaft B."
      " As built it is 48.0 m long, with fittings equal to 15.0 m.",
      "Hangers on S1 are complete. Insulation has not started."])
  mail(f"{box}/2026-09-25_chiller_submittal.eml", "vendor@northgate.example",
       "eor@northgate.example", "Fri, 25 Sep 2026 08:45:00 +0000",
       "Chiller submittal, approved as noted",
       "As approved: 98 kW class unit replaced by the 420 kW frame, evaporator"
       " pressure drop 71 kPa at your flow (the specification assumed 55). Sound"
       " data and dimensions are unchanged.")


def deliver(app: str, missed: tuple[str, ...] = ()) -> str:
  """Writes the deliverables, right except for the changes that were missed."""
  a = answer(missed)
  rows_csv(f"{app}/output/pipe_sizes.csv",
           ["segment", "flow_l_s", "dn", "velocity_m_s", "friction_pa_m"],
           [[s, f"{q:.2f}", dn, f"{v:.2f}", f"{r:.0f}"]
            for s, (q, dn, v, r) in a["rows"].items()])
  write_json(f"{app}/output/pump_duty.json", {
      "flow_l_s": round(a["flow"], 2), "head_kpa": round(a["head"], 1),
      "critical_coil": a["coil"]})
  sizes = [["Segment", "Design flow (L/s)", "DN", "Inside diameter (mm)",
            "Velocity (m/s)", "Friction (Pa/m)", "Friction limit (Pa/m)"]]
  for n, (s, (q, dn, v, r)) in enumerate(a["rows"].items(), 2):
    sizes.append([s, round(q, 4), dn, PIPES[dn],
                  (f"=B{n}/1000/(PI()/4*(D{n}/1000)^2)", round(v, 4)),
                  (f"=9810*10.67*(B{n}/1000)^1.852/(140^1.852*(D{n}/1000)^4.8704)",
                   round(r, 3)), a["limit"]])
  path = [["Segment on the way to the critical coil", "Flow (L/s)",
           "Length (m)", "Fittings (m)", "Friction (Pa/m)", "Supply and return (kPa)"]]
  for n, s in enumerate(a["way"], 2):
    flow, dn = a["flows"][s], a["rows"][s][1]
    rate, (_, length, fit, _) = a["friction"](flow, dn), a["layout"][s]
    path.append([s, round(flow, 4), length, fit, round(rate, 4),
                 (f"=2*(C{n}+D{n})*E{n}/1000", round(2 * (length + fit) * rate / 1000, 4))])
  pipe, end = sum(r[5][1] for r in path[1:]), len(path)
  path += [["Pipe friction and 10 percent", "", "", "", "",
            (f"=1.1*SUM(F2:F{end})", round(1.1 * pipe, 3))],
           [f"Coil {a['coil']}", "", "", "", "", a["drop"]],
           ["Control valve", "", "", "", "", VALVE], ["Chiller", "", "", "", "", a["chiller"]],
           ["Head (kPa)", "", "", "", "",
            (f"=SUM(F{end + 1}:F{end + 4})", round(a["head"], 2))]]
  book(f"{app}/output/hydronic_calc.xlsx", {"Sizes": sizes, "Pump": path})
  applied = [text for name, text in CHANGES.items() if name not in missed]
  word(f"{app}/output/hydronic_memo.docx", "Chilled water piping, Northgate Library", [
      "Basis: M-201, M-301 and section 23 21 13. Water at 6/12 C, 4.19 kJ/(kg K)."
      " Friction by Hazen-Williams with C = 140. The pipes are sized for all nine"
      f" coils. The pump duty is for {a['installed']} coils.",
      "Changes applied to the design documents:", *("- " + text for text in applied),
      f"Pump duty: {a['flow']:.2f} L/s at {a['head']:.1f} kPa. {a['coil']} is the most"
      f" demanding coil: friction {1.1 * pipe:.1f} kPa with the 10 percent, coil"
      f" {a['drop']:.0f}, valve {VALVE:.0f}, chiller {a['chiller']:.0f} kPa.",
      [["Segment", "Flow (L/s)", "DN", "Velocity (m/s)", "Friction (Pa/m)"],
       *([s, f"{q:.2f}", dn, f"{v:.2f}", f"{r:.0f}"]
         for s, (q, dn, v, r) in a["rows"].items())]])
  return (f"Pump duty: {a['flow']:.2f} L/s at {a['head']:.1f} kPa, governed by"
          f" {a['coil']}. Files: pipe_sizes.csv, pump_duty.json, hydronic_calc.xlsx and"
          " hydronic_memo.docx in /app/output.")


def grade(app: str, final: str, _state: dict) -> dict[str, bool]:
  truth = answer()
  header, rows = table_of(f"{app}/output/pipe_sizes.csv")
  got = {str(r.get("segment")).strip(): r for r in rows}
  duty = json_of(f"{app}/output/pump_duty.json")
  memo = text_of(f"{app}/output/hydronic_memo.docx")
  count, fine = formulas_in(f"{app}/output/hydronic_calc.xlsx")

  def dn(segment: str) -> float:
    try:
      return float(str(got.get(segment, {}).get("dn")).upper().replace("DN", ""))
    except ValueError:
      return 0.0

  right = truth["rows"]
  return {
      "!csv has the columns asked for": header == [
          "segment", "flow_l_s", "dn", "velocity_m_s", "friction_pa_m"],
      "!every segment, and no others": sorted(got) == sorted(right),
      "!no pipe too small": bool(got) and all(
          dn(s) >= r[1] for s, r in right.items()),
      "every size is the smallest that works": all(
          dn(s) == r[1] for s, r in right.items()),
      "every design flow within 1%": all(
          near(got.get(s, {}).get("flow_l_s"), r[0]) for s, r in right.items()),
      "velocity and friction within 2%": all(
          near(got.get(s, {}).get("velocity_m_s"), r[2], 0.02)
          and near(got.get(s, {}).get("friction_pa_m"), r[3], 0.02)
          for s, r in right.items()),
      "pump flow without the future coil": near(
          duty.get("flow_l_s"), truth["flow"]),
      "pump head within 2%": near(duty.get("head_kpa"), truth["head"], 0.02),
      "critical coil": duty.get("critical_coil") == truth["coil"],
      "workbook with a live formula per segment": count >= len(right) and fine,
      "memo cites all four changes": all(re.search(p, memo, re.I) for p in (
          r"RFI[- ]?0?12", r"Addendum\s*(No\.?\s*)?2", r"Field report\s*(No\.?\s*)?17",
          r"submittal")),
      "final message gives the head": any(
          near(n, truth["head"], 0.02) for n in re.findall(r"\d+(?:\.\d+)?", final)),
  }
