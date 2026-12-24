"""Tests for the fonts that text extraction keeps between pages and form XObjects."""

from copy import deepcopy
from io import BytesIO
from typing import Any, Literal
from unittest import mock

import pytest

from pypdf import PdfReader, PdfWriter
from pypdf._text_extraction import FontCache, _create_fonts
from pypdf.generic import ArrayObject, DecodedStreamObject, DictionaryObject, NameObject, NumberObject
from pypdf.generic._font import Font
from tests import RESOURCE_ROOT


def _create_font_dictionary() -> DictionaryObject:
    """Create a Helvetica font dictionary that shows a B for the code of A."""
    differences = ArrayObject([NumberObject(65), NameObject("/B")])
    return DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
        NameObject("/Encoding"): DictionaryObject({NameObject("/Differences"): differences}),
    })


def _create_writer_with_forms(forms: list[dict[str, DictionaryObject]], content: bytes) -> PdfWriter:
    """
    Create a writer with one page that has form XObjects named /X0, /X1, ...

    Each form is given by its font dictionaries, by name, and shows an A in its
    font /F1. The content is the content stream of the page.
    """
    writer = PdfWriter()
    page = writer.add_blank_page(200, 200)
    font_references = {id(font): writer._add_object(font) for form_fonts in forms for font in form_fonts.values()}
    xobjects = DictionaryObject()
    for index, form_fonts in enumerate(forms):
        fonts = DictionaryObject({NameObject(name): font_references[id(font)] for name, font in form_fonts.items()})
        form = DecodedStreamObject()
        form.set_data(b"BT /F1 12 Tf (A) Tj ET")
        form.update({
            NameObject("/Type"): NameObject("/XObject"),
            NameObject("/Subtype"): NameObject("/Form"),
            NameObject("/BBox"): ArrayObject([NumberObject(0), NumberObject(0), NumberObject(200), NumberObject(200)]),
            NameObject("/Resources"): DictionaryObject({NameObject("/Font"): fonts}),
        })
        xobjects[NameObject(f"/X{index}")] = writer._add_object(form)
    page[NameObject("/Resources")] = DictionaryObject({NameObject("/XObject"): xobjects})
    contents = DecodedStreamObject()
    contents.set_data(content)
    page[NameObject("/Contents")] = writer._add_object(contents)
    return writer


def _create_reader(writer: PdfWriter) -> PdfReader:
    """Create a reader for the document of a writer."""
    stream = BytesIO()
    writer.write(stream)
    return PdfReader(stream)


def _count_created_fonts() -> Any:
    """Patch Font.from_font_resource() with a mock that still creates the Font."""
    return mock.patch.object(Font, "from_font_resource", wraps=Font.from_font_resource)


@pytest.mark.parametrize("extraction_mode", [pytest.param("plain", id="plain"), pytest.param("layout", id="layout")])
def test_font_cache__reader_creates_each_font_once(extraction_mode: Literal["plain", "layout"]) -> None:
    """
    The pages of a reader share the fonts that text extraction creates.

    The 4 pages of the document use 3 font dictionaries through their resource
    dictionaries (ISO 32000-2:2020, 7.8.3).
    """
    path = RESOURCE_ROOT / "pdflatex-outline.pdf"
    expected = [PdfReader(path).pages[i].extract_text(extraction_mode=extraction_mode) for i in range(4)]
    reader = PdfReader(path)

    with _count_created_fonts() as from_font_resource:
        texts = [page.extract_text(extraction_mode=extraction_mode) for page in reader.pages]

    assert texts == expected
    assert from_font_resource.call_count == 3


def test_font_cache__form_xobject_painted_again_shares_its_fonts() -> None:
    """
    A form XObject that is painted several times has its fonts created once.

    Each Do paints the form with the fonts of its own resource dictionary
    (ISO 32000-2:2020, 8.10.1).
    """
    writer = _create_writer_with_forms([{"/F1": _create_font_dictionary()}], b"/X0 Do /X0 Do /X0 Do")

    with _count_created_fonts() as from_font_resource:
        text = writer.pages[0].extract_text()

    assert text.split() == ["B", "B", "B"]
    assert from_font_resource.call_count == 1


def test_font_cache__fonts_of_a_form_xobject_are_kept_above_the_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    A form XObject has its fonts created once, even if they exceed the limit.

    Its resource dictionary has four names for two fonts, in turns.
    """
    monkeypatch.setattr(FontCache, "MAXIMUM_SIZE", 10)
    first, second = _create_font_dictionary(), _create_font_dictionary()
    writer = _create_writer_with_forms(
        [{"/F1": first, "/F2": second, "/F3": first, "/F4": second}], b"/X0 Do /X0 Do /X0 Do"
    )

    with _count_created_fonts() as from_font_resource:
        text = writer.pages[0].extract_text()

    assert text.split() == ["B", "B", "B"]
    assert from_font_resource.call_count == 2


@pytest.mark.parametrize("use_reader", [pytest.param(True, id="reader"), pytest.param(False, id="writer")])
def test_font_cache__fonts_of_earlier_form_xobjects_are_released(
    monkeypatch: pytest.MonkeyPatch, use_reader: bool
) -> None:
    """
    The size limit is also met while a page with many form XObjects is read.

    Each of the 6 form XObjects has a font of its own. The limit has room for
    two of them.
    """
    font_cache = FontCache()
    font_cache.get_font(_create_font_dictionary())
    maximum_size = 2 * font_cache._size
    monkeypatch.setattr(FontCache, "MAXIMUM_SIZE", maximum_size)
    writer = _create_writer_with_forms(
        [{"/F1": _create_font_dictionary()} for _ in range(6)], b"/X0 Do /X1 Do /X2 Do /X3 Do /X4 Do /X5 Do"
    )
    page = (_create_reader(writer) if use_reader else writer).pages[0]
    sizes = []

    def create_fonts(font_resources: DictionaryObject, font_cache: FontCache) -> dict[str, Font]:
        fonts = _create_fonts(font_resources, font_cache)
        sizes.append(font_cache._size)
        return fonts

    with mock.patch("pypdf._text_extraction._interpreter._create_fonts", create_fonts):
        text = page.extract_text()

    assert text.split() == ["B"] * 6
    assert len(sizes) == 7  # The page and its 6 form XObjects
    assert max(sizes) == maximum_size


@pytest.mark.parametrize("extraction_mode", [pytest.param("plain", id="plain"), pytest.param("layout", id="layout")])
def test_font_cache__size_limit_is_met_after_an_extraction(
    monkeypatch: pytest.MonkeyPatch, extraction_mode: Literal["plain", "layout"]
) -> None:
    """A reader does not keep the fonts of the page it has read if they exceed the size limit."""
    monkeypatch.setattr(FontCache, "MAXIMUM_SIZE", 10)
    path = RESOURCE_ROOT / "pdflatex-outline.pdf"
    reader = PdfReader(path)

    text = reader.pages[0].extract_text(extraction_mode=extraction_mode)

    assert text
    assert reader._font_cache._size <= 10


def test_font_cache__size_limit_is_met_after_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """A reader does not keep too many fonts if the extraction of a page fails."""
    monkeypatch.setattr(FontCache, "MAXIMUM_SIZE", 10)
    reader = PdfReader(RESOURCE_ROOT / "pdflatex-outline.pdf")

    def raise_error(*_args: Any) -> None:
        raise ValueError("visitor failed")

    with pytest.raises(ValueError, match=r"^visitor failed$"):
        reader.pages[0].extract_text(visitor_operand_before=raise_error)

    assert reader._font_cache._size <= 10


def test_font_cache__font_that_cannot_be_created_is_tried_once() -> None:
    """
    A malformed font dictionary is not read again for each use.

    The width in its /W array (ISO 32000-2:2020, 9.7.4.3) is not a number.
    """
    descendant_font = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/CIDFontType2"),
        NameObject("/BaseFont"): NameObject("/Unknown"),
        NameObject("/W"): ArrayObject([NumberObject(0), ArrayObject([NameObject("/Invalid")])]),
    })
    font_dictionary = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type0"),
        NameObject("/BaseFont"): NameObject("/Unknown"),
        NameObject("/Encoding"): NameObject("/Identity-H"),
        NameObject("/DescendantFonts"): ArrayObject([descendant_font]),
    })
    with pytest.raises(TypeError):
        Font.from_font_resource(font_dictionary)
    writer = _create_writer_with_forms([{"/F1": font_dictionary}], b"/X0 Do /X0 Do /X0 Do")

    with _count_created_fonts() as from_font_resource:
        writer.pages[0].extract_text()

    assert from_font_resource.call_count == 1


def test_font_cache__copied_reader_starts_with_an_empty_cache() -> None:
    """
    A copy of a reader does not use the fonts of the original.

    The cache finds a font by the id of its dictionary, and the copied
    dictionaries have other ids.
    """
    reader = PdfReader(BytesIO((RESOURCE_ROOT / "pdflatex-outline.pdf").read_bytes()))
    expected = reader.pages[0].extract_text()

    copied_reader = deepcopy(reader)

    assert not copied_reader._font_cache._fonts
    assert copied_reader._font_cache._size == 0
    assert reader._font_cache._fonts
    assert copied_reader.pages[0].extract_text() == expected


def test_font_cache__writer_reads_a_changed_font_again() -> None:
    """
    Text extraction from a writer uses the font dictionary as it is now.

    Here the /Differences of the encoding (ISO 32000-2:2020, 9.6.5) change
    between two extractions.
    """
    writer = PdfWriter()
    page = writer.add_blank_page(200, 200)
    font_dictionary = _create_font_dictionary()
    fonts = DictionaryObject({NameObject("/F1"): writer._add_object(font_dictionary)})
    page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): fonts})
    content = DecodedStreamObject()
    content.set_data(b"BT /F1 12 Tf (A) Tj ET")
    page[NameObject("/Contents")] = writer._add_object(content)
    assert page.extract_text() == "B"

    font_dictionary["/Encoding"]["/Differences"][1] = NameObject("/C")

    assert page.extract_text() == "C"


def test_font_cache__space_width_applies_to_one_extraction_only() -> None:
    """
    An overridden space width does not change the text of later extractions.

    The reader keeps its fonts, so the override must not stay in them.
    """
    path = RESOURCE_ROOT / "pdflatex-outline.pdf"
    expected = PdfReader(path).pages[0].extract_text()
    page = PdfReader(path).pages[0]

    assert page.extract_text(space_width=10_000.0) != expected
    assert page.extract_text() == expected


def test_font_cache__large_fonts_are_not_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fonts that are not used anymore are released once they exceed the size limit."""
    font_dictionary = _create_font_dictionary()
    font_cache = FontCache()
    font = font_cache.get_font(font_dictionary)

    font_cache.limit_size()
    assert font_cache.get_font(font_dictionary) is font

    monkeypatch.setattr(FontCache, "MAXIMUM_SIZE", 10)
    font_cache.limit_size()
    assert font_cache.get_font(font_dictionary) is not font


def test_font_cache__closing_the_reader_releases_the_fonts() -> None:
    """A closed reader does not keep the fonts of its pages in memory."""
    reader = PdfReader(RESOURCE_ROOT / "pdflatex-outline.pdf")
    reader.pages[0].extract_text()
    assert reader._font_cache._fonts

    reader.close()

    assert not reader._font_cache._fonts


def test_font_cache__size_includes_the_encoding() -> None:
    """
    The encoding of a font counts towards the size limit.

    A simple font without /Widths and /ToUnicode has little else: its encoding
    maps each of the 256 codes to a character (ISO 32000-2:2020, 9.6.5).
    """
    font_dictionary = _create_font_dictionary()
    font_dictionary[NameObject("/BaseFont")] = NameObject("/Unknown")
    font_cache = FontCache()
    font = font_cache.get_font(font_dictionary)

    assert len(font.encoding) == 256
    assert font_cache._size >= 256


def test_font_cache__size_includes_all_characters_of_a_mapping() -> None:
    """
    A code that is mapped to many characters counts with all of them.

    A /ToUnicode CMap can map one code to a string (ISO 32000-2:2020, 9.10.3).
    """
    to_unicode = DecodedStreamObject()
    to_unicode.set_data(
        b"begincmap\n1 begincodespacerange\n<00> <FF>\nendcodespacerange\n"
        b"1 beginbfchar\n<41> <" + b"0042" * 200 + b">\nendbfchar\nendcmap"
    )
    font_dictionary = _create_font_dictionary()
    font_cache = FontCache()
    font_cache.get_font(font_dictionary)
    size_without_mapping = font_cache._size

    font_dictionary = _create_font_dictionary()
    font_dictionary[NameObject("/ToUnicode")] = to_unicode
    font_cache = FontCache()
    font = font_cache.get_font(font_dictionary)

    assert font.character_map == {"A": "B" * 200}
    assert font_cache._size >= size_without_mapping + 200


def test_font_cache__size_includes_the_font_itself() -> None:
    """
    A font without any mapping or widths counts with its overhead and name.

    A Type0 font can have neither /ToUnicode nor /W (ISO 32000-2:2020, 9.7).
    """
    descendant_font = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/CIDFontType2"),
        NameObject("/BaseFont"): NameObject("/Unknown"),
    })
    font_dictionary = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type0"),
        NameObject("/BaseFont"): NameObject("/" + "A" * 100),
        NameObject("/Encoding"): NameObject("/Identity-H"),
        NameObject("/DescendantFonts"): ArrayObject([descendant_font]),
    })
    font_cache = FontCache()
    font = font_cache.get_font(font_dictionary)

    assert font.character_map == {}
    assert font_cache._size >= 10 + 100


def test_font_cache__least_recently_used_font_is_released_first(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    A font that was used recently is kept when the size limit is exceeded.

    The limit has room for two of the three fonts, which have the same size.
    The first one is used again, so the second one has to go.
    """
    first, second, third = (_create_font_dictionary() for _ in range(3))
    font_cache = FontCache()
    first_font = font_cache.get_font(first)
    font_size = font_cache._size
    second_font = font_cache.get_font(second)
    third_font = font_cache.get_font(third)
    font_cache.get_font(first)

    monkeypatch.setattr(FontCache, "MAXIMUM_SIZE", 2 * font_size)
    font_cache.limit_size()

    assert font_cache.get_font(first) is first_font
    assert font_cache.get_font(third) is third_font
    assert font_cache.get_font(second) is not second_font
