import json
import time

import pytest

from incident_investigator.secret_removal import remove_secrets

X = "[secret removed]"

# Built from parts, so that the gitleaks hook does not take them for real ones.
KEY_START = "-----BEGIN RSA " + "PRIVATE KEY-----"
KEY_END = "-----END RSA " + "PRIVATE KEY-----"
JSON_WEB_TOKEN = "eyJ" + "hbGciOiJIUzI1NiJ9" + ".eyJ" + "zdWIiOiIxIn0" + ".c2lnbmF0dXJl"
KNOWN_KEYS = {
    "json-web-token": JSON_WEB_TOKEN,
    "aws": "AKIA" + "A" * 16,
    "github-classic": "ghp" + "_" + "a" * 36,
    "github-fine-grained": "github" + "_pat_" + "a" * 22,
    "slack": "xoxb" + "-" + "1" * 12,
    "stripe": "sk" + "_live_" + "a" * 24,
}


@pytest.mark.parametrize(
    ("text", "cleaned"),
    [
        ('{"password": "hunter2", "level": "error"}', f'{{"password": {X}, "level": "error"}}'),
        (r'{"db_password":"a\"b","x":1}', f'{{"db_password":{X},"x":1}}'),
        (
            r'{"msg": "{\"api_key\": \"abc\", \"n\": 1}"}',
            rf'{{"msg": "{{\"api_key\": {X}, \"n\": 1}}"}}',
        ),
        ('{"token": 123, "a": 2}', f'{{"token": {X}, "a": 2}}'),
        ('{"tokens": ["a","b"], "a": 2}', f'{{"tokens": {X}, "a": 2}}'),
        ("login password=abc user=bob", f"login password={X} user=bob"),
        ("https://u:p@ss@host/x?token=abc&y=1", f"https://u:{X}@host/x?token={X}&y=1"),
        ("Authorization: Bearer abc.def failed for bob", f"Authorization: {X} failed for bob"),
        (
            '{"m":"Authorization: Basic Zm9v","level":"error"}',
            f'{{"m":"Authorization: {X}","level":"error"}}',
        ),
        ("login password: abc user: bob", f"login password: {X} user: bob"),
        ('password: "a b" next', f"password: {X} next"),
        ("token: a1b2 next", f"token: {X} next"),
        ('{"m":"password: abc","level":"error"}', f'{{"m":"password: {X}","level":"error"}}'),
        ("passphrase=abc next", f"passphrase={X} next"),
        ("sent Bearer a1b2.c3 to bob", f"sent Bearer {X} to bob"),
        ("Cookie: session=abc; theme=dark", f"Cookie: {X}"),
        ("Cookie: session=abc failed for bob", f"Cookie: {X} failed for bob"),
        ('{"Set-Cookie": "id=abc; Path=/", "n": 1}', f'{{"Set-Cookie": "{X}", "n": 1}}'),
        ("postgres://u:ab/cd@db/x", f"postgres://u:{X}@db/x"),
        ("https://token:abc@host/x", f"https://token:{X}@host/x"),
    ],
)
def test_replaces_only_the_secret(text, cleaned):
    assert remove_secrets(text) == cleaned


@pytest.mark.parametrize(
    ("text", "cleaned"),
    [
        ('{"secret": {"value": "abc"}, "a": 2}', f'{{"secret": {X}, "a": 2}}'),
        ('{"secret": {"a": {"b": 1}, "c": "abc"}, "a": 2}', f'{{"secret": {X}, "a": 2}}'),
        ('{"secret": {"value": "x}abc"}, "a": 2}', f'{{"secret": {X}, "a": 2}}'),
        ('{"tokens": [["a"], "abc"], "a": 2}', f'{{"tokens": {X}, "a": 2}}'),
        (r'{"m": "{\"secret\": {\"v\": \"abc\"}}"}', rf'{{"m": "{{\"secret\": {X}}}"}}'),
        ("{secret: {value: abc}, a: 2}", f"{{secret: {X}, a: 2}}"),
        ('{"secret": {"value": "abc', f'{{"secret": {X}'),
    ],
)
def test_replaces_a_whole_object_or_list(text, cleaned):
    assert remove_secrets(text) == cleaned


def test_replaces_a_private_key_block_and_keeps_what_follows():
    text = f"before {KEY_START}\nabc\ndef\n{KEY_END}\nafter"

    assert remove_secrets(text) == f"before {X}\nafter"


def test_removes_everything_after_a_private_key_that_does_not_end():
    text = f"before {KEY_START}\nabc\ndef"

    assert remove_secrets(text) == f"before {X}"


@pytest.mark.parametrize("key", KNOWN_KEYS.values(), ids=KNOWN_KEYS.keys())
def test_replaces_known_key_formats(key):
    assert remove_secrets(f"used {key} today") == f"used {X} today"
    assert remove_secrets(json.dumps({"event": key, "n": 1})) == f'{{"event": "{X}", "n": 1}}'


@pytest.mark.parametrize(
    "text",
    [
        "provider did not respond",
        "invalid token: expired",
        '{"order_id": "1", "duration_ms": 21, "event": "payment succeeded", "level": "info"}',
        "user@host",
        '{"event": "invalid token: expired", "level": "error"}',
        '{"event": "wrong password:", "level": "error"}',
        "Bearer authentication failed",
        'WWW-Authenticate: Bearer realm="api"',
        "session cookie: expired",
        "http://host:8000/users/bob@example.com",
        "https://host/users/bob@example.com",
    ],
)
def test_leaves_ordinary_text_alone(text):
    assert remove_secrets(text) == text


@pytest.mark.parametrize(
    "part",
    [
        "password",
        "\\",
        "eyJ-",
        "://a:",
        '"',
        "authorization ",
        "token:",
        "bearer ",
        "cookie:",
        "cookie:a=b;",
        '"secret":{',
        '"secret":[],',
    ],
)
def test_long_hostile_text_is_handled_quickly(part):
    size = 256 * 1024
    text = part * (size // len(part))

    started = time.perf_counter()
    remove_secrets(text)

    assert time.perf_counter() - started < 2
