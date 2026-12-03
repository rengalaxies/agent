from pathlib import Path

from pydantic import ValidationError

from ._wire_primitives import load_json
from .models import ReviewBrief, ReviewScope
from .review import ReviewError, build_review

MAX_BYTES = 4 * 1024 * 1024


def _read(path: Path):
    try:
        if not path.is_file():
            raise ReviewError("not_regular_input")
        with path.open("rb") as file:
            value = file.read(MAX_BYTES + 1)
    except OSError:
        raise ReviewError("cannot_read_input") from None
    if len(value) > MAX_BYTES:
        raise ReviewError("input_too_large")
    try:
        return load_json(value.decode("utf-8"))
    except (ValueError, RecursionError):
        raise ReviewError("invalid_json") from None


def load_review(result_path: str | Path, scope_path: str | Path) -> ReviewBrief:
    """Read two bounded local JSON files, rejecting duplicate keys and foreign scope."""
    try:
        scope = ReviewScope.model_validate(_read(Path(scope_path)))
    except ValidationError:
        raise ReviewError("invalid_scope") from None
    return build_review(_read(Path(result_path)), scope)
