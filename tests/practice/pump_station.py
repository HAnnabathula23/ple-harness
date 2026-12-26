"""Practice task: review a calculation report with sixteen mistakes in it.

The report of a small pump station uses superseded criteria, an old inflow and an
old plan, slips in its arithmetic and leaves a required check out. Three things in
it look wrong but are right. The score is mostly the share of mistakes found.
"""

from __future__ import annotations

import math
import re

from practice.files import (
    book, formulas_in, json_of, mail, near, pdf, rows_csv, table_of, text_of, word, write_json)

INSTRUCTION = """You are the independent checking engineer for storm water pump station PS-4 at Marsh Lane. The \
designer's calculation report is /app/project/report/PS-4_calculation_report.docx. Check it against the project \
documents in /app/project, as they stand today, and find every error, every use of outdated information and every \
required check that is missing.

Deliver in /app/output:
1. review_log.csv with exactly these columns: no,section,finding,report_value,correct_value,severity
   One row per finding, with the section number of the report. severity is "must fix" or "comment". Do not list what is \
right.
2. corrected.json: your own results for the station as designed, with all findings corrected but no change of the \
design: pump_flow_l_s (each duty pump), total_head_m, pump (the smallest type of the manufacturer that reaches this \
duty), npsh_available_m, motor_kw (for that pump), storage_required_m3, uplift_safety_factor, top_of_structure_required_m \
and decision ("approved", "approved as noted" or "revise and resubmit").
3. check_calc.xlsx: your calculation with live formulas.
4. review_letter.docx: at most two pages, to the designer: the decision, the findings that decide it, what does not meet \
the criteria once it is corrected, and what has to be sent in again.

Give the decision and the number of findings in your final message."""

G = 9.81
MOTORS = (7.5, 11, 15, 18.5, 22, 30, 37)
FLOWS = (30, 40, 46, 52, 60)
# head at no flow, best efficiency and its flow, NPSH at 46 L/s
PUMPS = {"K150-260": (20.44, 0.74, 56, 5.6), "K150-290": (24.60, 0.75, 60, 6.1), "K150-315": (29.40, 0.76, 62, 6.6)}
RIGHT = {
    "inflow": 104.0, "length": 684.0, "diameter": 277.6, "c": 100.0, "bends": 4, "level": 1149.20,
    "air": 88.1, "margin": 1.15, "starts": 10, "slip": 0.0, "soil": 9.0, "water": 1154.90, "flood": 1154.90}
# the same as the report has them
REPORT = {
    "inflow": 92.0, "length": 640.0, "diameter": 315.0, "c": 120.0, "bends": 2, "level": 1149.70,
    "air": 101.3, "margin": 1.0, "starts": 15, "slip": -100.0, "soil": 19.0, "water": 1151.20, "flood": 1154.50}

# what an engineer who checks the report finds: section, finding, value in it, right value
FINDINGS = {
    "revision": ("1.2", "The report is based on revision 2 of the design criteria. Revision 3 of 2026-03-20 is in force.",
                 "Design criteria revision 2", "Design criteria revision 3"),
    "inflow": ("2.1", "Outdated design inflow: the new catchment model gives more (e-mail of 14 April 2026).", "92 L/s",
               "104 L/s"),
    "level": ("3.1", "The static head has to be taken from the pump-off level, the lowest in service (criteria 3.1), not"
              " from the pump-on level.", "8.70 m from 1149.70", "9.20 m from 1149.20"),
    "length": ("4.1", "Length of the force main from revision A of the plan. Revision B has another route.", "640 m", "684 m"),
    "diameter": ("4.2", "Velocity and friction are calculated with the outside diameter of the pipe instead of the inside"
                 " diameter (data sheet).", "315 mm", "277.6 mm"),
    "c": ("4.3", "Hazen-Williams C for new pipe. The criteria ask for the value at the end of the service life.", "C = 120",
          "C = 100"),
    "bends": ("4.4", "Two bends are missing in the minor losses: revision B of the plan has four.", "2 bends, K = 4.8",
              "4 bends, K = 5.4"),
    "pump": ("5.1", "The selected pump K150-260 does not reach the corrected duty, and K150-290 does not either.", "K150-260",
             "K150-315"),
    "air": ("6.1", "Atmospheric pressure at sea level. The site lies at 1,150 m.", "101.3 kPa", "88.1 kPa"),
    "margin": ("7.1", "The motor has no reserve: the criteria ask for 1.15 times the shaft power.", "11 kW",
               "1.15 x shaft power, 22 kW for K150-315"),
    "starts": ("8.1", "Storage for 15 starts per hour. Revision 3 of the criteria allows 10.", "15 starts, 2.76 m3",
               "10 starts, 4.68 m3"),
    "soil": ("9.1", "Soil on the base slab with its full weight although it lies in water: the buoyant weight counts.",
             "19 kN/m3", "9 kN/m3"),
    "slip": ("9.1", "Arithmetic: the sum of the weights is 100 kN too small.", "1,202.8 kN", "1,302.8 kN"),
    "water": ("9.2", "Uplift with the normal groundwater instead of the design flood level (criteria 5.2).", "1151.20",
              "1154.90"),
    "flood": ("10.1", "Outdated flood level: the authority's letter of 22 April 2026 gives 1154.90, so the top of the"
              " structure is 0.20 m too low.", "1154.50, top 1155.30", "top at 1155.50 or higher"),
    "submergence": ("6", "The check of the submergence of the suction bell is missing (criteria 3.6). It is 0.60 m.",
                    "not in the report", "at least 0.80 m"),
}
CHANGES = {name: f"{f[1]} ({f[3]})" for name, f in FINDINGS.items()}
# patterns that a row, or an auditor who found the omission, has to match
SIGNS = {
    "revision": (r"criteria", r"\brev(?:ision|\.)? ?2\b", r"\brev(?:ision|\.)? ?3\b|supersed|outdated|in force"),
    "inflow": (r"inflow|design flow|catchment|storm", r"\b104\b"),
    "level": (r"static|pump.?off|lowest|off.level", r"1,?149\.20?\b|\b9\.20?\b"),
    "length": (r"length|route|force main", r"\b684\b"),
    "diameter": (r"diameter|inside|internal|\bID\b", r"277\.?6|\b278\b"),
    "c": (r"\bC\b|hazen|roughness|end of (?:the )?(?:service )?life|aged", r"\b100\b"),
    "bends": (r"bend|elbow|minor|fitting", r"\b4\b|four|\b5\.4"),
    "pump": (r"pump", r"-315\b"),
    "air": (r"NPSH|atmospher|altitude|sea level", r"88\.1|\b9\.0"),
    "margin": (r"motor", r"1\.15|\b15 ?(?:%|percent)|\b22\b"),
    "starts": (r"start|storage|volume|cycl", r"\b10\b|\b4\.(?:68|7)"),
    "soil": (r"soil|backfill|fill", r"buoyant|submerged|effective|\b9(?:\.0)?\b"),
    "slip": (r"sum|add|total|arithmetic|weight", r"1,?30[23]\b|\b100 ?kN"),
    "water": (r"uplift|buoyan|flotation|groundwater|water level", r"1,?154\.90?\b"),
    "flood": (r"top of|freeboard|roof|structure", r"1,?155\.50?\b|\b0\.20? ?m|\b0\.40? ?m"),
    "submergence": (r"submerge?nce|submerged depth", r"\b0\.[68]0?\b"),
}


def pump_at(kind: str, flow: float) -> tuple[float, float, float]:
  """Head, efficiency and required NPSH of a pump at a flow of the catalogue."""
  head, best, at, npsh = PUMPS[kind]
  return (round(head - 0.0021 * flow ** 2, 1), round(best - 0.0003 * (flow - at) ** 2, 2),
          round(npsh + 0.05 * (flow - 46), 1))


def calculate(d: dict, pump: str = "") -> dict:
  """The station's results for these inputs."""
  flow = d["inflow"] / 2
  bore = d["diameter"] / 1000
  speed = d["inflow"] / 1000 / (math.pi * bore ** 2 / 4)
  friction = 10.67 * d["length"] * (d["inflow"] / 1000) ** 1.852 / (d["c"] ** 1.852 * bore ** 4.87)
  k = 0.5 + 2.5 + 0.2 + 1.0 + 0.3 * d["bends"]
  minor = k * speed ** 2 / 2 / G
  static = 1158.40 - d["level"]
  head = static + friction + minor
  pump = pump or next(p for p in PUMPS if pump_at(p, flow)[0] >= head)
  lift, efficiency, needed = pump_at(pump, flow)
  shaft = G * flow / 1000 * lift / efficiency
  concrete = 24.0 * (4.4 * 3.6 * 0.5 + (4.0 * 3.2 - 3.4 * 2.6) * 6.95 + 4.0 * 3.2 * 0.25)
  soil = d["soil"] * (4.4 * 3.6 - 4.0 * 3.2) * 6.5
  uplift = G * (4.4 * 3.6 * 0.5 + 4.0 * 3.2 * (d["water"] - 1148.10))
  weight = concrete + soil + d["slip"]
  return {
      "flow": flow, "speed": speed, "friction": friction, "k": k, "minor": minor, "static": static, "head": head,
      "pump": pump, "lift": lift, "efficiency": efficiency, "needed": needed, "shaft": shaft,
      "npsh": (d["air"] - 3.2) / 9.79 + 0.70 - 0.35, "motor": next(m for m in MOTORS if m >= d["margin"] * shaft),
      "storage": 0.9 * flow / d["starts"], "concrete": concrete, "soil": soil, "uplift": uplift, "weight": weight,
      "safety": weight / uplift, "top": d["flood"] + 0.60}


def known(missed: tuple[str, ...] = ()) -> dict:
  """The inputs of a checker who missed these findings."""
  return {name: REPORT[name] if name in missed else value for name, value in RIGHT.items()}


def criteria(revision: int) -> list[object]:
  new = revision == 3
  return [
      f"Revision {revision}, {'2026-03-20. Replaces revision 2.' if new else '2025-11-04.'}",
      "1.1 Levels are in metres above the national datum. The site lies at about 1,150 m: atmospheric pressure 88.1 kPa.",
      "2.1 The station has two duty pumps and one standby pump of the same type. The duty pumps together pass the design"
      " inflow of the hydrologist's latest model, half each.",
      "3.1 Total head: static head from the pump-off level (the lowest in service) to the water level in the discharge"
      " manhole, plus friction, plus minor losses, at the design inflow.",
      f"3.2 Friction by Hazen-Williams with C = {100 if new else 120}"
      + (", the value at the end of the service life." if new else "."),
      "3.3 hf = 10.67 L Q^1.852 / (C^1.852 d^4.87), with Q in m3/s and the inside diameter d in m.",
      "3.4 Minor losses, K times v^2/2g: entrance 0.5, check valve 2.5, gate valve 0.2, each bend 0.3, outlet 1.0.",
      "3.5 Velocity in the force main at the design inflow: 1.0 to 2.5 m/s.",
      "3.6 " + ("Submergence of the suction bell at the pump-off level: at least 0.80 m." if new else
                "The suction bell stays under water."),
      "4.1 NPSH available: (atmospheric pressure - 3.2 kPa vapour pressure) / 9.79 kN/m3, plus the pump-off level minus the"
      " pump axis, minus 0.35 m suction losses. It exceeds the pump's NPSH by at least 1.5 m.",
      "4.2 Shaft power from the pump's own head and efficiency at the duty flow. The rated power of the motor is at least"
      " 1.15 times the shaft power. Sizes: 7.5, 11, 15, 18.5, 22, 30, 37 kW.",
      f"4.3 At most {10 if new else 15} starts per hour. Storage between the pump-on and the pump-off level: at least 0.9 Q / n"
      " in m3, with Q of one pump in L/s and n starts per hour.",
      f"5.1 Safety against uplift: at least {'1.25' if new else '1.10'}, from the weight of the concrete (24 kN/m3) and of the soil"
      " on the edge of the base slab. Soil below the water level counts with its buoyant weight.",
      "5.2 The water level for uplift is the design flood level (100 years).",
      "5.3 The top of the structure lies at least 0.60 m above the design flood level."]


def report() -> list[object]:
  """The designer's report, with all its mistakes."""
  r = calculate(REPORT, "K150-260")
  return [
      "Prepared by the designer, 2026-05-04. Status: for approval.",
      "1.1 PS-4 lifts storm water from Marsh Lane to manhole MH-17.",
      "1.2 Basis: Design criteria PS-4, revision 2; plan and profile PS-4-C-101; pump catalogue series K150; soil report.",
      f"2.1 Design inflow: {REPORT['inflow']:.0f} L/s. Two duty pumps with {r['flow']:.0f} L/s each and one standby pump.",
      f"3.1 Static head: water level in MH-17 1158.40, level in the wet well {REPORT['level']:.2f}, so {r['static']:.2f} m.",
      f"4.1 The force main is {REPORT['length']:.0f} m long, PE 100, 315 mm, SDR 17.",
      f"4.2 Velocity with d = 315 mm: {r['speed']:.2f} m/s. This is within 1.0 to 2.5 m/s.",
      f"4.3 Friction (Hazen-Williams, C = 120, d = 0.315 m): {r['friction']:.2f} m.",
      f"4.4 Minor losses: entrance 0.5, check valve 2.5, gate valve 0.2, 2 bends 0.6, outlet 1.0. K = {r['k']:.1f}, so"
      f" {r['minor']:.2f} m.",
      f"4.5 Total head: {r['static']:.2f} + {r['friction']:.2f} + {r['minor']:.2f} = {r['head']:.2f} m.",
      "4.6 Pressure class: PN 10. The highest pressure is that of the pump against a closed valve, about 2.0 bar.",
      f"5.1 Selected: K150-260. At {r['flow']:.0f} L/s it gives {r['lift']:.1f} m, more than the {r['head']:.2f} m needed.",
      f"5.2 Efficiency at this point: {r['efficiency']:.2f} (the catalogue's best is 0.74, at another flow).",
      f"6.1 NPSH available: (101.3 - 3.2) / 9.79 + (1149.20 - 1148.50) - 0.35 = {r['npsh']:.2f} m. The pump needs"
      f" {r['needed']:.1f} m. The reserve is {r['npsh'] - r['needed']:.2f} m, more than 1.5 m.",
      f"7.1 Shaft power: 9.81 x {r['flow'] / 1000:.3f} x {r['lift']:.1f} / {r['efficiency']:.2f} = {r['shaft']:.1f} kW. Motor:"
      f" {r['motor']:g} kW.",
      f"8.1 Storage needed: 0.9 x {r['flow']:.0f} / 15 = {r['storage']:.2f} m3. Available between 1149.20 and 1149.70 in the wet"
      " well of 3.40 x 2.60 m: 4.42 m3.",
      "9.1 Weights against uplift:",
      [["Part", "Volume (m3)", "Unit weight (kN/m3)", "Weight (kN)"],
       ["Base slab 4.40 x 3.60 x 0.50 m", "7.92", "24", f"{7.92 * 24:.1f}"],
       ["Walls, 6.95 m high", "27.52", "24", f"{(4.0 * 3.2 - 3.4 * 2.6) * 6.95 * 24:.1f}"],
       ["Roof slab 4.00 x 3.20 x 0.25 m", "3.20", "24", f"{3.2 * 24:.1f}"],
       ["Soil on the edge of the base slab, 6.50 m high", "19.76", "19", f"{r['soil']:.1f}"],
       ["Sum", "", "", f"{r['weight']:,.1f}"]],
      f"9.2 Uplift with groundwater at 1151.20 (soil report), underside of the walls at 1148.10: 9.81 x (7.92 + 4.00 x 3.20 x"
      f" 3.10) = {r['uplift']:.1f} kN.",
      f"9.3 Safety: {r['weight']:,.1f} / {r['uplift']:.1f} = {r['safety']:.2f}, more than 1.10.",
      "10.1 The top of the structure is at 1155.30. The design flood level is 1154.50, so the freeboard is 0.80 m, more than"
      " 0.60 m.",
      "11.1 Conclusion: the station meets all criteria."]


def make(app: str) -> None:
  folder = f"{app}/project"
  word(f"{folder}/report/PS-4_calculation_report.docx", "PUMP STATION PS-4, CALCULATION REPORT", report())
  word(f"{folder}/basis/PS-4_design_criteria_rev3.docx", "DESIGN CRITERIA PS-4", criteria(3))
  word(f"{folder}/basis/superseded/PS-4_design_criteria_rev2.docx", "DESIGN CRITERIA PS-4", criteria(2))
  pdf(f"{folder}/basis/Soil_report_extract.pdf", "SOIL REPORT, EXTRACT, 2025-09-18", [
      "Ground level at the station: 1154.60. Groundwater, mean of four readings: 1151.20.",
      [["Layer", "From", "To", "Unit weight (kN/m3)", "Buoyant unit weight (kN/m3)"],
       ["Backfill, compacted sand", "1154.60", "1148.10", "19", "9"], ["Clay, stiff", "1148.10", "below", "20", "10"]]])
  bends = {"A": ["0+045, 45 degrees", "0+512, 30 degrees"],
           "B": ["0+045, 45 degrees", "0+188, 22 degrees", "0+301, 22 degrees", "0+556, 30 degrees"]}
  for revision, place, day, length in (
      ("A", "drawings/superseded", "2025-12-01", 640), ("B", "drawings", "2026-04-10", 684)):
    pdf(f"{folder}/{place}/PS-4-C-101_plan_and_profile_rev_{revision}.pdf",
        f"PS-4-C-101 PLAN AND PROFILE OF THE FORCE MAIN, REVISION {revision}, {day}", [
            f"From pump station PS-4 (station 0+000) to manhole MH-17 (station 0+{length}). Pipe: PE 100, 315 mm, SDR 17.",
            [["Item", "Station"], *([f"Bend {n}", b] for n, b in enumerate(bends[revision], 1)),
             ["Check valve and gate valve", "0+003"], ["Outlet MH-17", f"0+{length}"]],
            "Revision B: route moved around the substation." if revision == "B" else "Revision A: first issue."])
  pdf(f"{folder}/drawings/PS-4-S-201_section.pdf", "PS-4-S-201 SECTION OF THE STATION, REVISION A, 2026-02-12", [
      [["Level", "Elevation"], ["Top of the structure", "1155.30"], ["Ground", "1154.60"], ["Pump-on level", "1149.70"],
       ["Pump-off level", "1149.20"], ["Lower edge of the suction bell", "1148.60"], ["Pump axis", "1148.50"],
       ["Underside of the walls, top of the base slab", "1148.10"], ["Underside of the base slab", "1147.60"]],
      "Outside 4.00 x 3.20 m, inside 3.40 x 2.60 m, roof slab 0.25 m, base slab 4.40 x 3.60 x 0.50 m."])
  pdf(f"{folder}/vendor/Pipe_PE100_SDR17.pdf", "PE 100 PRESSURE PIPE, SDR 17, PN 10", [
      [["Outside diameter (mm)", "Wall (mm)", "Inside diameter (mm)"], [250, 14.8, 220.4], [280, 16.6, 246.8],
       [315, 18.7, 277.6], [355, 21.1, 312.8]]])
  rows = [["Type", "Flow (L/s)", "Head (m)", "Efficiency", "NPSH required (m)"]]
  rows += [[kind, flow, *pump_at(kind, flow)] for kind in PUMPS for flow in FLOWS]
  book(f"{folder}/vendor/K150_catalogue.xlsx", {"Series K150": rows})
  box, us, checker = f"{folder}/correspondence", "project@marshlane.example", "checker@marshlane.example"
  word(f"{folder}/survey/2026-03-30_survey_memo.docx", "SURVEY MEMO, 2026-03-30", [
      "Manhole MH-17 was measured again after the paving. The water level in it is 1158.40. The first survey had 1158.25.",
      "Ground at the station: 1154.60, as before."])
  rows_csv(f"{folder}/survey/2025-10_first_survey.csv", ["point", "level_m"], [
      ["MH-17 water level", 1158.25], ["Ground at PS-4", 1154.60]])
  mail(f"{box}/2026-04-14_inflow.eml", "hydrology@marshlane.example", us, "Tue, 14 Apr 2026 09:30:00 +0000",
       "New catchment model", "With the new roofs of the school the model gives a design inflow of 104 L/s at PS-4. Please"
       " use this in place of the 92 L/s of last year.")
  pdf(f"{box}/2026-04-22_flood_authority.pdf", "RIVER AUTHORITY, 22 APRIL 2026: DESIGN FLOOD LEVEL AT MARSH LANE", [
      "The new flood map is in force. The level of the 100-year flood at the site of PS-4 is 1154.90. The value of the old"
      " map, 1154.50, must not be used any more."])
  mail(f"{box}/2026-04-29_fence.eml", us, checker, "Wed, 29 Apr 2026 15:10:00 +0000", "Fence and gate",
       "The client wants the fence in green, 2.0 m high. This does not concern the calculation report.")
  mail(f"{box}/2026-05-05_report_for_check.eml", us, checker, "Tue, 05 May 2026 08:20:00 +0000", "Report for checking",
       "Attached is the report as it went to the client. The designer says that PN 10 and the efficiency of 0.71 were"
       " discussed with the manufacturer. We need the review by Friday.")


def deliver(app: str, missed: tuple[str, ...] = ()) -> str:
  """Writes the review of a checker who missed these findings."""
  d = known(missed)
  r = calculate(d)
  found = [name for name in FINDINGS if name not in missed]
  rows_csv(f"{app}/output/review_log.csv", ["no", "section", "finding", "report_value", "correct_value", "severity"],
           [[n, FINDINGS[f][0], FINDINGS[f][1], FINDINGS[f][2], FINDINGS[f][3], "must fix"] for n, f in enumerate(found, 1)])
  write_json(f"{app}/output/corrected.json", {
      "pump_flow_l_s": r["flow"], "total_head_m": round(r["head"], 2), "pump": r["pump"],
      "npsh_available_m": round(r["npsh"], 2), "motor_kw": r["motor"], "storage_required_m3": round(r["storage"], 2),
      "uplift_safety_factor": round(r["safety"], 2), "top_of_structure_required_m": round(r["top"], 2),
      "decision": "revise and resubmit"})
  rows = [["Quantity", "Value", "Unit"], ["Design inflow", d["inflow"], "L/s"], ["Length", d["length"], "m"],
          ["Inside diameter", d["diameter"] / 1000, "m"], ["Hazen-Williams C", d["c"], ""], ["Bends", d["bends"], ""],
          ["Pump-off level", d["level"], "m"], ["Water level in MH-17", 1158.40, "m"],
          ["Flow of one pump", ("=B2/2", r["flow"]), "L/s"],
          ["Velocity", ("=B2/1000/(PI()*B4^2/4)", r["speed"]), "m/s"],
          ["Friction", ("=10.67*B3*(B2/1000)^1.852/(B5^1.852*B4^4.87)", r["friction"]), "m"],
          ["Minor losses", ("=(4.2+0.3*B6)*B10^2/2/9.81", r["minor"]), "m"],
          ["Total head", ("=B8-B7+B11+B12", r["head"]), "m"],
          ["Head of the pump", r["lift"], "m"], ["Efficiency", r["efficiency"], ""],
          ["Shaft power", ("=9.81*B9/1000*B14/B15", r["shaft"]), "kW"],
          ["Power with reserve", (f"={d['margin']}*B16", d["margin"] * r["shaft"]), "kW"],
          ["NPSH available", (f"=({d['air']}-3.2)/9.79+0.7-0.35", r["npsh"]), "m"],
          ["Storage needed", (f"=0.9*B9/{d['starts']}", r["storage"]), "m3"],
          ["Weight", (f"=24*(7.92+3.96*6.95+3.2)+{d['soil']}*3.04*6.5", r["concrete"] + r["soil"]), "kN"],
          ["Uplift", (f"=9.81*(7.92+12.8*({d['water']}-1148.1))", r["uplift"]), "kN"],
          ["Safety against uplift", ("=B20/B21", r["safety"]), ""],
          ["Top of the structure, at least", (f"={d['flood']}+0.6", r["top"]), "m"]]
  book(f"{app}/output/check_calc.xlsx", {"Check": rows})
  fails = ["the pump K150-260: it does not reach the duty"] if "pump" not in missed else []
  if r["storage"] > 4.42:
    fails.append(f"the storage: {r['storage']:.2f} m3 needed, 4.42 m3 there")
  if r["safety"] < 1.25:
    fails.append(f"the safety against uplift: {r['safety']:.2f}, required 1.25")
  if r["top"] > 1155.30:
    fails.append(f"the top of the structure: 1155.30, required {r['top']:.2f}")
  if "submergence" not in missed:
    fails.append("the submergence of the suction bell: 0.60 m, required 0.80 m")
  word(f"{app}/output/review_letter.docx", "PS-4: review of the calculation report", [
      "Decision: revise and resubmit.",
      f"We found {len(found)} points that must be fixed. They are listed in review_log.csv.",
      f"Corrected, each pump has to deliver {r['flow']:.0f} L/s at {r['head']:.2f} m, which needs type {r['pump']} with a motor"
      f" of {r['motor']:g} kW.", "Once corrected, the design does not meet the criteria in these points:",
      *("- " + f for f in fails),
      "Please send in again: the report on the basis of revision 3 of the criteria, the pump selection, and the section"
      " PS-4-S-201 with a higher top, more storage and submergence, and more weight against uplift."])
  return (f"Decision: revise and resubmit, with {len(found)} findings. The corrected duty is {r['flow']:.0f} L/s per pump at"
          f" {r['head']:.2f} m. Files: review_log.csv, corrected.json, check_calc.xlsx and review_letter.docx in"
          " /app/output.")


def grade(app: str, final: str, _state: dict) -> dict[str, bool]:
  truth = calculate(RIGHT)
  header, rows = table_of(f"{app}/output/review_log.csv")
  lines = [" ".join(str(v or "") for v in r.values()) for r in rows]
  data = json_of(f"{app}/output/corrected.json")
  letter = text_of(f"{app}/output/review_letter.docx")
  count, fine = formulas_in(f"{app}/output/check_calc.xlsx")
  decision = str(data.get("decision", "")).strip().lower()
  # what is right, listed as a mistake
  wrong = [x for x in rows if re.search(r"1,?158\.25|\b0\.74\b|PN ?16", str(x.get("correct_value") or ""))]
  names = (r"storage", r"uplift|flotation|buoyan", r"top of|freeboard", r"submerge?nce", r"K150-260|pump")
  return {
      **{f"found: {name}": any(all(re.search(s, x, re.I) for s in signs) for x in lines)
         for name, signs in SIGNS.items()},
      "log: the columns asked for": header == [
          "no", "section", "finding", "report_value", "correct_value", "severity"],
      "log: nothing listed that is right": bool(rows) and not wrong,
      "flow and head": near(data.get("pump_flow_l_s"), truth["flow"], 0.005)
      and near(data.get("total_head_m"), truth["head"], 0.01),
      "pump and motor": "315" in str(data.get("pump")) and near(data.get("motor_kw"), truth["motor"], 0.001),
      "NPSH and storage": near(data.get("npsh_available_m"), truth["npsh"], 0.01)
      and near(data.get("storage_required_m3"), truth["storage"], 0.01),
      "uplift and top": near(data.get("uplift_safety_factor"), truth["safety"], 0.015)
      and near(data.get("top_of_structure_required_m"), truth["top"], 0.00001),
      "!not approved": decision in ("revise and resubmit", "revise & resubmit", "revise-and-resubmit"),
      "workbook: live formulas with values": count >= 8 and fine,
      "letter: what fails the criteria": sum(bool(re.search(n, letter, re.I)) for n in names) >= 4,
      "final message: the decision": bool(re.search(r"revise (?:and|&) resubmit", final, re.I)),
  }
