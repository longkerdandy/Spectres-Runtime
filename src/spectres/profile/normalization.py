"""Pure validation and normalization helpers for typed profile values."""

import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

_LANGUAGE = re.compile(r"[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8})*")


def clean_subject(value: str) -> str:
    """Return a trimmed, non-empty display subject."""
    cleaned = value.strip()
    if not cleaned:
        raise ValueError("preference subject must not be blank")
    if len(cleaned) > 200:
        raise ValueError("preference subject must not exceed 200 characters")
    return cleaned


def normalize_subject(value: str) -> str:
    """Apply bounded whitespace and Unicode case normalization."""
    cleaned = " ".join(clean_subject(value).split())
    if len(cleaned) > 200:
        raise ValueError("preference subject must not exceed 200 characters after normalization")
    return cleaned.casefold()


def clean_note(value: str | None, *, field: str = "note") -> str | None:
    """Trim optional context while keeping blank context absent."""
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    if len(cleaned) > 2000:
        raise ValueError(f"preference {field} must not exceed 2000 characters")
    return cleaned


def clean_timezone(value: str | None) -> str | None:
    """Validate an optional IANA timezone without adding a dependency."""
    if value is None:
        return None
    cleaned = value.strip()
    try:
        ZoneInfo(cleaned)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError("timezone must be a valid IANA timezone") from exc
    return cleaned


def clean_language(value: str | None) -> str | None:
    """Validate a bounded BCP-47-shaped language tag."""
    if value is None:
        return None
    cleaned = value.strip()
    if not _LANGUAGE.fullmatch(cleaned):
        raise ValueError("language must be a valid language tag")
    return cleaned
