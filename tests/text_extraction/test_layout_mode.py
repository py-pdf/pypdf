"""Tests for layout mode extraction."""
import pytest

from pypdf import PdfReader, apply_configuration
from pypdf._text_extraction._layout_mode._fixed_width_page import BTGroup, fixed_width_page
from pypdf.errors import LimitReachedError
from tests.test_text_extraction import _page_with_helvetica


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


@pytest.mark.timeout(5)
def test_layout_mode__intra_bt_whitespace_output_limit() -> None:
    """Repeated large Td gaps inside one BT block are bounded by layout_mode_maximum_output_length."""
    content = b"BT /F1 12 Tf (a) Tj " + b"1000000 0 Td (a) Tj " * 25 + b"ET"
    data = _page_with_helvetica(content)
    page = PdfReader(data).pages[0]

    with (
        apply_configuration(layout_mode_maximum_output_length=50_000),
        pytest.raises(LimitReachedError, match="Layout mode text output exceeds maximum allowed length"),
    ):
        page.extract_text(extraction_mode="layout")

    with apply_configuration(layout_mode_maximum_output_length=300_000):
        output = page.extract_text(extraction_mode="layout")
    assert len(output) == 250_026


@pytest.mark.timeout(5)
def test_layout_mode__cross_bt_whitespace_output_limit() -> None:
    """The layout output budget is shared across separate BT blocks on the same page."""
    blocks = [
        f"BT /F1 12 Tf 1 0 0 1 0 {700 - i * 20} Tm (a) Tj 1000000 0 Td (b) Tj ET ".encode()
        for i in range(10)
    ]
    data = _page_with_helvetica(b"".join(blocks))
    page = PdfReader(data).pages[0]

    with (
        apply_configuration(layout_mode_maximum_output_length=50_000),
        pytest.raises(LimitReachedError, match="Layout mode text output exceeds maximum allowed length"),
    ):
        page.extract_text(extraction_mode="layout")


def test_fixed_width_page__blank_lines_output_limit() -> None:
    """Repeated vertical gaps in fixed_width_page are bounded by layout_mode_maximum_output_length."""
    ty_groups: dict[int, list[BTGroup]] = {
        i * 2_000: [
            BTGroup(tx=0, text=f"L{i}", displaced_tx=2, font_height=1, ty=0, font_size=12, flip_sort=1)
        ]
        for i in range(6)
    }
    ty_groups[10_001] = [
        BTGroup(tx=0, text="Adj", displaced_tx=3, font_height=1, ty=0, font_size=12, flip_sort=1)
    ]

    with (
        apply_configuration(layout_mode_maximum_output_length=2_500),
        pytest.raises(LimitReachedError, match="Layout mode text output exceeds maximum allowed length"),
    ):
        fixed_width_page(ty_groups, char_width=1, space_vertically=True, font_height_weight=1)

    with apply_configuration(layout_mode_maximum_output_length=6_000):
        result = fixed_width_page(ty_groups, char_width=1, space_vertically=True, font_height_weight=1)
    assert len(result.splitlines()) == 5_007


def test_fixed_width_page__horizontal_padding_output_limit() -> None:
    """Repeated horizontal padding gaps on one line are bounded by layout_mode_maximum_output_length."""
    ty_groups: dict[int, list[BTGroup]] = {
        100: [
            BTGroup(
                tx=i * 20_000,
                text="X",
                displaced_tx=i * 20_000 + 1,
                font_height=12,
                ty=0,
                font_size=12,
                flip_sort=1,
            )
            for i in range(5)
        ]
    }

    with (
        apply_configuration(layout_mode_maximum_output_length=25_000),
        pytest.raises(LimitReachedError, match="Layout mode text output exceeds maximum allowed length"),
    ):
        fixed_width_page(ty_groups, char_width=1, space_vertically=True, font_height_weight=1)
