"""Tests for the fonts that text extraction keeps between pages and form XObjects."""

from copy import deepcopy
from io import BytesIO
from typing import Any, Literal
from unittest import mock

import pytest

from pypdf import PdfReader, PdfWriter
from pypdf._text_extraction import FontCache
from pypdf.generic import ArrayObject, DecodedStreamObject, DictionaryObject, NameObject, NumberObject, StreamObject
from pypdf.generic._font import Font
from tests import RESOURCE_ROOT

PDF_PATH = RESOURCE_ROOT / "pdflatex-outline.pdf"

both_extraction_modes = pytest.mark.parametrize(
    "extraction_mode", [pytest.param("plain", id="plain"), pytest.param("layout", id="layout")]
)


def _create_font_dictionary(base_font: str = "/Helvetica") -> DictionaryObject:
    """Create a Type1 font dictionary that shows a B for the code of A."""
    differences = ArrayObject([NumberObject(65), NameObject("/B")])
    return DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject(base_font),
        NameObject("/Encoding"): DictionaryObject({NameObject("/Differences"): differences}),
    })


def _create_type0_font_dictionary(base_font: str, widths: ArrayObject) -> DictionaryObject:
    """Create a Type0 font dictionary with the given /W array and without /ToUnicode."""
    descendant_font = DictionaryObject({
        NameObject("/Subtype"): NameObject("/CIDFontType2"),
        NameObject("/W"): widths,
    })
    return DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type0"),
        NameObject("/BaseFont"): NameObject(base_font),
        NameObject("/Encoding"): NameObject("/Identity-H"),
        NameObject("/DescendantFonts"): ArrayObject([descendant_font]),
    })


def _create_stream(data: bytes) -> StreamObject:
    """Create a stream with the given data."""
    stream = DecodedStreamObject()
    stream.set_data(data)
    return stream


def _create_writer_with_forms(forms: list[list[DictionaryObject]], content: bytes) -> PdfWriter:
    """
    Create a writer with one page that has form XObjects named /X0, /X1, ...

    Each form is given by its font dictionaries, which it names /F0, /F1, ...,
    and shows an A in /F0. The content is the content stream of the page.
    """
    writer = PdfWriter()
    page = writer.add_blank_page(200, 200)
    xobjects = DictionaryObject()
    for form_index, font_dictionaries in enumerate(forms):
        fonts = DictionaryObject({NameObject(f"/F{i}"): font for i, font in enumerate(font_dictionaries)})
        form = _create_stream(b"BT /F0 12 Tf (A) Tj ET")
        form[NameObject("/Subtype")] = NameObject("/Form")
        form[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): fonts})
        xobjects[NameObject(f"/X{form_index}")] = writer._add_object(form)
    page[NameObject("/Resources")] = DictionaryObject({NameObject("/XObject"): xobjects})
    page[NameObject("/Contents")] = writer._add_object(_create_stream(content))
    return writer


def _count_created_fonts() -> Any:
    """Patch Font.from_font_resource() with a mock that still creates the Font."""
    return mock.patch.object(Font, "from_font_resource", wraps=Font.from_font_resource)


@both_extraction_modes
def test_font_cache__reader_creates_each_font_once(extraction_mode: Literal["plain", "layout"]) -> None:
    """
    The pages of a reader share the fonts that text extraction creates.

    The 4 pages of the document use 3 font dictionaries through their resource
    dictionaries (ISO 32000-2:2020, 7.8.3).
    """
    expected = [PdfReader(PDF_PATH).pages[i].extract_text(extraction_mode=extraction_mode) for i in range(4)]
    reader = PdfReader(PDF_PATH)

    with _count_created_fonts() as from_font_resource:
        texts = [page.extract_text(extraction_mode=extraction_mode) for page in reader.pages]

    assert texts == expected
    assert from_font_resource.call_count == 3


@pytest.mark.parametrize(
    "maximum_size", [pytest.param(1_000_000, id="below-limit"), pytest.param(10, id="above-limit")]
)
def test_font_cache__form_xobject_painted_again_shares_its_fonts(
    monkeypatch: pytest.MonkeyPatch, maximum_size: int
) -> None:
    """
    A form XObject that is painted several times has its fonts created once.

    Each Do paints the form with the fonts of its own resource dictionary
    (ISO 32000-2:2020, 8.10.1). It has four names for two fonts, in turns.
    """
    monkeypatch.setattr(FontCache, "MAXIMUM_SIZE", maximum_size)
    fonts = [_create_font_dictionary(), _create_font_dictionary()]
    writer = _create_writer_with_forms([fonts * 2], b"/X0 Do /X0 Do /X0 Do")

    with _count_created_fonts() as from_font_resource:
        text = writer.pages[0].extract_text()

    assert text.split() == ["B", "B", "B"]
    assert from_font_resource.call_count == 2


def test_font_cache__fonts_of_earlier_form_xobjects_are_released(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    The size limit is also met while a page with many form XObjects is read.

    The limit has room for one font. Each of the 3 form XObjects has its own,
    under 4 names, so the font of the first one has to be created again.
    """
    monkeypatch.setattr(FontCache, "MAXIMUM_SIZE", 500)
    forms = [[_create_font_dictionary()] * 4 for _ in range(3)]
    writer = _create_writer_with_forms(forms, b"/X0 Do /X1 Do /X2 Do /X0 Do")

    with _count_created_fonts() as from_font_resource:
        text = writer.pages[0].extract_text()

    assert text.split() == ["B"] * 4
    assert from_font_resource.call_count == 4


def test_font_cache__font_that_cannot_be_created_is_tried_once() -> None:
    """
    A malformed font dictionary is not read again for each use.

    The width in its /W array (ISO 32000-2:2020, 9.7.4.3) is not a number.
    """
    widths = ArrayObject([NumberObject(0), ArrayObject([NameObject("/Invalid")])])
    writer = _create_writer_with_forms([[_create_type0_font_dictionary("/Unknown", widths)]], b"/X0 Do /X0 Do")

    with _count_created_fonts() as from_font_resource:
        writer.pages[0].extract_text()

    assert from_font_resource.call_count == 1


def test_font_cache__writer_reads_a_changed_font_again() -> None:
    """
    Text extraction from a writer uses the font dictionary as it is now.

    Here the /Differences of the encoding (ISO 32000-2:2020, 9.6.5) change
    between two extractions.
    """
    font_dictionary = _create_font_dictionary()
    page = _create_writer_with_forms([[font_dictionary]], b"/X0 Do").pages[0]
    assert page.extract_text().strip() == "B"

    font_dictionary["/Encoding"]["/Differences"][1] = NameObject("/C")

    assert page.extract_text().strip() == "C"


def test_font_cache__space_width_applies_to_one_extraction_only() -> None:
    """
    An overridden space width does not change the text of later extractions.

    The reader keeps its fonts, so the override must not stay in them.
    """
    expected = PdfReader(PDF_PATH).pages[0].extract_text()
    page = PdfReader(PDF_PATH).pages[0]

    assert page.extract_text(space_width=10_000.0) != expected
    assert page.extract_text() == expected


@both_extraction_modes
def test_font_cache__size_limit_is_met_after_an_extraction(
    monkeypatch: pytest.MonkeyPatch, extraction_mode: Literal["plain", "layout"]
) -> None:
    """A reader does not keep the fonts of the page it has read if they exceed the size limit."""
    monkeypatch.setattr(FontCache, "MAXIMUM_SIZE", 10)
    reader = PdfReader(PDF_PATH)

    assert reader.pages[0].extract_text(extraction_mode=extraction_mode)

    assert reader._font_cache._size == 0


def test_font_cache__size_limit_is_met_after_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """A reader does not keep too many fonts if the extraction of a page fails."""
    monkeypatch.setattr(FontCache, "MAXIMUM_SIZE", 10)
    reader = PdfReader(PDF_PATH)

    with pytest.raises(ValueError, match=r"^visitor failed$"):
        reader.pages[0].extract_text(visitor_operand_before=mock.Mock(side_effect=ValueError("visitor failed")))

    assert reader._font_cache._size == 0


def test_font_cache__closed_and_copied_readers_have_an_empty_cache() -> None:
    """
    Neither a closed reader nor a copy of a reader keeps the fonts of its pages.

    The cache finds a font by the id of its dictionary, and the dictionaries of
    the copy have other ids.
    """
    reader = PdfReader(BytesIO(PDF_PATH.read_bytes()))
    text = reader.pages[0].extract_text()
    assert reader._font_cache._fonts

    copied_reader = deepcopy(reader)
    assert not copied_reader._font_cache._fonts
    assert copied_reader.pages[0].extract_text() == text

    reader.close()
    assert not reader._font_cache._fonts


def _create_font_dictionary_with_long_mapping() -> DictionaryObject:
    """Create a font dictionary whose /ToUnicode CMap maps the code of A to 200 characters."""
    font_dictionary = _create_font_dictionary("/Unknown")
    font_dictionary[NameObject("/ToUnicode")] = _create_stream(
        b"begincmap\n1 begincodespacerange\n<00> <FF>\nendcodespacerange\n"
        b"1 beginbfchar\n<41> <" + b"0042" * 200 + b">\nendbfchar\nendcmap"
    )
    return font_dictionary


def _create_font_dictionary_with_long_subtype() -> DictionaryObject:
    """Create a font dictionary whose /Subtype is an unknown name of 100 characters."""
    font_dictionary = _create_font_dictionary("/Unknown")
    font_dictionary[NameObject("/Subtype")] = NameObject("/" + "A" * 100)
    return font_dictionary


@pytest.mark.parametrize(
    ("font_dictionary", "expected_size"),
    [
        # 10 for the font itself, its name and subtype, the encoding or mapping, and the default width
        pytest.param(_create_type0_font_dictionary("/" + "A" * 100, ArrayObject()), 10 + 100 + 5 + 1, id="name"),
        pytest.param(_create_font_dictionary_with_long_subtype(), 10 + 7 + 100 + 256 + 1, id="subtype"),
        pytest.param(_create_font_dictionary("/Unknown"), 10 + 7 + 5 + 256 + 1, id="encoding"),
        pytest.param(_create_font_dictionary_with_long_mapping(), 10 + 7 + 5 + 256 + 200 + 1, id="long-mapping"),
    ],
)
def test_font_cache__size_includes_everything_a_font_keeps(
    font_dictionary: DictionaryObject, expected_size: int
) -> None:
    """The size of a font includes its name, subtype, encoding, mapped characters and widths."""
    font_cache = FontCache()
    font_cache.get_font(font_dictionary)

    assert font_cache._size == expected_size


def test_font_cache__least_recently_used_font_is_released_first(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    A font that was used recently is kept when the size limit is exceeded.

    The limit has room for two of the three fonts, which have the same size.
    The first one is used again, so the second one has to go.
    """
    first, second, third = (_create_font_dictionary() for _ in range(3))
    font_cache = FontCache()
    for font_dictionary in (first, second, third, first):
        font_cache.get_font(font_dictionary)

    monkeypatch.setattr(FontCache, "MAXIMUM_SIZE", font_cache._size * 2 // 3)
    font_cache.limit_size()

    assert list(font_cache._fonts) == [id(third), id(first)]
