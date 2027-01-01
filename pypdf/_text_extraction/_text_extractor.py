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

import math
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from functools import partial
from typing import Any, NamedTuple

from ..generic import DictionaryObject, NameObject, NullObject, StreamObject
from . import OrientationNotFoundError, crlf_space_check, get_display_str, mult, orient
from ._interpreter import TextRun, TextState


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


class PlainTextAssembler:
    """
    Build the text of plain mode from what a TextInterpreter reports.

    Shown strings are added in the order of the content stream. A move to
    another line adds a line break, and a gap wider than a fraction of the
    width of a space adds a space. Right-to-left text is reversed.
    """

    def __init__(self, *, state: TextState | None = None) -> None:
        # The CTM and the text state, which q saves and Q restores, and the text matrix
        self.state = TextState() if state is None else state

        # Store the last modified matrices; can be an intermediate position
        self.cm_prev: list[float] = [1.0, 0.0, 0.0, 1.0, 0.0, 0.0]
        self.tm_prev: list[float] = [1.0, 0.0, 0.0, 1.0, 0.0, 0.0]

        # Store the position at the beginning of building the text
        self.memo_cm: list[float] = [1.0, 0.0, 0.0, 1.0, 0.0, 0.0]
        self.memo_tm: list[float] = [1.0, 0.0, 0.0, 1.0, 0.0, 0.0]

        # The threshold between kerning and a synthetic space, set to 0.475 * space_width.
        # A form XObject can show text in the inherited font, without a Tf of its own.
        self._synthetic_space_threshold: float = self._calculate_synthetic_space_threshold()
        # The synthetic space threshold from before the last Tf operation
        self._previous_synthetic_space_threshold: float | None = None
        self._actual_str_size: dict[str, float] = {
            "str_widths": 0.0,
            "str_height": 0.0,
        }  # will be set to string length calculation result
        # The last string shown, with its character spacing and horizontal scaling
        self._last_run: tuple[TextRun, float, float] | None = None
        # How far the numbers after it in its TJ array moved the text position
        self._offset_after_last_run = 0.0
        # (axis index, min, max) of baselines kept on the current extracted line.
        self._line_span: tuple[int, float, float] | None = None
        # A Td, Tm or T* that no text has been shown after yet, see move_text_position.
        self._pending_move: _PendingMove | None = None

        # Whether the last character of self.text is a space added for a gap, with no text shown since.
        self._has_added_space: bool = False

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
        self._has_added_space = False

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

    def create_form_assembler(self, *, xform: StreamObject) -> "PlainTextAssembler":
        """Create the PlainTextAssembler that builds the text of a form XObject."""
        assembler = PlainTextAssembler(state=self.state.create_form_state())
        assembler.initialize_extraction(self.orientations, self.visitor_text)
        return assembler

    def add_form_text(self, *, assembler: Any) -> None:
        """Add the text of a form XObject, built by create_form_assembler()."""
        # Each text piece inside the form has already been reported via visitor_text
        # while the form was being interpreted (issue #4079).
        self.output += assembler.finish()

    def end_xobject(self) -> None:
        """Handle the end of Do, whether the XObject could be read or not."""
        self.text = ""
        self.memo_cm = self.state.cm_matrix.copy()
        self.memo_tm = self.state.tm_matrix.copy()

    def begin_text(self) -> None:
        """Handle BT."""
        self._flush_text()

    def end_text(self) -> None:
        """Handle ET."""
        self._flush_text()

    def concatenate_matrix(self) -> None:
        """Handle cm."""
        self._flush_text()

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
            # text line matrix (see adjust_text_position).
            self._pending_move.str_widths += str_widths

    def _measure_widths(self, run: TextRun | None, following: Iterable[Any]) -> tuple[float, int, float]:
        """
        Measure how far a string and the TJ elements after it reach up to the first word gap.

        Returns:
            The width, the number of character codes shown, and how far the text
            position moved since the start of the last character shown before.

        """
        last_width = 0.0
        if self._last_run is not None:
            last_run, character_spacing, horizontal_scaling = self._last_run
            last_width = self.compute_str_widths(
                last_run.font.get_advance(
                    last_run.codes[-1:],
                    font_size=last_run.font_size,
                    character_spacing=character_spacing,
                    horizontal_scaling=horizontal_scaling,
                )
                + self._offset_after_last_run
            )
        if run is None:
            return 0.0, 0, last_width
        state = self.state
        encoding = state.font_resource.get("/Encoding", NullObject()).get_object() if state.font_resource else None
        if isinstance(encoding, str) and encoding.endswith("V"):
            # Such a font writes downwards, so its widths do not tell where the text ends.
            return math.inf, 0, last_width
        width = end = run.advance
        length = len(run.codes)
        for element in following:
            # A name is a str too, but not text to show
            if isinstance(element, (str, bytes)) and not isinstance(element, NameObject):
                next_run = state.create_text_run(operand=element)
                width += next_run.advance
                length += len(next_run.codes)
                end = width
            elif isinstance(element, (int, float)):
                if -element >= self._synthetic_space_threshold:
                    break
                width -= float(element) * state.font_size * state.horizontal_scaling
                if length and width < 0:
                    # The next string starts left of this one, like in a word drawn from its last letter to its first.
                    break
        return self.compute_str_widths(end), length, last_width

    def show_text(self, *, run: TextRun | None, following: Iterable[Any] = ()) -> None:
        """Show a string after the pending move; None for an operand that is no string."""
        if self._pending_move is not None:
            pending_move = self._pending_move
            self._pending_move = None
            self._post_process_text_operation(
                pending_move.str_widths, pending_move.font_state, partial(self._measure_widths, run, following)
            )
        if run is not None:
            self._previous_synthetic_space_threshold = None
            self._add_run(run=run)
        self._post_process_text_operation(0.0)

    def adjust_text_position(self, *, offset: float) -> None:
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
        advance = -offset * self.state.font_size * self.state.horizontal_scaling
        str_widths = self._actual_str_size["str_widths"] + advance
        # A Tf just before this TJ has already moved the text to the output.
        previous = self.text or self.output
        # A positive offset moves the next glyph back (kerning), so only a negative one can be a gap.
        if -offset >= self._synthetic_space_threshold and previous and previous[-1] not in " \n":
            self.show_text(run=self.state.create_text_run(operand=" "))
            # No space is added in an orientation that is not extracted.
            self._has_added_space = self.text.endswith(" ")
        self._actual_str_size["str_widths"] = str_widths
        self._offset_after_last_run += advance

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
        measure_widths: Callable[[], tuple[float, int, float]] | None = None,
    ) -> None:
        """Handle common post-processing for text positioning operations."""
        text_was_empty = self.text == ""
        text_length = len(self.text)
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
                measure_widths,
            )
            # The check either adds a space to the text or moves the text to the output.
            if len(self.text) > text_length:
                self._has_added_space = True
            if text_was_empty or self.text == "":
                self.memo_cm = self.state.cm_matrix.copy()
                self.memo_tm = self.state.tm_matrix.copy()
        except OrientationNotFoundError:
            pass

    def _add_run(self, *, run: TextRun) -> None:
        """Add a string shown in an extracted orientation; count its width."""
        state = self.state
        advance = 0.0
        if orient(mult(state.tm_matrix, state.cm_matrix)) in self.orientations:
            if self._has_added_space:
                self._remove_added_space(run=run)
            if run.is_text:
                self.text += run.codes
            else:
                self.text, self.rtl_dir, completed = get_display_str(
                    self.text,
                    state.cm_matrix,
                    state.tm_matrix,  # text matrix
                    run.font_resource,
                    run.font,
                    run.codes,
                    run.font_size,
                    self.rtl_dir,
                    self.visitor_text,
                )
                self.output += completed
            advance = run.advance
            if run.codes:
                # No spacing applies to a str, see measure_shown_string
                character_spacing = 0.0 if run.is_text else state.character_spacing
                self._last_run = run, character_spacing, state.horizontal_scaling
                self._offset_after_last_run = 0.0
        self._actual_str_size["str_widths"] += advance
        self._actual_str_size["str_height"] = run.font_size

    def _remove_added_space(self, *, run: TextRun) -> None:
        """Remove the space added for a gap if the run, the next text after it, starts with a space."""
        shown = run.codes if run.is_text else "".join(run.font.get_unicode_characters(run.codes))
        if not shown:
            return
        self._has_added_space = False
        if shown[0] == " ":
            # The PDF has its own space at this gap, so the added one would double it. The text is
            # empty if a Tf has already moved the added space to the output.
            self.text = self.text[:-1]

    def _flush_text(self) -> None:
        """Flush accumulated text to output and call visitor if present."""
        self.output += self.text
        if self.visitor_text is not None:
            self.visitor_text(self.text, self.memo_cm, self.memo_tm, self.state.font_resource, self.state.font_size)
        self.text = ""
        self.memo_cm = self.state.cm_matrix.copy()
        self.memo_tm = self.state.tm_matrix.copy()

    def set_font(self, *, previous_font_resource: DictionaryObject | None, previous_font_size: float) -> None:
        """Handle Tf, after the font was changed from the given one."""
        if self.text != "":
            self._previous_synthetic_space_threshold = self._synthetic_space_threshold
            self.output += self.text  # .translate(cmap)
            if self.visitor_text is not None:
                self.visitor_text(self.text, self.memo_cm, self.memo_tm, previous_font_resource, previous_font_size)
        self.text = ""
        self.memo_cm = self.state.cm_matrix.copy()
        self.memo_tm = self.state.tm_matrix.copy()
        self._synthetic_space_threshold = self._calculate_synthetic_space_threshold()

    def _calculate_synthetic_space_threshold(self) -> float:
        return .475 * self.state.font.space_width
