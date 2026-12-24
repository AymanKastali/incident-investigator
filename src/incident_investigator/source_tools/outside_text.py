"""Cleans text that others wrote, such as log lines, before it is stored or shown to a model."""

import unicodedata

from incident_investigator.secret_removal import remove_secrets

_MAX_LENGTH = 500
_CUT_MARK = " [cut] "

# Control, format, private use, surrogate and unassigned characters.
_INVISIBLE_CATEGORIES = frozenset({"Cc", "Cf", "Co", "Cs", "Cn"})

# Characters of other categories that render as nothing.
_BLANK_CODE_POINTS = frozenset(
    {
        0x034F,  # combining grapheme joiner
        *range(0x115F, 0x1160 + 1),  # Hangul fillers
        *range(0x17B4, 0x17B5 + 1),  # Khmer inherent vowels
        *range(0x180B, 0x180F + 1),  # Mongolian variation selectors
        0x2800,  # blank Braille pattern
        0x3164,  # Hangul filler
        *range(0xFE00, 0xFE0F + 1),  # variation selectors
        0xFFA0,  # half-width Hangul filler
        *range(0xE0100, 0xE01EF + 1),  # more variation selectors
    }
)


def clean_outside_text(text: str) -> str:
    """Return the text on one line of at most 500 characters, without secrets or hidden characters.

    Invisible characters go first, because one inside a secret would hide it from the patterns.
    Shortening comes last, because half a secret no longer matches its pattern.
    """
    visible_text = "".join(character for character in text if not _is_invisible(character))
    text_without_secrets = remove_secrets(visible_text)
    single_line = " ".join(text_without_secrets.split())
    return _shorten(single_line)


def _is_invisible(character: str) -> bool:
    if character.isspace():
        return False
    is_blank = ord(character) in _BLANK_CODE_POINTS
    return is_blank or unicodedata.category(character) in _INVISIBLE_CATEGORIES


def _shorten(text: str) -> str:
    """Keep the start and the end, because the end of a stack trace names the error."""
    if len(text) <= _MAX_LENGTH:
        return text
    kept_length = _MAX_LENGTH - len(_CUT_MARK)
    end_length = kept_length // 2
    start_length = kept_length - end_length
    return text[:start_length] + _CUT_MARK + text[-end_length:]
