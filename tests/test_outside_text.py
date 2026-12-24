import pytest

from incident_investigator.source_tools.outside_text import clean_outside_text


def test_puts_text_on_one_line():
    assert clean_outside_text("a\r\nb\tc\u2028d") == "a b c d"


@pytest.mark.parametrize(
    "invisible",
    ["\u200b", "\u202e", "\U000e0041", "\ufe0f", "\u3164", "\x00", "\x1b"],
    ids=[
        "zero-width-space",
        "right-to-left-override",
        "tag-character",
        "variation-selector",
        "hangul-filler",
        "nul",
        "escape",
    ],
)
def test_removes_invisible_characters(invisible):
    assert clean_outside_text(f"a{invisible}b") == "ab"


def test_finds_a_secret_split_by_an_invisible_character():
    assert clean_outside_text("pass\u200bword=abc") == "password=[secret removed]"


def test_shortens_long_text():
    shortened = clean_outside_text("s" * 1000 + "e" * 1000)

    assert len(shortened) == 500
    start, end = shortened.split(" [cut] ")
    assert set(start) == {"s"}
    assert set(end) == {"e"}


def test_keeps_text_of_500_characters():
    text = "a" * 500

    assert clean_outside_text(text) == text


def test_removes_a_secret_across_the_cut():
    cleaned = clean_outside_text("a" * 200 + " password=" + "s3cr3t" * 50 + " " + "b" * 200)

    assert "s3cr3t" not in cleaned
