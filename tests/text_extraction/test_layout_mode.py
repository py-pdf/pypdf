"""Tests for layout mode extraction."""
from pathlib import Path
from unittest import mock

import pytest

from pypdf import PdfReader
from pypdf.generic import (
    ArrayObject,
    ContentStream,
    DecodedStreamObject,
    DictionaryObject,
    IndirectObject,
    NameObject,
    NullObject,
    NumberObject,
)
from tests import RESOURCE_ROOT, SAMPLE_ROOT
from tests.test_text_extraction import _page_with_form_xobject, _page_with_helvetica


@pytest.mark.timeout(5)  # Before: 2 minutes
def test_add_tm__matrix_multiplications() -> None:
    n = 16_000
    content = b"BT /F1 12 Tf " + b"1 1 Td (x) Tj " * n + b"ET"
    data = _page_with_helvetica(content)

    reader = PdfReader(data)
    page = reader.pages[0]

    assert page.extract_text(extraction_mode="layout") == "x" * n


@pytest.mark.timeout(5)
def test_extra_operands_before_tm_are_tolerated() -> None:
    """Extra operands left on the stack before `Tm` must not overflow the transform (#4283).

    A matrix operator consumes the 6 operands nearest to it, so the layout output must
    match the equivalent stream carrying only those 6 operands.
    """
    extra = _page_with_helvetica(b"BT /F1 12 Tf 72 720 1 0 0 1 100 600 Tm (TmText) Tj ET")
    clean = _page_with_helvetica(b"BT /F1 12 Tf 1 0 0 1 100 600 Tm (TmText) Tj ET")

    assert PdfReader(extra).pages[0].extract_text(extraction_mode="layout") == PdfReader(
        clean
    ).pages[0].extract_text(extraction_mode="layout")


@pytest.mark.timeout(5)
def test_extra_operands_before_cm_are_tolerated() -> None:
    """Extra operands left on the stack before `cm` must not overflow the transform."""
    extra = _page_with_helvetica(
        b"BT /F1 12 Tf 5 5 1 0 0 1 100 600 cm 1 0 0 1 0 0 Tm (CmText) Tj ET"
    )
    clean = _page_with_helvetica(b"BT /F1 12 Tf 1 0 0 1 100 600 cm 1 0 0 1 0 0 Tm (CmText) Tj ET")

    assert PdfReader(extra).pages[0].extract_text(extraction_mode="layout") == PdfReader(
        clean
    ).pages[0].extract_text(extraction_mode="layout")


def test_layout_mode_applies_a_page_level_cm() -> None:
    """
    Layout mode applies a cm that is not between q and Q to the text after it.

    cm changes the current transformation matrix until the end of the page
    (ISO 32000-2:2020, 8.4.4). Left ends at 92 in Helvetica 12, and Right
    starts at 272, so spaces separate the two words.
    """
    page = PdfReader(
        _page_with_helvetica(
            b"BT /F1 12 Tf 72 700 Td (Left) Tj ET 1 0 0 1 200 0 cm BT /F1 12 Tf 72 700 Td (Right) Tj ET"
        )
    ).pages[0]

    words = page.extract_text(extraction_mode="layout").split(" ")
    assert (words[0], words[-1]) == ("Left", "Right")
    assert len(words) > 20


def test_layout_mode_places_the_text_of_form_xobjects() -> None:
    """
    Layout mode extracts the text of a form XObject where the form puts it on the page.

    The form is drawn with its /Matrix and the current transformation matrix
    at its Do (ISO 32000-2:2020, 8.10.1): scaled by 2 and moved down by 40,
    its string at (36, 350) lands at (72, 660), below the string of the page.
    """
    page = PdfReader(
        _page_with_form_xobject(
            page_content=b"BT /F1 12 Tf 72 700 Td (Page) Tj ET q 1 0 0 1 0 -40 cm /Fx Do Q",
            form_matrix=[2, 0, 0, 2, 0, 0],
            form_content=b"BT /F1 6 Tf 36 350 Td (Form) Tj ET",
        )
    ).pages[0]

    assert page.extract_text(extraction_mode="layout") == "Page\n\n\nForm"


def test_layout_mode_skips_a_text_object_without_text() -> None:
    """
    Layout mode extracts the text of a page that also has empty text objects.

    A text object may hold any number of operators, also none (ISO 32000-2:2020, 9.4.1).
    """
    page = PdfReader(_page_with_helvetica(b"BT ET BT /F1 12 Tf 72 700 Td (Text) Tj ET BT /F1 12 Tf ET")).pages[0]

    assert page.extract_text(extraction_mode="layout") == "Text"


def test_layout_mode_string_moves_the_text_position() -> None:
    """
    In layout mode, a string shown with Tj starts where the string before it ended.

    Each shown glyph moves the text position by its width (ISO 32000-2:2020,
    9.4.4). C ends at 96.7 in Helvetica 12; D is 30 points to the right of
    the start of the line, at 102, so about two spaces of 3.3 points follow C.
    """
    page = PdfReader(_page_with_helvetica(b"BT /F1 12 Tf 72 700 Td (A) Tj (B) Tj (C) Tj 30 0 Td (D) Tj ET")).pages[0]

    assert page.extract_text(extraction_mode="layout") == "ABC  D"


def test_layout_mode_restores_the_text_state_at_q() -> None:
    """
    In layout mode, Q restores the text state parameters that were set after q.

    The text state parameters are part of the graphics state (ISO 32000-2:2020,
    8.4.1 and 9.3.1), so the character spacing of 20 ends at Q.
    """
    page = PdfReader(
        _page_with_helvetica(
            b"BT /F1 12 Tf 72 700 Td q 20 Tc Q (Hello) Tj ET BT /F1 12 Tf 72 680 Td (Hello) Tj ET"
        )
    ).pages[0]

    assert page.extract_text(extraction_mode="layout") == "Hello\nHello"


@pytest.mark.parametrize(
    "matrix",
    [
        pytest.param(None, id="missing"),
        pytest.param(NullObject(), id="null"),
        pytest.param(ArrayObject([NumberObject(2)] * 5), id="five-numbers"),
        pytest.param(ArrayObject([NameObject("/A")] * 6), id="names"),
    ],
)
def test_layout_mode_form_xobject_without_a_valid_matrix(matrix: ArrayObject | NullObject | None) -> None:
    """
    Layout mode places the text of a form XObject without a valid /Matrix.

    The default is the identity matrix (ISO 32000-2:2020, Table 93).
    """
    page = PdfReader(
        _page_with_form_xobject(
            page_content=b"BT /F1 12 Tf 72 700 Td (Page) Tj ET /Fx Do",
            form_matrix=[1, 0, 0, 1, 0, 0],
            form_content=b"BT /F1 12 Tf 72 688 Td (Form) Tj ET",
        )
    ).pages[0]
    form = page["/Resources"]["/XObject"]["/Fx"]
    del form["/Matrix"]
    if matrix is not None:
        form[NameObject("/Matrix")] = matrix

    assert page.extract_text(extraction_mode="layout") == "Page\nForm"


def test_layout_mode_places_the_text_of_a_form_xobject_in_a_form_xobject() -> None:
    """
    Layout mode combines the matrices of nested form XObjects.

    Each form is placed by its /Matrix and the matrix at its Do (ISO
    32000-2:2020, 8.10.1). The inner form is moved down by 6 twice, so its
    string at 700 is 12 below the string of the page.
    """
    page = PdfReader(
        _page_with_form_xobject(
            page_content=b"BT /F1 12 Tf 72 700 Td (Page) Tj ET /Outer Do",
            form_matrix=[1, 0, 0, 1, 0, -6],
            form_content=b"BT /F1 12 Tf 72 700 Td (Form) Tj ET",
        )
    ).pages[0]
    xobjects = page["/Resources"]["/XObject"]
    outer = DecodedStreamObject()
    outer.set_data(b"1 0 0 1 0 -6 cm /Fx Do")
    outer[NameObject("/Subtype")] = NameObject("/Form")
    outer[NameObject("/Resources")] = DictionaryObject({NameObject("/XObject"): DictionaryObject(xobjects)})
    xobjects[NameObject("/Outer")] = outer

    assert page.extract_text(extraction_mode="layout") == "Page\nForm"


def test_layout_mode_text_rise() -> None:
    """
    Layout mode puts text with a text rise of a line height on the line above, until Q.

    Ts moves the baseline up (ISO 32000-2:2020, 9.3.7) and is part of the
    graphics state that q saves (9.3.1).
    """
    page = PdfReader(
        _page_with_helvetica(
            b"q 24 Ts BT /F1 12 Tf 72 676 Td (Above) Tj ET Q BT /F1 12 Tf 72 688 Td (Below) Tj ET"
        )
    ).pages[0]

    assert page.extract_text(extraction_mode="layout") == "Above\nBelow"


@pytest.mark.parametrize(
    ("page_content", "form_content", "expected"),
    [
        # 676 + 24 is above the string of the page at 688
        pytest.param(b"24 Ts /Fx Do", b"BT /F1 12 Tf 72 676 Td (Form) Tj ET", "Form\nPage", id="text-rise"),
        # Lines 7 points apart are separate lines at size 6, but not at the fallback size 12
        pytest.param(b"/F1 6 Tf /Fx Do", b"BT 72 660 Td (A) Tj 0 -7 Td (B) Tj ET", "Page\n\n\n\nA\nB", id="font-size"),
        pytest.param(b"20 TL /Fx Do", b"BT /F1 12 Tf 72 676 Td (A) Tj T* (B) Tj ET", "Page\nA\nB", id="leading"),
    ],
)
def test_layout_mode_form_xobject_inherits_the_text_state(
    page_content: bytes, form_content: bytes, expected: str
) -> None:
    """
    In layout mode, a form XObject starts with the text state at its Do.

    It inherits the graphics state (ISO 32000-2:2020, 8.10.1), which the text
    state parameters are part of (9.3.1).
    """
    page = PdfReader(
        _page_with_form_xobject(
            page_content=b"BT /F1 12 Tf 72 688 Td (Page) Tj ET " + page_content,
            form_matrix=[1, 0, 0, 1, 0, 0],
            form_content=form_content,
        )
    ).pages[0]

    assert page.extract_text(extraction_mode="layout") == expected


def test_layout_mode_form_xobject_does_not_change_the_text_state_of_the_page() -> None:
    """
    In layout mode, text after a form XObject has the text state from before it.

    Do saves the graphics state before it paints the form and restores it
    afterwards (ISO 32000-2:2020, 8.10.1), also if the form has a Q too many.
    """
    page = PdfReader(
        _page_with_form_xobject(
            page_content=b"q 12 Ts /Fx Do BT /F1 12 Tf 72 688 Td (Above) Tj ET Q BT /F1 12 Tf 72 688 Td (Below) Tj ET",
            form_matrix=[1, 0, 0, 1, 0, 0],
            form_content=b"Q 0 Ts BT /F1 12 Tf 72 676 Td (Form) Tj ET",
        )
    ).pages[0]

    assert page.extract_text(extraction_mode="layout") == "Above\nBelow\nForm"


@pytest.mark.parametrize(
    "resources",
    [
        pytest.param(None, id="missing"),
        pytest.param(DictionaryObject(), id="empty"),
    ],
)
def test_layout_mode_form_xobject_without_resources_uses_the_font_of_the_page(
    resources: DictionaryObject | None,
) -> None:
    """
    Layout mode extracts the text of a form XObject that has no resources of its own.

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

    assert page.extract_text(extraction_mode="layout") == "Page\nForm"


@pytest.mark.parametrize(
    ("path", "page_index", "expected"),
    [
        pytest.param(
            RESOURCE_ROOT / "GeoBase_NHNC1_Data_Model_UML_EN.pdf", 9, "cd Hydro Network", id="scaled-diagram"
        ),
        pytest.param(
            SAMPLE_ROOT / "029-optional-content-groups/ocg_map_test.pdf", 0, "OpenStreetMap", id="note-on-a-map"
        ),
    ],
)
def test_layout_mode_extracts_the_text_of_form_xobjects_in_files(path: Path, page_index: int, expected: str) -> None:
    """
    Layout mode extracts text that a file draws in a form XObject.

    ISO 32000-2:2020, 8.10 (form XObjects).
    """
    page = PdfReader(path).pages[page_index]

    assert expected in page.extract_text(extraction_mode="layout")


def test_layout_mode_ignores_image_xobjects(caplog: pytest.LogCaptureFixture) -> None:
    """
    Layout mode extracts the text of a page that also paints an image XObject.

    Do paints images and forms alike (ISO 32000-2:2020, 8.8.1), and an image
    has no text.
    """
    page = PdfReader(
        _page_with_form_xobject(
            page_content=b"/Im Do BT /F1 12 Tf 72 700 Td (Page) Tj ET",
            form_matrix=[1, 0, 0, 1, 0, 0],
            form_content=b"",
        )
    ).pages[0]
    image = DecodedStreamObject()
    image[NameObject("/Subtype")] = NameObject("/Image")
    page["/Resources"]["/XObject"][NameObject("/Im")] = image

    assert page.extract_text(extraction_mode="layout") == "Page"
    assert caplog.messages == []


def test_layout_mode_warns_about_a_missing_xobject(caplog: pytest.LogCaptureFixture) -> None:
    """
    Layout mode extracts the rest of the page if an XObject is missing.

    A reference to an undefined object is a reference to the null object (ISO
    32000-2:2020, 7.3.10).
    """
    reader = PdfReader(
        _page_with_form_xobject(
            page_content=b"/Missing Do /Fx Do",
            form_matrix=[1, 0, 0, 1, 0, 0],
            form_content=b"BT /F1 12 Tf 72 700 Td (Form) Tj ET",
        )
    )
    page = reader.pages[0]
    page["/Resources"]["/XObject"][NameObject("/Missing")] = IndirectObject(9999, 0, reader)

    assert page.extract_text(extraction_mode="layout") == "Form"
    assert any(message.startswith("Impossible to decode XFormObject /Missing") for message in caplog.messages)


def test_layout_mode_does_not_parse_a_form_xobject_without_text_operators() -> None:
    """
    Layout mode does not parse the content of a form XObject that cannot add text.

    Only the text-showing operators (ISO 32000-2:2020, 9.4.3, Table 107) and
    Do (8.8.1, Table 86) can add text.
    """
    page = PdfReader(
        _page_with_form_xobject(
            page_content=b"/Fx Do", form_matrix=[1, 0, 0, 1, 0, 0], form_content=b"0.5 g 0 0 10 10 re f"
        )
    ).pages[0]

    with mock.patch.object(
        ContentStream, "_parse_content_stream", autospec=True, side_effect=ContentStream._parse_content_stream
    ) as parse:
        assert page.extract_text(extraction_mode="layout") == ""

    parse.assert_called_once()  # for the content of the page
