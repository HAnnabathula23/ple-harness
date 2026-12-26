#!/usr/bin/env python3
"""Changes every measured value in what a run delivered, to test the judge.

The dev judge is a small model and may be too kind. This raises each number that
has a unit by 30%, in the Word files and the final message, and leaves the rest of
the wording alone. A judge that gives this work nearly the grade of the original
does not check the values. The grade is no score of the harness, and what was
changed must never become an artifact.

Usage: ci/spoil.py <run dir> <task id>    (needs python-docx)
"""

from __future__ import annotations

import pathlib
import re
import sys

import docx
from docx.oxml.ns import qn

from regrade import newest_trial

VALUE = re.compile(
    r"(?<![\w.,/$-])(?P<dollar>\$)?(?P<number>\d{1,3}(?:,\d{3})+|\d+)(?P<rest>\.\d+)?"
    r"(?(dollar)|(?=[ \u00a0\u202f-]?(?:%|°|(?:minutes?|mins?|hours?|hrs?|days?|seconds?|sec|[sh]"
    r"|mm|cm|km|m|ft|in|inch(?:es)?|feet|acres?|ac|sf|cy|gallons?|gal|gpm|cfm|cfs"
    r"|kN|kPa|MPa|psi|ksi|psf|pcf|plf|lbs?|kips?|kg|tons?|kWh?|MWh?|kVA|MVA|kV|V|A|K)\b)))")


def change(text: str) -> tuple[str, int]:
  """Raises the values in a text by 30%. Returns it, and how many there were."""

  def raised(m: re.Match) -> str:
    places = len(m["rest"] or ".") - 1
    value = float(m["number"].replace(",", "") + (m["rest"] or "")) * 1.3
    comma = "," if "," in m["number"] else ""
    return (m["dollar"] or "") + f"{value:{comma}.{places}f}"

  return VALUE.subn(raised, text)


def main(run: str, task: str) -> None:
  work = newest_trial(pathlib.Path(run), task) / "deliverables"
  changed = 0
  for path in work.rglob("*"):
    if path.suffix == ".docx":
      document = docx.Document(str(path))
      for paragraph in document.element.body.iter(qn("w:p")):
        # a value and its unit may stand in two pieces
        pieces = list(paragraph.iter(qn("w:t")))
        text, count = change("".join(p.text or "" for p in pieces))
        if count:
          pieces[0].text, changed = text, changed + count
          pieces[0].set(qn("xml:space"), "preserve")
          for piece in pieces[1:]:
            piece.text = ""
      document.save(str(path))
    elif path.name == "final_message.md":
      text, count = change(path.read_text())
      path.write_text(text)
      changed += count
    elif path.is_file() and path.name != "capture.json":
      sys.exit(f"cannot change a {path.suffix} file")
  print(f"changed {changed} values")
  if not changed:
    sys.exit("nothing to change")


if __name__ == "__main__":
  main(*sys.argv[1:3])
