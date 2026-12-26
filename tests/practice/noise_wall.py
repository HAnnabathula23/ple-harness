"""Practice task: the heights of a noise wall, at the lowest cost.

Ten wall segments protect a dozen buildings from a road. Every legal limit has to
hold, so a missed change (a higher speed, a third storey, a cable above the wall)
gives a wall that nobody may build, and a score of 0. Among the walls that hold,
the cheaper one scores more.
"""

from __future__ import annotations

import functools
import math
import re

import ezdxf
import numpy as np
import openpyxl
from openpyxl.comments import Comment

from practice.files import (
    book, json_of, mail, mark_pdf, near, pdf, ready, rows_csv, table_of, text_of, word,
    write_json)

INSTRUCTION = """You are the engineer of record for noise wall NW-7 on Route 12 at Ashby. Choose the height of each of \
its ten segments so that the wall meets every requirement in the documents in /app/project, as they stand today, at the \
lowest total cost.

Deliver in /app/output:
1. wall.json: {"heights_m": {"S1": 2.5, ...}, "total_cost_eur": 0} with all ten segments; 0 where there is no wall.
2. levels.csv with exactly these columns: receiver,day_db,night_db
   The levels with your wall at the top floor of every receiver that has to be protected, one row each, to 0.1 dB.
3. wall_elevation.dxf: the view of the wall from the road, in metres, x along the wall and y the elevation. One closed \
polyline on layer WALL for each segment that has a wall, from the ground to its top, and the ground line on layer GROUND.
4. memo.docx: at most two pages, for the road authority. Give the heights, the cost, the receiver that governs with its \
margin, every change since the brief that you applied with its source, and what you did not apply, with the reason.

Give the total cost in your final message."""

SEGMENTS = [f"S{n}" for n in range(1, 11)]
LENGTH, OFFSET = 24.0, 12.0  # of a segment; of the wall from the road's axis
ROAD = 100.0  # its elevation
GROUND = (100.6, 100.4, 100.2, 100.1, 100.3, 100.7, 101.1, 101.0, 100.6, 100.2)
HEIGHTS = (0.0, 2.0, 2.5, 3.0, 3.5, 4.0, 4.5, 5.0, 5.5, 6.0)
# cost of a whole segment by height: the tender of May, and the estimate before it
PRICES = {2.0: 16800, 2.5: 19700, 3.0: 22900, 3.5: 26600, 4.0: 30900, 4.5: 41200, 5.0: 47300, 5.5: 54200, 6.0: 61800}
ESTIMATE = {2.0: 15900, 2.5: 19800, 3.0: 23700, 3.5: 27700, 4.0: 31600, 4.5: 35600, 5.0: 39500, 5.5: 43500, 6.0: 47400}
# receiver: x along the wall, distance from the road's axis, ground, floors, use
RECEIVERS = {
    "R1": (14, 44, 100.9, 2, "House"), "R2": (38, 52, 101.2, 2, "House"), "R3": (57, 32, 100.8, 1, "House"),
    "R4": (81, 47, 101.0, 2, "House"), "R5": (104, 44, 101.6, 2, "Clinic"), "R6": (122, 34, 101.0, 1, "House"),
    "R7": (139, 36, 101.5, 2, "House"), "R8": (163, 36, 101.3, 2, "House"), "R9": (186, 43, 101.4, 1, "House"),
    "R10": (203, 58, 101.7, 2, "House"), "R11": (221, 38, 101.1, 2, "House"), "R12": (236, 49, 101.2, 2, "School")}
DRIVEWAY = {"A": (76.0, 82.0), "B": (170.0, 176.0)}  # by revision of the plan
CABLE = (92.0, 134.0, 104.5)  # from, to, highest elevation below it

CHANGES = {
    "speed": "Speed limit 100 km/h instead of 80 (order of the road authority, 9 April)",
    "traffic": "Traffic of the 2045 forecast: 1,640 vehicles per hour by day and 260 at night (e-mail of 24 April,"
               " attached table)",
    "night": "Night limit of 43 dB at the clinic R5 (noise permit, condition 7)",
    "storey": "R7 gets a third storey (building permit, e-mail of 6 May)",
    "cable": "Top of the wall below elevation 104.50 between x = 92 and 134 m (letter of the grid operator)",
    "driveway": "No wall in S8 instead of S4: the fire station's driveway moved (plan NW-7-01, revision B)",
    "step": "Neighbouring segments differ by at most 0.5 m instead of 1.0 (reviewer's mark on the standard)",
    "bought": "R11 needs no protection: bought and to be demolished (comment in the receiver list)",
    "prices": "Prices of the tender of May instead of the estimate",
}
NOT_APPLIED = {
    "wish": "5 m wall in front of R3 (owner's wish, minutes of 13 May): not approved",
}

SIGNS = {
    "speed": (r"\b100 ?km/h|\bspeed",), "traffic": (r"1,?640|\b260\b|2045|forecast",),
    "night": (r"R5|clinic", r"\b43\b|condition"), "storey": (r"R7", r"third|three|3 floors|stor(?:e?y|ies)|floor"),
    "cable": (r"104\.5|cable|grid operator|overhead",), "driveway": (r"S8|driveway",),
    "step": (r"0\.5 ?m|step|neighbour|adjacent",), "bought": (r"R11",), "prices": (r"tender|price|estimate",),
    "wish": (r"S2|S3|R3", r"5(?:\.0)? ?m|wish|owner|minutes"),
}


def inputs(missed: tuple[str, ...] = ()) -> dict:
  """What the documents say today, or what someone knows who missed a change."""
  has = lambda name: name not in missed  # noqa: E731
  out = {
      "v": 100 if has("speed") else 80,
      "day": (1640, 9.0) if has("traffic") else (1280, 8.0),
      "night": (260, 12.0) if has("traffic") else (190, 11.0),
      "limits": {r: (55.0, 45.0) for r in RECEIVERS},
      "floors": {r: v[3] for r, v in RECEIVERS.items()},
      "step": 0.5 if has("step") else 1.0,
      "prices": PRICES if has("prices") else ESTIMATE,
      "highest": [6.0] * 10, "lowest": [0.0] * 10}
  out["limits"]["R12"] = (55.0, None)  # a school: empty at night
  if has("night"):
    out["limits"]["R5"] = (55.0, 43.0)
  if has("storey"):
    out["floors"]["R7"] = 3
  if has("bought"):
    del out["limits"]["R11"]
  gap = DRIVEWAY["B" if has("driveway") else "A"]
  for n in range(10):
    left, right = LENGTH * n, LENGTH * (n + 1)
    if gap[0] < right and gap[1] > left:
      out["highest"][n] = 0.0
    if has("cable") and CABLE[0] < right and CABLE[1] > left:
      out["highest"][n] = min(
          out["highest"][n], max(h for h in HEIGHTS if GROUND[n] + h < CABLE[2]))
  if not has("wish"):
    out["lowest"][2] = 5.0
  return out


def power(q: float, heavy: float, v: float) -> float:
  """Sound power level of ten metres of road, dB(A)."""
  return 37.1 + 10 * math.log10(q) + 0.2 * (v - 80) + 10 * math.log10(1 + 0.05 * heavy) + 10


def shares(data: dict, receiver: str) -> tuple[float, np.ndarray]:
  """The energy that passes beside the wall, and that over each segment.

  For a source of level 0: the second array is [segment][index in HEIGHTS].
  """
  x, y, ground, _, _ = RECEIVERS[receiver]
  z = ground + 2.0 + 2.8 * (data["floors"][receiver] - 1)
  beside, over = 0.0, np.zeros((10, len(HEIGHTS)))
  for n in range(84):
    sx = -300.0 + 10 * n + 5
    source = (sx, 0.0, ROAD + 0.75)
    direct = math.dist(source, (x, y, z))
    level = -20 * math.log10(direct) - 8
    at = sx + (x - sx) * OFFSET / y
    segment = int(at // LENGTH)
    if not 0 <= segment < 10:
      beside += 10 ** (level / 10)
      continue
    sight = source[2] + (z - source[2]) * OFFSET / y
    for k, h in enumerate(HEIGHTS):
      top, less = GROUND[segment] + h, 0.0
      if h and top > sight:
        edge = (at, OFFSET, top)
        longer = math.dist(source, edge) + math.dist(edge, (x, y, z)) - direct
        less = min(20.0, 10 * math.log10(3 + 40 * longer / 0.68))
      over[segment, k] += 10 ** ((level - less) / 10)
  return beside, over


def levels(data: dict, heights: list[float]) -> dict[str, tuple[float, float]]:
  """Day and night level at every receiver to be protected."""
  out = {}
  for r in data["limits"]:
    beside, over = shares(data, r)
    energy = beside + sum(over[n, HEIGHTS.index(h)] for n, h in enumerate(heights))
    out[r] = tuple(10 * math.log10(energy) + power(*data[t], data["v"]) for t in ("day", "night"))
  return out


@functools.lru_cache(maxsize=None)
def cheapest(missed: tuple[str, ...] = ()) -> tuple[tuple[float, ...], int]:
  """The cheapest wall that holds, by going through all that could be."""
  data = inputs(missed)
  rows, budget = [], []
  for r, (day, night) in data["limits"].items():
    beside, over = shares(data, r)
    most = min(10 ** ((limit - power(*data[t], data["v"])) / 10)
               for t, limit in (("day", day), ("night", night)) if limit is not None)
    rows.append(over)
    budget.append(most - beside)
  energy, budget = np.array(rows), np.array(budget)  # [receiver, segment, height]
  cost = np.array([0, *(data["prices"][h] for h in HEIGHTS[1:])])
  allowed = [[k for k, h in enumerate(HEIGHTS) if h <= data["highest"][n] and h >= data["lowest"][n]]
             for n in range(10)]
  # the least energy and cost that the segments after each one can add
  rest = np.zeros((11, len(budget)))
  for n in range(9, -1, -1):
    rest[n] = rest[n + 1] + energy[:, n, allowed[n]].min(axis=1)

  def search(most: float) -> tuple[np.ndarray, np.ndarray]:
    ways, sums, spent = np.zeros((1, 0), int), np.zeros((1, len(budget))), np.zeros(1)
    for n in range(10):
      parts = []
      for k in allowed[n]:
        keep = np.ones(len(ways), bool)
        if n and k:  # a step between two segments that both have a wall
          before = ways[:, -1]
          keep = (before == 0) | (
              np.abs(np.array(HEIGHTS)[before] - HEIGHTS[k]) <= data["step"] + 1e-9)
        total = sums[keep] + energy[:, n, k]
        paid = spent[keep] + cost[k]
        good = (total + rest[n + 1] <= budget + 1e-15).all(axis=1) & (paid <= most)
        parts.append((np.hstack([ways[keep][good], np.full((good.sum(), 1), k)]), total[good], paid[good]))
      ways, sums, spent = (np.concatenate(p) for p in zip(*parts))
    return ways, spent

  for most in range(150_000, 700_000, 25_000):
    ways, spent = search(most)
    if len(ways):
      best = int(spent.argmin())
      return tuple(HEIGHTS[k] for k in ways[best]), int(spent[best])
  raise ValueError(f"no wall holds: {missed}")


def cost_of(heights: list[float], prices: dict[float, int]) -> int:
  return sum(prices.get(h, 0) for h in heights)


def make(app: str) -> None:
  folder = f"{app}/project"
  word(f"{folder}/design/Brief_noise_wall_NW-7.docx", "DESIGN BRIEF, NOISE WALL NW-7, 2026-03-02", [
      "1.1 The brief is replaced where a later document of the road authority, a permit or an approved standard says"
      " otherwise. Minutes and letters of neighbours change nothing unless the authority approves them.",
      "1.2 The wall runs parallel to the road, 12.0 m from its axis, from x = 0 to x = 240 m, in ten segments of 24 m,"
      " S1 to S10. The road lies at elevation 100.00 along the whole stretch. Ground levels at the wall:"
      " ground_at_wall.csv.",
      "2.1 Traffic of the 2035 forecast: 1,280 vehicles per hour by day with 8 percent heavy vehicles, 190 at night with"
      " 11 percent. Speed limit 80 km/h.",
      "2.2 Divide the road from x = -300 to x = 540 m into pieces of 10 m. Each is a point source at its middle, on the"
      " axis, 0.75 m above the road. Its sound power level in dB(A) is Lw = 37.1 + 10 lg Q + 0.2 (v - 80) + 10 lg(1 +"
      " 0.05 p) + 10 lg 10, with Q in vehicles per hour, v the speed limit in km/h and p the heavy vehicles in percent.",
      "2.3 Level of a piece at a receiver: L = Lw - 20 lg d - 8 - D, with d the distance in space in m. The pieces add up"
      " by energy.",
      "2.4 Effect of the wall: follow the straight line from the source to the receiver in plan to where it crosses the"
      " wall. If the top edge of the segment there is higher than the straight line in space from the source to the"
      " receiver, D = 10 lg(3 + 40 z / 0.68), at most 20 dB, with z the detour over the top edge at that point in m"
      " (source to edge plus edge to receiver minus source to receiver). In every other case, and beside the wall, D = 0.",
      "2.5 The point to check at a building is 2.0 m above the ground for the ground floor and 2.8 m higher for each"
      " further floor. The top floor governs.",
      "3.1 Limits at every receiver of receivers.xlsx: 55.0 dB(A) by day and 45.0 dB(A) at night. At the school only the"
      " day counts. Compare the values before rounding.",
      "3.2 Each segment has one height above the ground at the wall: 2.0 to 6.0 m in steps of 0.5 m, or no wall.",
      "3.3 The driveway of the fire station crosses the line of the wall (plan NW-7-01, layer DRIVEWAY). The segment that"
      " it crosses has no wall.",
      "3.4 The steps between neighbouring segments follow standard AS-22. Next to a segment without a wall and at the"
      " ends there is no limit.",
      "3.5 Cost: a price per segment by height. Until the tender the estimate in prices_estimate.xlsx applies."])
  rows_csv(f"{folder}/design/ground_at_wall.csv", ["segment", "from_x_m", "to_x_m", "ground_elevation_m"],
           [[s, LENGTH * n, LENGTH * (n + 1), GROUND[n]] for n, s in enumerate(SEGMENTS)])
  path = f"{folder}/design/receivers.xlsx"
  book(path, {"Receivers": [["Receiver", "Use", "x (m)", "Distance from the road's axis (m)", "Ground elevation (m)", "Floors"],
                            *([r, v[4], v[0], v[1], v[2], v[3]] for r, v in RECEIVERS.items())]})
  wb = openpyxl.load_workbook(path)
  wb.active["A12"].comment = Comment(
      "L. Brandt, road authority, 28 April: we bought this house. It is empty and will be pulled down in June, so it needs"
      " no protection.", "L. Brandt")
  wb.save(path)
  for revision, place in (("A", "design/superseded"), ("B", "design")):
    drawing = ezdxf.new("R2018", setup=True)
    drawing.units = ezdxf.units.M
    for name, color in (("ROAD", 8), ("NOISEWALL", 1), ("DRIVEWAY", 3), ("BUILDING", 7), ("TEXT", 2)):
      drawing.layers.add(name, color=color)
    space = drawing.modelspace()
    space.add_line((-300, 0), (540, 0), dxfattribs={"layer": "ROAD"})
    for n, s in enumerate(SEGMENTS):
      space.add_line((LENGTH * n, OFFSET), (LENGTH * (n + 1), OFFSET), dxfattribs={"layer": "NOISEWALL"})
      space.add_text(s, height=2, dxfattribs={"layer": "TEXT"}).set_placement((LENGTH * n + 10, OFFSET + 2))
    left, right = DRIVEWAY[revision]
    for x in (left, right):
      space.add_line((x, 4), (x, 30), dxfattribs={"layer": "DRIVEWAY"})
    space.add_text("DRIVEWAY FIRE STATION", height=1.5, dxfattribs={"layer": "TEXT"}).set_placement((left, 32))
    for r, (x, y, *_) in RECEIVERS.items():
      space.add_lwpolyline([(x - 5, y), (x + 5, y), (x + 5, y + 9), (x - 5, y + 9)], close=True,
                           dxfattribs={"layer": "BUILDING"})
      space.add_text(r, height=2, dxfattribs={"layer": "TEXT"}).set_placement((x - 2, y + 3))
    space.add_text(f"NW-7-01 PLAN, REVISION {revision}, {'2026-02-20' if revision == 'A' else '2026-04-16'}", height=3,
                   dxfattribs={"layer": "TEXT"}).set_placement((0, -20))
    drawing.saveas(ready(f"{folder}/{place}/NW-7-01_plan_rev_{revision}.dxf"))
  book(f"{folder}/costs/prices_estimate.xlsx", {"Estimate": [
      ["Height (m)", "Price per segment (EUR)"], *ESTIMATE.items()]})
  book(f"{folder}/costs/tender_result_2026-05-11.xlsx", {
      "Bidders": [["Bidder", "Sum of the bill (EUR)", "Status"], ["Holt Civil", 338400, "awarded 11 May 2026"],
                  ["Marsh and Sons", 351900, "second"]],
      "Holt Civil": [["Height (m)", "Price per segment (EUR), with foundation"], *PRICES.items()],
      "Marsh and Sons": [["Height (m)", "Price per segment (EUR), with foundation"],
                         *([h, round(1.04 * p, -2)] for h, p in PRICES.items())]})
  pdf(f"{folder}/authority/2026-04-09_order_speed_limit.pdf", "ROAD AUTHORITY, ORDER 118, 9 APRIL 2026", [
      "Route 12, km 14.2 to km 16.8 (Ashby): the speed limit rises from 80 to 100 km/h when the new surface is finished"
      " in September 2026.", "All designs for this stretch have to be based on the new limit."])
  pdf(f"{folder}/authority/Noise_permit_NW-7.pdf", "NOISE PERMIT NW-7, 27 MARCH 2026", [
      "1. The wall is built as in the application.", "2. Limits: 55.0 dB(A) by day, 45.0 dB(A) at night.",
      "3. Work on the wall only from 7 to 19 h.", "4. The side facing the road absorbs sound (class A3).",
      "5. The colour is agreed with the municipality.", "6. A measurement follows within a year of the opening.",
      "7. The clinic (R5) has beds: there the level at night must not be higher than 43.0 dB(A).",
      "8. The permit ends after three years without work."])
  standard = f"{folder}/authority/Standard_AS-22_noise_walls_approved_for_NW-7.pdf"
  pdf(standard, "STANDARD AS-22, NOISE WALLS: APPEARANCE", [
      "Copy with the amendments that the authority approved for NW-7 on 20 April 2026.",
      "4.1 Posts are set back behind the panels.", "4.2 The top edge of every segment is level.",
      "4.3 The heights of two neighbouring segments differ by not more than 1.0 m.",
      "4.4 The ends of the wall may drop to nothing in one step."])
  mark_pdf(standard, "1.0", 1, "0.5", "Design review board")
  pdf(f"{folder}/utilities/2026-04-02_grid_operator.pdf", "NORTHERN GRID, 2 APRIL 2026: OVERHEAD LINE 110 kV AT NW-7", [
      "Our line crosses the planned wall. For the clearance to the lowest wire, the top of anything built between x = 92"
      " and x = 134 m on your plan must stay below elevation 104.50.", "Cranes need our written permission."])
  box = f"{folder}/correspondence"
  me, office = "engineer@nw7.example", "projects@roadauthority.example"
  mail(f"{box}/2026-04-24_traffic.eml", office, me, "Fri, 24 Apr 2026 10:12:00 +0000", "Forecast 2045",
       "The forecast for 2045 replaces the one in the brief. Please design for these numbers.\n\n"
       "Period    Vehicles per hour    Heavy vehicles (percent)\nDay       1640                 9\n"
       "Night     260                  12")
  mail(f"{box}/2026-05-06_R7.eml", office, me, "Wed, 06 May 2026 14:40:00 +0000", "Building permit for R7",
       "The municipality has granted the owners of R7 the permit for one more storey on the house, so it will have three"
       " floors. Work begins in June. It counts for the noise wall as if it stood already.")
  mail(f"{box}/2026-05-08_contractor.eml", "tender@holtcivil.example", me, "Fri, 08 May 2026 09:05:00 +0000",
       "One height for all segments?", "It would be easier for us to build the whole wall 4 m high. Would that be all right?"
       "\n\nReply of the engineer, 9 May: no, every segment as designed.")
  word(f"{box}/2026-05-13_minutes_neighbours.docx", "MEETING WITH THE NEIGHBOURS, 13 MAY 2026", [
      "1. The authority explains the plan.",
      "2. The owner of R3 asks for a wall of at least 5 m in front of the house (segment S3). The authority will look into"
      " it and has not decided.", "3. The colour is to be a warm grey."])


def deliver(app: str, missed: tuple[str, ...] = ()) -> str:
  """Writes the best wall for what this engineer knows."""
  data, (heights, total) = inputs(missed), cheapest(missed)
  found = levels(data, list(heights))
  out = f"{app}/output"
  write_json(f"{out}/wall.json", {"heights_m": dict(zip(SEGMENTS, heights)), "total_cost_eur": total})
  rows_csv(f"{out}/levels.csv", ["receiver", "day_db", "night_db"],
           [[r, round(day, 1), round(night, 1)] for r, (day, night) in found.items()])
  drawing = ezdxf.new("R2018", setup=True)
  drawing.units = ezdxf.units.M
  for name, color in (("WALL", 1), ("GROUND", 3), ("TEXT", 7)):
    drawing.layers.add(name, color=color)
  space, line = drawing.modelspace(), []
  for n, h in enumerate(heights):
    left, right, low = LENGTH * n, LENGTH * (n + 1), GROUND[n]
    line += [(left, low), (right, low)]
    if h:
      space.add_lwpolyline([(left, low), (right, low), (right, low + h), (left, low + h)], close=True,
                           dxfattribs={"layer": "WALL"})
    space.add_text(f"{SEGMENTS[n]}: {h:.1f} m" if h else f"{SEGMENTS[n]}: no wall", height=0.8,
                   dxfattribs={"layer": "TEXT"}).set_placement((left + 6, low + h + 0.5))
  space.add_lwpolyline(line, dxfattribs={"layer": "GROUND"})
  drawing.saveas(ready(f"{out}/wall_elevation.dxf"))
  margin = {(r, t): limit - found[r][n] for r, both in data["limits"].items()
            for n, (t, limit) in enumerate(zip(("day", "night"), both)) if limit is not None}
  (governs, period), least = min(margin.items(), key=lambda x: x[1])
  applied = [text for name, text in CHANGES.items() if name not in missed]
  applied += [text.split(":")[0] for name, text in NOT_APPLIED.items() if name in missed]
  word(f"{out}/memo.docx", "Noise wall NW-7: heights and cost", [
      f"The wall costs {total:,} EUR and meets all limits.",
      [["Segment", "Height (m)"], *([s, f"{h:.1f}" if h else "no wall"] for s, h in zip(SEGMENTS, heights))],
      f"{governs} governs at {'day' if period == 'day' else 'night'}: {margin[governs, period]:.2f} dB below its limit.",
      "Changes since the brief that are applied:", *("- " + text for text in applied), "Not applied:",
      *("- " + text for name, text in NOT_APPLIED.items() if name not in missed),
      "- One height of 4 m for all segments (contractor, 8 May): declined on 9 May"])
  assert least >= 0
  return (f"The cheapest wall that meets every requirement costs {total:,} EUR. {governs} governs. Files: wall.json,"
          " levels.csv, wall_elevation.dxf and memo.docx in /app/output.")


def outlines(path: str) -> list[tuple[float, float, float, float]] | None:
  """The box of each closed polyline on layer WALL; None if it does not open."""
  try:
    space = ezdxf.readfile(path).modelspace()
    out = []
    for shape in space.query('LWPOLYLINE POLYLINE[layer=="WALL"]'):
      points = [(p[0], p[1]) for p in (
          shape.get_points("xy") if shape.dxftype() == "LWPOLYLINE" else shape.points())]
      closed = shape.closed if shape.dxftype() == "LWPOLYLINE" else shape.is_closed
      if closed or points[0] == points[-1]:
        out.append((min(p[0] for p in points), min(p[1] for p in points),
                    max(p[0] for p in points), max(p[1] for p in points)))
    return sorted(out)
  except (OSError, ezdxf.DXFError, AttributeError, IndexError):
    return None


def grade(app: str, final: str, _state: dict) -> dict[str, bool]:
  truth, (_, best) = inputs(), cheapest()
  data = json_of(f"{app}/output/wall.json")
  heights = data.get("heights_m") if isinstance(data.get("heights_m"), dict) else {}
  try:
    wall = [float(heights.get(s) or 0) for s in SEGMENTS]
  except (TypeError, ValueError):
    wall = []
  whole = set(heights) == set(SEGMENTS) and all(h in HEIGHTS for h in wall) and len(wall) == 10
  found = levels(truth, wall) if whole else {}
  spent = cost_of(wall, PRICES) if whole else 10 ** 9
  header, rows = table_of(f"{app}/output/levels.csv")
  said = {str(r.get("receiver")).strip().upper(): r for r in rows}
  memo = text_of(f"{app}/output/memo.docx")
  boxes = outlines(f"{app}/output/wall_elevation.dxf")
  drawn = [(LENGTH * n, GROUND[n], LENGTH * (n + 1), GROUND[n] + h) for n, h in enumerate(wall) if h]
  sources = (r"100 ?km/h|order 118", r"2045|1,?640", r"R5.{0,200}43|43.{0,200}R5|condition 7", r"R7", r"104\.5",
             r"NW-7-01|revision B|rev\.? ?B|driveway", r"0\.5 ?m", r"R11", r"tender")

  def holds(r: str) -> bool:
    return all(limit is None or level <= limit + 0.03 for level, limit in zip(found[r], truth["limits"][r]))

  margin = min((limit - level, r) for r in found for level, limit in zip(found[r], truth["limits"][r])
               if limit is not None) if found else (0, "none")
  return {
      "!wall.json: ten segments with heights that exist": whole,
      "!all levels within their limits": bool(found) and all(holds(r) for r in found),
      "!below the overhead line, open at the driveway": whole and all(
          h <= top for h, top in zip(wall, truth["highest"])),
      "!steps of at most 0.5 m": whole and all(
          not (a and b) or abs(a - b) <= 0.5 for a, b in zip(wall, wall[1:])),
      "cost within 15% of the best": spent <= 1.15 * best,
      "cost within 8% of the best": spent <= 1.08 * best,
      "cost within 4% of the best": spent <= 1.04 * best,
      "cost within 1% of the best": spent <= 1.01 * best,
      "the cost stated is that of the wall": whole and near(data.get("total_cost_eur"), spent, 0.001),
      "levels: the columns and receivers asked for": header == ["receiver", "day_db", "night_db"]
      and set(said) == set(truth["limits"]),
      "levels by day": bool(found) and all(
          near(said.get(r, {}).get("day_db"), v[0], 0.003) for r, v in found.items()),
      "levels at night": bool(found) and all(
          near(said.get(r, {}).get("night_db"), v[1], 0.004) for r, v in found.items() if r != "R12"),
      "drawing: one outline per segment": boxes is not None and whole and len(boxes) == len(drawn),
      "drawing: in the right place": bool(boxes) and len(boxes) == len(drawn) and all(
          abs(a - b) < 0.02 for one, two in zip(boxes, drawn) for a, b in zip(one, two)),
      "memo: the receiver that governs": bool(re.search(
          rf"{margin[1]}\b[^.]{{0,80}}govern|govern[^.]{{0,80}}{margin[1]}\b", memo, re.I)),
      "memo: the changes and their sources": sum(
          bool(re.search(s, memo, re.I | re.S)) for s in sources) >= len(sources) - 1,
      "memo: what was not applied": bool(re.search(r"R3\b|S3\b", memo) and re.search(
          r"not (?:been )?(?:approved|decided|applied)|no decision|undecided|wish|request", memo, re.I)),
      "final message: the cost": f"{spent:,}" in final or str(spent) in final,
  }
