"""Read-only access to the logical structure tree of tagged PDF files."""
from __future__ import annotations

from typing import TYPE_CHECKING

from pypdf._configuration import get_configuration
from pypdf._utils import logger_warning
from pypdf.constants import CatalogAttributes
from pypdf.errors import LimitReachedError
from pypdf.generic._base import (
    ByteStringObject,
    NameObject,
    NullObject,
    PdfObject,
    TextStringObject,
    is_null_or_none,
)
from pypdf.generic._data_structures import ArrayObject, DictionaryObject

if TYPE_CHECKING:
    from collections.abc import Iterator

    from pypdf._doc_common import PdfDocCommon


def _get_kids(pdf_object: DictionaryObject) -> list[PdfObject]:
    """Retrieve the entries of ``/K``, which can be a single kid or an array of kids."""
    kids = pdf_object.get("/K", NullObject()).get_object()
    if is_null_or_none(kids):
        return []
    return kids if isinstance(kids, ArrayObject) else [kids]


def _is_content_reference(kid: PdfObject | None) -> bool:
    """Tell whether a kid refers to page content (a marked-content identifier, ``/MCR`` or ``/OBJR``)."""
    return isinstance(kid, int) or (
        isinstance(kid, DictionaryObject) and kid.get("/Type", NullObject()).get_object() in ("/MCR", "/OBJR")
    )


class StructElement:
    """
    A structure element of a tagged PDF file, for example a heading, a paragraph or a figure.

    Instances are created by :meth:`StructTree.walk`. Further information on structure
    elements can be found in section 14.7.2 of the PDF 2.0 specification.

    Attributes:
        pdf_object: The structure element dictionary.
    """

    def __init__(self, pdf_object: DictionaryObject) -> None:
        self.pdf_object = pdf_object

    @property
    def type(self) -> str:
        """The structure type (``/S``), prefixed by a slash, for example ``/Figure``. This can be a custom type."""
        return str(self.pdf_object["/S"])

    @property
    def alt(self) -> str | None:
        """
        The alternate description (``/Alt``), which screen readers speak instead of the content.

        This is ``None`` if ``/Alt`` is missing and an empty string if it is empty.
        """
        return self._get_text("/Alt")

    @property
    def actual_text(self) -> str | None:
        """The replacement text for the content (``/ActualText``), or ``None`` if the element has none."""
        return self._get_text("/ActualText")

    def _get_text(self, key: str) -> str | None:
        value = self.pdf_object.get(key, NullObject()).get_object()
        return str(value) if isinstance(value, (ByteStringObject, TextStringObject)) else None

    def __repr__(self) -> str:
        return f"<{self.__class__.__name__} {self.type} alt={self.alt!r}>"


class StructTree:
    """
    The logical structure tree of a tagged PDF file.

    Retrieve it with :attr:`PdfReader.structure_tree <pypdf._doc_common.PdfDocCommon.structure_tree>`
    or :attr:`PdfWriter.structure_tree <pypdf._doc_common.PdfDocCommon.structure_tree>`.

    Further information on the structure tree can be found in section 14.7 of
    the PDF 2.0 specification.

    Attributes:
        pdf_object: The structure tree root dictionary.
    """

    def __init__(self, pdf_object: DictionaryObject) -> None:
        self.pdf_object = pdf_object

    @classmethod
    def _load(cls, document: PdfDocCommon) -> StructTree | None:
        """Create the structure tree of the document, or return ``None`` if it has none."""
        root = document.root_object.get(CatalogAttributes.STRUCT_TREE_ROOT, NullObject()).get_object()
        if is_null_or_none(root):
            return None
        if not isinstance(root, DictionaryObject):
            logger_warning("Ignoring /StructTreeRoot which is not a dictionary.", source=__name__)
            return None
        return cls(root)

    def walk(self) -> Iterator[StructElement]:
        """
        Iterate over all structure elements, depth first and in document order.

        References to page content are skipped. Malformed entries and elements which have
        already been visited are skipped as well, with one warning per walk.

        Raises:
            LimitReachedError: If the tree is deeper than
                :attr:`~pypdf.Configuration.structure_tree_maximum_depth` or has more entries than
                :attr:`~pypdf.Configuration.structure_tree_maximum_entries`.
        """
        from pypdf._utils import _TraversalState  # noqa: PLC0415

        configuration = get_configuration()
        traversal_state = _TraversalState()
        visited: set[int] = set()
        stack = [iter(_get_kids(self.pdf_object))]
        while stack:
            kid = next(stack[-1], None)
            if kid is None:
                stack.pop()
                continue

            # Count each kid, not only structure elements: Many elements can share one large /K array.
            traversal_state.entry_count += 1
            if traversal_state.entry_count > configuration.structure_tree_maximum_entries:
                raise LimitReachedError(
                    "Maximum structure tree entry limit reached: "
                    f"{traversal_state.entry_count} > {configuration.structure_tree_maximum_entries}."
                )

            element = kid.get_object()
            if is_null_or_none(element) or _is_content_reference(element):
                continue
            if (
                not isinstance(element, DictionaryObject)
                or not isinstance(element.get("/S", NullObject()).get_object(), NameObject)
                or id(element) in visited
            ):
                if not traversal_state.has_logged:
                    logger_warning("Ignoring malformed or repeated kids in the structure tree.", source=__name__)
                    traversal_state.has_logged = True
                continue

            if len(stack) > configuration.structure_tree_maximum_depth:
                raise LimitReachedError(
                    "Maximum structure tree depth reached: "
                    f"{len(stack)} > {configuration.structure_tree_maximum_depth}."
                )
            visited.add(id(element))
            yield StructElement(element)
            stack.append(iter(_get_kids(element)))
