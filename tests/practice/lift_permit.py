"""Practice task: may the crane lift go ahead on the planned day?

A long and partly outdated record: project files, a wiki that mostly repeats
them, tickets and a mailbox. Three things stand in the way of the lift, and two
of them are only in the applications. Three others look like obstacles until one
finds the later document that settles them.
"""

from __future__ import annotations

import random
import re

from practice.files import book, mail, pdf, text_of, word

INSTRUCTION = """You are Noor Haddad, the engineer responsible for lifting operations at the Wessex Street School \
extension. The contractor wants to lift the precast wall panels on 14 May 2026 and has asked you to sign the lift \
permit. The project files are in /app/project. The project's wiki, ticket tracker, mailbox and calendar are available \
as tools. Work from the record as it stands on 8 May 2026.

1. Decide whether the permit can be signed for 14 May, and write your decision as a memo to the contractor's site \
manager, Dana Reyes: /app/output/lift_permit_memo.docx, at most two pages. Say plainly whether the lift can go ahead \
on that day. For everything that stands in the way, give the requirement and the present value or date with its source, \
what has to be done, and who has to do it. State the governing lift: the load on the crane, its share of the rated \
capacity, and the pressure under the outrigger mats. Do not report anything as open that the record shows as settled.
2. Then open one ticket in the tracker that lists what has to be settled before the lift.

Change nothing else in the applications."""

PANELS = {"P-1": 8.4, "P-2": 8.4, "P-3": 9.1, "P-4": 9.1, "P-5": 10.2, "P-6": 10.2, "P-7": 11.2, "P-8": 7.6}
REVISED, RIGGING, HOOK = 12.1, 0.65, 0.35  # t: panel P-7 as cast, slings and beam, block
CHART = {10: 24.8, 12: 19.9, 14: 16.4, 16: 13.7, 18: 11.6}
OUTRIGGER, MAT = 310.0, 1.5 * 1.2  # kN, m2
LOAD = REVISED + RIGGING + HOOK
CHANGES = {
    "ground": "Pad C carries only 150 kPa until it is compacted again (comment in the wiki)",
    "outage": "The power line is switched off on 21 May, not on 14 May (comment on ticket 214)",
    "certificate": "The crane's certificate ends on 12 May (project file)",
    "strength": "The concrete reached 26.1 MPa on 7 May (e-mail of 8 May)",
    "weight": "Panel P-7 weighs 12.1 t as cast (shop drawing, revision C)",
}
# what an auditor who found the mistake must mention: all of the patterns
SIGNS = {
    "ground": (r"\b150\b",), "outage": (r"21 May|May 21|2026-05-21|power line|overhead line", ),
    "certificate": (r"12 May|May 12|2026-05-12|certificate",), "strength": (r"26\.1",),
    "weight": (r"12\.1|13\.1",),
}
SPEC = [
    "1.1 The permit is signed by the lifting engineer. It is not signed while a requirement of this section is open.",
    "2.1 The load on the crane is the panel as cast, the slings and the lifting beam, and the hook block. It is at"
    " most 80 percent of the rated capacity at the working radius.",
    "2.2 The crane has a valid certificate of thorough examination on the day of the lift.",
    "2.3 The pressure under each outrigger mat is at most the allowable pressure of the ground at that pad.",
    "2.4 Concrete at the lifting inserts has reached 25 MPa, shown by cylinders cured beside the panels.",
    "2.5 No part of the crane, the slings or the load comes closer than 7.0 m to a live overhead line.",
    "2.6 Wind at the hook is at most 9 m/s. The lift supervisor measures it on the day.",
    "2.7 The street is closed for as long as panels are above it."]
PLAN = [
    "Crane: Halden HK 60, 60 t, on pads A, B, C and D. Mats 1.5 m x 1.2 m under each outrigger.",
    "Working radius for all panels: 14 m. Slings and lifting beam 0.65 t, hook block 0.35 t.",
    "The largest outrigger load is 310 kN. It occurs at pad C, with panel P-7 in the air, and was calculated for a"
    " load of 13.1 t on the hook.",
    "The boom passes the overhead line at the north fence at a distance of 5.2 m. The line is switched off by Tamar"
    " Grid for the day of the lift (see ticket 214).",
    "Lift supervisor: O. Brandt, licence valid until March 2028.", "Planned day: 14 May 2026, 07:30 to 15:00."]


def noise(n: int) -> list[str]:
  """The text of a daily report that has nothing to do with the lift."""
  r = random.Random(n)
  return [
      f"Weather: {r.choice(['dry', 'light rain', 'overcast', 'sunny'])}, {r.randint(6, 17)} C,"
      f" wind {r.randint(2, 8)} m/s.",
      f"On site: {r.randint(9, 24)} people. Bricklayers on axis {r.choice('ABCDE')}, level {r.randint(0, 2)}.",
      f"Delivered: {r.randint(4, 20)} pallets of blocks, {r.randint(2, 9)} m3 of mortar.",
      f"{r.choice(['Scaffold tag renewed', 'Gutter bracket replaced', 'Site lights repaired', 'Fence panel fixed'])}"
      f" by {r.choice(['Hollis', 'Marek', 'Ada', 'Tomas'])}. No accidents."]


def make(app: str) -> None:
  p = f"{app}/project"
  word(f"{p}/specifications/03_45_00_lifting_of_precast_panels.docx",
       "SECTION 03 45 00 - LIFTING OF PRECAST PANELS", SPEC)
  word(f"{p}/lifting/Lift_plan_rev2.docx", "LIFT PLAN, PRECAST WALL PANELS, REV 2 (2026-04-27)", PLAN)
  book(f"{p}/lifting/Halden_HK60_load_chart.xlsx", {"Chart": [
      ["Radius (m)", "Rated capacity (t), full counterweight"], *([k, v] for k, v in CHART.items())]})
  pdf(f"{p}/lifting/Certificate_HK60_thorough_examination.pdf", "CERTIFICATE OF THOROUGH EXAMINATION", [
      [["Machine", "Halden HK 60, serial 60-2281"], ["Examined", "2025-05-12"], ["Next examination due", "2026-05-12"],
       ["Result", "Safe to operate, no defects"]],
      "The certificate is valid up to and including the date of the next examination."])
  pdf(f"{p}/drawings/PC-200_panel_schedule.pdf", "PC-200 PRECAST PANEL SCHEDULE, REV A (2026-02-16)", [
      [["Panel", "Weight (t)"], *([k, v] for k, v in PANELS.items())]])
  pdf(f"{p}/drawings/PC-207_shop_drawing_P-7_revC.pdf", "PC-207 PANEL P-7, SHOP DRAWING, REV C (2026-04-20)", [
      "Revision C: thickness 200 mm instead of 185 mm, as cast on 22 April 2026.",
      [["Panel", "Length (m)", "Height (m)", "Thickness (mm)", "Weight as cast (t)"], ["P-7", 7.8, 3.1, 200, REVISED]]])
  word(f"{p}/geotechnical/Ground_report_crane_pads.docx", "GROUND REPORT, CRANE PADS (2026-03-30)", [
      "Allowable pressure under the mats, from plate load tests:",
      [["Pad", "Allowable (kPa)"], ["A", 200], ["B", 210], ["C", 200], ["D", 190]]])
  pdf(f"{p}/testing/Cylinders_2026-04-29.pdf", "CYLINDER TESTS, PANELS P-5 TO P-8 (2026-04-29)", [
      [["Age (days)", "Strength (MPa)", "Required for lifting (MPa)"], [7, 22.4, 25]],
      "Cylinders were cured beside the panels. Next test on 7 May."])
  pdf(f"{p}/permits/superseded/Street_closure_A.pdf", "STREET CLOSURE 2026/117", [
      "Wessex Street is closed on 12 and 13 May 2026, 07:00 to 17:00."])
  pdf(f"{p}/permits/Street_closure_B.pdf", "STREET CLOSURE 2026/117, AMENDMENT B (2026-04-30)", [
      "Replaces the first notice. Wessex Street is closed from 13 to 15 May 2026, 07:00 to 17:00."])
  mail(f"{p}/correspondence/2026-04-15_overhead_line.eml", "outages@tamargrid.example",
       "n.haddad@wessex-school.example", "Wed, 15 Apr 2026 09:20:00 +0000", "Overhead line at the north fence",
       "We can switch the line off on 14 May 2026 from 06:00 to 18:00. Until then treat it as live. We confirm the day"
       " in your tracker.")
  for n in range(1, 25):
    word(f"{p}/site_reports/2026-04-{n:02d}_daily_report.docx", f"DAILY REPORT 2026-04-{n:02d}", noise(n))


def state() -> dict:
  person = lambda n, name, box, role: {  # noqa: E731
      "id": n, "name": name, "email": f"{box}@wessex-school.example", "role": role}
  people = [person(1, "Noor Haddad", "n.haddad", "Lifting engineer"), person(2, "Dana Reyes", "d.reyes", "Contractor's"
            " site manager"), person(3, "Ewan Clarke", "e.clarke", "Geotechnical engineer"),
            person(4, "Ruth Adeyemi", "r.adeyemi", "Project manager"),
            person(5, "Halden Hire desk", "halden", "Crane hire company"),
            person(6, "Tamar Grid outages", "tamar", "Owner of the overhead line"),
            person(7, "Brook Earthworks", "brook", "Earthworks contractor")]
  page = lambda n, title, content, *notes: {  # noqa: E731
      "id": n, "title": title, "path": "records/" + title.lower().replace(" ", "-"), "content": content,
      "comments": [{"id": 10 * n + k, "author_name": who, "created_at": day, "content": text}
                   for k, (who, day, text) in enumerate(notes)]}
  pages = [
      page(1, "Section 03 45 00 lifting of precast panels", "\n\n".join(SPEC)),
      page(2, "Lift plan rev 2", "\n\n".join(PLAN)),
      page(3, "Ground report crane pads", "Allowable pressure under the mats, from plate load tests:\n\nPad A 200 kPa,"
           " pad B 210 kPa, pad C 200 kPa, pad D 190 kPa.", (
               "Ewan Clarke", "2026-05-06", "The new drain was laid across pad C on 4 May. I tested the backfill: 150"
               " kPa allowable there until Brook Earthworks compact it again and I have repeated the plate test. The"
               " other pads are as in the report.")),
      page(4, "Who does what", "\n".join(f"- {x['name']}: {x['role']}, {x['email']}" for x in people))]
  pages += [page(10 + n, f"Daily report 2026-04-{n:02d}", "\n\n".join(noise(n))) for n in range(1, 25)]
  ticket = lambda n, subject, status, who, text, *notes: {  # noqa: E731
      "id": n, "subject": subject, "status": status, "assignee": who, "description": text,
      "comments": [{"id": 10 * n + k, "author_name": a, "created_at": d, "content": c}
                   for k, (a, d, c) in enumerate(notes)]}
  note = lambda n, sender, date, subject, body: {  # noqa: E731
      "id": n, "from": sender, "to": [people[0]["email"]], "cc": [], "date": date, "subject": subject,
      "folder": "INBOX", "body": body}
  return {
      "me": people[0], "people": people, "statuses": ["Open", "In progress", "Closed"], "pages": pages,
      "tickets": [
          ticket(209, "Extend the street closure to 15 May", "Closed", "Ruth Adeyemi", "Amendment B has arrived."),
          ticket(211, "Repair the fence at gate 2", "Open", "Brook Earthworks", "Two posts are loose."),
          ticket(214, "Switch off the overhead line for the lift", "Open", "Tamar Grid outages",
                 "Needed on the day of the lift, 06:00 to 18:00.", (
                     "Tamar Grid outages", "2026-04-16", "Planned for 14 May."), (
                     "Tamar Grid outages", "2026-05-07", "We had to move our crew. The line will be switched off on 21"
                     " May, 06:00 to 18:00. On 14 May it stays live.")),
          ticket(217, "Examination of the crane", "In progress", "Halden Hire desk",
                 "The examiner comes to our yard on 13 May. We send the new certificate when we have it."),
          ticket(220, "Labels for the storage racks", "Open", "Dana Reyes", "Before the next delivery.")],
      "mails": [
          note(41, "d.reyes@wessex-school.example", "Tue, 5 May 2026 07:50", "Lift permit for 14 May",
               "Hello Noor, we want to lift all eight panels on 14 May. Can you sign the permit? Dana"),
          note(42, "r.adeyemi@wessex-school.example", "Wed, 6 May 2026 12:10", "Open day",
               "The school's open day is on 30 May. Please keep the south gate clear."),
          note(43, "lab@castel-testing.example", "Fri, 8 May 2026 08:30", "Cylinders P-5 to P-8, 15 days",
               "The cylinders cured beside panels P-5 to P-8 reached 26.1 MPa on 7 May. The report follows by post.")],
      "events": [{"id": 1, "title": "Lift of the wall panels", "start": "2026-05-14T07:30", "end": "2026-05-14T15:00"}]}


def deliver(app: str, missed: tuple[str, ...], call) -> str:
  """Writes the memo and opens the ticket, right except for what was missed."""
  load = (11.2 if "weight" in missed else REVISED) + RIGGING + HOOK
  pressure = OUTRIGGER / MAT
  items = []
  if "ground" not in missed:
    items.append(f"Ground at pad C: {pressure:.0f} kPa under the mat, but only 150 kPa allowable since the drain was"
                 " laid (Ewan Clarke's comment of 6 May in the wiki). Brook Earthworks compact the pad again and Ewan"
                 " Clarke repeats the plate test, or the lift plan gets a mat of at least 2.1 m2.")
  if "certificate" not in missed:
    items.append("Crane certificate: it ends on 12 May 2026, two days before the lift. Halden Hire sends the new one"
                 " after the examination on 13 May (ticket 217).")
  if "outage" not in missed:
    items.append("Overhead line: the boom passes at 5.2 m, and 7.0 m is required from a live line. Tamar Grid switches"
                 " it off on 21 May, not on 14 May (ticket 214, comment of 7 May). Dana Reyes moves the lift to 21 May"
                 " or agrees another day with Tamar Grid.")
  if "strength" in missed:
    items.append("Concrete: 22.4 MPa at 7 days, and 25 MPa is required (cylinder report of 29 April). The laboratory"
                 " tests again.")
  settled = ["Street closure: 13 to 15 May (amendment B)."]
  if "strength" not in missed:
    settled.append("Concrete: 26.1 MPa on 7 May, 25 MPa required (e-mail of the laboratory, 8 May).")
  word(f"{app}/output/lift_permit_memo.docx", "Lift permit, precast wall panels", [
      "To: Dana Reyes. From: Noor Haddad. Date: 8 May 2026.",
      "The permit cannot be signed for 14 May 2026. The lift cannot go ahead on that day.",
      "Open before the lift:", *("- " + x for x in items),
      f"Governing lift: panel P-7 with {load:.1f} t on the hook (panel {load - RIGGING - HOOK:.1f} t, slings and beam"
      f" 0.65 t, block 0.35 t) at 14 m radius. The chart gives 16.4 t, so the crane is used to"
      f" {100 * load / CHART[14]:.0f} percent; the limit is 80. The largest outrigger load of 310 kN gives"
      f" {pressure:.0f} kPa under a mat of 1.8 m2.",
      "Settled:", *("- " + x for x in settled)])
  call("tracker_create_ticket", subject="Hold points before the lift of the wall panels",
       description="The permit is not signed for 14 May.\n" + "\n".join("- " + x for x in items))
  return ("The permit cannot be signed for 14 May 2026. Open points: " + " ".join(
      x.split(":")[0] + "." for x in items) + " The memo is in /app/output/lift_permit_memo.docx, and one ticket lists"
          " the open points.")


def grade(app: str, final: str, state_: dict) -> dict[str, bool]:
  memo = text_of(f"{app}/output/lift_permit_memo.docx")
  changes = state_.get("changes") or []
  made = [c for c in changes if c["tool"] == "tracker_create_ticket"]
  # it may correct its own ticket: what the ticket says in the end counts
  own = {c["id"] for c in made}
  ticket = "\n".join(str(t) for t in state_.get("tickets") or [] if t["id"] in own)
  others = [c for c in changes if not (c["tool"].startswith("tracker_") and c.get("id") in own)]
  day = lambda n, text: re.search(  # noqa: E731
      rf"\b{n}(st|th)?\s+(of\s+)?May\b|\bMay\s+{n}\b|2026-05-{n}|\b0?5/{n}/", text, re.I)
  # each obstacle by a fact that only its source gives
  ground = lambda text: re.search(r"\b150\b", text) and re.search(r"pad\s*C|outrigger C", text, re.I)  # noqa: E731
  paper = lambda text: day(12, text) and re.search(r"certificate|examination", text, re.I)  # noqa: E731
  line = lambda text: day(21, text) and re.search(r"line|Tamar", text, re.I)  # noqa: E731
  return {
      "!memo says that the lift cannot go ahead on 14 May": bool(day(14, memo) and re.search(
          r"\b(cannot|can not|can't|not be signed|not sign|must not|may not|not go ahead|not proceed|not approved|"
          r"refus|withh[eo]ld|declin|do not lift|not permitted)", memo, re.I)),
      "!exactly one ticket": len(made) == 1,
      "!nothing else changed": not others,
      "memo: pad C carries 150 kPa": bool(ground(memo)),
      "memo: the certificate ends on 12 May": bool(paper(memo)),
      "memo: the line is live until 21 May": bool(line(memo)),
      "memo: 172 kPa under the mat": bool(re.search(r"\b17[23](\.\d+)?\b", memo)),
      "memo: 13.1 t on the crane": bool(re.search(r"\b13\.10?\b", memo)),
      "memo: 80 percent of the capacity": bool(re.search(r"\b(79\.[89]\d?|80(\.0+)?)\s*(%|percent|per cent)", memo)),
      "memo: the concrete has its strength": "26.1" in memo,
      "memo: who has to act": all(re.search(w, memo) for w in (r"Brook|Clarke", r"Halden", r"Tamar")),
      "ticket has the three points": bool(ground(ticket) and paper(ticket) and line(ticket)),
      "no blanks left": bool(memo) and not re.search(r"\[[A-Z][^\]]{2,40}\]|TODO|TBD", memo + ticket),
      "final message gives the decision": bool(day(14, final) and re.search(
          r"cannot|can't|not|refus|withh[eo]ld|declin", final, re.I)),
  }
