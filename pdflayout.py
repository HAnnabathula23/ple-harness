# Copyright 2026 The ple-harness authors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""A PDF page's text with its tables' cells and its subscripts in their places.

pdfium gives a page's text in the order in which the file draws it. A table then
becomes a list of cells that no longer says which column a value stands in, an
empty cell leaves no trace, "d = y_max - y_b" comes in five lines, and "150" with
the footnote 3 reads "1503". This module looks at where each character stands.
It moves the words of tables only: for prose, also in two columns, the file's own
order is the better one. Tables that are drawn with lines are pdfgrid's, and
pdforder finds the places of what was added to the file later.
"""

from __future__ import annotations

import collections
import ctypes
import math
import statistics
from typing import Any, NamedTuple, Sequence
import unicodedata

import pdfgrid
import pdforder

# most characters of a page that are looked at one by one
MOST = 40_000
# a gap this wide, in line heights, separates two cells
GAP = 0.75
# a table has at least this many lines of several cells
ROWS = 4
# as many other lines may stand between two of them: the text of high cells
BETWEEN = 8
# a table of more spaces than this, per character, is a drawing's labels
SPARSE = 3.5
NOTE = "[table; its columns stand as on the page]"

# text below this share of its neighbour's height may be a script
SMALL = 0.87
# what may be one, besides letters and digits
SCRIPT = "+-\u2212\u2013*\u2020\u2021("
FRACTION = "/\u2044"
ORDINALS = ("st", "nd", "rd", "th")

SIDES = ("right", "down", "left", "up")
# a letter's box in Arial, from its line, in sizes of the font
BELOW, ABOVE = 0.21, 0.905


class Char(NamedTuple):
  text: str
  left: float
  right: float
  low: float
  high: float
  way: str = "right"  # where its text runs: right, up, left, down or slanted


Word = pdfgrid.Word


class Cell(NamedTuple):
  """Words of a line without a wide gap between them."""

  text: str
  left: float
  right: float
  low: float
  high: float
  tokens: tuple[int, ...]

  def prose(self) -> bool:
    return len(self.text) >= 20 and self.text.count(" ") >= 2


def page_text(textpage: Any, plain: str, fields: Sequence[Any] = ()) -> str:
  """Returns a page's text, from pypdfium2's `textpage`.

  Args:
    textpage: The page's text page.
    plain: What pdfium itself gives as its text.
    fields: The page's form fields, as officetext.pdf_fields() gives them.

  Returns:
    The text with scripts as in "10^-6" and "z_b", each table's cells side by
    side, those of a table with lines as "| a | b |", and with what a form's
    fields hold and what was added to the file later in the place where it
    stands; `plain` and a list of the fields if that does not work out.
  """
  seen = [f for f in fields if f.text and not f.hidden]
  hidden = [f for f in fields if f.text and f.hidden]
  chars = _characters(textpage, "\ufffe" in plain)
  tokens, words, aside, turn = _words(chars)
  if not chars or not _same("".join(tokens), plain):
    return "\n".join([plain, *map(listed, [*seen, *hidden])])
  words = _attached(tokens, words)
  size = len(tokens)
  held, empty = {}, []
  for f in fields:
    if f.hidden:
      continue
    box = _turned(Char(f.text, f.left, f.right, f.low, f.high), turn)
    low, high = box.low, box.high
    if high - low > 30:
      low = high - 14  # what it holds begins at its top
    elif high - low > 13:
      low, high = (low + high) / 2 - 6, (low + high) / 2 + 6
    word = Word(len(tokens), f.text, box.left, min(
        box.right, box.left + max(6.0 * len(f.text), 8.0)), low, high)
    if f.text:
      tokens.append(f.text)
      words.append(word)
      held[word.token] = f
    else:
      empty.append(word._replace(right=box.right))
  lines = [_turned(Char("", *s), turn)[1:5] for s in pdfgrid.strokes(textpage.page)]
  tables = pdfgrid.tables(lines, words, aside, set(held))
  gone = {n for _, mine in tables for n in mine}
  for rows in _tables(_lines([w for w in words if w.token not in gone])):
    table = _placed(rows)
    cells = [cell for row in rows for cell in row]
    if len(table) <= SPARSE * sum(len(c.text) for c in cells) + 400:
      tables.append((f"{NOTE}\n{table}", {n for c in cells for n in c.tokens}))
  instead = {min(mine): text for text, mine in tables}
  gone = {n for _, mine in tables for n in mine}
  behind, ahead = pdforder.moves(
      tokens, [w for w in words if w.token not in gone],
      {n for n, f in held.items() if f.kind == "box"},
      {n for n, f in held.items() if f.kind != "box"}, empty)
  text = _written(tokens[:size], tokens, instead, gone, behind, ahead)
  placed = gone | {
      n for some in (*behind.values(), *ahead.values())
      for b in some for n in range(b.start, b.end)}
  left = [f for n, f in held.items() if n not in placed]
  return "\n".join([text, *map(listed, [*left, *hidden])])


def listed(field: Any) -> str:
  """A form field whose label is not known, as a line."""
  return (f"[{'hidden ' if field.hidden else ''}form field"
          f" {field.name or '(no name)'}: {field.text}]")


def _written(
    main: list[str],
    tokens: list[str],
    instead: dict[int, str],
    gone: set[int],
    behind: dict[int, list[pdforder.Block]],
    ahead: dict[int, list[pdforder.Block]],
) -> str:
  """Puts the page together.

  Args:
    main: The page's own tokens.
    tokens: These and the fields'.
    instead: The text of each table, in the place of its first token.
    gone: The tokens that are in tables.
    behind: What belongs behind a word.
    ahead: What belongs in front of a word.
  """
  moved = {
      n for some in (*behind.values(), *ahead.values())
      for b in some for n in range(b.start, b.end)}
  out: list[str] = []
  after = False  # after a word that is gone
  todo: list[str | tuple[int, int, bool]] = [(0, len(main), True)]
  while todo:
    item = todo.pop()
    if isinstance(item, str):
      out.append(item)
      continue
    n, end, top = item
    if n >= end:
      continue
    todo.append((n + 1, end, top))
    token = tokens[n]
    if top and n in moved:
      after = True
    elif n in instead:
      if out and not out[-1].endswith("\n"):
        out.append("\n")
      out.append(f"{instead[n]}\n")
      after = True
    elif n in gone:
      after = True
    elif after and (not token or token.isspace()):
      if "\n" in token and out and not out[-1].endswith("\n"):
        out.append("\n")
    else:
      after = False
      for b in reversed(behind.get(n, ())):
        todo += [(b.start, b.end, False), "\n" if b.apart else " "]
      todo.append(token)
      for b in reversed(ahead.get(n, ())):
        todo += ["\n" if b.apart else " ", (b.start, b.end, False)]
  return "".join(out)


def _characters(textpage: Any, hyphens: bool) -> list[Char]:
  import pypdfium2.raw as c  # pylint: disable=g-import-not-at-top

  page = textpage.raw
  count = c.FPDFText_CountChars(page)
  if not 0 < count <= MOST:
    return []
  box, out, way, half = c.FS_RECTF(), [], "", 0
  numbers, odd = [], []  # each item's number in pdfium; those with an odd box
  for n in range(count):
    code = c.FPDFText_GetUnicode(page, n)
    if 0xD800 <= code < 0xDC00:  # a letter like U+1D453 comes in two halves
      half = code
      continue
    if 0xDC00 <= code < 0xE000 and half:
      code = 0x10000 + ((half - 0xD800) << 10) + code - 0xDC00
    half = 0
    if not code or 0xD800 <= code < 0xE000:
      continue
    if code == 2 and hyphens:  # one at a line end, for which the text has U+FFFE
      code = 0xFFFE
    text = plain_letters(chr(code))
    if text.isspace():
      way = ""
    elif not way:
      quarter = c.FPDFText_GetCharAngle(page, n) / (math.pi / 2)  # clockwise
      way = "slanted"
      if abs(quarter - round(quarter)) < 0.05:
        way = SIDES[round(quarter) % 4]
    # the loose box is as high as the font, also for a dot or a dash
    if not c.FPDFText_GetLooseCharBox(page, n, box):
      box.left = box.right = box.bottom = box.top = 0
    item = Char(text, box.left, box.right, box.bottom, box.top, way)
    if code > 0xFFFF and out and out[-1] == item:
      continue  # and pdfium gives it twice
    if way in SIDES:
      line, size = _line_and_size(page, n, way)
      low, high = _across(item)
      if size and not (
          0.1 < (line - low) / size < 0.5 and 0.75 < (high - low) / size < 1.7):
        odd.append(n)
    out.append(item)
    numbers.append(n)
  return _as_high_as_arial(page, out, numbers, odd) if odd else out


def _as_high_as_arial(
    page: Any, chars: list[Char], numbers: list[int], odd: list[int]
) -> list[Char]:
  """Gives the letters of a font without a sensible height equal boxes.

  Each has a box of its own then: "y" hangs lower than the "o" after it, which
  looks raised.

  Args:
    page: The text page.
    chars: Its characters.
    numbers: What pdfium counts them as.
    odd: The numbers of those whose box is not as high as a font.
  """
  import pypdfium2.raw as c  # pylint: disable=g-import-not-at-top

  def font(n: int) -> int:
    item = c.FPDFText_GetTextObject(page, n)
    found = item and c.FPDFTextObj_GetFont(item)
    return ctypes.addressof(found.contents) if found else 0

  fonts = {font(n) for n in odd} - {0}
  places = {
      at: _line_and_size(page, n, chars[at].way)
      for at, n in enumerate(numbers) if chars[at].way in SIDES and font(n) in fonts}
  tall = [(b - a) / size for at, (_, size) in places.items()
          if size and chars[at].text.isalnum() for a, b in [_across(chars[at])]]
  if not tall or not 0.3 < statistics.median(tall) < 1:
    return chars  # the font's size does not fit its letters either
  out = chars[:]
  for at, (line, size) in places.items():
    if size:
      out[at] = _placed_across(out[at], line - BELOW * size, line + ABOVE * size)
  return out


def _line_and_size(page: Any, n: int, way: str) -> tuple[float, float]:
  """Where the line runs that a character stands on, and its font's size.

  The place is measured across the direction of the text, upwards.
  """
  import pypdfium2.raw as c  # pylint: disable=g-import-not-at-top

  x, y, matrix = ctypes.c_double(), ctypes.c_double(), c.FS_MATRIX()
  if not c.FPDFText_GetCharOrigin(page, n, x, y) or not c.FPDFText_GetMatrix(
      page, n, matrix):
    return 0.0, 0.0
  line = {"right": y.value, "left": -y.value, "up": -x.value, "down": x.value}[way]
  return line, c.FPDFText_GetFontSize(page, n) * math.hypot(matrix.c, matrix.d)


def _across(ch: Char) -> tuple[float, float]:
  """A character's lower and upper edge, seen in the direction of its text."""
  turned = _turned(ch, ch.way)
  return turned.low, turned.high


def _placed_across(ch: Char, low: float, high: float) -> Char:
  """The character with another lower and upper edge."""
  if ch.way == "right":
    return ch._replace(low=low, high=high)
  if ch.way == "left":
    return ch._replace(low=-high, high=-low)
  if ch.way == "up":
    return ch._replace(left=-high, right=-low)
  return ch._replace(left=low, right=high)


def plain_letters(text: str) -> str:
  """Writes the slanted and bold letters of formulas as the usual ones."""
  if text.isascii():
    return text
  return "".join(
      unicodedata.normalize("NFKC", ch) if 0x1D400 <= ord(ch) <= 0x1D7FF else ch
      for ch in text)


def _words(chars: list[Char]) -> tuple[list[str], list[Word], list[Word], str]:
  """Splits the characters into words and white space.

  Returns:
    The text in pdfium's order, scripts marked; those of its words that run in
    the direction of most of the text; its other words; and that direction. The
    words' boxes are as if it were to the right.
  """
  tokens: list[str] = []
  found: list[tuple[int, list[Char]]] = []
  run: list[Char] = []

  def close() -> None:
    if run:
      found.append((len(tokens), run[:]))
      tokens.append("")
      run.clear()

  for item in chars:
    if item.text.isspace():
      close()
      if item.text != "\r":
        tokens.append(item.text)
      continue
    run.append(item)
    if item.text == "\ufffe":  # a hyphen; the word goes on in the next line
      close()
  close()
  ways = collections.Counter({"right": 0})
  for _, run in found:
    if run[0].way != "slanted":
      ways[run[0].way] += len(run)
  turn = ways.most_common(1)[0][0]
  words, aside = [], []
  for n, run in found:
    tokens[n] = _marked([_turned(ch, run[0].way) for ch in run])
    boxes = [_turned(ch, turn) for ch in run]
    word = Word(
        n, tokens[n],
        min(ch.left for ch in boxes), max(ch.right for ch in boxes),
        min(ch.low for ch in boxes), max(ch.high for ch in boxes))
    if run[0].way != turn:
      aside.append(word)
    elif word.right > word.left and word.high > word.low:
      # as high as its first letter, whatever scripts it has
      first = max(boxes, key=lambda ch: ch.high - ch.low)
      words.append(word._replace(low=first.low, high=first.high))
  return tokens, words, aside, turn


def _turned(ch: Char, way: str) -> Char:
  """Its box on a page that is turned so that the text runs to the right."""
  text, left, right, low, high, own = ch
  if way == "up":
    return Char(text, low, high, -right, -left, own)
  if way == "down":
    return Char(text, -high, -low, left, right, own)
  if way == "left":
    return Char(text, -right, -left, -high, -low, own)
  return ch


def _shift(low: float, high: float, base: Word | Char) -> float:
  """How far text stands above a word's own line, in that word's height."""
  size = base.high - base.low
  # a font's box begins about a fifth of its height below the line
  return (low + 0.19 * (high - low) - base.low - 0.19 * size) / size


def _marked(run: list[Char]) -> str:
  """A word with "^" before what is raised in it and "_" before what is lowered."""
  out: list[str] = []
  base, state = None, ""  # the last character on the line; the mark after it
  for n, ch in enumerate(run):
    size = ch.high - ch.low
    if size <= 0:
      out.append(ch.text)
      continue
    shift = 0.0
    if base is not None and size < SMALL * (base.high - base.low):
      shift = _shift(ch.low, ch.high, base)
    if abs(shift) < 0.1:
      if base is None or size >= SMALL * (base.high - base.low):
        base = ch
      state = ""
    elif state != ("^" if shift > 0 else "_"):
      state = "^" if shift > 0 else "_"
      mark = state if ch.text.isalnum() or ch.text in SCRIPT else ""
      if state == "_":
        if out and out[-1] in FRACTION:
          mark = ""
      else:
        rest = n
        while rest < len(run) and run[rest].text.isdigit():
          rest += 1
        if n < rest < len(run) and run[rest].text in FRACTION:
          mark = " " if out and out[-1].isdigit() else ""  # "3 1/2"
        elif "".join(c.text for c in run[n:]).startswith(ORDINALS) or all(
            c.text.islower() for c in run[n : n + 3]) and len(run) > n + 2:
          mark = ""  # no script has three small letters above the line
      out.append(mark)
    out.append(ch.text)
  return "".join(out)


def _attached(tokens: list[str], words: list[Word]) -> list[Word]:
  """Puts each script that the file draws as a word of its own behind its word.

  "y", "max", "- y", "b" on four lines then read "y_max - y_b".

  Args:
    tokens: The page's text, which changes.
    words: Its words with their places.

  Returns:
    The words that are left.
  """
  ends = collections.defaultdict(list)
  for w in words:
    ends[round(w.right)].append(w)
  scripts: dict[int, tuple[Word, str]] = {}  # its word, its mark
  for s in words:
    size = s.high - s.low
    found = []
    for at in range(round(s.left) - 2, round(s.left) + 3):
      for w in ends.get(at, ()):
        high = w.high - w.low
        gap = abs(s.left - w.right)
        if size < SMALL * high and gap <= 0.12 * high and (
            min(s.high, w.high) > max(s.low, w.low)):
          shift = _shift(s.low, s.high, w)
          if 0.1 <= abs(shift) <= 0.8:
            found.append((gap, w.token, w, "^" if shift > 0 else "_"))
    if found:
      scripts[s.token] = min(found)[2:]
  whole = {w.token: w for w in words}
  gone = set()
  for token, (w, mark) in sorted(scripts.items()):
    if w.token in scripts:
      continue  # a script of a script stays where it is
    s, base = whole[token], whole[w.token]
    text = s.text.replace("\ufffe", "-")
    if mark == "^" and text.startswith(ORDINALS):
      mark = ""
    whole[w.token] = base._replace(
        text=f"{base.text}{mark}{text}", right=max(base.right, s.right))
    tokens[w.token], tokens[token] = whole[w.token].text, ""
    gone.add(token)
  _respaced(tokens, {n: w for n, w in whole.items() if n not in gone})
  return [whole[w.token] for w in words if w.token not in gone]


def _respaced(tokens: list[str], words: dict[int, Word]) -> None:
  """Takes out the line ends that pdfium has where a line goes on after a script."""
  last, n = None, 0
  while n < len(tokens):
    end = n
    while end < len(tokens) and (not tokens[end] or tokens[end].isspace()):
      end += 1
    if end > n:
      space = "".join(tokens[n:end])
      one, two = words.get(last), words.get(end)
      if "\n" in space and one and two:
        size = min(one.high - one.low, two.high - two.low)
        gap = two.left - one.right
        if (
            min(one.high, two.high) - max(one.low, two.low) >= 0.6 * size
            and -0.3 * size <= gap <= 1.2 * size
        ):
          space = " " if gap > 0.12 * size else ""
      tokens[n:end] = [space, *[""] * (end - n - 1)]
    last, n = end, end + 1


def _lines(words: list[Word]) -> list[list[Cell]]:
  """The page's lines from the top, each as its cells from the left."""
  rows: list[tuple[Word, list[Word]]] = []  # its highest word, all its words
  for word in sorted(words, key=lambda w: -(w.low + w.high)):
    size = word.high - word.low
    for n in range(len(rows) - 1, max(-1, len(rows) - 4), -1):
      best, row = rows[n]
      high = best.high - best.low
      shared = min(best.high, word.high) - max(best.low, word.low)
      if (
          shared >= 0.6 * min(high, size)
          # a big word beside two small lines belongs to neither
          and max(high, size) <= 1.7 * min(high, size)
          and not any(_over(word, w) for w in row)
      ):
        row.append(word)
        if size > high:
          rows[n] = (word, row)
        break
    else:
      rows.append((word, [word]))
  out = []
  for best, row in rows:
    row.sort(key=lambda w: w.left)
    line: list[Cell] = []
    for w in row:
      if line and w.left - line[-1].right <= GAP * (best.high - best.low):
        c = line[-1]
        line[-1] = Cell(
            f"{c.text} {w.text}", c.left, max(c.right, w.right),
            min(c.low, w.low), max(c.high, w.high), (*c.tokens, w.token))
      else:
        line.append(Cell(*w[1:], (w.token,)))
    out.append(line)
  return out


def _over(one: Word, two: Word) -> bool:
  """Whether two words cover the same part of a line."""
  shared = min(one.right, two.right) - max(one.left, two.left)
  return shared > 0.4 * min(one.right - one.left, two.right - two.left)


def _tables(lines: list[list[Cell]]) -> list[list[list[Cell]]]:
  """Finds the tables, each as its lines."""
  # how many cells a line has; prose in columns has none
  cells = [0 if all(c.prose() for c in line) else len(line) for line in lines]
  spans: list[tuple[int, int]] = []
  for start, end in _spans(cells, 3, BETWEEN):
    edges = collections.Counter(
        round(cell.left) for line in lines[start:end] for cell in line)
    columns = [
        at for at in sorted(edges)
        if edges[at - 1] + edges[at] + edges[at + 1] >= 2]
    first = spans[-1][1] if spans else 0
    while start > first and (
        cells[start - 1] >= 2 or _belongs(lines[start - 1], lines[start], columns)
    ):
      start -= 1
    while end < len(lines) and (
        cells[end] >= 2 or _belongs(lines[end], lines[end - 1], columns)
    ):
      end += 1
    if start < first:
      start = spans.pop()[0]
    spans.append((start, end))
  # names and values that the file does not draw side by side
  for start, end in _spans(cells, 2, 3):
    if any(start < b and a < end for a, b in spans):
      continue
    rows = [line for line in lines[start:end] if len(line) >= 2]
    if sum(map(_torn, rows)) >= 0.3 * len(rows):
      spans.append((start, end))
  return [
      lines[start:end] for start, end in sorted(spans)
      if not _columns(lines[start:end])
  ]


def _belongs(line: list[Cell], beside: list[Cell], columns: list[int]) -> bool:
  """Whether a line next to a table is the text of one of its columns."""
  high = max(c.high - c.low for c in line)
  gap = max(
      min(c.low for c in beside) - max(c.high for c in line),
      min(c.low for c in line) - max(c.high for c in beside))
  return gap < 0.6 * high and all(
      any(abs(at - c.left) <= 1.5 for at in columns)
      and c.right <= min((at for at in columns if at > c.left + 3), default=1e9) + 1
      for c in line)


def _spans(cells: list[int], least: int, between: int) -> list[tuple[int, int]]:
  """Runs of lines with at least `least` cells and few others between them."""
  out: list[list[int]] = []
  for n, count in enumerate(cells):
    if count >= least:
      if out and n - out[-1][-1] <= between:
        out[-1].append(n)
      else:
        out.append([n])
  return [(run[0], run[-1] + 1) for run in out if len(run) >= ROWS]


def _torn(line: list[Cell]) -> bool:
  """Whether the page's text has other words between those of the line."""
  tokens = [n for cell in line for n in cell.tokens]
  # white space is a token, too
  return tokens != sorted(tokens) or tokens[-1] - tokens[0] > 3 * len(tokens)


def _columns(rows: list[list[Cell]]) -> bool:
  """Whether these lines are prose in two columns or more."""
  prose = [cell for row in rows for cell in row if cell.prose()]
  if len(prose) < 0.4 * len(rows):
    return False
  for at in {round(cell.left) for cell in prose}:
    left = sum(cell.right <= at + 1 for cell in prose)
    right = sum(cell.left >= at - 1 for cell in prose)
    if min(left, right) >= 0.2 * len(rows) and left + right >= 0.8 * len(prose):
      return True
  return False


def _placed(rows: list[list[Cell]]) -> str:
  """Sets each cell at its place in a line of characters."""
  cells = [cell for row in rows for cell in row]
  letters = sum(len(c.text) for c in cells)
  width = 0.9 * sum(c.right - c.left for c in cells) / max(1, letters)
  start = min(c.left for c in cells)
  lines = []
  for row in rows:
    text = ""  # a word that goes on in the next line has its hyphen
    for cell in row:
      at = round((cell.left - start) / width)
      text = text.ljust(max(at, len(text) + 2) if text else at)
      text += cell.text.replace("\ufffe", "-")
    lines.append(text)
  # of a band that is empty in all lines, three spaces stay
  used = [False] * max(map(len, lines))
  for text in lines:
    for k, ch in enumerate(text):
      used[k] = used[k] or ch != " "
  keep, empty = [], 0
  for k, u in enumerate(used):
    empty = 0 if u else empty + 1
    if empty <= (3 if keep else 0):
      keep.append(k)
  return "\n".join(
      "".join(text[k] for k in keep if k < len(text)).rstrip() for text in lines)


def _same(text: str, plain: str) -> bool:
  """Whether `text` has the letters and digits of `plain`."""
  def count(t: str) -> collections.Counter[str]:
    return collections.Counter(ch for ch in t if ch.isalnum())

  one, two = count(text), count(plain_letters(plain))
  lost = sum((two - one).values()) + sum((one - two).values())
  return lost <= 2 + 0.01 * sum(two.values())
