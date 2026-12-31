"""PDF function objects, see section 7.10 of ISO 32000-2:2020."""
import math
from abc import ABC, abstractmethod
from collections.abc import Sequence
from typing import Any

from ..constants import FunctionDictionaryAttributes
from ..errors import PdfReadError
from ._base import PdfObject, is_null_or_none
from ._data_structures import ArrayObject, DictionaryObject

_UNSUPPORTED_FUNCTION_TYPES = {
    0: "sampled",
    3: "stitching",
    4: "PostScript calculator",
}


def _resolve(value: Any) -> Any:
    """Resolve indirect objects and map null to None."""
    if is_null_or_none(value):
        return None
    return value.get_object() if isinstance(value, PdfObject) else value


def _to_number(value: Any, key: str) -> float:
    """Convert a value stored below the given key to a float."""
    value = _resolve(value)
    if not isinstance(value, (int, float)):
        raise PdfReadError(f"Expected a number for {key} of function, got {value!r}.")
    return float(value)


def _clip(values: Sequence[float], intervals: Sequence[tuple[float, float]]) -> list[float]:
    """Move each value outside its interval to the nearest boundary."""
    return [
        min(max(value, lower), upper)
        for value, (lower, upper) in zip(values, intervals, strict=True)
    ]


class PdfFunction(ABC):
    """
    Base class for all function types.

    It handles the entries common to all function dictionaries.
    """

    def __init__(self, dictionary: DictionaryObject) -> None:
        self._dictionary = dictionary
        domain = self._read_intervals(FunctionDictionaryAttributes.DOMAIN)
        if domain is None:
            raise PdfReadError(f"Function is missing the required {FunctionDictionaryAttributes.DOMAIN}.")
        self._domain = domain
        self._range = self._read_intervals(FunctionDictionaryAttributes.RANGE)

    def _read_numbers(self, key: str) -> list[float] | None:
        """Read an array of numbers. Returns None if the entry is missing or null."""
        array = _resolve(self._dictionary.get(key))
        if array is None:
            return None
        if not isinstance(array, ArrayObject):
            raise PdfReadError(f"Expected an array for {key} of function, got {array!r}.")
        return [_to_number(value, key) for value in array]

    def _read_intervals(self, key: str) -> list[tuple[float, float]] | None:
        """Read an array of interval boundaries. Returns None if the entry is missing or null."""
        numbers = self._read_numbers(key)
        if numbers is None:
            return None
        if not numbers or len(numbers) % 2:
            raise PdfReadError(f"Expected pairs of numbers for {key} of function, got {numbers!r}.")
        intervals = list(zip(numbers[::2], numbers[1::2], strict=True))
        if any(lower > upper for lower, upper in intervals):
            raise PdfReadError(f"Reversed interval in {key} of function: {numbers!r}.")
        return intervals

    def evaluate(self, inputs: Sequence[float]) -> list[float]:
        """
        Calculate the output values for the given input values.

        Args:
            inputs: The input values. Values outside the domain are clipped.

        Returns:
            The output values, clipped to the range if there is one.
        """
        if len(inputs) != len(self._domain):
            raise ValueError(f"Function expects {len(self._domain)} input value(s), got {len(inputs)}.")
        outputs = self._calculate(_clip(inputs, self._domain))
        if self._range is None:
            return outputs
        return _clip(outputs, self._range)

    @abstractmethod
    def _calculate(self, inputs: list[float]) -> list[float]:
        """Calculate the unclipped output values for input values inside the domain."""


class ExponentialInterpolationFunction(PdfFunction):
    """Type 2 function, see section 7.10.3 of ISO 32000-2:2020."""

    def __init__(self, dictionary: DictionaryObject) -> None:
        super().__init__(dictionary)
        if len(self._domain) != 1:
            raise PdfReadError(f"Type 2 function requires exactly one input, got {len(self._domain)}.")

        c0 = self._read_numbers(FunctionDictionaryAttributes.C0)
        c1 = self._read_numbers(FunctionDictionaryAttributes.C1)
        self._c0 = [0.0] if c0 is None else c0
        self._c1 = [1.0] if c1 is None else c1
        if not self._c0 or len(self._c0) != len(self._c1):
            raise PdfReadError(
                f"Type 2 function requires /C0 and /C1 of the same non-zero size, "
                f"got {len(self._c0)} and {len(self._c1)}."
            )
        if self._range is not None and len(self._range) != len(self._c0):
            raise PdfReadError(
                f"Type 2 function has {len(self._c0)} output(s), but /Range is for {len(self._range)}."
            )

        exponent = _resolve(self._dictionary.get(FunctionDictionaryAttributes.N))
        if exponent is None:
            raise PdfReadError(f"Type 2 function is missing the required {FunctionDictionaryAttributes.N}.")
        self._exponent = _to_number(exponent, FunctionDictionaryAttributes.N)

        lower, upper = self._domain[0]
        if lower < 0 and not self._exponent.is_integer():
            # Python would return a complex number.
            raise PdfReadError("Type 2 function with a non-integer /N requires a non-negative /Domain.")
        if self._exponent < 0 and lower <= 0 <= upper:
            # Python would raise a ZeroDivisionError.
            raise PdfReadError("Type 2 function with a negative /N requires a /Domain without zero.")

    def _calculate(self, inputs: list[float]) -> list[float]:
        try:
            power = inputs[0] ** self._exponent
        except OverflowError as exception:
            raise PdfReadError("Result of type 2 function is too large.") from exception
        outputs = [c0 + power * (c1 - c0) for c0, c1 in zip(self._c0, self._c1, strict=True)]
        # In contrast to the power, multiplications silently overflow to infinity.
        if not all(math.isfinite(output) for output in outputs):
            raise PdfReadError("Result of type 2 function is too large.")
        return outputs


def create_function(function: Any) -> PdfFunction:
    """
    Create the function for the given function dictionary or stream.

    Args:
        function: The function dictionary or stream, or an indirect reference to it.

    Returns:
        An instance of the class which implements the type of the function.
    """
    dictionary = _resolve(function)
    if not isinstance(dictionary, DictionaryObject):
        raise PdfReadError(f"Expected a function dictionary, got {dictionary!r}.")

    function_type = _resolve(dictionary.get(FunctionDictionaryAttributes.FUNCTION_TYPE))
    if function_type is None:
        raise PdfReadError(f"Function is missing the required {FunctionDictionaryAttributes.FUNCTION_TYPE}.")
    if isinstance(function_type, int):
        if function_type == 2:
            return ExponentialInterpolationFunction(dictionary)
        if function_type in _UNSUPPORTED_FUNCTION_TYPES:
            name = _UNSUPPORTED_FUNCTION_TYPES[function_type]
            raise NotImplementedError(f"Function type {function_type} ({name}) is not supported yet.")
    raise PdfReadError(f"Unknown function type {function_type!r}.")
