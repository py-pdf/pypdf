"""Interpret content streams for text extraction."""

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, NamedTuple, cast

from .._codecs import encoding_dict_from_named_encoding
from .._configuration import get_configuration
from .._utils import _TraversalState, logger_warning
from ..generic import (
    ArrayObject,
    ContentStream,
    DictionaryObject,
    FloatObject,
    NameObject,
    NumberObject,
    StreamObject,
)
from ..generic._font import Font, FontDescriptor
from . import (
    FontCache,
    _ActualTextTracker,
    _create_fonts,
    _get_content_stream_for_text,
    _get_font_resources,
    _get_page_resources,
    _get_properties_resource,
    mult,
)

if TYPE_CHECKING:
    from ._text_extractor import TextExtraction


def _create_identity_matrix() -> list[float]:
    return [1.0, 0.0, 0.0, 1.0, 0.0, 0.0]


def _get_number_operand(operands: list[Any], index: int, default: float) -> float:
    """Return the operand at index as a float, or default if it is missing or not a number."""
    if index < len(operands) and isinstance(operands[index], (int, float)):
        return float(operands[index])
    return default


class TextState:
    """
    The graphics state that text extraction uses, and the text matrix.

    q saves and Q restores the current transformation matrix and the text
    state parameters (ISO 32000-2:2020, 8.4.2 and 9.3.1), but not the text
    matrix, which belongs to the text object (9.4.1).
    """

    def __init__(self) -> None:
        self.cm_matrix: list[float] = _create_identity_matrix()
        self.tm_matrix: list[float] = _create_identity_matrix()
        self.font_resource: DictionaryObject | None = None
        self.font = Font(
            name="NotInitialized",
            sub_type="Unknown",
            encoding=encoding_dict_from_named_encoding("cp1252"),  # WinAnsiEncoding
            font_descriptor=FontDescriptor(),
        )
        # The font size has no initial value (ISO 32000-2:2020, Table 103).
        # 12 is a fallback for malformed files that show text before a Tf has
        # set the size.
        self.font_size = 12.0  # Tfs
        self.horizontal_scaling = 1.0  # Th, the operand of Tz divided by 100
        self.character_spacing = 0.0  # Tc
        self.word_spacing = 0.0  # Tw
        self.leading = 0.0  # Tl
        self._graphics_state_stack: list[
            tuple[list[float], DictionaryObject | None, Font, float, float, float, float, float]
        ] = []

    def save(self) -> None:
        """Save the graphics state, as q does."""
        self._graphics_state_stack.append(
            (
                self.cm_matrix,
                self.font_resource,
                self.font,
                self.font_size,
                self.horizontal_scaling,
                self.character_spacing,
                self.word_spacing,
                self.leading,
            )
        )

    def restore(self) -> None:
        """Restore the state that q saved; without one, reset the CTM."""
        try:
            (
                self.cm_matrix,
                self.font_resource,
                self.font,
                self.font_size,
                self.horizontal_scaling,
                self.character_spacing,
                self.word_spacing,
                self.leading,
            ) = self._graphics_state_stack.pop()
        except IndexError:
            self.cm_matrix = _create_identity_matrix()


@dataclass
class TextExtractionContext:
    """
    What stays the same for a page and all form XObjects it paints.

    Attributes:
        pdf: The document that the content streams belong to.
        space_width: The space width that overrides the one of every font,
            or None to keep the fonts' own.
        visitor_operand_before: Called before each operator. visitor_text
            is called by the TextExtraction, which builds the text.
        visitor_operand_after: Called after each operator.
        has_visitor: Whether any visitor is set. Then a content stream
            without text operators is interpreted too, for the visitors.
        known_ids: The ids of the form XObjects being read, to skip a form
            XObject that paints itself (a cycle).
        traversal_state: How many form XObjects were read so far, against
            the xform_maximum_invocations_per_extraction limit.
        font_cache: The fonts that were already created for pdf.

    """

    pdf: Any
    space_width: float | None = None
    visitor_operand_before: Callable[[Any, Any, Any, Any], None] | None = None
    visitor_operand_after: Callable[[Any, Any, Any, Any], None] | None = None
    has_visitor: bool = False
    known_ids: set[int] = field(default_factory=set)
    traversal_state: _TraversalState = field(default_factory=_TraversalState)
    font_cache: FontCache = field(default_factory=FontCache)


class _TextContent(NamedTuple):
    """The resources, fonts and content stream of a page or form XObject."""

    resources: DictionaryObject
    font_resources: dict[str, DictionaryObject]
    fonts: dict[str, Font]
    content: ContentStream


def interpret_content(
    obj: DictionaryObject,
    extractor: "TextExtraction",
    context: TextExtractionContext,
    content_key: str | None,
) -> None:
    """
    Interpret the content stream of a page or form XObject for text.

    Reads the fonts of obj and passes the operators of its content stream to
    the TextExtraction, which builds the text of plain mode. The text of each
    form XObject that the content stream paints is built by a TextExtraction
    of its own and added to the text of obj.

    Args:
        obj: The page or form XObject.
        extractor: The TextExtraction that builds the text.
        context: What stays the same for the page and its form XObjects.
        content_key: The key of the content stream in obj, or None if obj is
            the content stream.

    """
    text_content = _read_text_content(obj, context, content_key)
    if text_content is not None:
        _interpret_operators(text_content, extractor, context)


def _read_text_content(
    obj: DictionaryObject,
    context: TextExtractionContext,
    content_key: str | None,
) -> _TextContent | None:
    """
    Read the resources, fonts and content stream of a page or form XObject.

    Returns None if the content stream cannot hold text, so that no
    TextExtraction is created for a form XObject without text.
    """
    resources = _get_page_resources(obj)
    if not resources:
        # No resources means no text is possible (no font); we consider the
        # file as not damaged, no need to check for TJ or Tj
        return None

    all_font_resources = _get_font_resources(resources)
    fonts = _create_fonts(all_font_resources, context.font_cache)
    # Only fonts that could be created, so that Tf never resolves an entry
    # that _create_fonts had to skip.
    font_resources = {
        font_name: cast(DictionaryObject, all_font_resources[font_name]) for font_name in fonts
    }
    # Override space width, if the user supplied a space_width value; in copies,
    # as the fonts of the cache are shared
    if isinstance(context.space_width, (float, int)):
        fonts = {font_name: replace(font, space_width=context.space_width) for font_name, font in fonts.items()}

    content = _get_content_stream_for_text(obj, context.pdf, content_key, has_visitor=context.has_visitor)
    if content is None:
        return None
    return _TextContent(resources, font_resources, fonts, content)


class TextInterpreter:
    """
    Interpret the operators that text extraction needs, except Do.

    The handlers change the TextState and then tell the TextExtraction, which
    builds the text, what happened.
    """

    def __init__(self, text_content: _TextContent, extractor: "TextExtraction") -> None:
        self.state = extractor.state
        self.extractor = extractor
        extractor.actual_text = _ActualTextTracker(_get_properties_resource(text_content.resources))
        self.fonts = text_content.fonts
        self.font_resources = text_content.font_resources
        self._operator_handlers: dict[bytes, Callable[[list[Any]], None]] = {
            b"BMC": lambda _: extractor.actual_text.begin_bmc(),
            b"BDC": extractor.actual_text.begin_bdc,
            b"EMC": lambda _: extractor.actual_text.end_emc(),
            b"BT": self._handle_bt,
            b"ET": self._handle_et,
            b"q": self._handle_save_graphics_state,
            b"Q": self._handle_restore_graphics_state,
            b"cm": self._handle_cm,
            b"Tz": self._handle_tz,
            b"Tc": self._handle_tc,
            b"Tw": self._handle_tw,
            b"TL": self._handle_tl,
            b"Tf": self._handle_tf,
            b"Td": self._handle_td,
            b"TD": self._handle_td_with_leading,
            b"Tm": self._handle_tm,
            b"T*": self._handle_t_star,
            b"Tj": self._handle_tj,
            b"TJ": self._handle_tj_array,
            b"'": self._handle_move_and_show,
            b'"': self._handle_move_and_show_with_spacing,
        }

    def process_operation(self, operator: bytes, operands: list[Any]) -> None:
        """Handle an operator; operators that do not matter for text are ignored."""
        handler = self._operator_handlers.get(operator)
        if handler is not None:
            handler(operands)

    # Graphics state, ISO 32000-2:2020, 8.4.4

    def _handle_save_graphics_state(self, operands: list[Any]) -> None:
        self.state.save()

    def _handle_restore_graphics_state(self, operands: list[Any]) -> None:
        self.state.restore()

    def _handle_cm(self, operands: list[Any]) -> None:
        state = self.state
        try:
            state.cm_matrix = mult([float(operand) for operand in operands[:6]], state.cm_matrix)
        except MemoryError:  # pragma: no cover  # TODO: BLE001
            raise
        except Exception:
            state.cm_matrix = _create_identity_matrix()
        self.extractor.flush_text()

    # Text objects, 9.4.1

    def _handle_bt(self, operands: list[Any]) -> None:
        self.state.tm_matrix = _create_identity_matrix()
        self.extractor.flush_text()

    def _handle_et(self, operands: list[Any]) -> None:
        self.extractor.flush_text()

    # Text state, 9.3

    def _handle_tz(self, operands: list[Any]) -> None:
        self.state.horizontal_scaling = _get_number_operand(operands, 0, 100.0) / 100

    def _handle_tc(self, operands: list[Any]) -> None:
        self.state.character_spacing = _get_number_operand(operands, 0, 0.0)

    def _handle_tw(self, operands: list[Any]) -> None:
        self.state.word_spacing = _get_number_operand(operands, 0, 0.0)

    def _handle_tl(self, operands: list[Any]) -> None:
        # The leading is measured in unscaled text space units (9.3.5)
        # and T* applies the text matrix to it, so it must not be scaled here.
        self.state.leading = _get_number_operand(operands, 0, 0.0)

    def _handle_tf(self, operands: list[Any]) -> None:
        state = self.state
        previous_font_resource = state.font_resource
        previous_font_size = state.font_size
        try:
            state.font_resource = self.font_resources[operands[0]]
            state.font = self.fonts[operands[0]]
        except (KeyError, IndexError):  # font not found / operand missing
            state.font_resource = None
            state.font = Font(
                "Unknown",
                space_width=250,
                encoding=dict.fromkeys(range(256), "�"),
                font_descriptor=FontDescriptor(),
                character_map={},
            )
        try:
            state.font_size = float(operands[1])
        except MemoryError:  # pragma: no cover  # TODO: BLE001
            raise
        except Exception:
            pass  # keep previous size
        self.extractor.set_font(previous_font_resource, previous_font_size)

    # Text positioning, 9.4.2

    def _handle_td(self, operands: list[Any]) -> None:
        tx = _get_number_operand(operands, 0, 0.0)
        ty = _get_number_operand(operands, 1, 0.0)
        tm_matrix = self.state.tm_matrix
        tm_matrix[4] += tx * tm_matrix[0] + ty * tm_matrix[2]
        tm_matrix[5] += tx * tm_matrix[1] + ty * tm_matrix[3]
        self.extractor.move_text_position()

    def _handle_td_with_leading(self, operands: list[Any]) -> None:
        if len(operands) < 2:
            return
        # A non-numeric ty leaves the leading unchanged, like a non-numeric TL
        if isinstance(operands[1], (int, float)):
            self.state.leading = float(-operands[1])
        self._handle_td(operands)

    def _handle_tm(self, operands: list[Any]) -> None:
        try:
            tm_matrix = [float(operand) for operand in operands[:6]]
        except (TypeError, ValueError):
            tm_matrix = []
        # Fall back to the identity matrix when Tm carries the wrong number of
        # operands, mirroring cm, so the text matrix stays a six-element
        # list and later positioning operators do not read past its end.
        self.state.tm_matrix = tm_matrix if len(tm_matrix) == 6 else _create_identity_matrix()
        self.extractor.move_text_position()

    def _handle_t_star(self, operands: list[Any]) -> None:
        state = self.state
        state.tm_matrix[4] -= state.leading * state.tm_matrix[2]
        state.tm_matrix[5] -= state.leading * state.tm_matrix[3]
        self.extractor.move_text_position()

    # Text showing, 9.4.3

    def _handle_tj(self, operands: list[Any]) -> None:
        self.extractor.show_text(operands)

    def _handle_tj_array(self, operands: list[Any]) -> None:
        if not operands or not isinstance(operands[0], ArrayObject):
            return
        for element in operands[0]:
            # A name is a str too, but not text to show
            if isinstance(element, (str, bytes)) and not isinstance(element, NameObject):
                self.extractor.show_text([element])
            if isinstance(element, (int, float, NumberObject, FloatObject)):
                self.extractor.process_tj_offset(float(element))

    def _handle_move_and_show(self, operands: list[Any]) -> None:
        self._handle_t_star([])
        self.extractor.show_text(operands)

    def _handle_move_and_show_with_spacing(self, operands: list[Any]) -> None:
        if len(operands) < 3:
            return
        self.state.word_spacing = _get_number_operand(operands, 0, 0.0)
        self.state.character_spacing = _get_number_operand(operands, 1, 0.0)
        self._handle_t_star([])
        self.extractor.show_text(operands[2:])


def _interpret_operators(
    text_content: _TextContent,
    extractor: "TextExtraction",
    context: TextExtractionContext,
) -> None:
    """Pass the operators of the content stream to the TextExtraction."""
    resources = text_content.resources
    interpreter = TextInterpreter(text_content, extractor)

    visitor_operand_before = context.visitor_operand_before
    visitor_operand_after = context.visitor_operand_after
    for operands, operator in text_content.content.operations:
        if visitor_operand_before is not None:
            visitor_operand_before(operator, operands, extractor.state.cm_matrix, extractor.state.tm_matrix)
        if operator == b"Do" and operands:
            _handle_do(operands[0], resources, extractor, context)
        else:
            interpreter.process_operation(operator, operands)
        if visitor_operand_after is not None:
            visitor_operand_after(operator, operands, extractor.state.cm_matrix, extractor.state.tm_matrix)


def _handle_do(
    name: Any,
    resources: DictionaryObject,
    extractor: "TextExtraction",
    context: TextExtractionContext,
) -> None:
    """Handle Do (paint an XObject), ISO 32000-2:2020, 8.8."""
    extractor.begin_xobject()
    try:
        _interpret_form_xobject(name, resources, extractor, context)
    except MemoryError:  # pragma: no cover  # TODO: BLE001
        raise
    except Exception as exception:
        logger_warning(
            "Impossible to decode XFormObject %(operand)s: %(exception)s",
            source=__name__,
            operand=name,
            exception=exception,
        )
    finally:
        extractor.end_xobject()


def _interpret_form_xobject(
    name: Any,
    resources: DictionaryObject,
    extractor: "TextExtraction",
    context: TextExtractionContext,
) -> None:
    """Add the text of the form XObject of the given name (8.10)."""
    xobjects = cast(DictionaryObject, resources["/XObject"])
    xform = cast(StreamObject, xobjects[name])
    if xform["/Subtype"] == NameObject("/Image"):
        return

    xform_id = id(xform)
    if xform_id in context.known_ids:
        logger_warning(
            "Detected cyclic form XObject reference, skipping %(operand)s.",
            source=__name__,
            operand=name,
        )
        return

    configuration = get_configuration()
    traversal_state = context.traversal_state
    if traversal_state.entry_count >= configuration.xform_maximum_invocations_per_extraction:
        if not traversal_state.has_logged:
            traversal_state.has_logged = True
            logger_warning(
                (
                    "Exceeded %(limit)d form XObject invocations while extracting text; "
                    "further form content is skipped."
                ),
                source=__name__,
                limit=configuration.xform_maximum_invocations_per_extraction,
            )
        return

    traversal_state.entry_count += 1
    context.known_ids.add(xform_id)
    try:
        text_content = _read_text_content(xform, context, None)
        if text_content is not None:
            form_extractor = extractor.create_form_extractor()
            _interpret_operators(text_content, form_extractor, context)
            extractor.add_form_text(form_extractor)
    finally:
        context.known_ids.discard(xform_id)
