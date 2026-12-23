"""Markers for optional updates where None means to clear a stored value."""

from typing import Final, NewType

# Keep the original object identity semantics without widening every field to object.
NotGiven = NewType("NotGiven", object)
NOT_GIVEN: Final = NotGiven(object())
