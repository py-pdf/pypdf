"""Layout mode text extraction extension for pypdf"""
from ...generic._font import Font
from ._fixed_width_page import LayoutTextAssembler

__all__ = [
    "Font",
    "LayoutTextAssembler",
]
