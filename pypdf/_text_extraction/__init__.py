"""
Code related to text extraction.

Some parts are still in _page.py. In doubt, they will stay there.
"""

import math
import re
from collections import OrderedDict
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from typing import Any, Literal

from .._utils import RTL_CHARACTER_RANGES, is_char_neutral, is_char_rtl, logger_warning
from ..constants import PageAttributes, Resources
from ..generic import (
    ContentStream,
    DictionaryObject,
    IndirectObject,
    NameObject,
    create_string_object,
    is_null_or_none,
)
from ..generic._font import Font

CUSTOM_RTL_MIN: str = ""
CUSTOM_RTL_MAX: str = ""
CUSTOM_RTL_SPECIAL_CHARS: str = ""
LAYOUT_NEW_BT_GROUP_SPACE_WIDTHS: int = 5
UNICODE_LOWER_LIMIT = 0
UNICODE_UPPER_LIMIT = 0x10FFFF
RTL_CHARACTER_PATTERN = re.compile("[" + "".join(f"{start}-{end}" for start, end in RTL_CHARACTER_RANGES) + "]")

# The operators that can add text: the text-showing operators (ISO 32000-2:2020,
# 9.4.3, Table 107) and Do, which can paint a form XObject with text (8.8.1, Table 86).
# The bytes may also occur in strings, names or inline image data; that only
# means that the content stream is parsed.
_TEXT_OPERATORS = (b"Tj", b"TJ", b"Do", b"'", b'"')
# Searching for their first bytes and comparing the next byte is faster than
# searching for the alternation Tj|TJ|Do|'|" in content streams with many graphics.
_TEXT_OPERATOR_START = re.compile(rb"[TD'\"]")


class OrientationNotFoundError(Exception):
    pass


def set_custom_rtl(
    _min: str | int | None = "",
    _max: str | int | None = "",
    specials: str | list[int] | None = None,
) -> tuple[str, str, str]:
    """
    Change the Right-To-Left and special characters custom parameters.

    Args:
        _min: The new minimum value for the range of custom characters that
            will be written right to left.
            If set to ``None``, the value will not be changed.
            If set to a valid integer, it will be converted to its corresponding character.
            The default value is "", which sets no additional range to be converted.
        _max: The new maximum value for the range of custom characters that will
            be written right to left.
            If set to ``None``, the value will not be changed.
            If set to a valid integer, it will be converted to its corresponding character.
            The default value is "", which sets no additional range to be converted.
        specials: The new list of special characters to be inserted in the
            current insertion order.
            If set to ``None``, the current value will not be changed.
            If set to a string, it will be converted to a list of ASCII codes.
            The default value is an empty list.

    Returns:
        A tuple containing the new values for ``CUSTOM_RTL_MIN``,
        ``CUSTOM_RTL_MAX``, and ``CUSTOM_RTL_SPECIAL_CHARS``.

    """
    global CUSTOM_RTL_MIN, CUSTOM_RTL_MAX, CUSTOM_RTL_SPECIAL_CHARS
    if isinstance(_min, int):
        CUSTOM_RTL_MIN = chr(_min) if UNICODE_LOWER_LIMIT <= _min <= UNICODE_UPPER_LIMIT else ""
    elif isinstance(_min, str):
        CUSTOM_RTL_MIN = _min
    if isinstance(_max, int):
        CUSTOM_RTL_MAX = chr(_max) if UNICODE_LOWER_LIMIT <= _max <= UNICODE_UPPER_LIMIT else ""
    elif isinstance(_max, str):
        CUSTOM_RTL_MAX = _max
    if isinstance(specials, str):
        CUSTOM_RTL_SPECIAL_CHARS = specials
    elif isinstance(specials, list):
        CUSTOM_RTL_SPECIAL_CHARS = "".join(
            chr(char) for char in specials if UNICODE_LOWER_LIMIT <= char <= UNICODE_UPPER_LIMIT
        )
    return CUSTOM_RTL_MIN, CUSTOM_RTL_MAX, CUSTOM_RTL_SPECIAL_CHARS


def mult(
    m: list[float],
    n: (
        list[float] |
        Mapping[int | Literal["is_text", "is_render"], float | bool]
    ),
) -> list[float]:
    return [
        m[0] * n[0] + m[1] * n[2],
        m[0] * n[1] + m[1] * n[3],
        m[2] * n[0] + m[3] * n[2],
        m[2] * n[1] + m[3] * n[3],
        m[4] * n[0] + m[5] * n[2] + n[4],
        m[4] * n[1] + m[5] * n[3] + n[5],
    ]


def orient(m: list[float]) -> int:
    if m[3] > 1e-6:
        return 0
    if m[3] < -1e-6:
        return 180
    if m[1] > 0:
        return 90
    return 270


def crlf_space_check(  # noqa: PLR0913, PLR0917
    text: str,
    cmtm_prev: tuple[list[float], list[float]],
    cmtm_matrix: tuple[list[float], list[float]],
    memo_cmtm: tuple[list[float], list[float]],
    font_resource: DictionaryObject | None,
    orientations: tuple[int, ...],
    output: str,
    font_size: float,
    visitor_text: Callable[[Any, Any, Any, Any, Any], None] | None,
    str_widths: float,
    spacewidth: float,
    str_height: float,
    line_span: tuple[int, float, float] | None,
) -> tuple[str, str, list[float], list[float], tuple[int, float, float] | None]:
    cm_prev = cmtm_prev[0]
    tm_prev = cmtm_prev[1]
    cm_matrix = cmtm_matrix[0]
    tm_matrix = cmtm_matrix[1]
    memo_cm = memo_cmtm[0]
    memo_tm = memo_cmtm[1]

    m_prev = mult(tm_prev, cm_prev)
    m = mult(tm_matrix, cm_matrix)
    orientation = orient(m)
    delta_x = m[4] - m_prev[4]
    delta_y = m[5] - m_prev[5]
    # Table 108 of the 1.7 reference ("Text positioning operators")
    # delta_x/delta_y are expressed in the coordinate system produced by
    # text matrix x current transformation matrix, so the scaling factors
    # they get compared against have to be taken from the same combined
    # matrices instead of the text matrices alone.
    scale_prev_x = math.sqrt(m_prev[0]**2 + m_prev[1]**2)
    scale_prev_y = math.sqrt(m_prev[2]**2 + m_prev[3]**2)
    scale_y = math.sqrt(m[2]**2 + m[3]**2)
    cm_prev = m

    if orientation not in orientations:
        raise OrientationNotFoundError
    if orientation in (0, 180):
        moved_height: float = delta_y
        moved_width: float = delta_x
    elif orientation in (90, 270):
        moved_height = delta_x
        moved_width = delta_y
    # Keep track of the baseline range of the current extracted line. A centered
    # row label can fall between the two baselines of a wrapped cell (#4130), so
    # comparing only with the immediately preceding fragment can incorrectly
    # insert a line break. Use the established baseline range for that case.
    axis_index = 5 if orientation in (0, 180) else 4
    axis = m[axis_index]
    if line_span is None or line_span[0] != axis_index:
        distance = abs(moved_height)
    else:
        lower, upper = line_span[1], line_span[2]
        distance = 0.0 if lower <= axis <= upper else min(abs(axis - lower), abs(axis - upper))
    # The last character of output + text, without copying both strings.
    last = (text or output)[-1:]
    threshold = 0.8 * min(str_height * scale_prev_y, font_size * scale_y)
    if distance > threshold:
        if last not in ("", "\n"):
            output += text + "\n"
            if visitor_text is not None:
                visitor_text(
                    text + "\n",
                    memo_cm,
                    memo_tm,
                    font_resource,
                    font_size,
                )
            text = ""
        line_span = (axis_index, axis, axis)
    else:
        # A fragment kept on this line only by the line span moved to another
        # baseline, so comparing its horizontal gap with the previous fragment
        # would miss the word separation (#4254).
        moved_to_other_baseline = abs(moved_height) > threshold
        if (
            (moved_to_other_baseline or moved_width >= (spacewidth + str_widths) * scale_prev_x)
            and last not in ("", " ")
        ):
            text += " "
        if last in ("", "\n") or line_span is None or line_span[0] != axis_index:
            line_span = (axis_index, axis, axis)
        else:
            line_span = (axis_index, min(line_span[1], axis), max(line_span[2], axis))
    tm_prev = tm_matrix.copy()
    cm_prev = cm_matrix.copy()
    return text, output, cm_prev, tm_prev, line_span


def measure_shown_string(
    operand: str | bytes,
    font: Font,
    font_size: float,
    character_spacing: float,
    word_spacing: float,
    horizontal_scaling: float,
) -> tuple[str, bool, float]:
    """
    Get the character codes of a shown string and how far they move the text position.

    Args:
        operand: The string of the text-showing operator.
        font: The font used to show the string.
        font_size: The font size Tfs.
        character_spacing: The character spacing Tc.
        word_spacing: The word spacing Tw.
        horizontal_scaling: The horizontal scaling Th, the operand of Tz divided by 100.

    Returns:
        The character codes, or the operand itself if it is a str; whether the
        operand is a str; and the advance in thousandths of a text space unit.

    """
    if not isinstance(operand, str):
        codes = font.decode(operand)
        advance = font.get_advance(
            codes,
            font_size=font_size,
            character_spacing=character_spacing,
            word_spacing=word_spacing,
            horizontal_scaling=horizontal_scaling,
        )
        return codes, False, advance
    # A str operand, like the " " that plain mode adds for a gap in a TJ
    # array, has no codes: the glyph widths are those of its characters, and
    # no spacing applies.
    return operand, True, font.get_advance(operand, font_size=font_size) * horizontal_scaling


def get_display_str(
    text: str,
    cm_matrix: list[float],
    tm_matrix: list[float],
    font_resource: DictionaryObject | None,
    font: Font,
    codes: str,
    font_size: float,
    rtl_dir: bool,
    visitor_text: Callable[[Any, Any, Any, Any, Any], None] | None,
    *,
    is_actual_text: bool = False,
) -> tuple[str, bool, str]:
    """
    Add the text of the character ``codes`` to ``text`` in display order.

    Returns:
        A tuple containing the current text run, its direction, and any text runs completed
        because of a direction change. The completed runs precede the current run in display order.

    """
    # "\u0590 - \u08FF \uFB50 - \uFDFF"
    # Replacement text is already in logical order. Treat it as one unit.
    characters = [codes] if is_actual_text else font.get_unicode_characters(codes)
    if not rtl_dir and not (CUSTOM_RTL_MIN and CUSTOM_RTL_MAX):
        # Without a right-to-left character, all characters are appended in order.
        appended_text = "".join(characters)
        if RTL_CHARACTER_PATTERN.search(appended_text) is None:
            return text + appended_text, rtl_dir, ""

    completed_text: list[str] = []
    neutral_cache: dict[str, bool] = {}
    rtl_cache: dict[str, bool] = {}
    # Characters are only ever prepended in a right-to-left run and appended in a
    # left-to-right run. Collect them and join once, as building the string one
    # prepended character at a time takes quadratic time.
    run_parts = [text]

    def clear_character_caches() -> None:
        neutral_cache.clear()
        rtl_cache.clear()

    def get_run_text() -> str:
        return "".join(reversed(run_parts)) if rtl_dir else "".join(run_parts)

    for part in characters:
        x = part
        if is_actual_text:
            # The first directional character determines where to put the whole span.
            x = next((c for c in part if not is_char_neutral(c, CUSTOM_RTL_SPECIAL_CHARS)), "")
        # Test whether x is a sequence of bytes; ex: habibi.pdf
        if len(x) == 1:
            if x not in neutral_cache:
                neutral_cache[x] = is_char_neutral(x, CUSTOM_RTL_SPECIAL_CHARS)
            if neutral_cache[x]:
                # Cases where the current inserting order is kept
                run_parts.append(part)
            else:
                if x not in rtl_cache:
                    rtl_cache[x] = is_char_rtl(x, CUSTOM_RTL_MIN, CUSTOM_RTL_MAX)
                if rtl_cache[x] != rtl_dir:
                    # The direction changes: right-to-left or left-to-right characters
                    text = get_run_text()
                    rtl_dir = rtl_cache[x]
                    if visitor_text is not None:
                        visitor_text(text, cm_matrix, tm_matrix, font_resource, font_size)
                        clear_character_caches()
                    completed_text.append(text)
                    run_parts = []
                run_parts.append(part)
        else:
            # Treat a sequence of bytes as a neutral character.
            run_parts.append(part)
    return get_run_text(), rtl_dir, "".join(completed_text)


def _has_text_operator(data: bytes) -> bool:
    """Return whether the bytes contain an operator that can add text."""
    for match in _TEXT_OPERATOR_START.finditer(data):
        start = match.start()
        if data[start : start + 2] in _TEXT_OPERATORS or match[0] in _TEXT_OPERATORS:
            return True
    return False


def _get_content_stream_for_text(
    obj: DictionaryObject, pdf: Any, content_key: str | None, *, has_visitor: bool
) -> ContentStream | None:
    """
    Return the content stream to extract text from, or None if it cannot give any text.

    Content without text, e.g. a figure, gives no text either. It is only parsed if
    a visitor has to see its operators.
    """
    try:
        content = obj[content_key].get_object() if isinstance(content_key, str) else obj
        if not isinstance(content, ContentStream):
            content = ContentStream(content, pdf, "bytes")
    except (AttributeError, KeyError):  # no content can be extracted (certainly empty page)
        return None
    if not has_visitor and not _has_text_operator(content.get_data()):
        return None
    return content


def _get_page_resources(obj: Any, inherit: bool = True) -> DictionaryObject:
    """
    Return the /Resources, or an empty dictionary if missing or malformed.

    With ``inherit=False``, only the /Resources set on the page itself are used,
    not those inherited from its parents.
    """
    if inherit:
        resources = obj.get_inherited(key=PageAttributes.RESOURCES, default=DictionaryObject())
    else:
        resources = obj.get(PageAttributes.RESOURCES)
    if is_null_or_none(resources):
        return DictionaryObject()
    resources = resources.get_object()
    if not isinstance(resources, DictionaryObject):
        logger_warning(
            "Page resources are not a dictionary: %(resources)s",
            source=__name__,
            resources=resources,
        )
        return DictionaryObject()
    return resources


def _get_font_resources(resources: Any) -> DictionaryObject:
    """Return the /Font resources, or an empty dictionary if missing or malformed."""
    fonts = resources.get(Resources.FONT)
    if is_null_or_none(fonts):
        return DictionaryObject()
    fonts = fonts.get_object()
    if not isinstance(fonts, DictionaryObject):
        logger_warning(
            "Font resources are not a dictionary: %(fonts)s",
            source=__name__,
            fonts=fonts,
        )
        return DictionaryObject()
    return fonts


class FontCache:
    """
    The Font of each font dictionary that text extraction has read.

    Pages and form XObjects mostly share a few font dictionaries, and creating
    a Font parses the /ToUnicode, /Encoding and widths of its dictionary. A
    Font from the cache is shared, so it must not be changed.
    """

    # The limit for the total size of the fonts, which then take less than 200 MB
    MAXIMUM_SIZE = 1_000_000

    def __init__(self) -> None:
        # The font dictionary, its Font (None if it cannot be created) and size, by the
        # id of the font dictionary. The least recently used font comes first.
        self._fonts: OrderedDict[int, tuple[DictionaryObject, Font | None, int]] = OrderedDict()
        self._size = 0

    def __reduce__(self) -> tuple[type["FontCache"], tuple[()]]:
        """Copy the cache as an empty one, as copied font dictionaries have other ids."""
        return FontCache, ()

    def get_font(self, font_dictionary: DictionaryObject) -> Font | None:
        """Get the Font of a font dictionary, or None if it cannot be created."""
        if id(font_dictionary) in self._fonts:
            self._fonts.move_to_end(id(font_dictionary))
            return self._fonts[id(font_dictionary)][1]
        font = None
        size = 10  # Even an empty font takes about 1 kB, as much as 10 characters
        with suppress(AttributeError, TypeError):
            font = Font.from_font_resource(font_dictionary)
            size += len(font.name) + len(font.sub_type) + len(font.character_widths)
            # A /ToUnicode CMap can map one code to many characters
            size += sum(max(1, len(text)) for text in font.character_map.values())
            if isinstance(font.encoding, dict):
                size += len(font.encoding)
        self._fonts[id(font_dictionary)] = (font_dictionary, font, size)
        self._size += size
        return font

    def limit_size(self, used_count: int = 0) -> None:
        """Remove the least recently used fonts above the limit, but not the last used_count ones."""
        while self._size > self.MAXIMUM_SIZE and len(self._fonts) > used_count:
            self._size -= self._fonts.popitem(last=False)[1][2]


@contextmanager
def get_font_cache(pdf: Any) -> Iterator[FontCache]:
    """
    Get the font cache for one text extraction from pdf.

    The objects of a reader do not change, so it keeps its fonts for all pages.
    Those of a writer can change, so its fonts are only kept for one extraction.
    """
    font_cache = getattr(pdf, "_font_cache", None) or FontCache()
    try:
        yield font_cache
    finally:
        font_cache.limit_size()


def _create_fonts(font_resources: DictionaryObject, font_cache: FontCache) -> dict[str, Font]:
    """
    Create a Font for every entry of a /Font resource dictionary.

    Both text extraction modes use this, so that they read the same fonts. An
    entry that is not a font dictionary, or whose Font cannot be created, is
    skipped. The fonts come from the cache, so they must not be changed.

    Returns:
        The Font objects, keyed by font name.

    """
    fonts: dict[str, Font] = {}
    used_ids: set[int] = set()
    for font_name in font_resources:
        font_dictionary = font_resources[font_name]
        if not isinstance(font_dictionary, DictionaryObject):
            continue
        used_ids.add(id(font_dictionary))
        font = font_cache.get_font(font_dictionary)
        if font is not None:
            fonts[font_name] = font
    # The used fonts stay, as a form XObject that is painted again needs them again
    font_cache.limit_size(used_count=len(used_ids))
    return fonts


def _get_properties_resource(resources: DictionaryObject) -> DictionaryObject | None:
    """Return the /Properties dictionary from resources, if present."""
    properties_raw = resources.get("/Properties")
    properties_obj = (
        properties_raw.get_object()
        if isinstance(properties_raw, IndirectObject)
        else properties_raw
    )
    return properties_obj if isinstance(properties_obj, DictionaryObject) else None


@dataclass
class _ActualTextEntry:
    text: str
    emitted: bool = False


def _extract_actual_text(
    operands: list[Any], properties: DictionaryObject | None = None
) -> str | None:
    """Return the decoded /ActualText value from a BDC operand list, if present."""
    if len(operands) < 2:
        return None
    props = operands[1]
    if isinstance(props, NameObject) and properties is not None:
        props = properties.get(props)
        if isinstance(props, IndirectObject):
            props = props.get_object()
    if not isinstance(props, DictionaryObject):
        return None
    raw = props.get("/ActualText")
    if isinstance(raw, IndirectObject):
        raw = raw.get_object()
    if isinstance(raw, bytes):
        raw = create_string_object(raw)
    # Some producers replace a visible space with a line feed. Keep the
    # original glyphs for control-only values, but honor an empty replacement.
    if not isinstance(raw, str) or (raw and all(ord(char) < 32 for char in raw)):
        return None
    return str(raw)


class _ActualTextTracker:
    """Track nested marked-content sequences (BMC/BDC/EMC) and /ActualText (ISO 32000-1 14.9.4)."""

    def __init__(self, properties: DictionaryObject | None = None) -> None:
        self._properties = properties
        self._stack: list[_ActualTextEntry | None] = []
        self._active: _ActualTextEntry | None = None

    def begin_bmc(self) -> None:
        self._stack.append(None)

    def begin_bdc(self, operands: list[Any]) -> None:
        if self._active is not None:
            # An outer /ActualText replaces the entire enclosed sequence.
            self._stack.append(None)
            return
        actual_text = _extract_actual_text(operands, self._properties)
        if actual_text is not None:
            entry = _ActualTextEntry(actual_text)
            self._stack.append(entry)
            self._active = entry
        else:
            self._stack.append(None)

    def end_emc(self) -> None:
        if not self._stack:
            return
        popped = self._stack.pop()
        if popped is self._active:
            self._active = None

    def process_operation(self, op: bytes, operands: list[Any]) -> None:
        """Update marked-content state for BMC, BDC, or EMC operators."""
        if op == b"BMC":
            self.begin_bmc()
        elif op == b"BDC":
            self.begin_bdc(operands)
        else:
            self.end_emc()

    def consume(self) -> str | None:
        """Return replacement text if inside an /ActualText sequence, else None."""
        if self._active is None:
            return None
        if not self._active.emitted:
            self._active.emitted = True
            return self._active.text
        return ""
