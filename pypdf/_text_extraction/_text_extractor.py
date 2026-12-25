# Copyright (c) 2006, Mathieu Fenniak
# Copyright (c) 2007, Ashish Kulkarni <kulkarni.ashish@gmail.com>
#
# All rights reserved.
#
# Redistribution and use in source and binary forms, with or without
# modification, are permitted provided that the following conditions are
# met:
#
# * Redistributions of source code must retain the above copyright notice,
# this list of conditions and the following disclaimer.
# * Redistributions in binary form must reproduce the above copyright notice,
# this list of conditions and the following disclaimer in the documentation
# and/or other materials provided with the distribution.
# * The name of the author may not be used to endorse or promote products
# derived from this software without specific prior written permission.
#
# THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"
# AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
# IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE
# ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT OWNER OR CONTRIBUTORS BE
# LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR
# CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF
# SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS
# INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN
# CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE)
# ARISING IN ANY WAY OUT OF THE USE OF THIS SOFTWARE, EVEN IF ADVISED OF THE
# POSSIBILITY OF SUCH DAMAGE.

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from itertools import chain
from typing import Any, NamedTuple

from ..generic import DictionaryObject, NameObject, TextStringObject
from ..generic._font import Font
from . import OrientationNotFoundError, crlf_space_check, get_display_str, measure_shown_string, mult, orient
from ._interpreter import TextState


class _FontState(NamedTuple):
    """Font values the line and word-gap checks use for the text shown before a move."""

    font_resource: DictionaryObject | None
    font_size: float
    synthetic_space_threshold: float
    str_height: float


@dataclass
class _PendingMove:
    """A Td, Tm or T* that no text has been shown after yet."""

    str_widths: float  # Width of the text shown before the first of the moves
    font_state: _FontState  # Font values at the first of the moves


class TextExtraction:
    """
    A class to handle PDF text extraction operations.

    This class encapsulates all the state and operations needed for extracting
    text from PDF content streams, replacing the nested functions and nonlocal
    variables in the original implementation.
    """

    def __init__(self) -> None:
        # The CTM and the text state, which q saves and Q restores, and the text matrix
        self.state = TextState()

        # Store the last modified matrices; can be an intermediate position
        self.cm_prev: list[float] = [1.0, 0.0, 0.0, 1.0, 0.0, 0.0]
        self.tm_prev: list[float] = [1.0, 0.0, 0.0, 1.0, 0.0, 0.0]

        # Store the position at the beginning of building the text
        self.memo_cm: list[float] = [1.0, 0.0, 0.0, 1.0, 0.0, 0.0]
        self.memo_tm: list[float] = [1.0, 0.0, 0.0, 1.0, 0.0, 0.0]

        # The threshold between kerning and a synthetic space, set to 0.475 * space_width.
        # Will be set correctly at first Tf.
        self._synthetic_space_threshold: float = 119
        # The synthetic space threshold from before the last Tf operation
        self._previous_synthetic_space_threshold: float | None = None
        self._actual_str_size: dict[str, float] = {
            "str_widths": 0.0,
            "str_height": 0.0,
        }  # will be set to string length calculation result
        # Width of the last character shown, in the unit of str_widths
        self._last_width: float = 0.0
        # (axis index, min, max) of baselines kept on the current extracted line.
        self._line_span: tuple[int, float, float] | None = None
        # A Td, Tm or T* that no text has been shown after yet, see move_text_position.
        self._pending_move: _PendingMove | None = None

        # Text extraction variables
        self.text: str = ""
        self.output: str = ""
        self.rtl_dir: bool = False  # right-to-left
        self.orientations: tuple[int, ...] = (0, 90, 180, 270)
        self.visitor_text: Callable[[Any, Any, Any, Any, Any], None] | None = None

    def initialize_extraction(
        self,
        orientations: tuple[int, ...] = (0, 90, 180, 270),
        visitor_text: Callable[[Any, Any, Any, Any, Any], None] | None = None,
    ) -> None:
        """Initialize the extractor with extraction parameters."""
        self.orientations = orientations
        self.visitor_text = visitor_text

        # Reset state
        self.text = ""
        self.output = ""
        self.rtl_dir = False
        self._line_span = None
        self._pending_move = None

    def compute_str_widths(self, str_widths: float) -> float:
        return str_widths / 1000

    def finish(self) -> str:
        """Add the text that is still pending and return the whole text."""
        self.output += self.text
        if self.text != "" and self.visitor_text is not None:
            self.visitor_text(self.text, self.memo_cm, self.memo_tm, self.state.font_resource, self.state.font_size)
        return self.output

    def begin_xobject(self) -> None:
        """Handle Do, before the XObject: end the text with a line break."""
        self.output += self.text
        if self.visitor_text is not None:
            self.visitor_text(self.text, self.memo_cm, self.memo_tm, self.state.font_resource, self.state.font_size)
        if self.output and self.output[-1] != "\n":
            self.output += "\n"
            if self.visitor_text is not None:
                self.visitor_text("\n", self.memo_cm, self.memo_tm, self.state.font_resource, self.state.font_size)

    def create_form_extractor(self) -> "TextExtraction":
        """Create the TextExtraction that builds the text of a form XObject."""
        extractor = TextExtraction()
        extractor.initialize_extraction(self.orientations, self.visitor_text)
        return extractor

    def add_form_text(self, extractor: "TextExtraction") -> None:
        """Add the text of a form XObject, built by create_form_extractor()."""
        # Each text piece inside the form has already been reported via visitor_text
        # while the form was being interpreted (issue #4079).
        self.output += extractor.finish()

    def end_xobject(self) -> None:
        """Handle the end of Do, whether the XObject could be read or not."""
        self.text = ""
        self.memo_cm = self.state.cm_matrix.copy()
        self.memo_tm = self.state.tm_matrix.copy()

    def move_text_position(self) -> None:
        """Handle a move of the text position, after the text matrix changed."""
        # A move only matters once text is shown from the new position, so it is compared then:
        # a move that is not followed by text, like the T* that ends each text object written
        # by ReportLab, must not break the line when the next text object continues on it.
        # The font values are taken at the first move, as when moves were compared right away,
        # so a smaller font set before a superscript does not make its rise a line break.
        str_widths = self.compute_str_widths(self._actual_str_size["str_widths"])
        self._actual_str_size["str_widths"] = 0.0
        if self._pending_move is None:
            self._pending_move = _PendingMove(str_widths, self._font_state())
        else:
            # Includes a TJ offset shown since the previous move, which no longer applies:
            # the offset only moved the text matrix, and this move starts again from the
            # text line matrix (see process_tj_offset).
            self._pending_move.str_widths += str_widths

    def _measure_until_gap(self, elements: Iterable[Any]) -> tuple[float, int]:
        """Measure how far the strings among TJ elements reach up to the first word gap, and count their characters."""
        width = end = 0.0
        length = 0
        for element in elements:
            # A name is a str too, but not text to show
            if isinstance(element, (str, bytes)) and not isinstance(element, NameObject):
                shown, _, advance = measure_shown_string(
                    element,
                    self.state.font,
                    self.state.font_size,
                    self.state.character_spacing,
                    self.state.word_spacing,
                    self.state.horizontal_scaling,
                )
                width += advance
                length += len(shown)
                end = width
            elif isinstance(element, (int, float)):
                if -element >= self._synthetic_space_threshold:
                    break
                width -= float(element) * self.state.font_size * self.state.horizontal_scaling
        return self.compute_str_widths(end), length

    def show_text(self, operands: list[Any], following: Iterable[Any] = ()) -> None:
        """
        Show the string in operands like Tj, after the pending move. Other operands show no text.

        The elements that follow the string in a TJ array tell how far the text reaches.
        """
        if self._pending_move is not None:
            pending_move = self._pending_move
            self._pending_move = None
            self._post_process_text_operation(
                pending_move.str_widths,
                pending_move.font_state,
                *self._measure_until_gap(chain(operands[:1], following)),
            )
        self._handle_tj_operation(operands)
        self._post_process_text_operation(0.0)

    def process_tj_offset(self, offset: float) -> None:
        """Add a space for a word gap in a TJ array and count the offset in the text width."""
        if self._pending_move is not None:
            # No glyph has been shown since the last Td, Tm or T*, so the offset only moves where the
            # next glyph starts, and whether that is a word gap is decided when the glyph is shown. A Tm
            # back to the start of the line followed by [-3045.6 (es)] TJ can continue a word. The offset
            # counts as advance from the text line matrix, and for the word-gap check it shortens the
            # text shown before the move by as much.
            advance = -offset * self.state.font_size * self.state.horizontal_scaling
            self._actual_str_size["str_widths"] += advance
            self._pending_move.str_widths -= self.compute_str_widths(advance)
            return
        # The offset moved the pen, so it counts towards the width and the added space does not.
        # Like the glyph widths, it is scaled horizontally.
        str_widths = self._actual_str_size["str_widths"] - offset * self.state.font_size * self.state.horizontal_scaling
        # A Tf just before this TJ has already moved the text to the output.
        previous = self.text or self.output
        # A positive offset moves the next glyph back (kerning), so only a negative one can be a gap.
        if -offset >= self._synthetic_space_threshold and previous and previous[-1] not in " \n":
            self.show_text([" "])
        self._actual_str_size["str_widths"] = str_widths

    def _font_state(self) -> _FontState:
        """Return the font values the line and word-gap checks use for the current text."""
        if self._previous_synthetic_space_threshold is not None:
            synthetic_space_threshold = min(self._synthetic_space_threshold, self._previous_synthetic_space_threshold)
        else:
            synthetic_space_threshold = self._synthetic_space_threshold
        return _FontState(
            self.state.font_resource,
            self.state.font_size,
            synthetic_space_threshold,
            self._actual_str_size["str_height"],
        )

    def _post_process_text_operation(
        self,
        str_widths: float,
        font_state: _FontState | None = None,
        shown_width: float = 0.0,
        shown_length: int = 0,
    ) -> None:
        """Handle common post-processing for text positioning operations."""
        text_was_empty = self.text == ""
        if font_state is None:
            font_state = self._font_state()
        try:
            self.text, self.output, self.cm_prev, self.tm_prev, self._line_span = crlf_space_check(
                self.text,
                (self.cm_prev, self.tm_prev),
                (self.state.cm_matrix, self.state.tm_matrix),
                (self.memo_cm, self.memo_tm),
                font_state.font_resource,
                self.orientations,
                self.output,
                font_state.font_size,
                self.visitor_text,
                str_widths,
                self.compute_str_widths(font_state.synthetic_space_threshold * font_state.font_size),
                font_state.str_height,
                self._line_span,
                shown_width,
                self.compute_str_widths(self._last_width),
                shown_length,
            )
            if text_was_empty or self.text == "":
                self.memo_cm = self.state.cm_matrix.copy()
                self.memo_tm = self.state.tm_matrix.copy()
        except OrientationNotFoundError:
            pass

    def _handle_tj(
        self,
        text: str,
        operands: list[str | TextStringObject],
        cm_matrix: list[float],
        tm_matrix: list[float],
        font_resource: DictionaryObject | None,
        font: Font,
        orientations: tuple[int, ...],
        font_size: float,
        rtl_dir: bool,
        visitor_text: Callable[[Any, Any, Any, Any, Any], None] | None,
        actual_str_size: dict[str, float],
    ) -> tuple[str, bool, dict[str, float]]:
        if orient(mult(tm_matrix, cm_matrix)) not in orientations:
            # A string in an orientation that is not extracted adds no text and no width.
            actual_str_size["str_height"] = font_size
            return text, rtl_dir, actual_str_size
        text_operands, is_str_operands, advance = measure_shown_string(
            operands[0],
            font,
            font_size,
            self.state.character_spacing,
            self.state.word_spacing,
            self.state.horizontal_scaling,
        )
        if is_str_operands:
            text += text_operands
        else:
            text, rtl_dir, completed = get_display_str(
                text,
                cm_matrix,
                tm_matrix,  # text matrix
                font_resource,
                font,
                text_operands,
                font_size,
                rtl_dir,
                visitor_text,
            )
            self.output += completed
        self._last_width = font.get_advance(
            text_operands[-1:], font_size=font_size, horizontal_scaling=self.state.horizontal_scaling
        )
        actual_str_size["str_widths"] += advance
        actual_str_size["str_height"] = font_size
        return text, rtl_dir, actual_str_size

    def flush_text(self) -> None:
        """Flush accumulated text to output and call visitor if present."""
        self.output += self.text
        if self.visitor_text is not None:
            self.visitor_text(self.text, self.memo_cm, self.memo_tm, self.state.font_resource, self.state.font_size)
        self.text = ""
        self.memo_cm = self.state.cm_matrix.copy()
        self.memo_tm = self.state.tm_matrix.copy()

    def set_font(self, previous_font_resource: DictionaryObject | None, previous_font_size: float) -> None:
        """Handle Tf, after the font was changed from the given one."""
        if self.text != "":
            self._previous_synthetic_space_threshold = self._synthetic_space_threshold
            self.output += self.text  # .translate(cmap)
            if self.visitor_text is not None:
                self.visitor_text(self.text, self.memo_cm, self.memo_tm, previous_font_resource, previous_font_size)
        self.text = ""
        self.memo_cm = self.state.cm_matrix.copy()
        self.memo_tm = self.state.tm_matrix.copy()
        self._synthetic_space_threshold = .475 * self.state.font.space_width

    def _handle_tj_operation(self, operands: list[Any]) -> None:
        """Handle Tj (Show text) operation - Table 5.5 page 406."""
        if not operands or not isinstance(operands[0], (str, bytes)):
            return
        self._previous_synthetic_space_threshold = None
        self.text, self.rtl_dir, self._actual_str_size = self._handle_tj(
            self.text,
            operands,
            self.state.cm_matrix,
            self.state.tm_matrix,
            self.state.font_resource,
            self.state.font,
            self.orientations,
            self.state.font_size,
            self.rtl_dir,
            self.visitor_text,
            self._actual_str_size,
        )
