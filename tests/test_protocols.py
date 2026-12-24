"""Test the pypdf._protocols module."""
import inspect
import typing
from typing import Any

import pytest

from pypdf import PdfReader, PdfWriter
from pypdf._protocols import PdfObjectProtocol, PdfReaderProtocol, PdfWriterProtocol


class IPdfObjectProtocol(PdfObjectProtocol):
    pass


def test_pdfobjectprotocol() -> None:
    o = IPdfObjectProtocol()  # type: ignore[abstract]
    assert o.clone(None, False, None) is None
    assert o._reference_clone(None, None) is None
    assert o.get_object() is None
    assert o.hash_value() is None
    assert o.write_to_stream(None) is None  # type: ignore[func-returns-value, arg-type]


def _get_data_members(protocol: type[Any]) -> set[str]:
    """
    Collect the protocol members which are looked up as attributes, not as methods.

    This mirrors what CPython does in ``typing._get_protocol_attrs``, which is what
    runtime ``isinstance`` checks against a ``runtime_checkable`` protocol rely on.
    That helper is private, so this reimplements the part we need using public APIs
    and narrows it to data members: annotations and properties.
    """
    members = set(typing.get_type_hints(protocol))
    members.update(
        name
        for name in dir(protocol)
        if not name.startswith("__")
        and isinstance(inspect.getattr_static(protocol, name), property)
    )
    return members


@pytest.mark.parametrize(
    ("cls", "protocol"),
    [(PdfReader, PdfReaderProtocol), (PdfWriter, PdfWriterProtocol)],
)
def test_data_members_are_declared_on_the_class(cls: type[Any], protocol: type[Any]) -> None:
    """
    Every data member of the protocol is declared in the class body.

    Runtime protocol checks resolve members on the class, not on an instance,
    so a data member has to be visible on the class itself.
    """
    annotations = typing.get_type_hints(cls)
    missing = sorted(
        name
        for name in _get_data_members(protocol)
        if name not in annotations and not hasattr(cls, name)
    )
    assert not missing, (
        f"{cls.__name__} only assigns {missing} in __init__; declare them in the "
        f"class body as well so that runtime protocol checks can find them"
    )
