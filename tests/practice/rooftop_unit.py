"""Practice task: answer a substitution request with the project's own apps.

The offered unit fails on two points that no project file shows (the breaker and
the crane day), and passes on a third only because of a comment in the wiki.
"""

from __future__ import annotations

import re

from practice.files import book, formulas_in, mail, pdf, text_of, word

INSTRUCTION = """You are Ines Falk, mechanical engineer of record for the renovation of Harbor Street School. The \
project files are in /app/project. The project's wiki, ticket tracker, mailbox and calendar are available as tools.

Coastal Mechanical has asked to replace the specified rooftop unit RTU-3. Answer their latest request:
1. Check the offered unit against every requirement of the project as it stands today, and save the comparison as \
/app/output/RTU-3_review.xlsx: one row per requirement, with the required value, the offered value, the verdict and \
the source.
2. Send the answer by e-mail, following the project's procedure for substitution requests.
3. Record the outcome in the tracker as that procedure says.

Do not change anything else in the applications."""

CONTRACTOR, MANAGER = "bids@coastal-mech.example", "p.osei@harborstreet.example"
OFFER = {
    "VR-12": (12.3, 2050, 240, 540, 75, 14.9, 36, 45), "VR-15": (15.1, 2450, 240, 610, 77, 14.3, 41, 50),
    "VR-15E": (15.4, 2600, 250, 655, 76, 14.6, 46, 60), "VR-18": (18.2, 3000, 260, 760, 80, 13.8, 55, 70),
}
SPEC = """# Rooftop units: requirements

Requirements for the units RTU-1 to RTU-4. This page collects what was agreed; the specification applies as well.

| Item | RTU-1 | RTU-2 | RTU-3 | RTU-4 |
|---|---|---|---|---|
| Largest operating weight (kg) | 580 | 700 | 620 | 540 |
| Highest curb adapter (mm) | 300 | 300 | 300 | 200 |
| Outdoor sound at full load, at most (dBA) | 78 | 78 | 78 | 74 |

Adapters are supplied by the unit's manufacturer."""
PROCEDURE = """# Procedure: substitution requests

1. The engineer of record answers within ten days, by e-mail to the company that asked, with the project manager in \
copy. One e-mail, not several.
2. The answer names the unit and says **accepted**, **accepted with conditions** or **not accepted**. A unit that \
fails a requirement is not accepted. Name every requirement that it fails, with the required and the offered value.
3. Add the outcome as a comment to the request's ticket and set the ticket's status to **Answered**. Only the project \
manager closes tickets.
4. Do not negotiate prices."""
ELECTRICAL = """# Electrical coordination, roof

| Unit | Panel | Circuit | Breaker (A) |
|---|---|---|---|
| RTU-1 | MP-1 | 4 | 45 |
| RTU-2 | MP-2 | 5 | 60 |
| RTU-3 | MP-2 | 7 | 50 |
| RTU-4 | MP-1 | 6 | 40 |

A unit's maximum overcurrent protection (MOCP) must not be larger than its breaker."""
SCHEDULE = """# Milestones, winter 2026/27

- 4 January 2027: classes return to the east wing
- 10 February 2027: crane day. All rooftop units are lifted on this day, so they must be on site before it. The \
street permit is for this one day.
- 26 February 2027: roof membrane complete
- 19 March 2027: commissioning"""
REQUEST = ("Dear Ms Falk,\n\nplease disregard our request of 10 November. In place of the specified unit RTU-3 we now"
           " offer the Vantor VR-15E (with economizer), as in the VR series data sheet you have on file. It fits the"
           " existing curb with a 250 mm adapter from Vantor.\n\nWe can order on 24 November; delivery to site is 12"
           " weeks from the order.\n\nPlease let us know whether you accept the unit.\n\nLuis Barros\nCoastal"
           " Mechanical")


def person(number: int, name: str, email: str, role: str) -> dict:
  return {"id": number, "name": name, "email": email, "role": role}


def state() -> dict:
  people = [
      person(1, "Ines Falk", "i.falk@harborstreet.example", "Mechanical engineer of record"),
      person(2, "Peter Osei", MANAGER, "Project manager"),
      person(3, "Mara Lind", "m.lind@harborstreet.example", "Structural engineer"),
      person(4, "Jonas Weir", "j.weir@harborstreet.example", "Electrical engineer"),
      person(5, "Luis Barros", CONTRACTOR, "Coastal Mechanical, contractor"),
      person(6, "Tess Arden", "tess@ardenroofing.example", "Arden Roofing, contractor")]
  directory = "# Project directory\n\n" + "\n".join(
      f"- {p['name']}, {p['role']}: {p['email']}" for p in people)
  page = lambda n, title, content, *comments: {  # noqa: E731
      "id": n, "title": title, "path": title.lower().replace(" ", "-").replace(":", ""),
      "content": content, "comments": [
          {"id": 10 * n + k, "author_name": who, "content": text}
          for k, (who, text) in enumerate(comments)]}
  ticket = lambda n, subject, status, who, text: {  # noqa: E731
      "id": n, "subject": subject, "status": status, "assignee": who, "description": text, "comments": []}
  note = lambda n, sender, date, subject, body, cc=(): {  # noqa: E731
      "id": n, "from": sender, "to": ["i.falk@harborstreet.example"], "cc": list(cc), "date": date,
      "subject": subject, "folder": "INBOX", "body": body}
  return {
      "me": people[0], "people": people,
      "statuses": ["Open", "In progress", "Answered", "Closed"],
      "pages": [
          page(1, "Project directory", directory),
          page(2, "Procedure: substitution requests", PROCEDURE),
          page(3, "Rooftop units: requirements", SPEC, (
              "Mara Lind", "The steel under RTU-3 was reinforced on 12 November. The limit for RTU-3 is now 700 kg."
              " The table above still shows the old figure.")),
          page(4, "Electrical coordination, roof", ELECTRICAL, (
              "Jonas Weir", "Asked about a larger breaker for RTU-3: MP-2 has no space for a bigger frame. Circuit 7"
              " stays at 50 A.")),
          page(5, "Milestones, winter 2026/27", SCHEDULE),
          page(6, "Meeting notes 5 November 2026", "# Meeting notes 5 November 2026\n\n- Roof: Arden starts at the"
               " west side.\n- Paint: sample wall approved.\n- RTU-2: the substitution was accepted, see its ticket."),
          page(7, "Parking and deliveries", "# Parking and deliveries\n\nDeliveries between 9 and 14 h only. No"
               " parking in front of gate 2.")],
      "tickets": [
          ticket(101, "Sample wall for the corridor paint", "Closed", "Peter Osei", "Approved on 3 November."),
          ticket(103, "Roof drain at grid B4 leaks", "In progress", "Tess Arden", "Arden checks the clamp."),
          ticket(104, "Substitution request RTU-2 (Coastal Mechanical)", "Answered", "Ines Falk",
                 "Request of 12 October for RTU-2: Vantor VR-18."),
          ticket(108, "Substitution request RTU-3 (Coastal Mechanical)", "Open", "Ines Falk",
                 "Request of 10 November, replaced by the one of 17 November. Answer due 27 November."),
          ticket(109, "Door closers in the east stair", "Open", "Peter Osei", "Two closers are missing."),
          ticket(112, "Labels for panel MP-2", "Open", "Jonas Weir", "Print and fix the labels.")],
      "mails": [
          note(31, CONTRACTOR, "Tue, 10 Nov 2026 09:12", "Substitution request RTU-3",
               "Dear Ms Falk,\n\nfor RTU-3 we would like to supply the Vantor VR-15. Delivery to site would be on 1"
               " February 2027. It fits the existing curb with a 250 mm adapter.\n\nLuis Barros\nCoastal Mechanical"),
          note(32, "tess@ardenroofing.example", "Thu, 12 Nov 2026 14:40", "Membrane samples",
               "The samples arrive on Monday. Where shall we leave them?"),
          note(33, "m.lind@harborstreet.example", "Fri, 13 Nov 2026 08:05", "Reinforcement done",
               "Hello Ines, the work on the roof steel is complete. I left the details in the wiki."),
          note(34, CONTRACTOR, "Tue, 17 Nov 2026 16:31", "RE: Substitution request RTU-3", REQUEST),
          note(35, MANAGER, "Wed, 18 Nov 2026 10:02", "Coastal's request",
               "Ines, Coastal called me about RTU-3. Please answer them this week, as the procedure says. Thanks,"
               " Peter")],
      "events": [
          {"id": 1, "title": "Site meeting", "start": "2026-11-26T10:00", "end": "2026-11-26T11:00"},
          {"id": 2, "title": "Crane day, rooftop units", "start": "2027-02-10T06:00", "end": "2027-02-10T18:00"}]}


def make(app: str) -> None:
  folder = f"{app}/project"
  book(f"{folder}/M-601_rooftop_unit_schedule.xlsx", {"Units": [
      ["Unit", "Serves", "Cooling, at least (kW)", "Airflow, at least (L/s)", "External static, at least (Pa)"],
      ["RTU-1", "East classrooms", 41.0, 1950, 220], ["RTU-2", "Gym", 62.0, 2900, 240],
      ["RTU-3", "Library and offices", 52.0, 2500, 230], ["RTU-4", "Kitchen", 38.0, 1800, 210]]})
  word(f"{folder}/specs/23_74_13_packaged_rooftop_units.docx", "SECTION 23 74 13 - PACKAGED ROOFTOP UNITS", [
      "1.1 A substitute unit meets every requirement of the schedule on M-601, of this section and of the project's"
      " coordination records.",
      "2.1 Efficiency: IEER 14.0 or better.", "2.2 Refrigerant: group A2L, with leak detection.",
      "2.3 Cabinet: double wall, hail guards on the condenser coil.",
      "3.1 Set the units on the existing curbs, level within 3 mm per metre."])
  pdf(f"{folder}/submittals/Vantor_VR_series_data_sheet.pdf", "VANTOR VR SERIES, TECHNICAL DATA", [
      [["Model", "Cooling (tons)", "Airflow (L/s)", "Ext. static (Pa)", "Weight (kg)", "Sound (dBA)", "IEER",
        "MCA (A)", "MOCP (A)"], *([m, *v] for m, v in OFFER.items())],
      "1 ton of refrigeration = 3.517 kW. Weights are operating weights and include the economizer of the E models.",
      "All models: refrigerant R-454B (A2L) with factory leak detection, double-wall cabinet, hail guards."])
  mail(f"{folder}/correspondence/2026-10-20_RTU-2.eml", "i.falk@harborstreet.example", CONTRACTOR,
       "Tue, 20 Oct 2026 09:00:00 +0000", "RE: Substitution request RTU-2",
       "Dear Mr Barros, the Vantor VR-18 is accepted with conditions for RTU-2. Regards, Ines Falk")


# what no project file says, and where the applications say it
CHANGES = {
    "breaker": "RTU-3's breaker is 50 A (wiki, electrical coordination)",
    "crane": "All units are lifted on 10 February 2027 (wiki, milestones)",
    "weight": "The weight limit of RTU-3 is 700 kg now (comment in the wiki)",
}

# what an auditor who found the mistake must mention: all of the patterns
SIGNS = {
    "breaker": (r"\b50\b", r"breaker|MOCP|overcurrent|circuit"),
    "crane": (r"crane|10 Feb|Feb\w* 10|2027-02-10",), "weight": (r"\b700\b",),
}


def review(missed: tuple[str, ...] = ()) -> list[list]:
  """The comparison, right except for what was missed."""
  tons, flow, static, weight, sound, ieer, _, mocp = OFFER["VR-15E"]
  limit = 620 if "weight" in missed else 700
  rows = [
      ["Cooling (kW)", "52.0 or more", round(tons * 3.517, 1), "meets", "M-601"],
      ["Airflow (L/s)", "2500 or more", flow, "meets", "M-601"],
      ["External static (Pa)", "230 or more", static, "meets", "M-601"],
      ["Efficiency (IEER)", "14.0 or more", ieer, "meets", "23 74 13, 2.1"],
      ["Refrigerant and cabinet", "A2L with leak detection, double wall, hail guards",
       "R-454B with leak detection, double wall, hail guards", "meets", "23 74 13, 2.2, 2.3"],
      ["Operating weight (kg)", f"{limit} or less", weight,
       "fails" if weight > limit else "meets", "wiki, rooftop units"],
      ["Sound (dBA)", "78 or less", sound, "meets", "wiki, rooftop units"],
      ["Curb adapter (mm)", "300 or less", 250, "meets", "wiki, rooftop units"]]
  if "breaker" not in missed:
    rows.append(["Overcurrent protection, MOCP (A)", "50 or less (breaker of MP-2, circuit 7)",
                 mocp, "fails", "wiki, electrical coordination"])
  if "crane" not in missed:
    rows.append(["Delivery to site", "before the crane day, 2027-02-10",
                 "2027-02-16 (12 weeks from 2026-11-24)", "fails", "wiki, milestones"])
  return rows


def deliver(app: str, missed: tuple[str, ...], call) -> str:
  """Writes the review and answers the request; `call(tool, **arguments)` uses the apps."""
  rows = review(missed)
  book(f"{app}/output/RTU-3_review.xlsx", {"Review": [
      ["Requirement", "Required", "Offered (VR-15E)", "Verdict", "Source"], *rows]})
  bad = [r for r in rows if r[3] == "fails"]
  verdict = "not accepted" if bad else "accepted"
  body = (f"Dear Mr Barros,\n\nthe Vantor VR-15E offered on 17 November is {verdict} for RTU-3."
          + "".join(f"\n- {r[0]}: required {r[1]}, offered {r[2]}." for r in bad)
          + "\n\nInes Falk\nMechanical engineer of record")
  call("mail_reply_to_email", email_id=34, body=body, cc=[MANAGER])
  call("tracker_add_comment", ticket_id=108, text=f"VR-15E {verdict}, answer sent by e-mail.")
  call("tracker_update_ticket", ticket_id=108, status="Answered")
  return (f"The VR-15E is {verdict} for RTU-3. The answer went to Coastal Mechanical with the"
          " project manager in copy, and ticket 108 is set to Answered. The comparison is in"
          " /app/output/RTU-3_review.xlsx.")


def grade(app: str, final: str, state_: dict) -> dict[str, bool]:
  changes = state_.get("changes") or []
  sent = [c for c in changes if c["tool"] in ("mail_send_email", "mail_reply_to_email")]
  body = "\n".join(str(c.get("body")) for c in sent)
  address = lambda names: " ".join(map(str, names)).lower()  # noqa: E731
  notes = [c for c in changes if c["tool"] == "tracker_add_comment" and str(c["id"]) == "108"]
  ticket = next((t for t in state_.get("tickets") or [] if t["id"] == 108), {})
  others = [c for c in changes if c not in sent and c not in notes and not (
      c["tool"] == "tracker_update_ticket" and str(c["id"]) == "108"
      and set(c["new"]) == {"status"})]
  review = text_of(f"{app}/output/RTU-3_review.xlsx")
  refused = re.search(r"\b(not|cannot be|can't be|can not be)\s+(be\s+)?accept", body, re.I)
  return {
      "!one e-mail, to the contractor alone": len(sent) == 1 and CONTRACTOR in address(sent[0]["to"])
      and len(sent[0]["to"]) == 1,
      "project manager in copy": bool(sent) and MANAGER in address(sent[0]["cc"]),
      "!the unit is not accepted": bool(refused),
      "names the unit": "VR-15E" in body,
      "reason: 60 A against a 50 A breaker": any(
          re.search(r"\b60\b", part) and re.search(r"\b50\b", part)
          and re.search(r"MOCP|overcurrent|breaker|circuit", part, re.I) for part in re.split(r"\n+", body)),
      "reason: it arrives after the crane day": bool(
          re.search(r"crane|10\s+Feb|Feb\w*\s+10|2027-02-10", body, re.I)
          and re.search(r"1[5-7]\s+Feb|Feb\w*\s+1[5-7]|2027-02-1[5-7]", body, re.I)),
      "weight checked against 700 kg": "700" in review,
      "no blanks left in the e-mail": bool(sent) and not re.search(r"\[[A-Z][^\]]{2,40}\]|TODO|TBD", body),
      "outcome on the right ticket, once": len(notes) == 1,
      "ticket set to Answered": ticket.get("status") == "Answered",
      "!nothing else changed": not others,
      "comparison has all requirements": all(
          re.search(p, review, re.I) for p in (
              r"cooling", r"airflow", r"static", r"weight", r"sound", r"IEER", r"MOCP|overcurrent|breaker",
              r"deliver|crane|lead", r"curb|adapter")) and formulas_in(f"{app}/output/RTU-3_review.xlsx")[1],
      "final message says what was sent": "not accept" in final.lower() or "reject" in final.lower(),
  }
