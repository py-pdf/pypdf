"""Tests for the content stream interpreter that both text extraction modes share."""

import gc
import platform
import weakref

import pytest

from pypdf import PdfReader
from pypdf._text_extraction._interpreter import TextExtractionContext, TextState, interpret_content
from pypdf._text_extraction._layout_mode import LayoutTextAssembler
from pypdf.generic import TextStringObject
from pypdf.generic._font import Font
from tests.test_text_extraction import _page_with_helvetica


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
