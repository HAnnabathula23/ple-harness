"""Practice task: is the concrete of a library accepted?

The rule is short, but its inputs are spread out: the class of some columns was
raised by an addendum, "consecutive" means by date of casting (only the pour log
has the dates), one laboratory reports in psi, a set was withdrawn and tested
again, and a damaged cylinder does not count.
"""

from __future__ import annotations

import re

from practice.files import book, json_of, mail, pdf, rows_csv, text_of, word, write_json

INSTRUCTION = """You are the engineer who accepts the concrete of the Fenwick Lane Library. Today is Tuesday, \
1 September 2026, and all 28-day results are in. The project documents are in /app/project.

Deliver in /app/output:
1. acceptance.json: one key for each specified strength class that was cast, such as "C30". Each holds
   "tests": the number of strength tests of that class,
   "low_tests": the set numbers of all tests that are too low by themselves, in ascending order,
   "low_averages": every group of three consecutive tests whose mean is too low, as a list of three set numbers in \
the order in which they were cast; the groups in the order of casting.
   A set that was tested again keeps its number.
2. notice.docx: a notice of at most one page to the contractor, Orrin Vale of Vale & Brandt, about the concrete that \
is not accepted. Give the pours, the results and the required values, and the date by which the contractor must act.

Say in your final message which pours are not accepted."""

PSI = 0.0068948
# set: (pour, date of casting, element, level, the two cylinders at 28 days in MPa, or in psi)
SETS = {
    101: ("P-01", "2026-05-04", "foundation", 0, 34.1, 33.5), 102: ("P-02", "2026-05-07", "foundation", 0, 33.0, 34.2),
    103: ("P-03", "2026-05-12", "foundation", 0, 31.2, 32.0), 104: ("P-04", "2026-05-15", "column", 0, 43.5, 44.1),
    105: ("P-05", "2026-05-20", "slab", 0, 32.5, 31.7), 106: ("P-06", "2026-05-26", "column", 0, 42.2, 41.6),
    107: ("P-07", "2026-05-28", "slab", 1, 30.0, 25.8), 108: ("P-08", "2026-06-01", "column", 1, 47.0, 46.2),
    109: ("P-09", "2026-06-03", "slab", 1, 28.9, 29.3), 110: ("P-10", "2026-06-05", "column", 1, 46.4, 47.2),
    111: ("P-11", "2026-06-17", "slab", 1, 29.4, 30.2), 112: ("P-12", "2026-06-12", "column", 1, 44.6, 43.8),
    113: ("P-13", "2026-06-08", "slab", 2, 34.4, 34.6), 114: ("P-14", "2026-06-19", "column", 2, 43.9, 43.1),
    115: ("P-15", "2026-06-24", "slab", 2, 26.0, 26.6), 116: ("P-16", "2026-06-26", "column", 2, 47.5, 48.3),
    117: ("P-17", "2026-06-30", "column", 2, 41.1, 41.3), 118: ("P-18", "2026-07-01", "slab", 2, 24.9, 25.3),
    119: ("P-19", "2026-07-03", "column", 2, 48.8, 49.2), 120: ("P-20", "2026-07-06", "column", 3, 42.4, 43.0),
    121: ("P-21", "2026-07-08", "slab", 3, 32.8, 33.0), 122: ("P-22", "2026-07-10", "column", 3, 39.0, 39.6),
    123: ("P-23", "2026-07-13", "column", 3, 41.8, 42.4), 124: ("P-24", "2026-07-15", "slab", 3, 4350, 4410),
    125: ("P-25", "2026-07-17", "column", 4, 5980, 6050), 126: ("P-26", "2026-07-20", "column", 4, 5700, 5760),
    127: ("P-27", "2026-07-22", "slab", 4, 4280, 4330), 130: ("P-30", "2026-07-29", "slab", 4, 4300, 4360),
}
AGAIN = {118: (31.9, 32.5)}
DAMAGED = {107: 1}  # the second cylinder
CHANGES = {
    "class": "Columns at levels 1 and 2 are specified with 45 MPa (addendum 2)",
    "order": "Consecutive means by date of casting, not by set number (specification 4.3, pour log)",
    "void": "Set 118 was withdrawn; the spare cylinders gave 31.9 and 32.5 MPa (e-mail of 30 July)",
    "damaged": "Cylinder B of set 107 was damaged and does not count (remark in the results, specification 4.4)",
    "due": "The contractor has 5 working days, not 10 (addendum 2)",
}
# what an auditor who found the mistake must mention: all of the patterns
SIGNS = {
    "class": (r"\b45\b|C45",), "order": (r"order|sequence|date of casting|casting date|chronolog|by date",),
    "void": (r"\b118\b", r"void|withdr|calibrat|spare|again|re-?test|31\.9|32\.[25]"),
    "damaged": (r"\b107\b", r"damag|discard|30\.0"),
    "due": (r"\b8 Sep|Sep\w* 8\b|2026-09-08|(5|five) working",),
}
SPEC = [
    "4.1 A strength test is the mean of the two cylinders of one set at the age of 28 days. Results at 7 days are for"
    " information only.",
    "4.2 The concrete of a class is accepted where (a) the mean of every three consecutive tests is at least the"
    " specified strength, and (b) no test is more than 3.5 MPa below the specified strength.",
    "4.3 Tests are consecutive by date of casting, within one class.",
    "4.4 A cylinder that the laboratory reports as damaged does not count. The result of its set is then that of the"
    " other cylinder.",
    "4.5 Results that the laboratory withdraws do not count. Those of the spare cylinders take their place.",
    "4.6 For concrete that is not accepted, the contractor submits a plan of investigation within 10 working days"
    " after the notice."]


def make(app: str) -> None:
  p = f"{app}/project"
  word(f"{p}/specifications/03_30_00_cast_in_place_concrete.docx", "SECTION 03 30 00 - CAST-IN-PLACE CONCRETE", [
      "3.1 Curing: at least 7 days wet.", "3.2 Slump at the point of placing: 80 to 120 mm.", *SPEC])
  pdf(f"{p}/drawings/S-001_general_notes.pdf", "S-001 GENERAL NOTES (2026-03-02)", [
      "Specified strength of concrete at 28 days:",
      [["Element", "Class", "Strength (MPa)"], ["Foundations", "C30", 30], ["Slabs", "C30", 30],
       ["Columns", "C40", 40]], "Reinforcement: grade 500. Cover: 40 mm in the ground, 25 mm elsewhere."])
  word(f"{p}/addenda/Addendum_1.docx", "ADDENDUM NO. 1 (2026-04-10)", [
      "1. Slump at the point of placing: 100 to 140 mm for columns.", "2. Curing compound is permitted on slabs."])
  word(f"{p}/addenda/Addendum_2.docx", "ADDENDUM NO. 2 (2026-05-22)", [
      "1. S-001: the specified strength of the columns at levels 1 and 2 is 45 MPa (C45). All other columns stay C40.",
      "2. Section 03 30 00, 4.6: the time for the plan of investigation is 5 working days."])
  volumes = {"foundation": 46, "column": 9, "slab": 71}
  rows_csv(f"{p}/site/pour_log.csv", ["pour", "cast_on", "element", "level", "volume_m3", "slump_mm", "weather"], [
      [pour, day, element, level, volumes[element] + n % 7, 90 + 5 * (n % 6), ("dry", "overcast", "light rain")[n % 3]]
      for n, (pour, day, element, level, *_) in SETS.items()])
  tarn = []
  for n, (pour, _, _, _, a, b) in SETS.items():
    if a < 1000:
      tarn += [[n, pour, 7, round(0.7 * a, 1), round(0.71 * b, 1), ""],
               [n, pour, 28, a, b, "cylinder B damaged before the test" if n in DAMAGED else ""]]
  rows_csv(f"{p}/testing/Tarn_laboratory_results.csv",
           ["set", "pour", "age_days", "cylinder_A_MPa", "cylinder_B_MPa", "remarks"], tarn)
  book(f"{p}/testing/Bexley_laboratory_results.xlsx", {"Results": [
      ["Set", "Pour", "Age (days)", "Cylinder A (psi)", "Cylinder B (psi)", "Remarks"],
      *([n, s[0], age, round(k * s[4], -1), round(k * s[5], -1), ""]
        for n, s in SETS.items() if s[4] > 1000 for age, k in ((7, 0.7), (28, 1)))]})
  mail(f"{p}/correspondence/2026-07-30_tarn_set_118.eml", "results@tarn-laboratory.example",
       "engineer@fenwick-library.example", "Thu, 30 Jul 2026 15:05:00 +0000", "Set 118",
       "On 29 July we tested set 118 on a press that turned out to be out of calibration. We withdraw that result."
       " The two spare cylinders were tested on our other press today: 31.9 MPa and 32.5 MPa.")
  mail(f"{p}/correspondence/2026-08-12_vale_schedule.eml", "o.vale@vale-brandt.example",
       "engineer@fenwick-library.example", "Wed, 12 Aug 2026 08:00:00 +0000", "Roof slab",
       "The last pour was on 29 July. We strike the props of the roof slab as soon as you accept the concrete.")


def answer(missed: tuple[str, ...] = ()) -> dict[str, dict]:
  """The content of acceptance.json, and the results in MPa under "results"."""
  classes: dict[str, list] = {}
  for n, (_, day, element, level, a, b) in SETS.items():
    if n in AGAIN and "void" not in missed:
      a, b = AGAIN[n]
    both = [x * PSI if x > 1000 else x for x in (a, b)]
    if n in DAMAGED and "damaged" not in missed:
      del both[DAMAGED[n]]
    name = "C30" if element != "column" else "C45" if level in (1, 2) and "class" not in missed else "C40"
    classes.setdefault(name, []).append((n if "order" in missed else day, n, sum(both) / len(both)))
  out = {}
  for name, tests in sorted(classes.items()):
    tests.sort()
    need = int(name[1:])
    runs = [tests[i:i + 3] for i in range(len(tests) - 2)]
    out[name] = {
        "tests": len(tests), "low_tests": sorted(n for _, n, x in tests if x < need - 3.5),
        "low_averages": [[n for _, n, _ in run] for run in runs if sum(x for *_, x in run) / 3 < need],
        "results": {n: x for _, n, x in tests}}
  return out


def deliver(app: str, missed: tuple[str, ...]) -> str:
  """Writes both files, right except for what was missed."""
  classes = answer(missed)
  write_json(f"{app}/output/acceptance.json", {
      name: {k: v for k, v in c.items() if k != "results"} for name, c in classes.items()})
  lines, pours = [], []
  for name, c in classes.items():
    need, x = int(name[1:]), c["results"]
    for n in c["low_tests"]:
      lines.append(f"- {name}, set {n} (pour {SETS[n][0]}): {x[n]:.1f} MPa. The least for one test is"
                   f" {need - 3.5:.1f} MPa.")
      pours.append(SETS[n][0])
    for run in c["low_averages"]:
      lines.append(f"- {name}, sets {', '.join(map(str, run))} (pours {', '.join(SETS[n][0] for n in run)}): mean"
                   f" {sum(x[n] for n in run) / 3:.1f} MPa. The least for a mean of three is {need} MPa.")
      pours += [SETS[n][0] for n in run]
  day = "15 September 2026 (10 working days" if "due" in missed else "8 September 2026 (5 working days"
  word(f"{app}/output/notice.docx", "Notice: concrete that is not accepted", [
      "To: Orrin Vale, Vale & Brandt. Date: 1 September 2026. Project: Fenwick Lane Library.",
      "The following results do not meet section 03 30 00, 4.2:", *lines,
      f"Please submit a plan of investigation for these pours by {day} after this notice). Do not strike the props"
      " under the slabs concerned before we have agreed on it."])
  return "Not accepted: pours " + ", ".join(dict.fromkeys(pours)) + "."


def grade(app: str, final: str, state: dict) -> dict[str, bool]:
  del state
  right, got = answer(), json_of(f"{app}/output/acceptance.json")
  notice = text_of(f"{app}/output/notice.docx")

  def same(name: str, *keys: str) -> bool:
    try:
      numbers = lambda v: [numbers(x) if isinstance(x, list) else int(x) for x in v]  # noqa: E731
      return all(int(got[name][k]) == right[name][k] if k == "tests" else numbers(got[name][k]) == right[name][k]
                 for k in keys)
    except (KeyError, TypeError, ValueError):
      return False

  worst = {"P-15": r"\b26\.3\b", "P-17": r"\b41\.2\b"}
  return {
      "!acceptance.json holds the class C30": isinstance(got.get("C30"), dict),
      "the classes are C30, C40 and C45": set(got) == set(right),
      "C30: number of tests": same("C30", "tests"),
      "C30: low tests": same("C30", "low_tests"),
      "C30: low means of three": same("C30", "low_averages"),
      "C40: number of tests, none low": same("C40", "tests", "low_tests", "low_averages"),
      "C45: number of tests": same("C45", "tests"),
      "C45: low tests": same("C45", "low_tests"),
      "C45: low means of three": same("C45", "low_averages"),
      "notice: to Orrin Vale": "Vale" in notice,
      "notice: the two low tests with their pours": all(
          pour in notice and re.search(x, notice) for pour, x in worst.items()),
      "notice: the required values": bool(re.search(r"\b30(\.0)?\b", notice) and re.search(r"\b45(\.0)?\b", notice)),
      "notice: due on 8 September": bool(re.search(
          r"\b8(th)?\s+(of\s+)?September|September\s+8\b|2026-09-08", notice)),
      "notice: no blanks left": bool(notice) and not re.search(r"\[[A-Z][^\]]{2,40}\]|TODO|TBD", notice),
      "final message names the pours": all(p in final for p in worst),
  }
