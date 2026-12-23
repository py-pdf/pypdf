"""Interpret content streams for text extraction."""

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, NamedTuple, cast

from .._codecs import encoding_dict_from_named_encoding
from .._configuration import get_configuration
from .._utils import _TraversalState, logger_warning
from ..generic import ContentStream, DictionaryObject, NameObject, StreamObject
from ..generic._font import Font, FontDescriptor
from . import (
    _create_fonts,
    _get_content_stream_for_text,
    _get_font_resources,
    _get_page_resources,
    _get_properties_resource,
)

if TYPE_CHECKING:
    from ._text_extractor import TextExtraction


def _create_identity_matrix() -> list[float]:
    return [1.0, 0.0, 0.0, 1.0, 0.0, 0.0]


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

    """

    pdf: Any
    space_width: float | None = None
    visitor_operand_before: Callable[[Any, Any, Any, Any], None] | None = None
    visitor_operand_after: Callable[[Any, Any, Any, Any], None] | None = None
    has_visitor: bool = False
    known_ids: set[int] = field(default_factory=set)
    traversal_state: _TraversalState = field(default_factory=_TraversalState)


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
    fonts = _create_fonts(all_font_resources)
    # Only fonts that could be created, so that Tf never resolves an entry
    # that _create_fonts had to skip.
    font_resources = {
        font_name: cast(DictionaryObject, all_font_resources[font_name]) for font_name in fonts
    }
    # Override space width, if the user supplied a space_width value
    if isinstance(context.space_width, (float, int)):
        for font in fonts.values():
            font.space_width = context.space_width

    content = _get_content_stream_for_text(obj, context.pdf, content_key, has_visitor=context.has_visitor)
    if content is None:
        return None
    return _TextContent(resources, font_resources, fonts, content)


def _interpret_operators(
    text_content: _TextContent,
    extractor: "TextExtraction",
    context: TextExtractionContext,
) -> None:
    """Pass the operators of the content stream to the TextExtraction."""
    resources = text_content.resources
    extractor.set_fonts(
        text_content.font_resources,
        text_content.fonts,
        properties=_get_properties_resource(resources),
    )

    visitor_operand_before = context.visitor_operand_before
    visitor_operand_after = context.visitor_operand_after
    for operands, operator in text_content.content.operations:
        if visitor_operand_before is not None:
            visitor_operand_before(operator, operands, extractor.state.cm_matrix, extractor.state.tm_matrix)
        if operator == b"Do" and operands:
            _handle_do(operands[0], resources, extractor, context)
        else:
            extractor.process_operation(operator, operands)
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
