"""Test the pypdf.generic._base module."""
from collections.abc import Callable
from contextlib import nullcontext
from functools import partial
from io import BytesIO
from typing import TYPE_CHECKING

import pytest

from pypdf import PdfReader, PdfWriter
from pypdf._utils import StreamType
from pypdf.errors import LimitReachedError, PdfReadError
from pypdf.generic import (
    ByteStringObject,
    FloatObject,
    IndirectObject,
    NameObject,
    NumberObject,
    PdfObject,
    create_string_object,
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
    ("value", "expected"),
    [
        pytest.param(b"Title\x00", "Title", id="even length"),
        pytest.param(b"My title\x00", "My title", id="odd length"),
        pytest.param(b"Title\x00\x00", "Title", id="several null bytes"),
        pytest.param(b"na\xefve \x80\x00", "na\xefve \u2022", id="PDFDocEncoding"),
    ],
)
def test_byte_string_object__str__trailing_null_byte(value: bytes, expected: str) -> None:
    """A trailing null byte is ignored, and the bytes of the object are kept."""
    result = create_string_object(value)
    assert isinstance(result, ByteStringObject)
    assert result == value
    assert str(result) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param(b"\xfe\xff\x4e\x2d\x4e\x00", "\u4e2d\u4e00", id="big endian"),
        pytest.param(b"\xff\xfeA\x00", "A", id="little endian"),
        pytest.param(b"A\x00B\x00", "AB", id="no byte order mark"),
    ],
)
def test_byte_string_object__str__utf16_ending_in_null_byte(value: bytes, expected: str) -> None:
    """The null byte at the end of UTF-16 text belongs to its last character."""
    assert str(ByteStringObject(value)) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param(b"Title\x00", "Title", id="text"),
        # With an empty text, metadata.title would return the raw ByteStringObject.
        pytest.param(b"\x00", "\x00", id="only null byte"),
    ],
)
def test_byte_string_object__str__metadata_title(value: bytes, expected: str) -> None:
    writer = PdfWriter()
    writer.add_blank_page(100, 100)
    writer.add_metadata({"/Title": "placeholder"})
    assert writer._info is not None
    writer._info[NameObject("/Title")] = ByteStringObject(value)
    stream = BytesIO()
    writer.write(stream)

    metadata = PdfReader(stream).metadata
    assert metadata is not None
    assert isinstance(metadata.title, str)
    assert metadata.title == expected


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
            "无译形带 r 的参 z 慧队手行 c 要枪互工先调 uC 一在你 k 该方导最 xT 况 M 味政没出 v 大同团\n"
            "想急压游这体构主 m 基重张预另做内已织程术并 U 种规被中应 s 过小立就公测和 F 更为 BS\n"
            "把强型 w 利 qfJ 现能您关文）己个言 VW 是 Z 亲社 y。说准密令 K 络通自力 i 诸旦明量放及 I\n"
            "成战康养 d 都蜂多开 pE 次提朋动比台有培愿 A 确 l 充计标去人如么 b 灵 N 它 g 弃语看 X；j\n"
            "轮 HG 采共由地友入（器 Y 果感建切理情从集德翻 a 单第识任 Q 模 eh 目经相哪受起时着 DR\n"
            "用好 o 备划付信、度解效作协读 O 讨高具击始者意群治扩到 P 才兰网认 t 马倒来本整 L 们 n\n"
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
