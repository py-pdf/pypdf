"""Composing the slash overlay of TeX's negated relations."""
import pytest

from pypdf import PdfReader, PdfWriter
from pypdf._text_extraction import compose_negated_relations
from pypdf.generic import (
    ArrayObject,
    DecodedStreamObject,
    DictionaryObject,
    NameObject,
    NumberObject,
)
from tests import SAMPLE_ROOT


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        pytest.param("c \u0338= d", "c ≠ d", id="before-equal-sign"),
        pytest.param("x\u0338∈A", "x∉A", id="before-element-of"),
        pytest.param("a\u0338<b", "a≮b", id="before-less-than"),
        pytest.param("x =\u0338∈ y", "x =∉ y", id="between-two-relations"),
        pytest.param("a=\u0338b", "a≠b", id="in-unicode-order"),
        pytest.param("a=\u0338", "a≠", id="at-end"),
        pytest.param("a=\u0338\nb", "a≠\nb", id="at-end-of-line"),
        pytest.param("\u0338x", "\u0338x", id="without-relation"),
        pytest.param("\u0338\u0338=", "\u0338≠", id="twice"),
        pytest.param("Press /→ key", "Press /→ key", id="ascii-slash-before-arrow"),
        pytest.param("x /= 2", "x /= 2", id="operator-in-code"),
        pytest.param("plain text", "plain text", id="plain-text"),
    ],
)
def test_compose_negated_relations(raw: str, expected: str):
    """
    A slash overlay is composed with its relation, and an ordinary slash stays.

    A combining character follows its base in Unicode, but TeX draws the
    overlay first.
    """
    assert compose_negated_relations(raw) == expected


def _create_form_with_negated_relation() -> DecodedStreamObject:
    """Create a form XObject that shows the glyph negationslash and then "="."""
    font = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
        NameObject("/Encoding"): DictionaryObject({
            NameObject("/Differences"): ArrayObject([NumberObject(0x36), NameObject("/negationslash")]),
        }),
    })
    form = DecodedStreamObject()
    form.set_data(b"BT /F1 12 Tf 10 10 Td (a6=b) Tj ET")
    form.update({
        NameObject("/Type"): NameObject("/XObject"),
        NameObject("/Subtype"): NameObject("/Form"),
        NameObject("/Resources"): DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font}),
        }),
    })
    return form


def test_extract_xform_text__negated_relation():
    """
    The text of a form XObject has its negated relations composed.

    The glyph gets its text from the glyph name (ISO 32000-2:2020, 9.10.2).
    """
    page = PdfWriter().add_blank_page(width=100, height=100)

    assert page.extract_xform_text(_create_form_with_negated_relation()) == "a≠b"


@pytest.mark.samples
@pytest.mark.parametrize("extraction_mode", ["plain", "layout"])
def test_extract_text__negated_relations_of_pdflatex(extraction_mode: str):
    """
    Negated relations of a pdfLaTeX document without /ToUnicode maps are extracted as one character.

    The glyph negationslash is not in the Adobe Glyph List, which ISO 32000-2:2020, 9.10.2 refers to. TeX's
    glyphtounicode.tex maps it to U+0338.
    """
    page = PdfReader(SAMPLE_ROOT / "009-pdflatex-geotopo/GeoTopo.pdf").pages[15]

    text = page.extract_text(extraction_mode=extraction_mode)

    assert "≠" in text
    assert "\u2044" not in text
    assert "\u0338" not in text
