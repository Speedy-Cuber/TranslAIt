"""Review backends. Only an OpenAI-compatible endpoint is implemented."""
from . import openai_compatible

__all__ = ["openai_compatible", "ReviewError"]

from .openai_compatible import ReviewError  # noqa: E402  (after the module import for a simple public name)
