"""Tests for the content stream interpreter that both text extraction modes share."""

import gc
import platform
import weakref
from unittest import mock

import pytest

from pypdf import PdfReader
from pypdf._text_extraction import _text_extractor
from pypdf._text_extraction._interpreter import TextExtractionContext, TextState, interpret_content
from pypdf._text_extraction._layout_mode import LayoutTextAssembler
from pypdf.generic import ArrayObject, DictionaryObject, NameObject, NumberObject, TextStringObject
from pypdf.generic._font import Font
from tests.test_text_extraction import _page_with_form_xobject, _page_with_helvetica


@pytest.mark.parametrize(
    "codes",
    [
        pytest.param(b"A A", id="one-byte-codes"),
        pytest.param(b"\x00A\x00 \x00A", id="two-byte-codes"),
    ],
)
def test_text_run__text_string_is_shown_as_its_bytes(codes: bytes) -> None:
    """
    A text string operand is shown and measured as the bytes it was read from.

    A content stream that was not parsed as bytes, like one that a PdfWriter
    changed, has text strings instead of byte strings. The bytes of a string
    are its character codes (ISO 32000-2:2020, 9.4.3).
    """
    state = TextState()
    state.font = Font(name="Test", encoding={65: "A", 32: " "}, character_map={}, character_widths={"default": 500})
    state.word_spacing = 2.0

    text_string_run = state.create_text_run(operand=TextStringObject(codes))
    bytes_run = state.create_text_run(operand=codes)

    assert text_string_run == bytes_run
    assert not text_string_run.is_text


def test_text_run__python_string_is_text_and_not_codes() -> None:
    """
    A Python string is shown as it is, also if the font maps its characters.

    Plain mode shows " " for a wide gap in a TJ array. No character code
    stands for it, so the /ToUnicode CMap of the font must not change it.
    """
    state = TextState()
    state.font = Font(name="Test", encoding={}, character_map={" ": "X"}, character_widths={"default": 500})

    assert state.create_text_run(operand=b" ").get_text() == "X"
    assert state.create_text_run(operand=" ").get_text() == " "


@pytest.mark.parametrize(
    ("content", "expected_cm", "expected_tm"),
    [
        pytest.param(
            b"5 5 1 0 0 1 100 600 cm BT /F1 12 Tf (A) Tj ET",
            [1.0, 0.0, 0.0, 1.0, 100.0, 600.0],
            [1.0, 0.0, 0.0, 1.0, 0.0, 0.0],
            id="cm",
        ),
        pytest.param(
            b"BT /F1 12 Tf 72 720 1 0 0 1 100 600 Tm (A) Tj ET",
            [1.0, 0.0, 0.0, 1.0, 0.0, 0.0],
            [1.0, 0.0, 0.0, 1.0, 100.0, 600.0],
            id="Tm",
        ),
    ],
)
def test_plain_mode_matrix_operator_takes_the_six_operands_before_it(
    content: bytes, expected_cm: list[float], expected_tm: list[float]
) -> None:
    """
    A matrix operator with extra operands before it uses the six nearest to it.

    cm and Tm take six numbers (ISO 32000-2:2020, 8.4.4 and 9.4.2); operands
    that a malformed content stream leaves before them are ignored.
    """
    matrices = []

    def visitor_text(text, cm, tm, font_resource, font_size) -> None:
        if text.strip():
            matrices.append((cm, tm))

    PdfReader(_page_with_helvetica(content)).pages[0].extract_text(visitor_text=visitor_text)

    assert matrices == [(expected_cm, expected_tm)]


def test_layout_mode_leaves_out_text_in_a_font_not_in_the_resources(caplog: pytest.LogCaptureFixture) -> None:
    """
    Layout mode warns about a font that is not in the resources and skips its text.

    Tf names an entry of the /Font resources (ISO 32000-2:2020, 9.3.1).
    """
    page = PdfReader(
        _page_with_helvetica(b"BT /F1 12 Tf 72 700 Td (Known) Tj /F9 12 Tf 0 -20 Td (Unknown) Tj ET")
    ).pages[0]

    assert page.extract_text(extraction_mode="layout") == "Known"
    assert "Font /F9 is not in the page resources." in caplog.messages


@pytest.mark.skipif(
    platform.python_implementation() == "PyPy", reason="PyPy frees memory only by garbage collection"
)
def test_interpreter__releases_the_text_of_a_page_without_garbage_collection() -> None:
    """
    The memory for the text of a page is free as soon as the page is done.

    With a reference cycle, the text of many pages would stay in memory until
    the next garbage collection.
    """
    page = PdfReader(_page_with_helvetica(b"BT /F1 12 Tf 72 700 Td (Text) Tj ET")).pages[0]
    assembler = LayoutTextAssembler()
    reference = weakref.ref(assembler)
    gc.disable()
    try:
        interpret_content(page, assembler, TextExtractionContext(page.pdf), "/Contents")
        assert [group["text"] for group in assembler.finish()] == ["Text"]
        del assembler
        assert reference() is None
    finally:
        gc.enable()


@pytest.mark.parametrize(
    "malformed_operator",
    [
        pytest.param(b"Tc", id="Tc-without-operand"),
        pytest.param(b"/X Tc", id="Tc-with-a-name"),
        pytest.param(b"Tw", id="Tw-without-operand"),
        pytest.param(b"/X Tw", id="Tw-with-a-name"),
        pytest.param(b"Tz", id="Tz-without-operand"),
        pytest.param(b"/X Tz", id="Tz-with-a-name"),
        pytest.param(b"TL", id="TL-without-operand"),
        pytest.param(b"/X TL", id="TL-with-a-name"),
        pytest.param(b"Ts", id="Ts-without-operand"),
        pytest.param(b"/X Ts", id="Ts-with-a-name"),
        pytest.param(b'/X /X () "', id="double-quote-with-names"),
    ],
)
def test_malformed_text_state_operator_keeps_the_current_value(malformed_operator: bytes) -> None:
    """
    A text state operator without a number leaves the text state as it is.

    Tc, Tw, Tz, TL and Ts take one number (ISO 32000-2:2020, Table 103), and "
    takes Tw and Tc before its string (Table 107).
    """
    page = PdfReader(
        _page_with_helvetica(b"5 Tc 6 Tw 150 Tz 14 TL 3 Ts " + malformed_operator + b" BT /F1 12 Tf (A) Tj ET")
    ).pages[0]
    assembler = LayoutTextAssembler()
    interpret_content(page, assembler, TextExtractionContext(page.pdf), "/Contents")

    state = assembler.state
    assert (
        state.character_spacing, state.word_spacing, state.horizontal_scaling, state.leading, state.rise
    ) == (5.0, 6.0, 1.5, 14.0, 3.0)


@pytest.mark.parametrize("extraction_mode", [pytest.param("plain", id="plain"), pytest.param("layout", id="layout")])
def test_malformed_leading_operator_does_not_join_lines(extraction_mode: str) -> None:
    """
    T* moves to the next line by the last valid leading, also after a TL without a number.

    T* moves by the leading that TL set (ISO 32000-2:2020, 9.4.2).
    """
    page = PdfReader(_page_with_helvetica(b"BT /F1 12 Tf 14 TL 72 700 Td (A) Tj TL T* (B) Tj ET")).pages[0]

    assert page.extract_text(extraction_mode=extraction_mode) == "A\nB"


@pytest.mark.parametrize(
    ("page_content", "form_content", "expected"),
    [
        pytest.param(
            b"BT /F1 6 Tf ET", b"BT 72 600 Td (A) Tj 0 -8 Td (B) Tj ET", "Page\nA\nB", id="small-font-size"
        ),
        pytest.param(
            b"BT /F1 24 Tf ET", b"BT 72 600 Td (A) Tj 0 -8 Td (B) Tj ET", "Page\nAB", id="large-font-size"
        ),
        pytest.param(b"14 TL", b"BT /F1 12 Tf 72 600 Td (A) Tj T* (B) Tj ET", "Page\nA\nB", id="leading"),
        pytest.param(
            b"200 Tz", b"BT /F1 12 Tf 72 600 Td (AA) Tj 32 0 Td (B) Tj ET", "Page\nAAB", id="horizontal-scaling"
        ),
        pytest.param(
            b"10 Tc", b"BT /F1 12 Tf 72 600 Td (AA) Tj 36 0 Td (B) Tj ET", "Page\nAAB", id="character-spacing"
        ),
        pytest.param(
            b"20 Tw", b"BT /F1 12 Tf 72 600 Td (A A) Tj 40 0 Td (B) Tj ET", "Page\nA AB", id="word-spacing"
        ),
        pytest.param(b"", b"BT 72 600 Td [(A) -125 (B)] TJ ET", "Page\nAB", id="kerning-below-the-space-width"),
        pytest.param(b"", b"BT 72 600 Td [(A) -135 (B)] TJ ET", "Page\nA B", id="gap-of-the-space-width"),
    ],
)
def test_plain_mode_form_xobject_inherits_the_text_state(
    page_content: bytes, form_content: bytes, expected: str
) -> None:
    """
    In plain mode, a form XObject starts with the text state at its Do.

    It inherits the graphics state (ISO 32000-2:2020, 8.10.1), which the text
    state parameters are part of (9.3.1).
    """
    page = PdfReader(
        _page_with_form_xobject(
            page_content=b"BT /F1 12 Tf 72 700 Td (Page) Tj ET " + page_content + b" /Fx Do",
            form_matrix=[1, 0, 0, 1, 0, 0],
            form_content=form_content,
        )
    ).pages[0]

    assert page.extract_text() == expected


def test_plain_mode_form_xobject_decodes_text_with_the_inherited_font() -> None:
    """
    In plain mode, the inherited font decodes the text of a form XObject.

    The character codes are those of the font that is set at the Do
    (ISO 32000-2:2020, 8.10.1), here with /Differences (9.6.5.1).
    """
    page = PdfReader(
        _page_with_form_xobject(
            page_content=b"BT /F1 12 Tf ET /Fx Do",
            form_matrix=[1, 0, 0, 1, 0, 0],
            form_content=b"BT 72 600 Td (A) Tj ET",
        )
    ).pages[0]
    page["/Resources"]["/Font"]["/F1"][NameObject("/Encoding")] = DictionaryObject({
        NameObject("/Type"): NameObject("/Encoding"),
        NameObject("/Differences"): ArrayObject([NumberObject(65), NameObject("/germandbls")]),
    })

    assert page.extract_text() == "ß"


def test_plain_mode_form_xobject_does_not_change_the_text_state_of_the_page() -> None:
    """
    In plain mode, text after a form XObject has the text state from before it.

    Do saves the graphics state before it paints the form and restores it
    afterwards (ISO 32000-2:2020, 8.10.1), also if the form has a Q too many.
    """
    page = PdfReader(
        _page_with_form_xobject(
            page_content=b"BT /F1 12 Tf 14 TL ET q /Fx Do BT 72 600 Td (A) Tj T* (B) Tj ET Q",
            form_matrix=[1, 0, 0, 1, 0, 0],
            form_content=b"Q BT /F1 5 Tf 0 TL 72 700 Td (Form) Tj ET",
        )
    ).pages[0]
    font_sizes = {}

    def store_font_size(text: str, _cm: object, _tm: object, _font: object, font_size: float) -> None:
        font_sizes[text.strip()] = font_size

    assert page.extract_text(visitor_text=store_font_size) == "Form\nA\nB"
    assert (font_sizes["Form"], font_sizes["A"], font_sizes["B"]) == (5.0, 12.0, 12.0)


def test_plain_mode_visitor_gets_the_inherited_font_of_a_form_xobject() -> None:
    """
    The text visitor gets the font and size that a form XObject inherits.

    The form sets no font, so its text is shown in the font at its Do
    (ISO 32000-2:2020, 8.10.1).
    """
    page = PdfReader(
        _page_with_form_xobject(
            page_content=b"BT /F1 9 Tf ET /Fx Do",
            form_matrix=[1, 0, 0, 1, 0, 0],
            form_content=b"BT 72 600 Td (Form) Tj ET",
        )
    ).pages[0]
    fonts = {}

    def store_font(text: str, _cm: object, _tm: object, font: DictionaryObject | None, font_size: float) -> None:
        fonts[text.strip()] = (font and font["/BaseFont"], font_size)

    page.extract_text(visitor_text=store_font)

    assert fonts["Form"] == ("/Helvetica", 9.0)


@pytest.mark.parametrize(
    "resources",
    [
        pytest.param(None, id="missing"),
        pytest.param(DictionaryObject(), id="empty"),
    ],
)
def test_plain_mode_form_xobject_without_resources_uses_the_font_of_the_page(
    resources: DictionaryObject | None,
) -> None:
    """
    Plain mode extracts the text of a form XObject that has no resources of its own.

    It needs no /Font resource, as it inherits the font that is set at its Do
    (ISO 32000-2:2020, 8.10.1).
    """
    page = PdfReader(
        _page_with_form_xobject(
            page_content=b"BT /F1 12 Tf 72 700 Td (Page) Tj ET /Fx Do",
            form_matrix=[1, 0, 0, 1, 0, 0],
            form_content=b"BT 72 688 Td (Form) Tj ET",
        )
    ).pages[0]
    form = page["/Resources"]["/XObject"]["/Fx"]
    del form["/Resources"]
    if resources is not None:
        form[NameObject("/Resources")] = resources

    assert page.extract_text() == "Page\nForm"


@pytest.mark.parametrize("extraction_mode", [pytest.param("plain", id="plain"), pytest.param("layout", id="layout")])
@pytest.mark.parametrize(
    "resources",
    [
        pytest.param(None, id="missing"),
        pytest.param(DictionaryObject(), id="empty"),
    ],
)
def test_form_xobject_without_resources_uses_the_resources_of_the_page(
    resources: DictionaryObject | None, extraction_mode: str
) -> None:
    """
    A form XObject without resources finds its fonts in the page's resources.

    PDF files written for earlier versions of PDF may leave out the /Resources
    of a form XObject (ISO 32000-2:2020, 7.8.3).
    """
    page = PdfReader(
        _page_with_form_xobject(
            page_content=b"/Fx Do", form_matrix=[1, 0, 0, 1, 0, 0], form_content=b"BT /F1 12 Tf 72 688 Td (Form) Tj ET"
        )
    ).pages[0]
    form = page["/Resources"]["/XObject"]["/Fx"]
    del form["/Resources"]
    if resources is not None:
        form[NameObject("/Resources")] = resources

    assert page.extract_text(extraction_mode=extraction_mode) == "Form"


@pytest.mark.parametrize("extraction_mode", [pytest.param("plain", id="plain"), pytest.param("layout", id="layout")])
def test_form_xobject_without_resources_that_paints_itself_is_extracted_once(
    extraction_mode: str, caplog: pytest.LogCaptureFixture
) -> None:
    """
    A form XObject that paints itself through the page's resources is extracted once.

    Its name for itself comes from the resources of the page, as it has none of
    its own (ISO 32000-2:2020, 7.8.3).
    """
    page = PdfReader(
        _page_with_form_xobject(
            page_content=b"/Fx Do",
            form_matrix=[1, 0, 0, 1, 0, 0],
            form_content=b"BT /F1 12 Tf 72 688 Td (Form) Tj ET /Fx Do",
        )
    ).pages[0]
    del page["/Resources"]["/XObject"]["/Fx"]["/Resources"]

    assert page.extract_text(extraction_mode=extraction_mode).strip() == "Form"
    assert "Detected cyclic form XObject reference, skipping /Fx." in caplog.text


@pytest.mark.parametrize(
    ("content", "checks"),
    [
        pytest.param(b"50 700 Td (a) Tj (b) Tj [(c) -50 (d) 20 (e)] TJ", 1, id="no-move"),
        pytest.param(b"50 700 Td (a) Tj (b) Tj 50 0 Td (c) Tj (d) Tj", 2, id="move"),
        pytest.param(b"50 700 Td (a) Tj 0 -20 Td (b) Tj (c) Tj", 2, id="line-break"),
    ],
)
def test_show_text__position_is_checked_once(content: bytes, checks: int) -> None:
    """The position checks run once for strings that are shown without a move in between."""
    page = PdfReader(_page_with_helvetica(b"BT /F1 12 Tf " + content + b" ET")).pages[0]
    with mock.patch.object(_text_extractor, "crlf_space_check", wraps=_text_extractor.crlf_space_check) as check:
        page.extract_text()
    assert check.call_count == checks


@pytest.mark.parametrize(
    "content",
    [
        pytest.param(b"(a) Tj 5 8 Td (b) Tj 5 -13 Td (c) Tj", id="first-string-without-a-move"),
        pytest.param(b"50 700 Td (a) Tj ET BT (b) Tj (c) Tj", id="text-object-without-a-move"),
        pytest.param(b"(a) Tj 5 8 Td (b\\012) Tj 5 -13 Td (c) Tj", id="text-ending-in-a-line-break"),
        pytest.param(b"50 700 Td (a) Tj 2 0 0 1 50 700 cm (b) Tj (c) Tj", id="cm-in-text-object"),
        pytest.param(b"(a) Tj 0 0 0 0 50 700 Tm (b) Tj (c) Tj", id="text-without-width"),
        pytest.param(b"/F1 -12 Tf (a) Tj (b) Tj", id="negative-font-size"),
    ],
)
def test_show_text__same_text_without_the_second_check(content: bytes) -> None:
    """
    Text and visitor calls are the same with and without the second position check.

    ISO 32000-2:2020, 9.4.4: showing a string moves the text position to its end.
    """
    page = PdfReader(_page_with_helvetica(b"BT /F1 12 Tf " + content + b" ET")).pages[0]

    def extract() -> tuple[str, list[tuple[str, list[float], list[float]]]]:
        calls = []
        text = page.extract_text(visitor_text=lambda text, cm, tm, *_: calls.append((text, list(cm), list(tm))))
        return text, calls

    with mock.patch.object(_text_extractor.PlainTextAssembler, "_is_position_checked", return_value=False):
        expected = extract()
    assert extract() == expected


def test_show_text__text_turned_by_cm_in_a_text_object() -> None:
    """
    Text turned by a cm inside a text object is extracted in its new orientation.

    ISO 32000-2:2020, 9.4.4: the CTM is part of the text rendering matrix.
    """
    content = b"BT /F1 12 Tf (a) Tj 0 1 -1 0 0 0 cm (b) Tj ET"
    page = PdfReader(_page_with_helvetica(content)).pages[0]
    assert page.extract_text(orientations=90) == "b"


def test_show_text__empty_string_after_restored_graphics_state() -> None:
    """A visitor gets the matrices at the position of the text, not those of a graphics state restored before it."""
    content = b"BT /F1 12 Tf 50 700 Td (a) Tj q 2 0 0 2 0 0 cm Q () Tj (b) Tj ET"
    page = PdfReader(_page_with_helvetica(content)).pages[0]
    matrices = {}
    page.extract_text(visitor_text=lambda text, cm, *_: matrices.update({text: cm}))
    assert matrices["a"] == matrices["b"] == [1.0, 0.0, 0.0, 1.0, 0.0, 0.0]
