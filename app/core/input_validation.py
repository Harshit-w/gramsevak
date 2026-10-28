"""Validate Unicode input without rewriting prose, credentials, or literal markup."""

import unicodedata


_PROSE_WHITESPACE = frozenset({"\t", "\n", "\r"})
# These joiners are used by Indic scripts and normal emoji sequences.
_TEXT_JOINERS = frozenset({"\u200c", "\u200d"})


def validate_text(
    value,
    *,
    field_name: str = "Text",
    multiline: bool = True,
    strip: bool = False,
    min_length: int = 0,
    max_length: int | None = None,
) -> str:
    """Reject unsafe controls while preserving meaningful Unicode and markup.

    Length is checked before optional outer whitespace trimming, so oversized
    padding cannot bypass a field limit. Plain text must still be escaped for
    its output context; HTML-looking input is deliberately not removed here.
    """
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be text.")
    if max_length is not None and len(value) > max_length:
        raise ValueError(f"{field_name} must be at most {max_length} characters.")
    for character in value:
        category = unicodedata.category(character)
        if multiline and character in _PROSE_WHITESPACE:
            continue
        if category in {"Cc", "Cs"} or (category == "Cf" and character not in _TEXT_JOINERS):
            raise ValueError(f"{field_name} contains unsupported control characters.")
        if not multiline and category in {"Zl", "Zp"}:
            raise ValueError(f"{field_name} must be a single line.")
    text = value.strip() if strip else value
    if len(text) < min_length or (min_length > 0 and not text.strip()):
        raise ValueError(f"{field_name} must contain at least {min_length} characters.")
    return text


def validate_single_line(
    value,
    *,
    field_name: str = "Text",
    strip: bool = False,
    min_length: int = 0,
    max_length: int | None = None,
) -> str:
    return validate_text(
        value,
        field_name=field_name,
        multiline=False,
        strip=strip,
        min_length=min_length,
        max_length=max_length,
    )


def validate_username(value) -> str:
    """Keep existing username punctuation and casing; trim outer whitespace only."""
    return validate_single_line(value, field_name="Username", strip=True, min_length=1, max_length=255)


def validate_optional_email(value) -> str | None:
    if value is None:
        return None
    return validate_single_line(value, field_name="Email", strip=True, max_length=255) or None


def validate_question(value) -> str:
    return validate_text(value, field_name="Question", multiline=True, strip=True, min_length=1, max_length=8000)
