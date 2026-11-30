import pytest

from app.text import clean


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("<|en|><|NEUTRAL|><|Speech|><|withitn|>Hello there.", "Hello there."),
        ("  plain text  ", "plain text"),
        ("<|en|>", ""),
        ("", ""),
        ("a <|tag|> b", "a  b"),
        ("x < y and y > z", "x < y and y > z"),
        ("<|bad|tag|>keep", "<|bad|tag|>keep"),
    ],
)
def test_clean_strips_sensevoice_tags_and_whitespace(raw, expected):
    assert clean(raw) == expected
