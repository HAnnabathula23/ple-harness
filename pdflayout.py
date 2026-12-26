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

"""A PDF page's text with its tables' columns in place and its superscripts marked.

pdfium gives a page's text in the order in which the file draws it. A table then
becomes a list of cells that no longer says which column a value stands in, an
empty cell leaves no trace, and "150" with the footnote 3 reads "1503". This
module looks at where each character stands. It moves the words of tables only:
for prose, also in two columns, the file's own order is the better one.
"""

from __future__ import annotations

import collections
from typing import Any, NamedTuple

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
RAISED = "0123456789+-\u2212\u2013*\u2020\u2021("
NOTE = "[table; its columns stand as on the page]"


class Char(NamedTuple):
  text: str
  left: float
  right: float
  low: float
  high: float


class Word(NamedTuple):
  token: int  # its place in the page's text
  text: str
  left: float
  right: float
  low: float
  high: float


class Cell(NamedTuple):
  """Words of a line without a wide gap between them."""

  text: str
  left: float
  right: float
  tokens: tuple[int, ...]

  def prose(self) -> bool:
    return len(self.text) >= 20 and self.text.count(" ") >= 2


def page_text(textpage: Any, plain: str) -> str:
  """Returns a page's text, from pypdfium2's `textpage`.

  Args:
    textpage: The page's text page.
    plain: What pdfium itself gives as its text.

  Returns:
    The text with superscripts as in "10^-6" and each table's cells side by
    side; `plain` if that does not work out.
  """
  chars = _characters(textpage, "\ufffe" in plain)
  tokens, words = _words(chars)
  if not chars or not _same("".join(tokens), plain):
    return plain
  gone: set[int] = set()
  for rows in _tables(_lines(words)):
    table = _placed(rows)
    cells = [cell for row in rows for cell in row]
    if len(table) > SPARSE * sum(len(c.text) for c in cells) + 400:
      continue
    mine = {n for cell in cells for n in cell.tokens}
    tokens[min(mine)] = f"\n{NOTE}\n{table}\n"
    gone |= mine - {min(mine)}
  out: list[str] = []
  after = False  # after a word that is gone, or a table
  for n, token in enumerate(tokens):
    if n in gone:
      after = True
    elif after and token.isspace():
      if "\n" in token and out and not out[-1].endswith("\n"):
        out.append("\n")
    else:
      out.append(token)
      after = NOTE in token
  return "".join(out)


def _characters(textpage: Any, hyphens: bool) -> list[Char]:
  import pypdfium2.raw as c  # pylint: disable=g-import-not-at-top

  page = textpage.raw
  count = c.FPDFText_CountChars(page)
  if not 0 < count <= MOST:
    return []
  box, out = c.FS_RECTF(), []
  for n in range(count):
    code = c.FPDFText_GetUnicode(page, n)
    if not code or 0xD800 <= code < 0xE000:
      continue
    if code == 2 and hyphens:  # one at a line end, for which the text has U+FFFE
      code = 0xFFFE
    # the loose box is as high as the font, also for a dot or a dash
    if not c.FPDFText_GetLooseCharBox(page, n, box):
      box.left = box.right = box.bottom = box.top = 0
    out.append(Char(chr(code), box.left, box.right, box.bottom, box.top))
  return out


def _words(chars: list[Char]) -> tuple[list[str], list[Word]]:
  """Splits the characters into words and white space.

  Returns:
    The text in pdfium's order, superscripts marked; and those of its words that
    run in the direction of most of the text, with boxes as if that were to the
    right.
  """
  tokens: list[str] = []
  found: list[tuple[int, str, list[Char]]] = []
  run: list[Char] = []

  def close() -> None:
    if not run:
      return
    x = (run[-1].left + run[-1].right - run[0].left - run[0].right) / 2
    y = (run[-1].low + run[-1].high - run[0].low - run[0].high) / 2
    if len(run) == 1:
      way = ""  # that of the others
    elif abs(x) >= abs(y):
      way = "right" if x >= 0 else "left"
    else:
      way = "up" if y > 0 else "down"
    found.append((len(tokens), way, run[:]))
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
  ways = collections.Counter()
  for _, way, item in found:
    if way:
      ways[way] += len(item)
  turn = ways.most_common(1)[0][0] if ways else "right"
  words = []
  for n, way, item in found:
    way = way or turn
    item = [_turned(ch, way) for ch in item]
    tokens[n] = _raised(item)
    word = Word(
        n, tokens[n].replace("\ufffe", "-"),
        min(ch.left for ch in item), max(ch.right for ch in item),
        min(ch.low for ch in item), max(ch.high for ch in item))
    if way == turn and word.right > word.left and word.high > word.low:
      words.append(word)
  return tokens, words


def _turned(ch: Char, way: str) -> Char:
  """Its box on a page that is turned so that the text runs to the right."""
  text, left, right, low, high = ch
  if way == "up":
    return Char(text, low, high, -right, -left)
  if way == "down":
    return Char(text, -high, -low, left, right)
  if way == "left":
    return Char(text, -right, -left, -high, -low)
  return ch


def _raised(run: list[Char]) -> str:
  """A word with "^" before its superscripts, and a gap before a small fraction."""
  out, up = [], False
  height, middle = 0.0, 0.0  # of the last character on the line
  for n, (ch, _, _, low, high) in enumerate(run):
    size, at = high - low, (low + high) / 2
    small = 0 < size < 0.8 * height
    if small and at > middle + 0.08 * height:
      if not up and ch in RAISED:
        rest = n
        while rest < len(run) and run[rest].text.isdigit():
          rest += 1
        fraction = n < rest < len(run) and run[rest].text in "/\u2044"
        out.append(" " if fraction and out[-1].isdigit() else "^")
      up = True
    elif not small:
      height, middle, up = size, at, False
    else:
      up = False
    out.append(ch)
  return "".join(out).replace("^/", "/").replace("^\u2044", "\u2044")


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
        text, left, right, tokens = line[-1]
        line[-1] = Cell(
            f"{text} {w.text}", left, max(right, w.right), (*tokens, w.token))
      else:
        line.append(Cell(w.text, w.left, w.right, (w.token,)))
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
  spans = []
  for start, end in _spans(cells, 3, BETWEEN):
    # the lines of two cells before and after belong to it
    while start and cells[start - 1] >= 2:
      start -= 1
    while end < len(lines) and cells[end] >= 2:
      end += 1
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
    text = ""
    for cell in row:
      at = round((cell.left - start) / width)
      text = text.ljust(max(at, len(text) + 2) if text else at) + cell.text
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

  one, two = count(text), count(plain)
  lost = sum((two - one).values()) + sum((one - two).values())
  return lost <= 2 + 0.01 * sum(two.values())
