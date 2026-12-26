"""Tries the document reader on real files that other programs wrote.

Reads every Word, Excel, PowerPoint, e-mail and PDF file under a folder, and
compares each Word file with the plain text that LibreOffice makes of it: how
many of LibreOffice's words, and how many of its clause numbers, the reader has.
PDFs are compared with pdftotext's text in the same way, and read in a process of
their own, as in the harness: some of them crash the library that reads them.
It prints the names of the files that fail or differ. With --show it also prints a
few of the words and numbered lines that differ: only for files that are public.
The names in the environment variable PRINT are printed as both programs read them.

  python ci/check_reader.py <folder> [<folder with the other program's .txt files>] [--show]
"""

from __future__ import annotations

import asyncio
import collections
import os
import re
import signal
import sys
import time
import unicodedata

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import engtools  # noqa: E402
import reader  # noqa: E402

KINDS = (".docx", ".docm", ".xlsx", ".xlsm", ".pptx", ".pptm", ".eml", ".pdf")
LABEL = re.compile(r"^\W*((?:[A-Za-z]{1,8} )?\(?(?:\d+(?:\.\d+)*|[A-Za-z]|[ivxIVX]+)[.):]*)\s")


def words(text: str) -> collections.Counter[str]:
  # one form for ligatures and the like, which programs write in different ways
  text = unicodedata.normalize("NFKC", text).replace("\u00ad", "")
  text = re.sub(r"(?<=\w)[_^](?=[-\w])", "", text)  # our signs for a script
  return collections.Counter(re.findall(r"\w+", text.lower()))


def labels(text: str) -> collections.Counter[tuple[str, str]]:
  """The number and the first words of each line that starts with a number."""
  out: collections.Counter[tuple[str, str]] = collections.Counter()
  for line in text.splitlines():
    m = LABEL.match(line.lstrip("#").strip() + " ")
    if m:
      rest = " ".join(re.findall(r"\w+", line.lstrip("#").strip()[m.end():])[:4])
      if rest:
        out[m[1].strip(), rest.lower()] += 1
  return out


def main(folder: str, other: str = "", show: str = "") -> int:
  signal.signal(signal.SIGALRM, lambda *_: (_ for _ in ()).throw(TimeoutError()))
  count, failed, slow, simple = collections.Counter(), [], [], []
  share, numbers = [], []
  found = collections.Counter()
  loop, second = asyncio.new_event_loop(), reader.Reader()
  reader.LIMIT_SEC = 60
  for path in sorted(os.path.join(d, f) for d, _, fs in os.walk(folder) for f in fs):
    kind = engtools.ext(path)
    if kind not in KINDS:
      continue
    name = os.path.relpath(path, folder)
    with open(path, "rb") as f:
      data = f.read()
    count[kind] += 1
    began = time.monotonic()
    signal.alarm(0 if kind == ".pdf" else 60)
    try:
      if kind in (".docx", ".docm"):
        try:
          text = engtools.officetext.docx_text(data)
        except Exception as exc:  # pylint: disable=broad-exception-caught
          simple.append(f"{name}: {type(exc).__name__}: {str(exc)[:80]}")
          raise
      elif kind == ".pdf":
        text = loop.run_until_complete(second.call(engtools.to_text, path, data, "all"))
        found["pages not read"] += len(re.findall(r"^\(this page could not be read", text, re.M))
      else:
        text = engtools.to_text(path, data)
    except Exception as exc:  # pylint: disable=broad-exception-caught
      failed.append(f"{name}: {type(exc).__name__}: {str(exc)[:80]}")
      continue
    finally:
      signal.alarm(0)
    if time.monotonic() - began > 5:
      slow.append(f"{name}: {time.monotonic() - began:.0f} s")
    for sign, pattern in (
        ("comments", r"^\[comment|^\[comments\]"), ("markups", r"^\[markup"),
        ("changes", r"^\[tracked changes"), ("struck out", r"~~"),
        ("hidden", r"\(hidden\)|hidden sheet|hidden slide|hidden text"),
        ("text boxes", r"\[text box"), ("charts", r"^\[chart"), ("pictures", r"\[picture"),
        ("notes", r"^\[(?:foot|end)notes\]"), ("form fields", r"^\[form field"),
        ("drawn text", r"^\[in stamps"), ("fonts without letters", r"^\[this page's text is not")):
      found[sign] += bool(re.search(pattern, text, re.M))
    twin = os.path.join(other, os.path.splitext(name)[0].replace(os.sep, "__") + ".txt")
    if other and kind in (".docx", ".docm", ".pdf") and os.path.exists(twin):
      with open(twin, encoding="utf-8", errors="replace") as f:
        theirs = f.read()
      if show and name in os.environ.get("PRINT", "").split():
        print(f"######## {name}: ours\n{text[:6000]}\n######## {name}: theirs\n{theirs[:6000]}")
      want, have = words(theirs), words(text)
      if sum(want.values()) >= 5:
        missing = want - have
        share.append((1 - sum(missing.values()) / sum(want.values()), name,
                      list(missing)[:12] if show else "", sum(want.values())))
      want, have = labels(theirs), labels(text)
      if want:
        numbers.append((1 - sum((want - have).values()) / sum(want.values()),
                        sum(want.values()), name,
                        list(want - have)[:: max(1, len(want - have) // 6)] if show else ""))
  print("files:", dict(count), "| with", dict(found))
  for title, items in (("does not open", failed), ("slow", slow)):
    print(f"\n{title}: {len(items)}")
    print("\n".join("  " + x for x in items[:80]))
  if share:
    print(f"\nthe other program's words that are there: mean {sum(x[0] for x in share) / len(share):.4f}"
          f" over {len(share)} files; the lowest:")
    print("\n".join(f"  {s:.3f} {n} {m}" for s, n, m, _ in sorted(share)[:25]))
    long = sorted(x for x in share if x[3] >= 300)
    if long:
      print(f"\nin those with 300 words or more: mean {sum(x[0] for x in long) / len(long):.4f}"
            f" over {len(long)} files; the lowest:")
      print("\n".join(f"  {s:.3f} of {k:5} {n} {m}" for s, n, m, k in long[:30]))
    total = sum(x[1] for x in numbers)
    print(f"\nits numbered lines that are there: {sum(x[0] * x[1] for x in numbers) / max(1, total):.4f}"
          f" of {total} in {len(numbers)} files; the lowest:")
    print("\n".join(f"  {s:.3f} of {n:4} {name} {m}" for s, n, name, m in sorted(numbers)[:20]))
  return 0


if __name__ == "__main__":
  sys.exit(main(*sys.argv[1:]))
