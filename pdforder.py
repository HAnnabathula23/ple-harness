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

"""Puts what was added to a PDF later into the lines where it stands.

Who corrects a date in a finished PDF adds the new text behind everything else in
the file, and what a form's fields hold is not in the page's text at all. In the
file's order "Date of test:" then looks empty, and the date follows after the
page's last line. This module finds for each such piece of text the word beside,
above or below it that it belongs to.
"""

from __future__ import annotations

import collections
from typing import NamedTuple

import pdfgrid

Word = pdfgrid.Word

# in heights of a line: two words this close follow each other, a line this far
# below another one goes on with it
CLOSE = 0.8
NEXT = 3.0
# and what "Date:" is the name of may stand this far from it
NAMED = 12.0
# height of the bands in which the pieces of a page are looked up
BAND = 4.0
# most pieces of a page that are looked at
MOST = 6_000


class Block(NamedTuple):
  """Tokens that move together, and whether they are lines of their own."""

  start: int
  end: int
  apart: bool


class Piece(NamedTuple):
  """Words that follow each other in the file and stand side by side."""

  start: int  # its first token
  end: int  # behind its last token
  left: float
  right: float
  low: float
  high: float
  blank: bool  # a line to write on
  name: bool  # it ends with a colon

  @property
  def middle(self) -> float:
    return (self.low + self.high) / 2

  @property
  def size(self) -> float:
    return self.high - self.low


def moves(
    tokens: list[str],
    words: list[Word],
    boxes: set[int],
    texts: set[int],
    empty: list[Word],
) -> tuple[dict[int, list[Block]], dict[int, list[Block]]]:
  """Finds the places of what the file has too late.

  Args:
    tokens: The page's words and white space, in the file's order; a form's
      fields follow after them.
    words: Those of its words that are not in a table.
    boxes: The tokens of fields to tick.
    texts: The tokens of other fields.
    empty: The fields that hold nothing.

  Returns:
    For a word's token, what belongs behind it; and what belongs in front of it.
  """
  pieces = _pieces(tokens, words)
  behind = collections.defaultdict(list)
  ahead = collections.defaultdict(list)
  if len(pieces) > MOST:
    return {}, {}
  page = _Page(pieces, empty)
  n, where = 0, ""
  while n < len(pieces):
    piece = pieces[n]
    n += 1
    if piece.start in boxes:
      where, token = page.of_box(piece)
      apart = False
    elif piece.start in texts:
      where, token = page.of_field(piece, texts)
      apart = False
    else:
      where, token, apart, count = page.of_text(n - 1, bool(where))
      if where:
        n += count - 1
    if where:
      block = Block(piece.start, pieces[n - 1].end, apart)
      (behind if where == "behind" else ahead)[token].append(block)
  place = {p.start: (-round(p.middle / 3), p.left) for p in pieces}
  for some in (*behind.values(), *ahead.values()):
    some.sort(key=lambda b: place[b.start])
  return dict(behind), dict(ahead)


def _pieces(tokens: list[str], words: list[Word]) -> list[Piece]:
  runs: list[list[Word]] = []
  for w in words:
    if runs:
      last = runs[-1][-1]
      size = min(last.high - last.low, w.high - w.low)
      if (
          _level(last, w) and -0.3 * size <= w.left - last.right <= size
          and _blank(last.text) == _blank(w.text)
          and not any(t and not t.isspace() for t in tokens[last.token + 1 : w.token])
      ):
        runs[-1].append(w)
        continue
    runs.append([w])
  return [
      Piece(
          run[0].token, run[-1].token + 1,
          min(w.left for w in run), max(w.right for w in run),
          min(w.low for w in run), max(w.high for w in run),
          all(_blank(w.text) for w in run), run[-1].text.endswith(":"))
      for run in runs]


def _blank(text: str) -> bool:
  return len(text) >= 3 and not text.strip("_.\u2026")


def _level(one: Word | Piece, two: Word | Piece) -> bool:
  """Whether two pieces stand on the same line."""
  shared = min(one.high, two.high) - max(one.low, two.low)
  return shared >= 0.6 * min(one.high - one.low, two.high - two.low)


def _shared(one: Word | Piece, two: Word | Piece) -> bool:
  """Whether one stands above the other."""
  shared = min(one.right, two.right) - max(one.left, two.left)
  return shared > 0.3 * min(one.right - one.left, two.right - two.left)


class _Page:
  """The pieces of a page, to be found by their place."""

  def __init__(self, pieces: list[Piece], empty: list[Word]):
    self.pieces = pieces
    self.number = {p.start: n for n, p in enumerate(pieces)}
    self.empty = empty
    self.bands = collections.defaultdict(list)
    for n, p in enumerate(pieces):
      self.bands[int(p.middle // BAND)].append(n)

  def _near(self, piece: Piece, low: float, high: float) -> list[Piece]:
    """The pieces with their middles between two heights."""
    return [
        self.pieces[n]
        for band in range(int(low // BAND), int(high // BAND) + 1)
        for n in self.bands.get(band, ())
        if self.pieces[n].start != piece.start]

  def _line(self, piece: Piece) -> list[Piece]:
    reach = max(piece.size, 12)
    return [p for p in self._near(piece, piece.middle - reach, piece.middle + reach)
            if _level(p, piece)]

  def _above(self, piece: Piece, reach: float) -> list[Piece]:
    """What stands above it, the nearest line first, from the left."""
    found = [
        p for p in self._near(piece, piece.high - 0.2 * piece.size, piece.high + reach + 20)
        if p.start < piece.start and not p.blank and _shared(p, piece)
        and -0.3 * p.size <= p.low - piece.high <= reach]
    return sorted(found, key=lambda p: (round(p.middle / 3), p.left))

  def _below(self, piece: Piece, reach: float) -> list[Piece]:
    found = [
        p for p in self._near(piece, piece.low - reach - 20, piece.low + 0.2 * piece.size)
        if p.start < piece.start and not p.blank and _shared(p, piece)
        and -0.3 * p.size <= piece.low - p.high <= reach]
    return sorted(found, key=lambda p: (-round(p.middle / 3), p.left))

  def of_box(self, box: Piece) -> tuple[str, int]:
    """A box to tick belongs to the nearest word beside it."""
    line = [p for p in self._line(box) if p.start < box.start and not p.blank]
    reach = 3 * max(box.size, 8)
    right = [p for p in line if -2 <= p.left - box.right <= reach]
    left = [p for p in line if -2 <= box.left - p.right <= reach]
    if right and (not left or min(p.left for p in right) - box.right
                  <= box.left - max(p.right for p in left)):
      return "ahead", min(right, key=lambda p: p.left).start
    if left:
      return "behind", max(left, key=lambda p: p.right).end - 1
    return "", 0

  def of_field(self, field: Piece, fields: set[int]) -> tuple[str, int]:
    """What a field holds belongs behind its label: beside it, above or below."""
    line = [p for p in self._line(field) if not p.blank]
    if any(p.start not in fields and _over(p, field) for p in line):
      return "", 0  # printed there, too
    left = [p for p in line if p.right <= field.left + 3 and p.start < field.start]
    label = max(left, key=lambda p: p.right, default=None)
    if label and label.start not in fields and not any(
        _level(e, field) and label.right - 3 <= e.left and e.right <= field.left + 3
        for e in self.empty):
      return "behind", label.end - 1
    above = self._above(field, 1.2 * field.size)
    if above:
      near = [p for p in above if _level(p, above[0])]
      return "behind", near[-1].end - 1
    below = self._below(field, field.size)
    if below:
      return "ahead", below[0].start
    if label:
      return "behind", label.end - 1
    return "", 0

  def of_text(self, n: int, moved: bool) -> tuple[str, int, bool, int]:
    """The place of a piece that the file has after what stands around it.

    Args:
      n: Its number.
      moved: Whether the piece before it goes to another place.

    Returns:
      "behind" or "ahead", the word it belongs to, whether it is a line of its
      own, and how many pieces from this one on go there.
    """
    nothing = "", 0, False, 0
    piece = self.pieces[n]
    if not n or piece.blank:
      return nothing
    follows = _follows(self.pieces[n - 1], piece)
    line = [p for p in self._line(piece) if p.start < piece.start]
    if any(_over(p, piece) for p in line if not p.blank):
      return nothing  # drawn twice, or over each other
    if follows and not moved and abs(self.pieces[n - 1].left - piece.left) < 3:
      return nothing  # the next line of a text in a column
    size = piece.size
    line = [p for p in line if not p.blank or not _over(p, piece)]
    left = [p for p in line if p.right <= piece.left + 0.3 * size]
    word = max(left, key=lambda p: p.right, default=None)
    if word and piece.left - word.right <= size * (NAMED if word.name else CLOSE):
      if self.number[word.start] == n - 1 or word.blank:
        return nothing
      after = self._after(self.number[word.start], piece)
      return "behind", word.end - 1, False, self._count(n, after)[0]
    right = [p for p in line if not p.blank
             and -0.3 * size <= p.left - piece.right <= CLOSE * size]
    if right:
      return "ahead", min(right, key=lambda p: p.left).start, False, 1
    if line or follows:
      return nothing  # beside something else: a table, or another column
    above, below = self._above(piece, NEXT * size), self._below(piece, NEXT * size)
    if above:
      last = max(self.number[p.start] for p in above if _level(p, above[0]))
      top = above[0].high + 2 * size
      # with what stands beside it: a value beside the two lines of its name
      while last + 1 < n and piece.high < self.pieces[last + 1].middle < top:
        last += 1
      after = self._after(last, piece)
      count, whole = self._count(n, after)
      if last != n - 1 and whole and not (after and _level(after, piece)):
        return "behind", self.pieces[last].end - 1, True, count
    if below:
      first = self.number[below[0].start]
      while first and _level(self.pieces[first - 1], self.pieces[first]):
        first -= 1
      count, whole = self._count(n, self.pieces[first])
      if whole and (not first or self.pieces[first - 1].middle > piece.high):
        return "ahead", self.pieces[first].start, True, count
    return nothing

  def _after(self, n: int, piece: Piece) -> Piece | None:
    """What the file has behind a piece."""
    n += 1
    return self.pieces[n] if n < self.number[piece.start] else None

  def _count(self, n: int, after: Piece | None) -> tuple[int, bool]:
    """How many lines from this one on stand together before `after` begins.

    Returns:
      Their number, and whether the file has nothing behind them that a reader
      would look for there: a heading must not lose its list.
    """
    count, start = 1, self.pieces[n].start
    while n + count < len(self.pieces):
      last, piece = self.pieces[n + count - 1], self.pieces[n + count]
      if not _follows(last, piece) or piece.blank:
        break
      if after and _shared(after, piece) and piece.low < after.middle < last.low:
        # what was added to two lines one below the other
        return count, any(p.start < start for p in self._line(piece))
      if any(p.start < start and not p.blank for p in self._line(piece)):
        return count, False
      count += 1
    return count, True


def _over(one: Piece, two: Piece) -> bool:
  """Whether two pieces of a line cover the same part of it."""
  shared = min(one.right, two.right) - max(one.left, two.left)
  return shared > 0.3 * min(one.size, two.size)


def _follows(one: Piece, two: Piece) -> bool:
  """Whether a piece is where a reader looks after another one."""
  size = max(one.size, two.size)
  if _level(one, two):
    return two.left >= one.right - 0.3 * size
  down = one.middle - two.middle
  return 0 < down <= NEXT * size and (
      _shared(one, two) or one.left - 6 * size <= two.left <= one.right + 4 * size)
