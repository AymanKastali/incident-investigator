"""Removes known secret patterns from text before it is stored or shown to a model."""

import re

_MARKER = "[secret removed]"

# Each pattern keeps its first group and replaces the rest. Every repetition is bounded or starts
# only once per run of characters, so hostile text cannot make a search slow.
_SENSITIVE_NAME = r"(?:password|passwd|pwd|passphrase|secret|token|api[_-]?key)[\w.-]{0,40}"
# Between the name of a header or field and its value, quoted or not.
_FIELD_SEPARATOR = r"""\\{0,8}["']?\s{0,5}[:=]\s{0,5}\\{0,8}["']?"""
# Runs to the matching quote, or to the end of a text that was cut off.
_QUOTED_VALUE = r"""(?P<quote>\\{0,8}["']).*?(?:(?<!\\)(?P=quote)|\Z)"""
_NOT_YET_REMOVED = rf"(?!{re.escape(_MARKER)})"
# Says what went wrong, as in "invalid token: expired" or 'Bearer realm="api"', and is no secret.
_PLAIN_WORD = r"""(?-i:[a-z]+)(?:[.;:)]?(?![^\s"'\\,])|=["\\])"""
# The quote in {"event": "wrong password:", "level": "error"} ends the text and starts no value.
_END_OF_JSON_STRING = r"""\\{0,8}["']\s{0,5}(?:[}\]]|,\s{0,5}\\{0,8}["']|\Z)"""

_PRIVATE_KEY_BLOCK = re.compile(
    r"()-----BEGIN [A-Z ]{0,30}PRIVATE KEY(?: BLOCK)?-----"
    r".*?(?:-----END [A-Z ]{0,30}PRIVATE KEY(?: BLOCK)?-----|\Z)",
    re.DOTALL,
)
_AUTHORIZATION_VALUE = re.compile(
    rf"""(authorization{_FIELD_SEPARATOR})"""
    r"""(?:digest [^\r\n]*|(?:[\w-]{1,40}\s{1,5})?[^\s"'\\,]+)""",
    re.IGNORECASE,
)
_BEARER_TOKEN = re.compile(
    rf"(\bbearer\s{{1,5}})(?!{_PLAIN_WORD})[\w.~+/-]+=*",
    re.IGNORECASE,
)
_COOKIES = re.compile(
    rf"""(cookie{_FIELD_SEPARATOR})"""
    r"""[^\s;,"'\\=]{1,100}=[^\s;"'\\]*(?:;\s{0,5}[^\s;"'\\]+)*""",
    re.IGNORECASE,
)
# The password may contain a slash. In http://host:8000/users/bob@example.com the number is a port.
_PASSWORD_IN_URL = re.compile(
    r"""(://[^\s/:@"']{0,200}:)(?:[^\s/"']+|(?!\d{1,5}/)[^\s"']{1,200})(?=@)"""
)
# An object or a list. _end_of_container finds where it ends, because a pattern cannot count.
_CONTAINER_FIELD = re.compile(
    rf"""{_SENSITIVE_NAME}\\{{0,8}}["']?\s{{0,5}}[:=]\s{{0,5}}(?=[\[{{])""",
    re.IGNORECASE,
)
_STRING_OR_BRACKET = re.compile(
    rf"""{_QUOTED_VALUE}|(?P<opening>[\[{{])|(?P<closing>[\]}}])""",
    re.DOTALL,
)
# Also finds a field of JSON that is itself inside a JSON string, where quotes are escaped.
_JSON_FIELD = re.compile(
    rf"""({_SENSITIVE_NAME}\\{{0,8}}["']\s{{0,5}}:\s{{0,5}}){_NOT_YET_REMOVED}"""
    rf"""(?:{_QUOTED_VALUE}|[^\s,}}\]]+)""",
    re.IGNORECASE | re.DOTALL,
)
_KEY_VALUE_PAIR = re.compile(
    rf"""((?!token\s{{0,5}}:\s{{0,5}}{_PLAIN_WORD}){_SENSITIVE_NAME}\s{{0,5}}[:=]\s{{0,5}})"""
    rf"""{_NOT_YET_REMOVED}(?!{_END_OF_JSON_STRING})"""
    rf"""(?:{_QUOTED_VALUE}|[^\s&"'\\]+)""",
    re.IGNORECASE | re.DOTALL,
)
_JSON_WEB_TOKEN = re.compile(r"()(?<![\w-])eyJ[\w-]+\.[\w-]+\.[\w-]*")
_AWS_GITHUB_SLACK_OR_STRIPE_KEY = re.compile(
    r"()(?:(?:AKIA|ASIA)[A-Z0-9]{16}"
    r"|gh[pousr]_[A-Za-z0-9]{36,255}|github_pat_\w{22,255}"
    r"|xox[a-z]-[A-Za-z0-9-]{10,255}|xapp-[A-Za-z0-9-]{10,255}"
    r"|(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{10,255}|whsec_[A-Za-z0-9+/=]{10,255})"
)

_SECRET_PATTERNS = (
    _PRIVATE_KEY_BLOCK,
    _AUTHORIZATION_VALUE,
    _BEARER_TOKEN,
    _COOKIES,
    _PASSWORD_IN_URL,
    _JSON_FIELD,
    _KEY_VALUE_PAIR,
    _JSON_WEB_TOKEN,
    _AWS_GITHUB_SLACK_OR_STRIPE_KEY,
)


def remove_secrets(text: str) -> str:
    """Replace each known secret with a marker. Secrets in other formats are missed."""
    cleaned_text = _remove_container_values(text)
    for pattern in _SECRET_PATTERNS:
        cleaned_text = pattern.sub(rf"\g<1>{_MARKER}", cleaned_text)
    return cleaned_text


def _remove_container_values(text: str) -> str:
    """Replace each object or list that is the value of a sensitive field."""
    kept_parts: list[str] = []
    position = 0
    while field := _CONTAINER_FIELD.search(text, position):
        container_start = field.end()
        kept_parts += [text[position:container_start], _MARKER]
        position = _end_of_container(text, container_start)
    return "".join([*kept_parts, text[position:]])


def _end_of_container(text: str, container_start: int) -> int:
    """Return where the object or list ends. One that is cut off runs to the end of the text."""
    open_brackets = 0
    for part in _STRING_OR_BRACKET.finditer(text, container_start):
        if part["opening"]:
            open_brackets += 1
        elif part["closing"]:
            open_brackets -= 1
        if open_brackets == 0:
            return part.end()
    return len(text)
