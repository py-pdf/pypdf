"""Test the pypdf.generic._structure module."""
from io import BytesIO

import pytest

from pypdf import PdfReader, PdfWriter, apply_configuration
from pypdf.errors import LimitReachedError
from pypdf.generic import (
    ArrayObject,
    ByteStringObject,
    DictionaryObject,
    NameObject,
    NullObject,
    NumberObject,
    PdfObject,
    StructTree,
    TextStringObject,
)
from tests import RESOURCE_ROOT, SAMPLE_ROOT

MALFORMED_KIDS_MESSAGE = "Ignoring malformed or repeated kids in the structure tree."


def _create_element(structure_type: str, kids: PdfObject | None = None, **entries: PdfObject) -> DictionaryObject:
    """Create a structure element dictionary, passing further entries without their leading slash."""
    element = DictionaryObject({NameObject("/S"): NameObject(structure_type)})
    if kids is not None:
        element[NameObject("/K")] = kids
    for key, value in entries.items():
        element[NameObject(f"/{key}")] = value
    return element


def _add_structure_tree(writer: PdfWriter, kids: PdfObject) -> StructTree:
    """Add a structure tree root with the given kids to the writer and return its structure tree."""
    root = DictionaryObject({NameObject("/Type"): NameObject("/StructTreeRoot"), NameObject("/K"): kids})
    writer.root_object[NameObject("/StructTreeRoot")] = writer._add_object(root)
    tree = writer.structure_tree
    assert tree is not None
    return tree


def _get_types(tree: StructTree) -> list[str]:
    return [element.type for element in tree.walk()]


def test_structure_tree__missing(caplog: pytest.LogCaptureFixture) -> None:
    assert PdfReader(RESOURCE_ROOT / "crazyones.pdf").structure_tree is None

    writer = PdfWriter()
    assert writer.structure_tree is None
    writer.root_object[NameObject("/StructTreeRoot")] = NullObject()
    assert writer.structure_tree is None
    assert caplog.text == ""


def test_structure_tree__root_is_not_a_dictionary(caplog: pytest.LogCaptureFixture) -> None:
    writer = PdfWriter()
    writer.root_object[NameObject("/StructTreeRoot")] = ArrayObject()
    assert writer.structure_tree is None
    assert "Ignoring /StructTreeRoot which is not a dictionary." in caplog.text


def test_structure_tree__walk() -> None:
    tree = PdfReader(RESOURCE_ROOT / "git.pdf").structure_tree
    assert tree is not None
    assert tree.pdf_object["/Type"] == NameObject("/StructTreeRoot")

    document, paragraph, figure = tree.walk()
    assert (document.type, document.alt) == ("/Document", None)
    assert (paragraph.type, paragraph.alt) == ("/P", None)
    assert (figure.type, figure.alt) == ("/Figure", "Logo github - Icônes des médias sociaux gratuites")
    assert figure.actual_text is None
    assert figure.pdf_object["/S"] == NameObject("/Figure")
    assert repr(figure) == "<StructElement /Figure alt='Logo github - Icônes des médias sociaux gratuites'>"


@pytest.mark.samples
def test_structure_tree__walk__document_order() -> None:
    """The kids of an element come before its next sibling."""
    tree = PdfReader(SAMPLE_ROOT / "030-tagged-pdf" / "tagged.pdf").structure_tree
    assert tree is not None
    assert _get_types(tree) == [
        "/Document",
        "/Chapter", "/H1", "/P", "/Link",
        "/Chapter", "/H1", "/Figure", "/P", "/P", "/P", "/Link",
    ]


@pytest.mark.parametrize(
    ("name", "element_count", "figure_alts"),
    [
        ("GeoBase_NHNC1_Data_Model_UML_EN.pdf", 492, [""] * 17),
        ("issue-604.pdf", 8716, [None]),
        ("issue-914-xmp-data.pdf", 355, []),
        (
            "missing_info.pdf",
            24,
            [None, "A puzzle ball with letters and symbols\n\nDescription automatically generated"],
        ),
    ],
)
def test_structure_tree__walk__real_files(
    name: str, element_count: int, figure_alts: list[str | None], caplog: pytest.LogCaptureFixture
) -> None:
    """Real files are walked completely, also after cloning them into a writer."""
    reader = PdfReader(RESOURCE_ROOT / name)
    for document in (reader, PdfWriter(clone_from=reader)):
        tree = document.structure_tree
        assert tree is not None
        elements = list(tree.walk())
        assert len(elements) == element_count
        assert [element.alt for element in elements if element.type == "/Figure"] == figure_alts
    assert MALFORMED_KIDS_MESSAGE not in caplog.text


@pytest.mark.parametrize(
    ("kids", "expected"),
    [
        pytest.param(NullObject(), [], id="null"),
        pytest.param(_create_element("/P"), ["/P"], id="element"),
        pytest.param(NumberObject(0), [], id="marked-content identifier"),
        pytest.param(
            DictionaryObject({NameObject("/Type"): NameObject("/MCR"), NameObject("/MCID"): NumberObject(0)}),
            [],
            id="marked-content reference",
        ),
        pytest.param(
            DictionaryObject({NameObject("/Type"): NameObject("/OBJR"), NameObject("/Obj"): DictionaryObject()}),
            [],
            id="object reference",
        ),
        pytest.param(
            ArrayObject([NumberObject(0), _create_element("/P"), NullObject(), _create_element("/H1")]),
            ["/P", "/H1"],
            id="array",
        ),
    ],
)
def test_structure_tree__walk__kid_types(
    kids: PdfObject, expected: list[str], caplog: pytest.LogCaptureFixture
) -> None:
    tree = _add_structure_tree(PdfWriter(), _create_element("/Document", kids))
    assert _get_types(tree) == ["/Document", *expected]
    assert caplog.text == ""


def test_structure_tree__walk__indirect_objects(caplog: pytest.LogCaptureFixture) -> None:
    """The /K array, its kids and their /S and /Type entries can all be indirect objects."""
    writer = PdfWriter()
    paragraph = DictionaryObject({NameObject("/S"): writer._add_object(NameObject("/P"))})
    reference = DictionaryObject({NameObject("/Type"): writer._add_object(NameObject("/MCR"))})
    kids = ArrayObject([writer._add_object(kid) for kid in (NumberObject(0), paragraph, reference)])
    tree = _add_structure_tree(writer, writer._add_object(kids))
    assert _get_types(tree) == ["/P"]
    assert caplog.text == ""


@pytest.mark.parametrize(
    "kid",
    [
        pytest.param(TextStringObject("text"), id="no dictionary"),
        pytest.param(DictionaryObject(), id="no structure type"),
        pytest.param(DictionaryObject({NameObject("/S"): TextStringObject("P")}), id="structure type is no name"),
    ],
)
def test_structure_tree__walk__malformed_kids(kid: PdfObject, caplog: pytest.LogCaptureFixture) -> None:
    """Malformed kids are skipped, with one warning per walk."""
    tree = _add_structure_tree(PdfWriter(), ArrayObject([kid, _create_element("/P"), kid]))
    assert _get_types(tree) == ["/P"]
    assert caplog.text.count(MALFORMED_KIDS_MESSAGE) == 1
    assert _get_types(tree) == ["/P"]
    assert caplog.text.count(MALFORMED_KIDS_MESSAGE) == 2


def test_structure_tree__walk__repeated_elements(caplog: pytest.LogCaptureFixture) -> None:
    """Each element is visited once, even if the file contains cycles."""
    writer = PdfWriter()
    section = _create_element("/Sect")
    section_reference = writer._add_object(section)
    paragraph_reference = writer._add_object(_create_element("/P", section_reference))
    section[NameObject("/K")] = ArrayObject([paragraph_reference, paragraph_reference])
    _add_structure_tree(writer, section_reference)
    stream = BytesIO()
    writer.write(stream)

    for document in (writer, PdfReader(stream)):
        caplog.clear()
        tree = document.structure_tree
        assert tree is not None
        assert _get_types(tree) == ["/Sect", "/P"]
        assert caplog.text.count(MALFORMED_KIDS_MESSAGE) == 1


def test_structure_tree__walk__entry_limit() -> None:
    """All kids count, including references to page content and null."""
    kids = ArrayObject([NumberObject(0), NullObject(), _create_element("/Span")])
    tree = _add_structure_tree(PdfWriter(), _create_element("/P", kids))

    with apply_configuration(structure_tree_maximum_entries=4):
        assert _get_types(tree) == ["/P", "/Span"]
    with apply_configuration(structure_tree_maximum_entries=3), pytest.raises(
        LimitReachedError, match=r"^Maximum structure tree entry limit reached: 4 > 3\.$"
    ):
        list(tree.walk())


def test_structure_tree__walk__entry_limit__shared_kids() -> None:
    """A /K array shared by several elements is counted once per element."""
    writer = PdfWriter()
    shared_kids = writer._add_object(ArrayObject([NumberObject(index) for index in range(100)]))
    tree = _add_structure_tree(writer, ArrayObject([_create_element("/P", shared_kids) for _ in range(100)]))

    with apply_configuration(structure_tree_maximum_entries=10_100):
        assert _get_types(tree) == ["/P"] * 100
    with apply_configuration(structure_tree_maximum_entries=10_099), pytest.raises(LimitReachedError):
        list(tree.walk())


def test_structure_tree__walk__depth_limit() -> None:
    tree = _add_structure_tree(PdfWriter(), _create_element("/Sect", _create_element("/P", _create_element("/Span"))))

    with apply_configuration(structure_tree_maximum_depth=3):
        assert _get_types(tree) == ["/Sect", "/P", "/Span"]
    with apply_configuration(structure_tree_maximum_depth=2), pytest.raises(
        LimitReachedError, match=r"^Maximum structure tree depth reached: 3 > 2\.$"
    ):
        list(tree.walk())


def test_structure_tree__walk__is_not_recursive() -> None:
    element = _create_element("/Span")
    for _ in range(5000):
        element = _create_element("/Div", element)
    tree = _add_structure_tree(PdfWriter(), element)

    with apply_configuration(structure_tree_maximum_depth=10_000):
        assert sum(1 for _ in tree.walk()) == 5001


def test_structure_element__text() -> None:
    """A missing text is None, while an empty text is kept."""
    writer = PdfWriter()
    tree = _add_structure_tree(
        writer,
        ArrayObject([
            _create_element("/Figure", Alt=TextStringObject(""), ActualText=TextStringObject("text")),
            _create_element("/Figure", Alt=writer._add_object(TextStringObject("indirect"))),
            _create_element("/Figure", Alt=ByteStringObject(b"byte string")),
            _create_element("/Figure", Alt=NullObject(), ActualText=NumberObject(42)),
        ]),
    )
    assert [(element.alt, element.actual_text) for element in tree.walk()] == [
        ("", "text"),
        ("indirect", None),
        ("byte string", None),
        (None, None),
    ]
