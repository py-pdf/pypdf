"""
Read-only access to the logical structure tree of tagged PDF files.

The structure tree describes the logical document (headings, paragraphs, tables,
figures, ...) independently of the page content. Assistive technology such as
screen readers relies on it. See sections 14.7 (logical structure) and 14.8
(tagged PDF) of the PDF 2.0 specification. Alternate descriptions (``/Alt``) are
covered in section 14.9.3.
"""
from __future__ import annotations

import codecs
from typing import TYPE_CHECKING, TypeGuard

from pypdf._configuration import get_configuration
from pypdf._utils import logger_warning
from pypdf.constants import CatalogAttributes
from pypdf.errors import LimitReachedError
from pypdf.generic._base import (
    ByteStringObject,
    IndirectObject,
    NameObject,
    NullObject,
    PdfObject,
    TextStringObject,
    is_null_or_none,
)
from pypdf.generic._data_structures import ArrayObject, DictionaryObject, StreamObject
from pypdf.generic._utils import _PDFDOC_DECODE_MAP

if TYPE_CHECKING:
    from collections.abc import Iterator

    from pypdf._doc_common import PdfDocCommon

# Kids of a structure element which refer to page content instead of other structure elements:
# Marked-content references (/MCR, holding /MCID) and object references (/OBJR, holding /Obj).
_CONTENT_REFERENCE_TYPES = ("/MCR", "/OBJR")
_CONTENT_REFERENCE_KEYS = ("/MCID", "/Obj")


def _reference_key(reference: IndirectObject) -> tuple[int, int, int]:
    """Identify an indirect object. Objects of different documents can share an object number."""
    return id(reference.pdf), reference.idnum, reference.generation


def _object_key(pdf_object: DictionaryObject) -> tuple[int, int, int] | int:
    """Identify a dictionary by its indirect reference if it has one, else by its identity."""
    # Direct objects have no indirect reference attribute at all.
    reference = getattr(pdf_object, "indirect_reference", None)
    if reference is not None:
        return _reference_key(reference)
    return id(pdf_object)


def _describe(pdf_object: PdfObject) -> str:
    """Describe an object by its type and reference, as objects of malformed files can be too large to log."""
    resolved: PdfObject | None = pdf_object
    if isinstance(pdf_object, IndirectObject):
        reference: IndirectObject | None = pdf_object
        resolved = pdf_object.get_object()
    else:
        reference = getattr(pdf_object, "indirect_reference", None)
    description = type(resolved).__name__
    if reference is not None:
        description += f" {reference.idnum} {reference.generation} R"
    return description



def _is_content_reference(kid: PdfObject | None) -> TypeGuard[int | DictionaryObject]:
    """Tell whether a resolved kid of a structure element refers to page content instead of a structure element."""
    if isinstance(kid, int):
        return True
    return (
        isinstance(kid, DictionaryObject)
        and "/S" not in kid
        and (
            kid.get("/Type", NullObject()).get_object() in _CONTENT_REFERENCE_TYPES
            or any(key in kid for key in _CONTENT_REFERENCE_KEYS)
        )
    )


class _WalkState:
    """The state of one walk through a structure tree, for handling repetitions in malformed files."""

    def __init__(self) -> None:
        self.visited_kids: set[tuple[int, int, int]] = set()
        self.has_logged = False


def _decode_byte_string(value: bytes) -> str:
    """
    Decode a byte string which pypdf could not decode as a text string.

    Strings starting with a byte order mark are decoded as UTF-16 or UTF-8, replacing
    malformed parts. Other strings are decoded as PDFDocEncoding, keeping bytes
    undefined in it as Latin-1.
    """
    if value[:2] in {codecs.BOM_UTF16_BE, codecs.BOM_UTF16_LE}:
        return value.decode("utf-16", errors="replace")
    if value.startswith(codecs.BOM_UTF8):
        return value[len(codecs.BOM_UTF8) :].decode("utf-8", errors="replace")
    return "".join(
        chr(byte) if _PDFDOC_DECODE_MAP[byte] == "\u0000" else _PDFDOC_DECODE_MAP[byte] for byte in value
    )


def _get_page(pdf_object: DictionaryObject) -> IndirectObject | None:
    """Retrieve the ``/Pg`` entry, treating a reference to null like a missing entry."""
    page = pdf_object.get("/Pg")
    if isinstance(page, IndirectObject) and not is_null_or_none(page.get_object()):
        return page
    return None


def _get_text(pdf_object: DictionaryObject, key: str) -> str | None:
    """Retrieve a text string entry, keeping a missing entry (``None``) apart from an empty one (``""``)."""
    raw_value = pdf_object.get(key, NullObject())
    value = raw_value.get_object()
    if is_null_or_none(value):
        return None
    if isinstance(value, TextStringObject):
        return str(value)
    if isinstance(value, ByteStringObject):
        return _decode_byte_string(value)
    logger_warning(
        "Ignoring %(key)s entry which is not a string: %(value)s", source=__name__, key=key, value=_describe(raw_value)
    )
    return None


class MarkedContentReference:
    """
    A reference from a structure element to a marked-content sequence of the page content.

    The sequence consists of the operators between a ``BDC`` operator whose properties
    hold the marked-content identifier (``/MCID``) and the matching ``EMC`` operator.

    Instances are created by :attr:`StructElement.kids`. Further information can be
    found in section 14.7.5.2 of the PDF 2.0 specification.

    Attributes:
        mcid: The marked-content identifier. It is unique within one content stream only.
        stream: The content stream holding the sequence, such as a form XObject, or
            ``None`` if the sequence is part of the content stream of the page.
        pdf_object: The marked-content reference (``/MCR``) dictionary, or ``None`` if
            the structure element gives the identifier as an integer.
    """

    def __init__(
        self,
        mcid: int,
        stream: StreamObject | None,
        pdf_object: DictionaryObject | None,
        page: IndirectObject | None,
        tree: StructTree,
    ) -> None:
        self.mcid = mcid
        self.stream = stream
        self.pdf_object = pdf_object
        self._page = page
        self._tree = tree

    @property
    def page_number(self) -> int | None:
        """
        The zero-based number of the page the content is rendered on.

        ``None`` if the file gives no page, or if the page is not part of the document.
        """
        return self._tree._get_page_number(self._page)

    def __repr__(self) -> str:
        stream = "" if self.stream is None else f" stream={_describe(self.stream)}"
        return f"<{self.__class__.__name__} mcid={self.mcid} page_number={self.page_number}{stream}>"


class StructObjectReference:
    """
    A reference from a structure element to a whole PDF object, such as an annotation or an XObject.

    Instances are created by :attr:`StructElement.kids`. Further information can be
    found in section 14.7.5.3 of the PDF 2.0 specification.

    Attributes:
        target: The referenced object.
        pdf_object: The object reference (``/OBJR``) dictionary.
    """

    def __init__(
        self, target: DictionaryObject, pdf_object: DictionaryObject, page: IndirectObject | None, tree: StructTree
    ) -> None:
        self.target = target
        self.pdf_object = pdf_object
        self._page = page
        self._tree = tree

    @property
    def page_number(self) -> int | None:
        """
        The zero-based number of the page the object is rendered on.

        ``None`` if the file gives no page, or if the page is not part of the document.
        """
        return self._tree._get_page_number(self._page)

    def __repr__(self) -> str:
        return f"<{self.__class__.__name__} target={_describe(self.target)} page_number={self.page_number}>"


class StructElement:
    """
    A structure element (``StructElem`` dictionary) of a tagged PDF file.

    Instances are created by :class:`StructTree`. They wrap the dictionary of the
    document instead of copying it.

    Further information on structure elements can be found in section 14.7.2 of
    the PDF 2.0 specification.
    """

    def __init__(
        self,
        pdf_object: DictionaryObject,
        tree: StructTree,
        depth: int,
    ) -> None:
        """
        Args:
            pdf_object: The structure element dictionary.
            tree: The structure tree this element belongs to.
            depth: The nesting level of this element, starting at 1 for the kids of the
                structure tree root.
        """
        self.pdf_object = pdf_object
        self._tree = tree
        self._depth = depth

    @property
    def type(self) -> str:
        """
        The structure type as given by the ``/S`` entry, prefixed by a slash, for example ``/Figure``.

        This can be a custom type. See :attr:`standard_type` for the type it maps to.
        """
        return str(self.pdf_object["/S"])

    @property
    def standard_type(self) -> str:
        """
        The structure type after resolving it through the role map of the structure tree.

        For a type which the role map does not map, this is the same as :attr:`type`.
        Custom types are mapped by word processors, for example ``/Diagram`` to ``/Figure``.
        """
        return self._tree._resolve_role(self.type)

    @property
    def alt(self) -> str | None:
        """
        The alternate description (``/Alt``), which screen readers speak instead of the content.

        ``None`` if the element has no ``/Alt`` entry, and an empty string if the entry
        is present but empty. Both mean that the element lacks a usable description.
        """
        return _get_text(self.pdf_object, "/Alt")

    @property
    def actual_text(self) -> str | None:
        """
        The replacement text (``/ActualText``) for the content of this element.

        ``None`` if the element has no ``/ActualText`` entry.
        """
        return _get_text(self.pdf_object, "/ActualText")

    @property
    def page_number(self) -> int | None:
        """
        The zero-based number of the page the content of this element is rendered on.

        This is the page given by the ``/Pg`` entry of the element. Without one, it is
        the page of the first marked-content reference (``/MCR``) or object reference
        (``/OBJR``) in ``/K`` which gives a page. Content can span several pages, in
        which case this is the first one given.

        ``None`` if no page is given, which is common for elements that only group other
        elements, or if the page is not part of the document.
        """
        page = _get_page(self.pdf_object)
        if page is None:
            page = self._tree._get_content_page(self.pdf_object)
        return self._tree._get_page_number(page)

    @property
    def kids(self) -> list[StructElement | MarkedContentReference | StructObjectReference]:
        """
        The direct child structure elements and the references to page content, in document order.

        Marked-content identifiers and marked-content references (``/MCR``) give a
        :class:`MarkedContentReference`, object references (``/OBJR``) give a
        :class:`StructObjectReference`. Malformed references are skipped with a warning.

        Use :attr:`children` for the structure elements only.
        """
        return self._tree._get_kids(self.pdf_object, self._depth + 1)

    @property
    def children(self) -> list[StructElement]:
        """
        The direct child structure elements, in document order.

        References to page content are skipped. :attr:`kids` includes them. To visit
        the whole tree, use :meth:`StructTree.walk`, which is protected against cycles.
        """
        return self._tree._get_children(self.pdf_object, self._depth + 1)

    def __repr__(self) -> str:
        return f"<{self.__class__.__name__} {self.type} alt={self.alt!r}>"


class StructTree:
    """
    The logical structure tree of a tagged PDF file, rooted at the ``/StructTreeRoot`` dictionary.

    Retrieve it with :attr:`PdfReader.structure_tree <pypdf._doc_common.PdfDocCommon.structure_tree>`
    or :attr:`PdfWriter.structure_tree <pypdf._doc_common.PdfDocCommon.structure_tree>`.

    :meth:`walk` visits the structure elements only. :attr:`StructElement.kids`
    gives the references from an element to page content, but the content itself is
    not read. The ``/ParentTree``, attributes, class maps and the PDF 2.0 namespaces
    are not interpreted.

    Further information on the structure tree can be found in section 14.7 of
    the PDF 2.0 specification.
    """

    def __init__(self, pdf_object: DictionaryObject, document: PdfDocCommon) -> None:
        """
        Args:
            pdf_object: The structure tree root dictionary.
            document: The document the structure tree belongs to.
        """
        self.pdf_object = pdf_object
        self._document = document
        self._role_map: dict[str, str] | None = None
        self._standard_types: dict[str, str] = {}
        self._cyclic_types: set[str] = set()
        self._content_pages: dict[tuple[int, int, int], IndirectObject | None] = {}
        self._has_logged_malformed_reference = False

    @classmethod
    def _load(cls, document: PdfDocCommon) -> StructTree | None:
        """Create the structure tree of the document, or return ``None`` if it is not tagged."""
        root = document.root_object.get(CatalogAttributes.STRUCT_TREE_ROOT, NullObject()).get_object()
        if is_null_or_none(root):
            return None
        if not isinstance(root, DictionaryObject):
            logger_warning(
                "Ignoring /StructTreeRoot which is not a dictionary: %(root)s", source=__name__, root=_describe(root)
            )
            return None
        return cls(root, document)

    @property
    def role_map(self) -> dict[str, str]:
        """
        The role map, which maps custom structure types to other types.

        Keys and values are prefixed by a slash, for example ``{"/Diagram": "/Figure"}``.
        """
        return dict(self._get_role_map())

    def _get_role_map(self) -> dict[str, str]:
        """Parse the role map once, skipping entries which do not map to a name."""
        if self._role_map is None:
            self._role_map = {}
            role_map = self.pdf_object.get("/RoleMap", NullObject()).get_object()
            if isinstance(role_map, DictionaryObject):
                for key, value in role_map.items():
                    value_object = value.get_object()
                    if isinstance(value_object, NameObject):
                        self._role_map[str(key)] = str(value_object)
        return self._role_map

    @property
    def children(self) -> list[StructElement]:
        """The structure elements at the top of the tree, in document order."""
        return self._get_children(self.pdf_object, 1)

    def walk(self) -> Iterator[StructElement]:
        """
        Iterate over all structure elements, depth first and in document order.

        Each element is yielded once, even if the file references it more than once
        or contains cycles. A ``/K`` entry shared by several elements is followed for
        the first of them only. These repetitions are logged once per walk.

        Raises:
            LimitReachedError: If the tree is deeper than
                :attr:`~pypdf.Configuration.structure_tree_maximum_depth` or has more elements than
                :attr:`~pypdf.Configuration.structure_tree_maximum_entries`.
        """
        configuration = get_configuration()
        visited: set[tuple[int, int, int] | int] = set()
        state = _WalkState()
        stack: list[Iterator[StructElement]] = [iter(self._get_unvisited_children(self.pdf_object, 1, state))]
        while stack:
            element = next(stack[-1], None)
            if element is None:
                stack.pop()
                continue

            key = _object_key(element.pdf_object)
            if key in visited:
                self._log_repetition(element.pdf_object, state)
                continue
            visited.add(key)
            if element._depth > configuration.structure_tree_maximum_depth:
                raise LimitReachedError(
                    "Maximum structure tree depth reached: "
                    f"{element._depth} > {configuration.structure_tree_maximum_depth}."
                )
            if len(visited) > configuration.structure_tree_maximum_entries:
                raise LimitReachedError(
                    "Maximum structure tree entry limit reached: "
                    f"{len(visited)} > {configuration.structure_tree_maximum_entries}."
                )

            yield element
            stack.append(iter(self._get_unvisited_children(element.pdf_object, element._depth + 1, state)))

    def find(self, structure_type: str) -> Iterator[StructElement]:
        """
        Iterate over the structure elements of the given type, in the order of :meth:`walk`.

        An element matches if either its :attr:`~StructElement.type` or its
        :attr:`~StructElement.standard_type` is the given type. This way, looking for
        ``/Figure`` also finds custom types such as ``/Diagram`` which the role map
        maps to ``/Figure``.

        Args:
            structure_type: The structure type, with or without the leading slash.
        """
        if not structure_type.startswith("/"):
            structure_type = f"/{structure_type}"
        for element in self.walk():
            if structure_type in (element.type, element.standard_type):
                yield element

    def _resolve_role(self, structure_type: str) -> str:
        """
        Follow the role map from the given structure type until reaching a type it does not map.

        A type mapped to itself counts as not mapped. Types which lead into a cycle are not
        resolved. The result is cached for every type along the way, as a malformed file can
        chain many types.
        """
        if structure_type in self._standard_types:
            return self._standard_types[structure_type]

        role_map = self._get_role_map()
        chain = [structure_type]
        seen = {structure_type}
        resolved = structure_type
        is_cyclic = False
        while True:
            target = role_map.get(resolved)
            if target is None or target == resolved:
                break
            if target in self._standard_types:
                is_cyclic = target in self._cyclic_types
                resolved = self._standard_types[target]
                break
            if target in seen:
                logger_warning(
                    "Detected cycle in structure type role map for %(type)s",
                    source=__name__,
                    type=structure_type,
                )
                is_cyclic = True
                break
            chain.append(target)
            seen.add(target)
            resolved = target

        if is_cyclic:
            self._cyclic_types.update(chain)
        for chained_type in chain:
            self._standard_types[chained_type] = chained_type if is_cyclic else resolved
        return self._standard_types[structure_type]

    @staticmethod
    def _log_repetition(repeated: PdfObject, state: _WalkState) -> None:
        """Log the first repeated element or ``/K`` entry of a walk only, as a malformed file can repeat many."""
        if not state.has_logged:
            logger_warning(
                "Ignoring repeated reference in structure tree, as well as any further ones: %(repeated)s",
                source=__name__,
                repeated=_describe(repeated),
            )
            state.has_logged = True

    def _get_unvisited_children(
        self,
        pdf_object: DictionaryObject,
        depth: int,
        state: _WalkState,
    ) -> list[StructElement]:
        """
        Retrieve the child structure elements, unless the ``/K`` entry is an indirect array visited before.

        A ``/K`` entry belongs to one structure element. Following an array which is shared
        by several elements again would scan the same kids repeatedly.
        """
        kids = pdf_object.get("/K")
        if isinstance(kids, IndirectObject) and isinstance(kids.get_object(), ArrayObject):
            key = _reference_key(kids)
            if key in state.visited_kids:
                self._log_repetition(kids, state)
                return []
            state.visited_kids.add(key)
        return self._get_children(pdf_object, depth)

    def _get_content_page(self, pdf_object: DictionaryObject) -> IndirectObject | None:
        """
        Retrieve the page of the first content reference among the kids (``/K``) which gives one.

        The result for an indirect ``/K`` entry is cached, as a malformed file can share
        one with many elements.
        """
        kids = pdf_object.get("/K")
        if not isinstance(kids, IndirectObject):
            return self._find_content_page(kids)
        key = _reference_key(kids)
        if key not in self._content_pages:
            self._content_pages[key] = self._find_content_page(kids)
        return self._content_pages[key]

    def _find_content_page(self, kids: PdfObject | None) -> IndirectObject | None:
        """Find the page of the first marked-content or object reference dictionary which gives one."""
        kids_object = None if kids is None else kids.get_object()
        if kids_object is None or is_null_or_none(kids_object):
            return None
        for kid in kids_object if isinstance(kids_object, ArrayObject) else [kids_object]:
            kid_object = kid.get_object()
            if _is_content_reference(kid_object):
                reference = self._get_content_reference(kid_object, None)
                if not isinstance(reference, str) and reference._page is not None:
                    return reference._page
        return None

    def _get_page_number(self, page: IndirectObject | None) -> int | None:
        """Retrieve the zero-based number of a page, or ``None`` if it is not part of the document."""
        return None if page is None else self._document._get_page_number_by_indirect(page)

    def _get_content_reference(
        self, kid: int | DictionaryObject, element_page: IndirectObject | None
    ) -> MarkedContentReference | StructObjectReference | str:
        """
        Interpret a resolved kid which refers to page content.

        The page of a reference dictionary takes precedence over the page of the element.

        Returns:
            The reference, or the reason why the kid is malformed.
        """
        if isinstance(kid, int):
            if kid < 0:
                return "negative marked-content identifier"
            return MarkedContentReference(int(kid), None, None, element_page, self)

        own_page = _get_page(kid)
        page = element_page if own_page is None else own_page
        reference_type = kid.get("/Type", NullObject()).get_object()
        if reference_type == "/OBJR" or (reference_type != "/MCR" and "/Obj" in kid):
            target = kid.get("/Obj", NullObject()).get_object()
            if not isinstance(target, DictionaryObject):
                return "/Obj is missing or not a dictionary"
            return StructObjectReference(target, kid, page, self)

        mcid = kid.get("/MCID", NullObject()).get_object()
        if not isinstance(mcid, int) or mcid < 0:
            return "/MCID is missing or not a non-negative integer"
        stream = kid.get("/Stm", NullObject()).get_object()
        if is_null_or_none(stream):
            return MarkedContentReference(int(mcid), None, kid, page, self)
        if not isinstance(stream, StreamObject):
            return "/Stm is not a stream"
        return MarkedContentReference(int(mcid), stream, kid, page, self)

    def _log_malformed_reference(self, element: DictionaryObject, kid: PdfObject, reason: str) -> None:
        """Log the first malformed reference to page content only, as a malformed file can contain many."""
        if not self._has_logged_malformed_reference:
            logger_warning(
                "Ignoring malformed reference to page content, as well as any further ones: "
                "%(kid)s in %(element)s (%(reason)s)",
                source=__name__,
                kid=_describe(kid),
                element=_describe(element),
                reason=reason,
            )
            self._has_logged_malformed_reference = True

    def _get_children(self, pdf_object: DictionaryObject, depth: int) -> list[StructElement]:
        """Retrieve the structure elements among the kids, skipping references to page content."""
        kids = self._get_kids(pdf_object, depth, include_content=False)
        return [kid for kid in kids if isinstance(kid, StructElement)]

    def _get_kids(
        self, pdf_object: DictionaryObject, depth: int, include_content: bool = True
    ) -> list[StructElement | MarkedContentReference | StructObjectReference]:
        """
        Retrieve the kids (``/K``) of a structure element or the tree root.

        Args:
            pdf_object: The dictionary holding the ``/K`` entry.
            depth: The depth of child structure elements.
            include_content: Whether to include the references to page content.
        """
        element_page = _get_page(pdf_object)
        kids = pdf_object.get("/K", NullObject()).get_object()
        if is_null_or_none(kids):
            return []
        kid_list = kids if isinstance(kids, ArrayObject) else [kids]

        result: list[StructElement | MarkedContentReference | StructObjectReference] = []
        for kid in kid_list:
            kid_object = kid.get_object()
            if _is_content_reference(kid_object):
                if include_content:
                    reference = self._get_content_reference(kid_object, element_page)
                    if isinstance(reference, str):
                        self._log_malformed_reference(pdf_object, kid, reference)
                    else:
                        result.append(reference)
                continue
            if is_null_or_none(kid_object):
                continue
            if not isinstance(kid_object, DictionaryObject):
                logger_warning(
                    "Ignoring structure element kid which is not a dictionary: %(kid)s",
                    source=__name__,
                    kid=_describe(kid),
                )
                continue
            structure_type = kid_object.get("/S", NullObject()).get_object()
            if not isinstance(structure_type, NameObject):
                logger_warning(
                    "Ignoring structure element whose structure type is %(type)s instead of a name: %(kid)s",
                    source=__name__,
                    type=type(structure_type).__name__,
                    kid=_describe(kid),
                )
                continue
            result.append(StructElement(kid_object, self, depth))
        return result
