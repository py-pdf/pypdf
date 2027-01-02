"""Extract PDF text preserving the layout of the source PDF"""

from itertools import groupby
from math import ceil
from pathlib import Path
from typing import Literal, TypedDict, cast

from ..._utils import logger_warning
from ...errors import PyPdfError
from ...generic import ArrayObject, DictionaryObject, StreamObject
from .. import LAYOUT_NEW_BT_GROUP_SPACE_WIDTHS, mult
from .._interpreter import TextAssembler, TextRun, TextState
from ._text_state_params import TextStateParams

WHITESPACE_LIMIT = 10_000
NEWLINE_LIMIT = 1_000


class BTGroup(TypedDict):
    """
    Dict describing a line of text rendered within a BT/ET operator pair.
    If multiple text show operations render text on the same line, the text
    will be combined into a single BTGroup dict.

    Keys:
        tx: x coordinate of first character in BTGroup
        ty: y coordinate of first character in BTGroup
        font_size: nominal font size
        font_height: effective font height
        text: rendered text
        displaced_tx: x coordinate of last character in BTGroup
        flip_sort: -1 if page is upside down, else 1
    """

    tx: float
    ty: float
    font_size: float
    font_height: float
    text: str
    displaced_tx: float
    flip_sort: Literal[-1, 1]


def bt_group(tj_op: TextStateParams, rendered_text: str, displaced_tx: float) -> BTGroup:
    """
    BTGroup constructed from a TextStateParams instance, rendered text, and
    displaced tx value.

    Args:
        tj_op (TextStateParams): TextStateParams instance
        rendered_text (str): rendered text
        displaced_tx (float): x coordinate of last character in BTGroup

    """
    return BTGroup(
        tx=tj_op.tx,
        ty=tj_op.ty,
        font_size=tj_op.font_size,
        font_height=tj_op.font_height,
        text=rendered_text,
        displaced_tx=displaced_tx,
        flip_sort=-1 if tj_op.flip_vertical else 1,
    )


class LayoutTextAssembler:
    """
    Collect the strings of a page and its form XObjects for layout mode.

    The strings of a text object (BT/ET) become BTGroups at its ET, one per
    line. The strings of a form XObject go into the same lists, placed on the
    page by the matrix of the form (ISO 32000-2:2020, 8.10.1).

    A shown string moves the text position by its advance, and a number in a
    TJ array moves it back by that many thousandths of a text space unit
    (9.4.3, 9.4.4). Text positioning operators start again from the text line
    matrix, which TextState keeps as tm_matrix.
    """

    def __init__(
        self,
        *,
        space_vertically: bool = True,
        scale_weight: float = 1.25,
        strip_rotated: bool = True,
        debug_path: Path | None = None,
        font_height_weight: float = 1,
        state: TextState | None = None,
        form_matrix: list[float] | None = None,
        tj_ops: list[TextStateParams] | None = None,
        bt_groups: list[BTGroup] | None = None,
    ) -> None:
        self.state = TextState() if state is None else state

        self._form_matrix = form_matrix
        """From form space to the space of the page; None for a page."""

        self.space_vertically = space_vertically
        """Whether to add blank lines for the vertical distance between lines."""

        self.scale_weight = scale_weight
        """Factor for the string length in the weighted average character width."""

        self.strip_rotated = strip_rotated
        """Whether to leave out text that is rotated with respect to the page."""

        self.debug_path = debug_path
        """Directory for files with debug information; None to write none."""

        self.font_height_weight = font_height_weight
        """Factor for the font height when blank lines are calculated."""

        self.tj_ops: list[TextStateParams] = [] if tj_ops is None else tj_ops
        """One entry per string shown in a text object, of the page and its forms."""

        self.bt_groups: list[BTGroup] = [] if bt_groups is None else bt_groups
        """One entry per line of text rendered within each BT/ET operation."""

        self._text_object: list[TextStateParams] | None = None
        """The strings of the current text object; None outside of one."""

        self._displacement: float | None = None
        """How far the text position has moved from the text line matrix."""

        self._pending_advance: float | None = None
        """The advance of the last string, until a TJ number or a string adds it."""

    def _reset_text_position(self) -> None:
        self._displacement = None
        self._pending_advance = None

    def _add_displacement(self, *, displacement: float) -> None:
        self._displacement = displacement if self._displacement is None else self._displacement + displacement

    def begin_text(self) -> None:
        # Text objects cannot be nested and end at the first ET: a BT inside
        # one only resets the text matrix, as in plain mode
        if self._text_object is None:
            self._text_object = []
        self._reset_text_position()

    def end_text(self) -> None:
        if self._text_object is not None:
            self._group_text_object(tj_ops=self._text_object)
            self._text_object = None
        self._reset_text_position()

    def concatenate_matrix(self) -> None:
        pass

    def set_font(self, *, previous_font_resource: DictionaryObject | None, previous_font_size: float) -> None:
        pass

    def move_text_position(self) -> None:
        self._reset_text_position()

    def show_text(self, *, run: TextRun | None) -> None:
        if run is None or self._text_object is None:
            return
        if self._pending_advance is not None:
            # The string before this one was not followed by a TJ number
            self._add_displacement(displacement=self._pending_advance / 1000.0)
        tj_op = self._create_text_state_params(run=run)
        self._text_object.append(tj_op)
        self.tj_ops.append(tj_op)
        self._pending_advance = run.advance

    def adjust_text_position(self, *, offset: float) -> None:
        state = self.state
        advance = 0.0 if self._pending_advance is None else self._pending_advance
        self._add_displacement(
            displacement=(advance - offset * state.font_size * state.horizontal_scaling) / 1000.0
        )
        self._pending_advance = None

    def begin_xobject(self) -> None:
        pass

    def create_form_assembler(self, *, xform: StreamObject) -> "LayoutTextAssembler":
        return LayoutTextAssembler(
            strip_rotated=self.strip_rotated,
            state=self.state.create_form_state(),
            form_matrix=self._get_form_matrix(xform=xform),
            tj_ops=self.tj_ops,
            bt_groups=self.bt_groups,
        )

    def _get_form_matrix(self, *, xform: StreamObject) -> list[float]:
        """Get the transformation from form space to the space of the page (8.10.1)."""
        matrix = self.state.cm_matrix
        try:
            values = [float(value) for value in cast(ArrayObject, xform["/Matrix"])]
            if len(values) == 6:
                matrix = mult(values, matrix)
        except (KeyError, TypeError, ValueError, PyPdfError):
            pass  # a missing or malformed /Matrix is the identity matrix
        return matrix if self._form_matrix is None else mult(matrix, self._form_matrix)

    def add_form_text(self, *, assembler: TextAssembler) -> None:
        # The form shares the lists of this assembler; only a text object it
        # left open is still to be grouped.
        cast(LayoutTextAssembler, assembler)._end_open_text_object()

    def end_xobject(self) -> None:
        pass

    def _create_text_state_params(self, *, run: TextRun) -> TextStateParams:
        """Place a string on the page."""
        state = self.state
        transform = state.tm_matrix
        if self._displacement is not None:
            transform = mult([1.0, 0.0, 0.0, 1.0, self._displacement, 0.0], transform)
        transform = mult(transform, state.cm_matrix)
        if self._form_matrix is not None:
            transform = mult(transform, self._form_matrix)
        return TextStateParams(
            run.get_text(),
            run.advance,
            run.font,
            run.font_size,
            state.character_spacing,
            state.word_spacing,
            state.horizontal_scaling,
            state.leading,
            state.rise,
            transform,
        )

    def _end_open_text_object(self) -> None:
        if self._text_object is not None:
            logger_warning("Unbalanced target operations, expected b'ET'.", source=__name__)
            self.end_text()

    def _group_text_object(self, *, tj_ops: list[TextStateParams]) -> None:
        """Group the strings of a text object into lines."""
        if not tj_ops:
            return
        bt_groups = self.bt_groups
        _text = ""
        bt_idx = 0  # idx of first tj in this bt group
        last_displaced_tx = tj_ops[bt_idx].displaced_tx
        last_ty = tj_ops[bt_idx].ty
        for _idx, _tj in enumerate(tj_ops):  # ... build text from new Tj operators
            if self.strip_rotated and _tj.rotated:
                continue
            if not _tj.font.interpretable:  # generates warning
                continue
            # if the y position of the text is greater than the font height, assume
            # the text is on a new line and start a new group
            if abs(_tj.ty - last_ty) > _tj.font_height:
                if _text.strip():
                    bt_groups.append(bt_group(tj_ops[bt_idx], _text, last_displaced_tx))
                bt_idx = _idx
                _text = ""

            # if the x position of the text is less than the last x position by
            # more than 5 spaces widths, assume the text order should be flipped
            # and start a new group
            if last_displaced_tx - _tj.tx > _tj.space_tx * LAYOUT_NEW_BT_GROUP_SPACE_WIDTHS:
                if _text.strip():
                    bt_groups.append(bt_group(tj_ops[bt_idx], _text, last_displaced_tx))
                bt_idx = _idx
                last_displaced_tx = _tj.displaced_tx
                _text = ""

            # calculate excess x translation based on ending tx of previous Tj.
            # multiply by bool (_idx != bt_idx) to ensure spaces aren't double
            # applied to the first tj of a BTGroup in fixed_width_page().
            excess_tx = round(_tj.tx - last_displaced_tx, 3) * (_idx != bt_idx)
            # space_tx is measured in text space, while excess_tx is measured
            # in page-space x coordinates. Convert the space width using the
            # effective horizontal transform. This matters for PDFs that use
            # Tf 1 and put the font size in Tm (e.g. Illustrator/InDesign/Figma).
            # The backward-jump test above stays on text-space space_tx:
            # scaling it splits same-line runs when a CTM scale < 1 makes
            # 5 page-space widths tiny (resources/toy.pdf).
            page_space_tx = _tj.space_tx * abs(_tj.transform[0])
            # page_space_tx is 0 when Tz, font_size, or the horizontal scale is 0.
            spaces = round(excess_tx / page_space_tx) if excess_tx > 0 and page_space_tx else 0
            if spaces > WHITESPACE_LIMIT:
                logger_warning(
                    "Limiting excessive whitespace from %(actual)d to %(limit)d characters.",
                    actual=spaces, limit=WHITESPACE_LIMIT, source=__name__
                )
                spaces = WHITESPACE_LIMIT
            new_text = f'{" " * spaces}{_tj.text}'

            last_ty = _tj.ty
            _text = f"{_text}{new_text}"
            last_displaced_tx = _tj.displaced_tx
        if _text:
            bt_groups.append(bt_group(tj_ops[bt_idx], _text, last_displaced_tx))

    def finish(self) -> str:
        """Arrange the lines of all text objects on a page of fixed-width characters."""
        bt_groups = self.get_line_groups()
        if not bt_groups:
            return ""
        ty_groups = y_coordinate_groups(bt_groups, self.debug_path)
        char_width = fixed_char_width(bt_groups, self.scale_weight)
        return fixed_width_page(ty_groups, char_width, self.space_vertically, self.font_height_weight)

    def get_line_groups(self) -> list[BTGroup]:
        """
        Get the lines of all text objects, left aligned and sorted from the top.

        Returns:
            One group per line of text within each text object.

        """
        self._end_open_text_object()
        tj_ops = self.tj_ops
        if any(tj.rotated for tj in tj_ops):
            if self.strip_rotated:
                logger_warning(
                    "Rotated text discovered. Output will be incomplete.", source=__name__
                )
            else:
                logger_warning(
                    "Rotated text discovered. Layout will be degraded.", source=__name__
                )
        if not all(tj.font.interpretable for tj in tj_ops):
            logger_warning(
                "PDF contains an uninterpretable font. Output will be incomplete.", source=__name__
            )

        # left align the data, i.e. decrement all tx values by min(tx)
        min_x = min((x["tx"] for x in self.bt_groups), default=0.0)
        bt_groups: list[BTGroup] = [
            dict(ogrp, tx=ogrp["tx"] - min_x, displaced_tx=ogrp["displaced_tx"] - min_x)  # type: ignore[misc]
            for ogrp in sorted(
                self.bt_groups, key=lambda x: (x["ty"] * x["flip_sort"], -x["tx"]), reverse=True
            )
        ]

        if self.debug_path:  # pragma: no cover
            import json  # noqa: PLC0415

            self.debug_path.joinpath("bts.json").write_text(
                json.dumps(bt_groups, indent=2, default=str), "utf-8"
            )
            self.debug_path.joinpath("tjs.json").write_text(
                json.dumps(
                    tj_ops, indent=2, default=lambda x: getattr(x, "to_dict", str)(x)
                ),
                "utf-8",
            )
        return bt_groups


def y_coordinate_groups(
    bt_groups: list[BTGroup], debug_path: Path | None = None
) -> dict[int, list[BTGroup]]:
    """
    Group text operations by rendered y coordinate, i.e. the line number.

    Args:
        bt_groups: list of dicts as returned by LayoutTextAssembler.get_line_groups()
        debug_path (Path, optional): Path to a directory for saving debug output.

    Returns:
        Dict[int, List[BTGroup]]: dict of lists of text rendered by each BT operator
            keyed by y coordinate

    """
    ty_groups = {
        ty: sorted(grp, key=lambda x: x["tx"])
        for ty, grp in groupby(
            bt_groups, key=lambda bt_grp: int(bt_grp["ty"] * bt_grp["flip_sort"])
        )
    }
    # combine groups whose y coordinates differ by less than the effective font height
    # (accounts for mixed fonts and other minor oddities)
    last_ty = next(iter(ty_groups))
    last_txs = {int(_t["tx"]) for _t in ty_groups[last_ty] if _t["text"].strip()}
    for ty in list(ty_groups)[1:]:
        fsz = min(ty_groups[_y][0]["font_height"] for _y in (ty, last_ty))
        txs = {int(_t["tx"]) for _t in ty_groups[ty] if _t["text"].strip()}
        # prevent merge if both groups are rendering in the same x position.
        no_text_overlap = not (txs & last_txs)
        offset_less_than_font_height = abs(ty - last_ty) < fsz
        if no_text_overlap and offset_less_than_font_height:
            ty_groups[last_ty] = sorted(
                ty_groups.pop(ty) + ty_groups[last_ty], key=lambda x: x["tx"]
            )
            last_txs |= txs
        else:
            last_ty = ty
            last_txs = txs
    if debug_path:  # pragma: no cover
        import json  # noqa: PLC0415

        debug_path.joinpath("bt_groups.json").write_text(
            json.dumps(ty_groups, indent=2, default=str), "utf-8"
        )
    return ty_groups


def fixed_char_width(bt_groups: list[BTGroup], scale_weight: float = 1.25) -> float:
    """
    Calculate average character width weighted by the length of the rendered
    text in each sample for conversion to fixed-width layout.

    Args:
        bt_groups (List[BTGroup]): List of dicts of text rendered by each
            BT operator

    Returns:
        float: fixed character width

    """
    char_widths = []
    for _bt in bt_groups:
        _len = len(_bt["text"]) * scale_weight
        char_widths.append(((_bt["displaced_tx"] - _bt["tx"]) / _len, _len))
    return sum(_w * _l for _w, _l in char_widths) / sum(_l for _, _l in char_widths)


def fixed_width_page(
    ty_groups: dict[int, list[BTGroup]], char_width: float, space_vertically: bool, font_height_weight: float
) -> str:
    """
    Generate page text from text operations grouped by rendered y coordinate.

    Args:
        ty_groups: dict of text show ops as returned by y_coordinate_groups()
        char_width: fixed character width
        space_vertically: include blank lines inferred from y distance + font height.
        font_height_weight: multiplier for font height when calculating blank lines.

    Returns:
        str: page text in a fixed width format that closely adheres to the rendered
            layout in the source pdf.

    """
    lines: list[str] = []
    last_y_coord = 0
    table = str.maketrans(dict.fromkeys(range(14, 32), " "))
    for y_coord, line_data in ty_groups.items():
        if space_vertically and lines:
            fh = line_data[0]["font_height"]
            blank_lines = 0 if fh == 0 else (
                int(abs(y_coord - last_y_coord) / (fh * font_height_weight)) - 1
            )
            if blank_lines > NEWLINE_LIMIT:
                logger_warning(
                    "Limiting excessive newlines from %(actual)d to %(limit)d.",
                    actual=blank_lines, limit=NEWLINE_LIMIT, source=__name__
                )
                blank_lines = NEWLINE_LIMIT
            lines.extend([""] * blank_lines)

        line_parts = []  # It uses a list to construct the line, avoiding string concatenation.
        current_len = 0  # Track the size with int instead of len(str) overhead.
        last_disp = 0.0
        for bt_op in line_data:
            tx = bt_op["tx"]
            # Text drawn with no width (a font size or horizontal scaling of 0) has no column to align to.
            offset = int(tx // char_width) if char_width else current_len
            needed_spaces = offset - current_len
            if needed_spaces > 0 and ceil(last_disp) < int(tx):
                if needed_spaces > WHITESPACE_LIMIT:
                    logger_warning(
                        "Limiting excessive whitespace from %(actual)d to %(limit)d characters.",
                        actual=needed_spaces, limit=WHITESPACE_LIMIT, source=__name__
                    )
                    needed_spaces = WHITESPACE_LIMIT
                padding = " " * needed_spaces
                line_parts.append(padding)
                current_len += needed_spaces

            raw_text = bt_op["text"]
            text = raw_text.translate(table)
            line_parts.append(text)
            current_len += len(text)
            last_disp = bt_op["displaced_tx"]

        full_line = "".join(line_parts).rstrip()
        if full_line.strip() or (space_vertically and lines):
            lines.append(full_line)

        last_y_coord = y_coord

    return "\n".join(lines)
