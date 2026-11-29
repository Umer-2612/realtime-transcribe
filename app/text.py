import re

# SenseVoice prefixes output with tags like <|en|><|NEUTRAL|><|Speech|><|withitn|>.
_TOKEN_RE = re.compile(r"<\|[^|>]+\|>")


def clean(text: str) -> str:
    return _TOKEN_RE.sub("", text).strip()
