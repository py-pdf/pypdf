"""Test the pypdf.generic._structure module."""
from io import BytesIO
from unittest import mock

import pytest

from pypdf import PdfReader, PdfWriter, apply_configuration
from pypdf.errors import LimitReachedError
from pypdf.generic import (
    ArrayObject,
    ByteStringObject,
    DictionaryObject,
    FloatObject,
    IndirectObject,
    MarkedContentReference,
    NameObject,
    NullObject,
    NumberObject,
    PdfObject,
    StreamObject,
    StructElement,
    StructObjectReference,
    StructTree,
    TextStringObject,
)
from tests import RESOURCE_ROOT, SAMPLE_ROOT

GEOBASE_PATH = RESOURCE_ROOT / "GeoBase_NHNC1_Data_Model_UML_EN.pdf"


def _element(structure_type: str, kids: PdfObject | None = None, **entries: PdfObject) -> DictionaryObject:
    """Create a structure element dictionary, passing further entries without their leading slash."""
    element = DictionaryObject({NameObject("/S"): NameObject(structure_type)})
    if kids is not None:
        element[NameObject("/K")] = kids
    for key, value in entries.items():
        element[NameObject(f"/{key}")] = value
    return element


def _reference(reference_type: str | None = None, **entries: PdfObject) -> DictionaryObject:
    """Create a marked-content or object reference dictionary, passing entries without their leading slash."""
    reference = DictionaryObject({NameObject(f"/{key}"): value for key, value in entries.items()})
    if reference_type is not None:
        reference[NameObject("/Type")] = NameObject(reference_type)
    return reference


def _add_structure_tree(
    writer: PdfWriter, kids: PdfObject, role_map: PdfObject | None = None
) -> StructTree:
    """Add a structure tree root with the given kids to the writer and return its structure tree."""
    root = DictionaryObject({NameObject("/Type"): NameObject("/StructTreeRoot"), NameObject("/K"): kids})
    if role_map is not None:
        root[NameObject("/RoleMap")] = role_map
    writer.root_object[NameObject("/StructTreeRoot")] = writer._add_object(root)
    tree = writer.structure_tree
    assert tree is not None
    return tree


def _types(elements: list[StructElement]) -> list[str]:
    return [element.type for element in elements]


def test_structure_tree__untagged() -> None:
    """Documents without a structure tree have no structure tree object."""
    assert PdfReader(RESOURCE_ROOT / "crazyones.pdf").structure_tree is None
    assert PdfWriter().structure_tree is None

    writer = PdfWriter()
    writer.root_object[NameObject("/StructTreeRoot")] = NullObject()
    assert writer.structure_tree is None


def test_structure_tree__root_is_not_a_dictionary(caplog: pytest.LogCaptureFixture) -> None:
    """A /StructTreeRoot which is not a dictionary is ignored with a warning."""
    writer = PdfWriter()
    writer.root_object[NameObject("/StructTreeRoot")] = ArrayObject()
    assert writer.structure_tree is None
    assert "Ignoring /StructTreeRoot which is not a dictionary: ArrayObject" in caplog.text


def test_structure_tree__alt_text_is_read() -> None:
    """The alternate description of a figure is read."""
    reader = PdfReader(RESOURCE_ROOT / "git.pdf")
    tree = reader.structure_tree
    assert tree is not None
    assert isinstance(tree.pdf_object, DictionaryObject)
    assert _types(list(tree.walk())) == ["/Document", "/P", "/Figure"]

    figures = list(tree.find("Figure"))
    assert len(figures) == 1
    figure = figures[0]
    assert figure.alt == "Logo github - Icônes des médias sociaux gratuites"
    assert figure.actual_text is None
    assert figure.page_number == 0
    assert figure.children == []
    assert repr(figure) == "<StructElement /Figure alt='Logo github - Icônes des médias sociaux gratuites'>"


def test_structure_tree__empty_and_missing_alt() -> None:
    """An empty /Alt is an empty string, while a missing /Alt is None."""
    tree = PdfReader(GEOBASE_PATH).structure_tree
    assert tree is not None
    figures = list(tree.find("/Figure"))
    assert len(figures) == 17
    assert {figure.alt for figure in figures} == {""}

    tree = PdfReader(RESOURCE_ROOT / "missing_info.pdf").structure_tree
    assert tree is not None
    assert [figure.alt for figure in tree.find("Figure")] == [
        None,
        "A puzzle ball with letters and symbols\n\nDescription automatically generated",
    ]


def test_structure_tree__survey_of_tagged_resources() -> None:
    """Structure trees of real files are walked completely, including a large one, and their kids are read."""
    expected = {
        "GeoBase_NHNC1_Data_Model_UML_EN.pdf": (492, 17, 420, 14),
        "git.pdf": (3, 1, 2, 0),
        "issue-604.pdf": (8716, 1, 8070, 937),
        "missing_info.pdf": (24, 2, 14, 0),
        "issue-914-xmp-data.pdf": (355, 0, 308, 0),
        "two-different-pages.pdf": (4, 0, 3, 0),
    }
    for name, (element_count, figure_count, marked_content_count, object_count) in expected.items():
        tree = PdfReader(RESOURCE_ROOT / name).structure_tree
        assert tree is not None, name
        elements = list(tree.walk())
        assert len(elements) == element_count, name
        assert sum(1 for _ in tree.find("Figure")) == figure_count, name

        references = [kid for element in elements for kid in element.kids if not isinstance(kid, StructElement)]
        assert sum(isinstance(kid, MarkedContentReference) for kid in references) == marked_content_count, name
        assert sum(isinstance(kid, StructObjectReference) for kid in references) == object_count, name
        # Apart from the references, the kids are the children.
        for element in elements:
            child_elements = [kid.pdf_object for kid in element.kids if isinstance(kid, StructElement)]
            assert child_elements == [child.pdf_object for child in element.children], name


@pytest.mark.samples
def test_structure_tree__tagged_sample() -> None:
    """Content references in a tagged file give the page of elements without /Pg, and are listed in the kids."""
    reader = PdfReader(SAMPLE_ROOT / "030-tagged-pdf" / "tagged.pdf")
    tree = reader.structure_tree
    assert tree is not None
    assert tree.role_map == {"/Chapter": "/Sect"}
    assert [(element.type, element.standard_type, element.page_number) for element in tree.walk()] == [
        ("/Document", "/Document", None),
        ("/Chapter", "/Sect", None),
        ("/H1", "/H1", 0),
        ("/P", "/P", 0),
        ("/Link", "/Link", 0),
        ("/Chapter", "/Sect", None),
        ("/H1", "/H1", 1),
        ("/Figure", "/Figure", 1),
        # Its content is split across pages 2 and 3 by marked-content references.
        ("/P", "/P", 1),
        # Its marked-content reference points into a form XObject.
        ("/P", "/P", 2),
        ("/P", "/P", None),
        ("/Link", "/Link", 2),
    ]
    assert [figure.alt for figure in tree.find("Figure")] == ["Eight coloured squares in two rows"]
    assert len(list(tree.find("Sect"))) == 2

    # The link is in the middle of the paragraph.
    paragraph = next(tree.find("P"))
    assert [repr(kid) for kid in paragraph.kids] == [
        "<MarkedContentReference mcid=1 page_number=0>",
        "<StructElement /Link alt=None>",
        "<MarkedContentReference mcid=3 page_number=0>",
    ]
    link = next(tree.find("Link"))
    annotation = link.kids[1]
    assert isinstance(annotation, StructObjectReference)
    assert annotation.target["/Subtype"] == NameObject("/Link")
    assert annotation.page_number == 0

    figure = next(tree.find("Figure"))
    (image,) = figure.kids
    assert isinstance(image, StructObjectReference)
    assert image.target["/Subtype"] == NameObject("/Image")
    assert image.page_number == 1

    form_paragraph = list(tree.find("P"))[2]
    (reference,) = form_paragraph.kids
    assert isinstance(reference, MarkedContentReference)
    assert reference.mcid == 0
    assert reference.page_number == 2
    assert reference.stream is not None
    assert reference.stream["/Subtype"] == NameObject("/Form")


def test_structure_tree__role_map() -> None:
    """Custom structure types are resolved to standard types through the role map."""
    tree = PdfReader(GEOBASE_PATH).structure_tree
    assert tree is not None
    assert len(tree.role_map) == 16
    assert tree.role_map["/InlineShape"] == "/Sect"
    assert tree.role_map["/Diagram"] == "/Figure"

    inline_shapes = list(tree.find("InlineShape"))
    assert len(inline_shapes) == 14
    assert {(element.type, element.standard_type) for element in inline_shapes} == {("/InlineShape", "/Sect")}
    sections = list(tree.find("Sect"))
    assert set(_types(sections)) == {"/InlineShape", "/Textbox"}

    # Standard types without a mapping are returned unchanged.
    paragraph = next(tree.find("P"))
    assert paragraph.standard_type == paragraph.type == "/P"

    # The returned role map is a copy.
    tree.role_map["/P"] = "/Figure"
    assert "/P" not in tree.role_map


def test_structure_tree__role_map_chain_and_invalid_entries() -> None:
    """Role map chains are followed, and malformed role maps are tolerated."""
    writer = PdfWriter()
    role_map = DictionaryObject(
        {
            NameObject("/Chart"): NameObject("/Diagram"),
            NameObject("/Diagram"): writer._add_object(NameObject("/Figure")),
            NameObject("/Broken"): NumberObject(1),
        }
    )
    tree = _add_structure_tree(
        writer, ArrayObject([_element("/Chart"), _element("/Broken")]), role_map=writer._add_object(role_map)
    )
    assert tree.role_map == {"/Chart": "/Diagram", "/Diagram": "/Figure"}
    assert [element.standard_type for element in tree.walk()] == ["/Figure", "/Broken"]
    assert _types(list(tree.find("Figure"))) == ["/Chart"]
    assert _types(list(tree.find("Diagram"))) == []

    tree = _add_structure_tree(writer, _element("/P"), role_map=ArrayObject())
    assert tree.role_map == {}


def test_structure_tree__role_map_cycle(caplog: pytest.LogCaptureFixture) -> None:
    """A looping role map terminates and leaves the type unresolved."""
    writer = PdfWriter()
    role_map = DictionaryObject({NameObject("/A"): NameObject("/B"), NameObject("/B"): NameObject("/A")})
    tree = _add_structure_tree(writer, ArrayObject([_element("/A"), _element("/A")]), role_map=role_map)
    assert [element.standard_type for element in tree.walk()] == ["/A", "/A"]
    # The resolution is cached, so the warning is logged once.
    assert caplog.text.count("Detected cycle in structure type role map for /A") == 1


def test_structure_tree__role_map_chain_into_cycle(caplog: pytest.LogCaptureFixture) -> None:
    """Types leading into a cycle are left unresolved, and types mapped to themselves count as standard."""
    writer = PdfWriter()
    role_map = DictionaryObject(
        {
            NameObject("/X"): NameObject("/A"),
            NameObject("/A"): NameObject("/B"),
            NameObject("/B"): NameObject("/A"),
            NameObject("/Y"): NameObject("/X"),
            NameObject("/Document"): NameObject("/Document"),
            NameObject("/Book"): NameObject("/Document"),
        }
    )
    kids = ArrayObject([_element(structure_type) for structure_type in ("/X", "/B", "/Y", "/Document", "/Book")])
    tree = _add_structure_tree(writer, kids, role_map=role_map)
    assert [element.standard_type for element in tree.walk()] == ["/X", "/B", "/Y", "/Document", "/Document"]
    assert caplog.text.count("Detected cycle") == 1
    assert "Detected cycle in structure type role map for /X" in caplog.text


def test_structure_tree__role_map_chain_is_cached() -> None:
    """Resolving a type caches every type of its chain, so long chains take linear time."""
    writer = PdfWriter()
    chain_length = 50
    role_map = DictionaryObject(
        {NameObject(f"/T{index}"): NameObject(f"/T{index + 1}") for index in range(chain_length)}
    )
    role_map[NameObject(f"/T{chain_length}")] = NameObject("/Figure")
    kids = ArrayObject([_element(f"/T{index}") for index in range(chain_length + 1)])
    tree = _add_structure_tree(writer, kids, role_map=role_map)

    with mock.patch.object(StructTree, "_get_role_map", autospec=True, side_effect=StructTree._get_role_map) as get:
        assert {element.standard_type for element in tree.walk()} == {"/Figure"}
    assert get.call_count == 1

    # A chain resolved from its end reuses the types resolved before: the last type needs
    # two lookups, and every other type one.
    tree = _add_structure_tree(writer, ArrayObject(reversed(kids)), role_map=role_map)
    lookups = mock.MagicMock(wraps=tree.role_map)
    tree._role_map = lookups
    assert {element.standard_type for element in tree.walk()} == {"/Figure"}
    assert lookups.get.call_count == len(kids) + 1


def test_structure_tree__page_number() -> None:
    """The page is taken from /Pg, else from the first content reference which gives one."""
    writer = PdfWriter()
    pages: list[IndirectObject] = []
    for _ in range(3):
        page = writer.add_blank_page(100, 100).indirect_reference
        assert page is not None
        pages.append(page)

    annotation = writer._add_object(DictionaryObject())

    def content_reference(reference_type: str, page: IndirectObject | None = None) -> DictionaryObject:
        if reference_type == "/MCR":
            reference = _reference(reference_type, MCID=NumberObject(0))
        else:
            reference = _reference(reference_type, Obj=annotation)
        if page is not None:
            reference[NameObject("/Pg")] = page
        return reference

    own_page = _element("/H1", NumberObject(0), Pg=pages[0])
    # A marked-content reference overrides /Pg for its own content only.
    own_page_and_reference = _element("/P", content_reference("/MCR", pages[2]), Pg=pages[1])
    # A malformed reference gives no page, as it is not part of the kids either.
    malformed = _reference("/MCR", MCID=NumberObject(-1), Pg=pages[0])
    spanning = _element(
        "/P", ArrayObject([NumberObject(0), content_reference("/MCR"), malformed, content_reference("/MCR", pages[1]),
                           content_reference("/MCR", pages[2])])
    )
    link = _element("/Link", writer._add_object(content_reference("/OBJR", pages[2])))
    # The page is supposed to be an indirect reference. A direct one is ignored.
    invalid_page = _element("/Figure", content_reference("/MCR", pages[0]), Pg=DictionaryObject())
    # Grouping elements do not take the page of their parent or their kids.
    section = _element("/Sect", ArrayObject([own_page, own_page_and_reference, spanning, link, invalid_page]))
    document = _element("/Document", ArrayObject([section, _element("/P", NumberObject(1))]), Pg=pages[2])
    tree = _add_structure_tree(writer, document)

    assert [(element.type, element.page_number) for element in tree.walk()] == [
        ("/Document", 2),
        ("/Sect", None),
        ("/H1", 0),
        ("/P", 1),
        ("/P", 1),
        ("/Link", 2),
        ("/Figure", 0),
        ("/P", None),
    ]

    # Pages which are no longer part of the document have no page number.
    writer.remove_page(2)
    assert next(tree.walk()).page_number is None

    # A missing /K has no content page.
    writer.root_object[NameObject("/StructTreeRoot")] = NullObject()
    tree = _add_structure_tree(writer, _element("/P", writer._add_object(NullObject())))
    assert tree.children[0].page_number is None


def test_structure_tree__content_references(caplog: pytest.LogCaptureFixture) -> None:
    """All forms of references to page content are read, with the page of the reference, else of the element."""
    writer = PdfWriter()
    pages: list[IndirectObject] = []
    for _ in range(2):
        page = writer.add_blank_page(100, 100).indirect_reference
        assert page is not None
        pages.append(page)
    form = writer._add_object(StreamObject())
    link = writer._add_object(DictionaryObject({NameObject("/Subtype"): NameObject("/Link")}))
    kids = ArrayObject(
        [
            NumberObject(0),
            writer._add_object(NumberObject(1)),
            _reference("/MCR", MCID=NumberObject(2)),
            _reference("/MCR", MCID=writer._add_object(NumberObject(3)), Pg=pages[1]),
            _reference("/MCR", MCID=NumberObject(0), Stm=form),
            _reference("/MCR", MCID=NumberObject(4), Stm=NullObject()),
            _reference("/OBJR", Obj=link),
            _reference("/OBJR", Obj=link, Pg=pages[1]),
            _reference("/OBJR", Obj=form),
            # Without /Type, the entries tell the kind of reference, and /Obj takes precedence.
            _reference(MCID=NumberObject(5)),
            _reference(Obj=link),
            _reference(MCID=NumberObject(6), Obj=link),
            # /Type takes precedence over the entries, also if it is an indirect object.
            _reference("/MCR", MCID=NumberObject(7), Obj=link),
            _reference(MCID=NumberObject(8), Obj=link, Type=writer._add_object(NameObject("/MCR"))),
            # A page which is not an indirect reference is ignored.
            _reference("/MCR", MCID=NumberObject(9), Pg=DictionaryObject()),
        ]
    )
    tree = _add_structure_tree(writer, _element("/P", kids, Pg=pages[0]))
    element = tree.children[0]

    form_reference = f"{form.idnum} {form.generation} R"
    link_reference = f"{link.idnum} {link.generation} R"
    assert [repr(kid) for kid in element.kids] == [
        "<MarkedContentReference mcid=0 page_number=0>",
        "<MarkedContentReference mcid=1 page_number=0>",
        "<MarkedContentReference mcid=2 page_number=0>",
        "<MarkedContentReference mcid=3 page_number=1>",
        f"<MarkedContentReference mcid=0 page_number=0 stream=StreamObject {form_reference}>",
        "<MarkedContentReference mcid=4 page_number=0>",
        f"<StructObjectReference target=DictionaryObject {link_reference} page_number=0>",
        f"<StructObjectReference target=DictionaryObject {link_reference} page_number=1>",
        f"<StructObjectReference target=StreamObject {form_reference} page_number=0>",
        "<MarkedContentReference mcid=5 page_number=0>",
        f"<StructObjectReference target=DictionaryObject {link_reference} page_number=0>",
        f"<StructObjectReference target=DictionaryObject {link_reference} page_number=0>",
        "<MarkedContentReference mcid=7 page_number=0>",
        "<MarkedContentReference mcid=8 page_number=0>",
        "<MarkedContentReference mcid=9 page_number=0>",
    ]
    assert element.children == []
    assert caplog.text == ""

    # An integer identifier has no dictionary of its own.
    integer = element.kids[0]
    assert isinstance(integer, MarkedContentReference)
    assert integer.pdf_object is None
    assert type(integer.mcid) is int
    in_form = element.kids[4]
    assert isinstance(in_form, MarkedContentReference)
    assert in_form.pdf_object is kids[4]
    assert in_form.stream is form.get_object()
    annotation = element.kids[6]
    assert isinstance(annotation, StructObjectReference)
    assert annotation.pdf_object is kids[6]
    assert annotation.target is link.get_object()


def test_structure_tree__content_references_without_page() -> None:
    """References without a valid page are kept, without a page number."""
    writer = PdfWriter()
    writer.add_blank_page(100, 100)
    removed_page = writer.add_blank_page(100, 100).indirect_reference
    assert removed_page is not None
    link = writer._add_object(DictionaryObject({NameObject("/Subtype"): NameObject("/Link")}))
    kids = ArrayObject(
        [
            NumberObject(0),
            _reference("/MCR", MCID=NumberObject(1)),
            _reference("/OBJR", Obj=link),
            _reference("/MCR", MCID=NumberObject(2), Pg=removed_page),
        ]
    )
    # The page of the element is supposed to be an indirect reference. A direct one is ignored.
    tree = _add_structure_tree(writer, _element("/P", kids, Pg=DictionaryObject()))
    writer.remove_page(1)
    assert [(type(kid), kid.page_number) for kid in tree.children[0].kids] == [
        (MarkedContentReference, None),
        (MarkedContentReference, None),
        (StructObjectReference, None),
        (MarkedContentReference, None),
    ]


def test_structure_tree__page_referring_to_null() -> None:
    """A /Pg which refers to null counts as missing, as a direct null does."""
    writer = PdfWriter()
    writer.add_blank_page(100, 100)
    page = writer.add_blank_page(100, 100).indirect_reference
    assert page is not None
    null_page = writer._add_object(NullObject())
    kids = ArrayObject(
        [
            _element("/P", _reference("/MCR", MCID=NumberObject(0), Pg=page), Pg=null_page),
            _element("/P", _reference("/MCR", MCID=NumberObject(0), Pg=null_page), Pg=page),
        ]
    )
    tree = _add_structure_tree(writer, kids)
    elements = list(tree.walk())
    assert [element.page_number for element in elements] == [1, 1]
    assert [kid.page_number for element in elements for kid in element.kids] == [1, 1]


@pytest.mark.parametrize(
    ("kid", "reason"),
    [
        pytest.param(NumberObject(-1), "negative marked-content identifier", id="negative identifier"),
        pytest.param(_reference("/MCR"), "/MCID is missing or not a non-negative integer", id="missing /MCID"),
        pytest.param(
            _reference("/MCR", MCID=NumberObject(-1)),
            "/MCID is missing or not a non-negative integer",
            id="negative /MCID",
        ),
        pytest.param(
            _reference("/MCR", MCID=FloatObject(1.5)),
            "/MCID is missing or not a non-negative integer",
            id="/MCID which is not an integer",
        ),
        pytest.param(
            _reference("/MCR", MCID=NumberObject(0), Stm=NumberObject(7)),
            "/Stm is not a stream",
            id="/Stm which is not a stream",
        ),
        pytest.param(
            _reference("/MCR", MCID=NumberObject(0), Stm=DictionaryObject()),
            "/Stm is not a stream",
            id="/Stm which is a dictionary",
        ),
        pytest.param(_reference("/OBJR"), "/Obj is missing or not a dictionary", id="missing /Obj"),
        pytest.param(_reference("/OBJR", Obj=NullObject()), "/Obj is missing or not a dictionary", id="null /Obj"),
        pytest.param(
            _reference("/OBJR", MCID=NumberObject(0)), "/Obj is missing or not a dictionary", id="/OBJR with /MCID"
        ),
        pytest.param(
            _reference(Obj=NumberObject(3)), "/Obj is missing or not a dictionary", id="/Obj which is not a dictionary"
        ),
    ],
)
def test_structure_tree__malformed_content_references(
    kid: PdfObject, reason: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Malformed references to page content are skipped, and only reading the kids logs it."""
    writer = PdfWriter()
    element = writer._add_object(_element("/P", ArrayObject([kid, NumberObject(0)])))
    tree = _add_structure_tree(writer, element)
    assert _types(list(tree.walk())) == ["/P"]
    assert caplog.text == ""

    assert [repr(reference) for reference in tree.children[0].kids] == [
        "<MarkedContentReference mcid=0 page_number=None>"
    ]
    assert caplog.text.count("Ignoring malformed reference to page content") == 1
    assert (
        "Ignoring malformed reference to page content, as well as any further ones: "
        f"{type(kid).__name__} in DictionaryObject {element.idnum} {element.generation} R ({reason})\n"
    ) in caplog.text


def test_structure_tree__malformed_content_references_are_logged_once(caplog: pytest.LogCaptureFixture) -> None:
    """Malformed references are logged once per structure tree, as a small file can reference many of them often."""
    writer = PdfWriter()
    shared_kids = writer._add_object(ArrayObject([NumberObject(-1)] * 1000))
    tree = _add_structure_tree(writer, ArrayObject([_element("/P", shared_kids) for _ in range(100)]))
    assert [len(element.kids) for element in tree.children] == [0] * 100
    assert caplog.text.count("Ignoring malformed reference to page content") == 1


def test_structure_tree__kids_keep_document_order() -> None:
    """The kids keep the order of elements and references, and each element uses its own page only."""
    writer = PdfWriter()
    page = writer.add_blank_page(100, 100).indirect_reference
    assert page is not None
    link = _element("/Link", NumberObject(1))
    tree = _add_structure_tree(writer, _element("/P", ArrayObject([NumberObject(0), link, NumberObject(2)]), Pg=page))

    paragraph = tree.children[0]
    assert [repr(kid) for kid in paragraph.kids] == [
        "<MarkedContentReference mcid=0 page_number=0>",
        "<StructElement /Link alt=None>",
        "<MarkedContentReference mcid=2 page_number=0>",
    ]
    assert _types(paragraph.children) == ["/Link"]
    # The link has no /Pg, and does not take the page of its parent.
    child = paragraph.kids[1]
    assert isinstance(child, StructElement)
    assert [repr(kid) for kid in child.kids] == ["<MarkedContentReference mcid=1 page_number=None>"]


def test_structure_tree__kids_of_elements_sharing_kids() -> None:
    """Elements sharing an indirect /K array each list all of its kids, on their own page."""
    writer = PdfWriter()
    pages = [writer.add_blank_page(100, 100).indirect_reference for _ in range(2)]
    shared_kids = writer._add_object(ArrayObject([NumberObject(0), _element("/Span")]))
    tree = _add_structure_tree(writer, ArrayObject([_element("/P", shared_kids, Pg=page) for page in pages if page]))
    assert [[repr(kid) for kid in element.kids] for element in tree.children] == [
        ["<MarkedContentReference mcid=0 page_number=0>", "<StructElement /Span alt=None>"],
        ["<MarkedContentReference mcid=0 page_number=1>", "<StructElement /Span alt=None>"],
    ]


def test_structure_tree__cyclic_kids(caplog: pytest.LogCaptureFixture) -> None:
    """A cycle of /K references terminates after visiting each element once."""
    writer = PdfWriter()
    writer.add_blank_page(100, 100)
    section = _element("/Sect")
    section_reference = writer._add_object(section)
    figure_reference = writer._add_object(_element("/Figure", section_reference))
    section[NameObject("/K")] = figure_reference
    _add_structure_tree(writer, section_reference)

    output = BytesIO()
    writer.write(output)
    tree = PdfReader(output).structure_tree
    assert tree is not None
    assert _types(list(tree.walk())) == ["/Sect", "/Figure"]
    assert caplog.text.count("Ignoring repeated reference in structure tree, as well as any further ones: ") == 1


def test_structure_tree__repeated_direct_element(caplog: pytest.LogCaptureFixture) -> None:
    """A direct element referenced several times is visited once, and the repetition is logged once."""
    writer = PdfWriter()
    paragraph = _element("/P")
    tree = _add_structure_tree(writer, ArrayObject([paragraph, paragraph, paragraph]))
    assert _types(list(tree.walk())) == ["/P"]
    assert caplog.text.count("Ignoring repeated reference in structure tree") == 1


def test_structure_tree__shared_kids_are_scanned_once(caplog: pytest.LogCaptureFixture) -> None:
    """An indirect /K array shared by several elements is scanned once, so a small file cannot cause repeated work."""
    writer = PdfWriter()
    page = writer.add_blank_page(100, 100).indirect_reference
    assert page is not None
    marked_content_reference = DictionaryObject(
        {NameObject("/Type"): NameObject("/MCR"), NameObject("/MCID"): NumberObject(0), NameObject("/Pg"): page}
    )
    shared_kids = writer._add_object(
        ArrayObject([NumberObject(0), TextStringObject("invalid"), marked_content_reference, _element("/Span")])
    )
    tree = _add_structure_tree(writer, ArrayObject([_element("/P", shared_kids) for _ in range(3)]))

    with mock.patch.object(
        StructTree, "_find_content_page", autospec=True, side_effect=StructTree._find_content_page
    ) as find_page:
        assert [(element.type, element.page_number) for element in tree.walk()] == [
            ("/P", 0),
            ("/Span", None),
            ("/P", 0),
            ("/P", 0),
        ]
    # The page of the shared array is looked up once, and /Span has a direct /K.
    assert find_page.call_count == 2
    # The kids, including the invalid one, are scanned for the first element only.
    assert caplog.text.count("Ignoring structure element kid which is not a dictionary") == 1
    assert caplog.text.count("Ignoring repeated reference in structure tree") == 1
    # Looking at the kids of a single element is not affected.
    caplog.clear()
    assert [_types(element.children) for element in tree.children] == [["/Span"]] * 3
    assert caplog.text.count("Ignoring structure element kid which is not a dictionary") == 3


def test_structure_tree__shared_marked_content_identifier(caplog: pytest.LogCaptureFixture) -> None:
    """Elements sharing an indirect marked-content identifier as /K are no repetition."""
    writer = PdfWriter()
    pages = [writer.add_blank_page(100, 100).indirect_reference for _ in range(2)]
    identifier = writer._add_object(NumberObject(0))
    tree = _add_structure_tree(writer, ArrayObject([_element("/P", identifier, Pg=page) for page in pages if page]))
    assert [(element.type, element.page_number) for element in tree.walk()] == [("/P", 0), ("/P", 1)]
    assert caplog.text == ""


def test_structure_tree__objects_of_other_documents() -> None:
    """Objects of another document are not mistaken for repetitions of objects with the same number."""
    reader = PdfReader(RESOURCE_ROOT / "git.pdf")
    foreign_document = reader.structure_tree
    assert foreign_document is not None
    foreign_element = foreign_document.children[0].pdf_object
    assert foreign_element.indirect_reference is not None

    writer = PdfWriter()
    while len(writer._objects) < foreign_element.indirect_reference.idnum:
        writer._add_object(NullObject())
    local_element = _element("/P")
    local_reference = writer._add_object(local_element)
    assert local_reference.idnum == foreign_element.indirect_reference.idnum + 1
    writer._objects[foreign_element.indirect_reference.idnum - 1] = local_element
    local_element.indirect_reference = IndirectObject(foreign_element.indirect_reference.idnum, 0, writer)

    tree = _add_structure_tree(writer, ArrayObject([local_element, foreign_element]))
    assert _types(list(tree.walk())) == ["/P", "/Document", "/P", "/Figure"]


def test_structure_tree__entry_limit() -> None:
    """The configured maximum number of structure elements is enforced."""
    writer = PdfWriter()
    # References to page content do not count.
    paragraph = _element("/P", ArrayObject([NumberObject(0), NumberObject(1)]))
    tree = _add_structure_tree(writer, ArrayObject([paragraph, _element("/P", _element("/Span"))]))

    with apply_configuration(structure_tree_maximum_entries=3):
        assert len(list(tree.walk())) == 3
    with apply_configuration(structure_tree_maximum_entries=2), pytest.raises(
        LimitReachedError, match=r"^Maximum structure tree entry limit reached: 3 > 2\.$"
    ):
        list(tree.walk())


def test_structure_tree__depth_limit() -> None:
    """The configured maximum nesting depth of structure elements is enforced."""
    writer = PdfWriter()
    tree = _add_structure_tree(writer, _element("/Sect", _element("/P", _element("/Span"))))

    with apply_configuration(structure_tree_maximum_depth=3):
        assert [element.type for element in tree.walk()] == ["/Sect", "/P", "/Span"]
    with apply_configuration(structure_tree_maximum_depth=2), pytest.raises(
        LimitReachedError, match=r"^Maximum structure tree depth reached: 3 > 2\.$"
    ):
        list(tree.walk())


def test_structure_tree__deep_tree_without_recursion() -> None:
    """Deep trees are walked without hitting the recursion limit."""
    writer = PdfWriter()
    element = _element("/Span")
    for _ in range(5000):
        element = _element("/Div", element)
    tree = _add_structure_tree(writer, element)

    with apply_configuration(structure_tree_maximum_depth=10_000):
        assert sum(1 for _ in tree.walk()) == 5001


@pytest.mark.parametrize(
    ("kids", "expected"),
    [
        pytest.param(_element("/P"), ["/P"], id="dictionary"),
        pytest.param(NumberObject(3), [], id="marked-content identifier"),
        pytest.param(NullObject(), [], id="null"),
        pytest.param(
            ArrayObject([NumberObject(0), _element("/P"), _element("/H1")]), ["/P", "/H1"], id="array"
        ),
        pytest.param(ArrayObject([NullObject(), _element("/P")]), ["/P"], id="null in array"),
        pytest.param(
            DictionaryObject({NameObject("/Type"): NameObject("/MCR"), NameObject("/MCID"): NumberObject(0)}),
            [],
            id="marked-content reference",
        ),
        pytest.param(
            DictionaryObject({NameObject("/Type"): NameObject("/OBJR"), NameObject("/Obj"): NullObject()}),
            [],
            id="object reference",
        ),
        pytest.param(
            DictionaryObject({NameObject("/MCID"): NumberObject(0)}),
            [],
            id="marked-content reference without type",
        ),
    ],
)
def test_structure_tree__kid_forms(kids: PdfObject, expected: list[str], caplog: pytest.LogCaptureFixture) -> None:
    """All forms of /K are handled, and references to page content are skipped."""
    writer = PdfWriter()
    tree = _add_structure_tree(writer, _element("/Document", kids))
    assert _types(list(tree.walk())) == ["/Document", *expected]
    assert caplog.text == ""


def test_structure_tree__indirect_kids() -> None:
    """Indirect /K arrays and indirect kids are resolved."""
    writer = PdfWriter()
    kids = ArrayObject([writer._add_object(_element("/P")), writer._add_object(NumberObject(0))])
    tree = _add_structure_tree(writer, writer._add_object(kids))
    assert _types(tree.children) == ["/P"]
    assert isinstance(tree.pdf_object.raw_get("/K"), IndirectObject)


def test_structure_tree__invalid_kids(caplog: pytest.LogCaptureFixture) -> None:
    """Kids which are no structure elements are skipped with a warning."""
    writer = PdfWriter()
    kids = ArrayObject([TextStringObject("text"), DictionaryObject({NameObject("/Alt"): TextStringObject("")})])
    tree = _add_structure_tree(writer, kids)
    assert tree.children == []
    assert "Ignoring structure element kid which is not a dictionary: TextStringObject\n" in caplog.text
    assert (
        "Ignoring structure element whose structure type is NullObject instead of a name: DictionaryObject\n"
    ) in caplog.text


def test_structure_tree__large_invalid_kids_are_logged_briefly(caplog: pytest.LogCaptureFixture) -> None:
    """Warnings describe invalid kids by type and reference, as a small file can reference large objects often."""
    writer = PdfWriter()
    large = writer._add_object(ArrayObject([NumberObject(0)] * 10_000))
    invalid_type = writer._add_object(ArrayObject([NameObject("/Figure")] * 10_000))
    invalid = writer._add_object(DictionaryObject({NameObject("/S"): invalid_type}))
    tree = _add_structure_tree(writer, ArrayObject([_element("/P", ArrayObject([large, invalid])) for _ in range(20)]))
    assert _types(list(tree.walk())) == ["/P"] * 20

    reference = f"{large.idnum} {large.generation} R"
    assert caplog.text.count(f"Ignoring structure element kid which is not a dictionary: ArrayObject {reference}") == 20
    assert caplog.text.count(
        "Ignoring structure element whose structure type is ArrayObject instead of a name: "
        f"DictionaryObject {invalid.idnum} {invalid.generation} R"
    ) == 20
    assert len(caplog.text) < 20_000


@pytest.mark.parametrize(
    "structure_type",
    [NullObject(), TextStringObject("Figure"), NumberObject(3), ArrayObject([NameObject("/Figure")])],
    ids=["null", "string", "number", "array"],
)
def test_structure_tree__invalid_structure_type(structure_type: PdfObject, caplog: pytest.LogCaptureFixture) -> None:
    """Elements whose structure type is not a name are skipped with a warning."""
    writer = PdfWriter()
    invalid = DictionaryObject({NameObject("/S"): structure_type, NameObject("/K"): _element("/Figure")})
    tree = _add_structure_tree(writer, ArrayObject([invalid, _element("/P", S=writer._add_object(NameObject("/H1")))]))
    assert _types(list(tree.walk())) == ["/H1"]
    assert "instead of a name: DictionaryObject\n" in caplog.text


def test_structure_tree__text_entries(caplog: pytest.LogCaptureFixture) -> None:
    """Text entries in any valid form are read, and invalid ones are ignored."""
    writer = PdfWriter()
    elements = [
        _element("/Figure", Alt=writer._add_object(TextStringObject("indirect")), ActualText=TextStringObject("x")),
        # Bytes undefined in PDFDocEncoding (here 0x9F) prevent decoding it as a text string.
        _element("/Figure", Alt=ByteStringObject(b"caf\xe9\x80\x9f")),
        # Malformed UTF-16 and UTF-8 text keeps the readable part.
        _element("/Figure", Alt=ByteStringObject(b"\xfe\xff\x00A\x00B\x00")),
        _element("/Figure", Alt=ByteStringObject(b"\xef\xbb\xbfcaf\x9f")),
        _element("/Figure", Alt=NullObject()),
        _element("/Figure", Alt=NumberObject(42)),
    ]
    tree = _add_structure_tree(writer, ArrayObject(elements))

    assert [(element.alt, element.actual_text) for element in tree.walk()] == [
        ("indirect", "x"),
        ("caf\xe9\u2022\x9f", None),
        ("AB\ufffd", None),
        ("caf\ufffd", None),
        (None, None),
        (None, None),
    ]
    assert "Ignoring /Alt entry which is not a string: NumberObject" in caplog.text


def test_structure_tree__cloned_writer() -> None:
    """A writer cloned from a tagged file exposes the same structure tree."""
    reader = PdfReader(GEOBASE_PATH)
    writer = PdfWriter(clone_from=reader)
    reader_tree = reader.structure_tree
    writer_tree = writer.structure_tree
    assert reader_tree is not None
    assert writer_tree is not None

    def describe(tree: StructTree) -> list[tuple[str, str, str | None, int | None]]:
        return [(element.type, element.standard_type, element.alt, element.page_number) for element in tree.walk()]

    assert describe(reader_tree) == describe(writer_tree)
