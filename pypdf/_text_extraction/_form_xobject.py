"""Handling of the form XObjects that the Do operator paints during text extraction."""

from collections.abc import Iterator
from contextlib import contextmanager

from .._configuration import get_configuration
from .._utils import _TraversalState, logger_warning
from ..generic import DictionaryObject, NameObject, StreamObject


@contextmanager
def enter_form_xobject(
    xform: StreamObject,
    operand: object,
    known_ids: set[int],
    traversal_state: _TraversalState,
) -> Iterator[StreamObject | None]:
    """
    Track the descent into the form XObject that a Do operator paints.

    Both extraction modes share this, so that they agree on the recursion depth
    and on the forms they refuse to paint.

    Args:
        xform: the form XObject the Do operator selected.
        operand: the operand of the Do operator, for the warnings.
        known_ids: the forms currently being extracted, to detect cycles.
        traversal_state: the invocation counter of the running extraction.

    Yields:
        The form XObject, or None when it is already being extracted or when
        the configured invocation limit is reached. The caller paints no text
        of the form then.

    """
    xform_id = id(xform)
    if xform_id in known_ids:
        logger_warning(
            "Detected cyclic form XObject reference, skipping %(operand)s.",
            source=__name__,
            operand=operand,
        )
        yield None
        return
    limit = get_configuration().xform_maximum_invocations_per_extraction
    if traversal_state.entry_count >= limit:
        if not traversal_state.has_logged:
            traversal_state.has_logged = True
            logger_warning(
                "Exceeded %(limit)d form XObject invocations while extracting text; "
                "further form content is skipped.",
                source=__name__,
                limit=limit,
            )
        yield None
        return
    traversal_state.entry_count += 1
    known_ids.add(xform_id)
    try:
        yield xform
    finally:
        known_ids.discard(xform_id)


def select_form_xobject(resources: DictionaryObject, operand: object, *, warn: bool = False) -> StreamObject | None:
    """
    Return the form XObject a Do operand names, or None when it names no form.

    An image XObject is a valid Do target that paints no text, so it is never
    reported. Every other operand that names no usable XObject means the file
    references something it does not define, which ``warn`` reports.

    Args:
        resources: resources of the content stream containing the Do operator.
            A missing or malformed /XObject names no form.
        operand: the operand of the Do operator.
        warn: report an operand that names no usable XObject, naming the reason.
            Layout mode leaves this off, because it has always ignored the Do
            operands it cannot resolve.

    Returns:
        The form XObject, or None for a missing, malformed or image XObject.

    """
    reason = None
    xform = None
    if not isinstance(operand, (str, bytes)):
        reason = "the operand is not a name"
    elif "/XObject" not in resources:
        reason = "no /XObject in the resources"
    else:
        xobjects = resources["/XObject"].get_object()
        if not isinstance(xobjects, DictionaryObject):
            reason = "/XObject is not a dictionary"
        elif operand not in xobjects:
            reason = "no such entry in /XObject"
        else:
            candidate = xobjects[operand].get_object()
            if not isinstance(candidate, StreamObject):
                reason = "the XObject is not a stream"
            elif candidate.get("/Subtype", NameObject("/Form")).get_object() == NameObject("/Image"):
                return None
            else:
                xform = candidate
    if warn and reason is not None:
        logger_warning(
            "Impossible to decode XFormObject %(operand)s: %(reason)s",
            source=__name__,
            operand=operand,
            reason=reason,
        )
    return xform
