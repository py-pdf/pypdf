"""Test the pypdf.generic._base module."""
from collections.abc import Callable
from contextlib import nullcontext
from functools import partial
from io import BytesIO
from typing import TYPE_CHECKING

import pytest

from pypdf import PdfReader, PdfWriter
from pypdf._utils import StreamType
from pypdf.annotations import Popup
from pypdf.errors import LimitReachedError, PdfReadError
from pypdf.generic import (
    ArrayObject,
    BooleanObject,
    ByteStringObject,
    DictionaryObject,
    FloatObject,
    IndirectObject,
    NameObject,
    NullObject,
    NumberObject,
    PdfObject,
    StreamObject,
    TextStringObject,
    read_hex_string_from_stream,
)
from tests import RESOURCE_ROOT, get_data_from_url

if TYPE_CHECKING:
    from pypdf._protocols import PdfObjectProtocol


def test_pdf_object__satisfies_protocol_without_inheriting_from_it() -> None:
    """
    PdfObject satisfies PdfObjectProtocol without inheriting from it.

    mypy checks the annotated assignment below structurally. Inheriting from a
    Protocol would make typing._ProtocolMeta the metaclass, and every isinstance()
    check against a PDF object class would run Python code, see #2136.
    """
    pdf_object: PdfObjectProtocol = PdfObject()

    assert pdf_object.get_object() is pdf_object
    assert type(PdfObject) is type


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        (b"<00FE00FF>", "\xfe\xff"),
        (b"<00FE00FF00D6>", "\xfe\xff\xd6"),
    ]
)
def test_text_string_object__looks_like_bom(source: bytes, expected: str) -> None:
    stream = BytesIO(source)
    result = read_hex_string_from_stream(stream)
    assert result == expected


@pytest.mark.enable_socket
def test_text_string_object__wrongly_detected_bom() -> None:
    url = "https://github.com/user-attachments/files/24401507/minimal.pdf"
    name = "issue3587.pdf"
    reader = PdfReader(BytesIO(get_data_from_url(url=url, name=name)))
    reader_page = reader.pages[0]

    writer = PdfWriter()
    for page in reader.pages:
        writer_page = writer.add_blank_page(reader_page.mediabox.width, reader_page.mediabox.height)
        writer_page.merge_page(page)

        assert writer_page.extract_text() == (
            "无译形带r的参z慧队手行c要枪互工先调uC一在你k该方导最xT况M味政没出v大同团\n"
            "想急压游这体构主m基重张预另做内已织程术并U种规被中应s过小立就公测和F更为BS\n"
            "把强型w利qfJ现能您关文）己个言VW是Z亲社y。说准密令K络通自力i诸旦明量放及I\n"
            "成战康养d都蜂多开pE次提朋动比台有培愿A确l充计标去人如么b灵N它g弃语看X；j\n"
            "轮HG采共由地友入（器Y果感建切理情从集德翻a单第识任Q模eh目经相哪受起时着DR\n"
            "用好o备划付信、度解效作协读O讨高具击始者意群治扩到P才兰网认t马倒来本整L们n\n"
            "系可论，步各之但\n"
            "12"
        )


def test_number_object__read_from_stream__limits() -> None:
    stream = BytesIO(b"13.37\n")
    assert NumberObject.read_from_stream(stream) == FloatObject("13.37")

    stream = BytesIO(f"{'1' * 100}\n".encode())
    with pytest.raises(
            expected_exception=LimitReachedError,
            match=r"^Read stream length of 101 exceeds maximum allowed length of 64\.$"
    ):
        NumberObject.read_from_stream(stream)


def test_name_object__read_from_stream__limits() -> None:
    stream = BytesIO(b"/My#20Name\n")
    assert NameObject.read_from_stream(stream, pdf=None) == NameObject("/My Name")

    stream = BytesIO(f"/{'SomeName' * 5000}\n".encode())
    with pytest.raises(
            expected_exception=LimitReachedError,
            match=r"^Read stream length of 8176 exceeds maximum allowed length of 4096\.$"
    ):
        NameObject.read_from_stream(stream, pdf=None)


def _check_indirect_object_reading_limits(
        function: Callable[[StreamType], IndirectObject], should_raise: bool = True
) -> None:
    stream = BytesIO(b"42 0 R")
    obj = function(stream)
    assert obj.idnum == 42
    assert obj.generation == 0

    stream = BytesIO(b"13      37    R")
    obj = function(stream)
    assert obj.idnum == 13
    assert obj.generation == 37

    stream = BytesIO(b"2" * 64 + b" 0 R")
    obj = function(stream)
    assert obj.idnum == int("2" * 64)
    assert obj.generation == 0

    stream = BytesIO(b"10 " + b"2" * 64 + b" R")
    obj = function(stream)
    assert obj.idnum == 10
    assert obj.generation == int("2" * 64)

    stream = BytesIO(b"2" * 65)
    context = pytest.raises(
        expected_exception=PdfReadError, match=r"^Object ID exceeds maximum length limit of 64\.$"
    ) if should_raise else nullcontext()
    with context:
        obj = function(stream)
        assert obj.idnum == int("2" * 64)
        assert obj.generation == 2

    stream = BytesIO(b"2" * 100)
    with context:
        obj = function(stream)
        assert obj.idnum == int("2" * 64)
        assert obj.generation == int("2" * 35)

    stream = BytesIO(b"10  " + b"3" * 65)
    context = pytest.raises(
        expected_exception=PdfReadError, match=r"^Generation number exceeds maximum length limit of 64\.$"
    ) if should_raise else nullcontext()
    with context:
        obj = function(stream)
        assert obj.idnum == 10
        assert obj.generation == int("3" * 64)

    stream = BytesIO(b"10  " + b"3" * 99)
    with context:
        obj = function(stream)
        assert obj.idnum == 10
        assert obj.generation == int("3" * 64)

    stream = BytesIO(b"xxx 0 R")
    context = pytest.raises(
        expected_exception=PdfReadError if should_raise else ValueError,  # type: ignore[arg-type]
        match=r"^Invalid indirect object reference \(b'xxx' b'0' R\): invalid literal for int\(\) with base 10: b'xxx'$"
    )
    with context:
        obj = function(stream)
        assert obj.idnum == 10
        assert obj.generation == int("3" * 64)


def test_indirect_object__read_from_stream__limits() -> None:
    test_function = partial(IndirectObject.read_from_stream, pdf=None)
    _check_indirect_object_reading_limits(test_function)


def test_pdf_reader__read_object_header__limits(caplog: pytest.LogCaptureFixture) -> None:
    def test_function(stream: StreamType) -> IndirectObject:
        reader = PdfReader(RESOURCE_ROOT / "crazyones.pdf")
        idnum, generation = reader.read_object_header(stream)
        return IndirectObject(idnum, generation, pdf=None)

    _check_indirect_object_reading_limits(test_function, should_raise=False)


def test_indirect_object__int() -> None:
    writer = PdfWriter()
    reference = writer._add_object(NumberObject(42))
    assert isinstance(reference, IndirectObject)
    assert int(reference) == 42


def test_pdf_object__default_indirect_reference() -> None:
    """Every PdfObject instance provides indirect_reference defaulting to None (issue #3294)."""
    objects: list[PdfObject] = [
        PdfObject(),
        NullObject(),
        BooleanObject(True),
        NumberObject(1),
        FloatObject(1.5),
        NameObject("/Test"),
        TextStringObject("hello"),
        ByteStringObject(b"hello"),
        ArrayObject(),
        DictionaryObject(),
        StreamObject(),
    ]
    for obj in objects:
        assert obj.indirect_reference is None

    # Unregistered DictionaryObject passed as Popup parent should not raise TypeError.
    popup = Popup(rect=(0, 0, 10, 10), parent=DictionaryObject())
    assert "/Parent" not in popup
