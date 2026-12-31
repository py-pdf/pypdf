"""Test the pypdf.generic._function module."""
import re
from io import BytesIO

import pytest

from pypdf import PdfWriter
from pypdf.errors import PdfReadError
from pypdf.generic import DictionaryObject, NameObject, NullObject, read_object
from pypdf.generic._function import ExponentialInterpolationFunction, create_function


def parse(data: str) -> DictionaryObject:
    """Parse a dictionary given in PDF syntax."""
    result = read_object(BytesIO(data.encode()), None)
    assert isinstance(result, DictionaryObject)
    return result


# Separation color space of the file from issue #3033.
PANTONE = (
    "<</C0[0.0 0.0 0.0 0.0]/C1[1.0 0.641566 0.0 0.0]/Domain[0 1]/FunctionType 2/N 1.0"
    "/Range[0.0 1.0 0.0 1.0 0.0 1.0 0.0 1.0]>>"
)


@pytest.mark.parametrize(
    ("data", "x", "expected"),
    [
        pytest.param(PANTONE, 0, [0, 0, 0, 0], id="pantone-start"),
        pytest.param(PANTONE, 0.5, [0.5, 0.320783, 0, 0], id="pantone-middle"),
        pytest.param(PANTONE, 1, [1, 0.641566, 0, 0], id="pantone-end"),
        pytest.param(PANTONE, 2, [1, 0.641566, 0, 0], id="pantone-above-domain"),
        pytest.param(PANTONE, -1, [0, 0, 0, 0], id="pantone-below-domain"),
        pytest.param("<</FunctionType 2 /Domain [0 1] /N 2>>", 0.5, [0.25], id="default-c0-c1"),
        pytest.param("<</FunctionType 2 /Domain [0 1] /N 2 /C0 [3]>>", 0.5, [2.5], id="default-c1"),
        pytest.param("<</FunctionType 2 /Domain [0 1] /N 2 /C1 [3]>>", 0.5, [0.75], id="default-c0"),
        pytest.param(
            "<</FunctionType 2 /Domain [0 1] /N 2 /C0 null /C1 null /Range null>>", 0.5, [0.25], id="null-is-missing"
        ),
        pytest.param(
            "<</FunctionType 2 /Domain [0 1] /N 1 /C0 [-10 0 0] /C1 [-10 10 0.5] /Range [-1 1 -1 1 -1 1]>>",
            1,
            [-1, 1, 0.5],
            id="clipped-to-range",
        ),
        pytest.param("<</FunctionType 2 /Domain [0 9] /N 0.5>>", 9, [3], id="non-integer-exponent"),
        pytest.param("<</FunctionType 2 /Domain [-2 2] /N 2.0>>", -2, [4], id="negative-input-integer-exponent"),
        pytest.param("<</FunctionType 2 /Domain [1 2] /N -1>>", 2, [0.5], id="negative-exponent"),
        pytest.param("<</FunctionType 2 /Domain [-2 -1] /N -1>>", -2, [-0.5], id="negative-input-and-exponent"),
        pytest.param("<</FunctionType 2 /Domain [0 1] /N 0>>", 0, [1], id="zero-exponent"),
        pytest.param("<</FunctionType 2 /Domain [1 1] /N 1>>", 5, [1], id="single-point-domain"),
    ],
)
def test_exponential_interpolation(data: str, x: float, expected: list[float]) -> None:
    function = create_function(parse(data))
    assert isinstance(function, ExponentialInterpolationFunction)
    assert function.evaluate([x]) == pytest.approx(expected)


def test_indirect_objects() -> None:
    """The function, its entries and the array items can all be indirect objects."""
    writer = PdfWriter()
    dictionary = parse(PANTONE)
    for key in ("/C0", "/C1", "/Domain", "/Range"):
        array = dictionary[key]
        assert isinstance(array, list)
        array[1] = writer._add_object(array[1])
    for key, value in list(dictionary.items()):
        dictionary[key] = writer._add_object(value)

    function = create_function(writer._add_object(dictionary))
    assert function.evaluate([0.5]) == pytest.approx([0.5, 0.320783, 0, 0])


def test_indirect_null() -> None:
    """An indirect reference to null is handled like a missing entry."""
    writer = PdfWriter()
    dictionary = parse("<</FunctionType 2 /Domain [0 1] /N 2>>")
    for key in ("/C0", "/C1", "/Range"):
        dictionary[NameObject(key)] = writer._add_object(NullObject())
    assert create_function(dictionary).evaluate([0.5]) == [0.25]


@pytest.mark.parametrize(
    ("data", "message"),
    [
        # /Domain and /Range
        ("<</FunctionType 2 /N 1>>", "Function is missing the required /Domain."),
        ("<</FunctionType 2 /N 1 /Domain null>>", "Function is missing the required /Domain."),
        ("<</FunctionType 2 /N 1 /Domain 1>>", "Expected an array for /Domain of function, got 1."),
        ("<</FunctionType 2 /N 1 /Domain []>>", "Expected pairs of numbers for /Domain of function, got []."),
        (
            "<</FunctionType 2 /N 1 /Domain [0 1 2]>>",
            "Expected pairs of numbers for /Domain of function, got [0.0, 1.0, 2.0].",
        ),
        ("<</FunctionType 2 /N 1 /Domain [1 0]>>", "Reversed interval in /Domain of function: [1.0, 0.0]."),
        ("<</FunctionType 2 /N 1 /Domain [0 1 0 1]>>", "Type 2 function requires exactly one input, got 2."),
        (
            "<</FunctionType 2 /N 1 /Domain [0 1] /Range [1 0]>>",
            "Reversed interval in /Range of function: [1.0, 0.0].",
        ),
        (
            "<</FunctionType 2 /N 1 /Domain [0 1] /Range [0]>>",
            "Expected pairs of numbers for /Range of function, got [0.0].",
        ),
        (
            "<</FunctionType 2 /N 1 /Domain [0 1] /Range [0 1 0 1]>>",
            "Type 2 function has 1 output(s), but /Range is for 2.",
        ),
        # /C0 and /C1
        (
            "<</FunctionType 2 /N 1 /Domain [0 1] /C0 [0 0]>>",
            "Type 2 function requires /C0 and /C1 of the same non-zero size, got 2 and 1.",
        ),
        (
            "<</FunctionType 2 /N 1 /Domain [0 1] /C0 [] /C1 []>>",
            "Type 2 function requires /C0 and /C1 of the same non-zero size, got 0 and 0.",
        ),
        ("<</FunctionType 2 /N 1 /Domain [0 1] /C0 [/A]>>", "Expected a number for /C0 of function, got '/A'."),
        ("<</FunctionType 2 /N 1 /Domain [0 1] /C1 [null]>>", "Expected a number for /C1 of function, got None."),
        ("<</FunctionType 2 /N 1 /Domain [0 1] /C1 /A>>", "Expected an array for /C1 of function, got '/A'."),
        # /N
        ("<</FunctionType 2 /Domain [0 1]>>", "Type 2 function is missing the required /N."),
        ("<</FunctionType 2 /Domain [0 1] /N null>>", "Type 2 function is missing the required /N."),
        ("<</FunctionType 2 /Domain [0 1] /N /A>>", "Expected a number for /N of function, got '/A'."),
        (
            "<</FunctionType 2 /Domain [-1 1] /N 0.5>>",
            "Type 2 function with a non-integer /N requires a non-negative /Domain.",
        ),
        (
            "<</FunctionType 2 /Domain [0 1] /N -1>>",
            "Type 2 function with a negative /N requires a /Domain without zero.",
        ),
        (
            "<</FunctionType 2 /Domain [-1 1] /N -1>>",
            "Type 2 function with a negative /N requires a /Domain without zero.",
        ),
        # /FunctionType
        ("<</Domain [0 1] /N 1>>", "Function is missing the required /FunctionType."),
        ("<</FunctionType null /Domain [0 1] /N 1>>", "Function is missing the required /FunctionType."),
        ("<</FunctionType 1 /Domain [0 1] /N 1>>", "Unknown function type 1."),
        ("<</FunctionType /A /Domain [0 1] /N 1>>", "Unknown function type '/A'."),
        ("<</FunctionType [2] /Domain [0 1] /N 1>>", "Unknown function type [2]."),
    ],
)
def test_invalid_function(data: str, message: str) -> None:
    with pytest.raises(PdfReadError, match=f"^{re.escape(message)}$"):
        create_function(parse(data))


@pytest.mark.parametrize("function", [None, NullObject(), 2])
def test_not_a_dictionary(function: object) -> None:
    with pytest.raises(PdfReadError, match=r"^Expected a function dictionary, got "):
        create_function(function)


@pytest.mark.parametrize(
    ("function_type", "name"),
    [(0, "sampled"), (3, "stitching"), (4, "PostScript calculator")],
)
def test_unsupported_function_type(function_type: int, name: str) -> None:
    message = f"Function type {function_type} ({name}) is not supported yet."
    with pytest.raises(NotImplementedError, match=f"^{re.escape(message)}$"):
        create_function(parse(f"<</FunctionType {function_type} /Domain [0 1]>>"))


@pytest.mark.parametrize(
    "data",
    [
        pytest.param("<</FunctionType 2 /Domain [0 1000] /N 1000>>", id="power"),
        pytest.param(f"<</FunctionType 2 /Domain [0 10] /N 300 /C1 [1{'0' * 20}]>>", id="multiplication"),
    ],
)
def test_result_too_large(data: str) -> None:
    function = create_function(parse(data))
    assert function.evaluate([0]) == [0]
    with pytest.raises(PdfReadError, match=r"^Result of type 2 function is too large\.$"):
        function.evaluate([1000])


@pytest.mark.parametrize("inputs", [[], [0, 1]])
def test_wrong_number_of_inputs(inputs: list[float]) -> None:
    function = create_function(parse(PANTONE))
    with pytest.raises(ValueError, match=rf"^Function expects 1 input value\(s\), got {len(inputs)}\.$"):
        function.evaluate(inputs)
