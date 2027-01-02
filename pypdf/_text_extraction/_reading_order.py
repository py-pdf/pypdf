"""Put the text of a line with right-to-left text in reading order."""

import math
import re
from itertools import pairwise
from typing import NamedTuple
from unicodedata import bidirectional

from ._interpreter import TextRun

# The kind of a character as one letter, for the patterns below, by its bidirectional character type
# (Unicode Standard Annex #9, Table 4): "L" and "R" are letters of left-to-right and right-to-left
# scripts, "D" is a digit, "S" can separate the digits of a number, like 1,234.50, and "T" can stand
# next to them, like 15%. Brackets of any shape are "(" and ")", and all other characters are "O".
_KINDS = {"L": "L", "R": "R", "AL": "R", "EN": "D", "AN": "D", "ES": "S", "CS": "S", "ET": "T"}
_BRACKET_KINDS = {"(": "(", "[": "(", "{": "(", ")": ")", "]": ")", "}": ")"}

# The parts of right-to-left text that are read from left to right, or any other character alone:
# A number with the signs next to it, like "1,234.50" or "15%"
_NUMBER = "(?<!T)T*D(?:S?D)*T*"
# Left-to-right text up to its last letter, number or pair of brackets, like "5G", "Windows 11" or "API (REST)"
_BRACKETS = r"\([^R()]+\)"
_LEFT_TO_RIGHT_TEXT = rf"(?:{_NUMBER})?L(?:(?:{_BRACKETS}|[^R()])*(?:L|DT*|{_BRACKETS}))?"
_PARTS = re.compile(rf"{_LEFT_TO_RIGHT_TEXT}|{_NUMBER}|.")
# The right-to-left text in a left-to-right line, up to its last letter, and the text between
_RIGHT_TO_LEFT_TEXT = re.compile("R(?:[^L]*R)?|[^R]+")

_MIRRORED = dict(zip("()[]{}<>«»", ")(][}{><»«", strict=True))
# A bracket next to the text that it encloses, with white space on its other side
_BRACKET = re.compile(r"(?<!\S)[(\[{«](?=\S)|(?<=\S)[)\]}»](?!\S)")

# How many times wider than in other text a gap must be to separate two words in letter-spaced text. With less
# than 6, letters that are far apart become words of their own. Values from 6 to 16 give nearly the same text.
_LETTER_SPACED_GAP_FACTOR = 8


class PlacedRun(NamedTuple):
    """A shown string and its place on the line."""

    run: TextRun
    matrix: list[float]  # From text space to the page
    offset: float  # The width of the text since the text matrix was set, in thousandths of a text space unit
    space_threshold: float  # The width from which a gap separates two words, in thousandths of the font size


class _Piece(NamedTuple):
    """The characters of a shown string from left to right, and their place on the line."""

    characters: list[str]
    start: float
    end: float
    minimum_gap: float  # The width from which a gap separates two words


def get_line_in_reading_order(placed_runs: list[PlacedRun], *, is_right_to_left: bool) -> str:
    """
    Get the text of a line that has right-to-left text in reading order.

    Files show such a line from left to right, or word by word or letter by
    letter from right to left. So first order the strings by their places, with a
    space for each gap between two words. This gives the text as on the page, from
    left to right. Then reverse the right-to-left text in it, or the whole line if
    it belongs to a right-to-left paragraph.
    """
    pieces: list[_Piece] = []
    for piece in sorted(_get_pieces(placed_runs), key=lambda piece: piece.start):
        # A space that is covered by other characters cannot be seen
        if not pieces or piece.characters != [" "] or piece.end > pieces[-1].end:
            pieces.append(piece)
    gaps = [after.start - before.end for before, after in pairwise(pieces)]
    # In letter-spaced text, there is a gap after each letter, so only a wide one separates two words
    is_letter_spaced = all(len(piece.characters) == 1 for piece in pieces) and all(
        gap >= after.minimum_gap
        for gap, (before, after) in zip(gaps, pairwise(pieces), strict=True)
        if before.characters != [" "] != after.characters
    )
    characters = pieces[0].characters
    for gap, piece in zip(gaps, pieces[1:], strict=True):
        is_separate = gap > (_LETTER_SPACED_GAP_FACTOR if is_letter_spaced else 1) * piece.minimum_gap
        if is_separate and characters[-1] != " " != piece.characters[0]:
            characters.append(" ")
        characters += piece.characters
    return _undo_display_order(characters, is_right_to_left=is_right_to_left)


def _get_pieces(placed_runs: list[PlacedRun]) -> list[_Piece]:
    """Get the strings with their places, with each combining mark at its letter."""
    pieces: list[_Piece] = []
    marks: list[str] = []  # Combining marks that do not have a letter yet
    for run, (a, b, _, _, x, y), offset, space_threshold in placed_runs:
        length = math.hypot(a, b) or 1.0
        scale = length / 1000
        start = (x * a + y * b) / length + offset * scale
        if marks and pieces and start < pieces[-1].start:
            # The text goes on to the left, so the marks belong to the letter before them
            pieces[-1].characters[-1] += "".join(marks)
            marks = []
        characters: list[str] = []
        texts = [run.codes] if run.is_text else run.font.get_unicode_characters(run.codes)
        for text in filter(None, texts):
            before = characters or (pieces[-1].characters if pieces else [])
            if not _is_mark(text):
                characters.append(text + "".join(reversed(marks)))
                marks = []
            elif before and bidirectional(before[-1][0]) == "L":
                before[-1] += text
            else:
                # From left to right, the marks of a right-to-left letter come before it
                marks.append(text)
        if characters:
            minimum_gap = abs(space_threshold * run.font_size * scale)
            pieces.append(_Piece(characters, start, start + run.advance * scale, minimum_gap))
    if not pieces:
        return [_Piece(marks, 0, 0, 0)]
    pieces[-1].characters[-1] += "".join(marks)
    return pieces


def _is_mark(text: str) -> bool:
    # The Arabic ligatures of two marks have the bidirectional character type of a letter
    return bidirectional(text[0]) == "NSM" or "\ufc5e" <= text[0] <= "\ufc63"


def _undo_display_order(characters: list[str], *, is_right_to_left: bool) -> str:
    """Put characters that are in the order of the page, from left to right, in reading order."""
    if any({"L", "R"} <= {_KINDS.get(bidirectional(c)) for c in text} for text in characters):
        # Some files give one glyph the text of the whole line. Then the places of the letters are not known.
        return "".join(characters)
    # Some files give a shown hyphen the text of a soft hyphen
    types = [bidirectional("-" if text == "\xad" else text[0]) for text in characters]
    if "AL" in types:
        # Next to Arabic letters, "%" and "-" do not belong to the number (rules W2, W4 and W5)
        types = ["ON" if type_ in ("ET", "ES") else type_ for type_ in types]
    kinds = "".join(
        _BRACKET_KINDS.get(text) or _KINDS.get(type_, "O") for text, type_ in zip(characters, types, strict=True)
    )
    # A line that starts and ends with right-to-left text is one, whatever the text before it
    ends = kinds.strip("ST()O")
    if is_right_to_left or ends[:1] == ends[-1:] == "R":
        return _reverse(characters, kinds)
    return "".join(
        _reverse(characters[start:end], kinds[start:end]) if kinds[start] == "R" else "".join(characters[start:end])
        for start, end in (match.span() for match in _RIGHT_TO_LEFT_TEXT.finditer(kinds))
    )


def _reverse(characters: list[str], kinds: str) -> str:
    """Reverse right-to-left text, but not the left-to-right text and the numbers in it."""
    parts = ["".join(characters[slice(*match.span())]) for match in _PARTS.finditer(kinds)]
    parts.reverse()
    # Some files give the text of the shown glyphs, and right-to-left text shows mirrored brackets
    mirrored_parts = [_MIRRORED.get(part, part) for part in parts]
    return "".join(max(parts, mirrored_parts, key=_count_enclosing_brackets))


def _count_enclosing_brackets(parts: list[str]) -> int:
    """Count the brackets that stand the right way round, but not those in left-to-right text."""
    return len(_BRACKET.findall("".join(part if len(part) == 1 else "1" for part in parts)))
