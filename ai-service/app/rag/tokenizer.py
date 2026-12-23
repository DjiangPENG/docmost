import re
from collections import Counter

_CJK = r"一-鿿"
_CJK_DIGIT_RUN = re.compile(f"[{_CJK}0-9]+")
_ALNUM_WORD = re.compile(r"[A-Za-z0-9]+")
_DIGITS = re.compile(r"\d+")
_CJK_DIGIT_SPACE = re.compile(
    f"(?<=[{_CJK}])\\s+(?=\\d)|(?<=\\d)\\s+(?=[{_CJK}])"
)


def normalize_for_bigrams(text: str) -> str:
    """Remove whitespace between Chinese characters and digits."""
    return _CJK_DIGIT_SPACE.sub("", text)


def tokenize(text: str) -> list[str]:
    """Produce English/digit words, standalone digits, and CJK/digit bigrams."""
    tokens: list[str] = []
    lowered = text.lower()
    tokens.extend(_ALNUM_WORD.findall(lowered))
    tokens.extend(_DIGITS.findall(lowered))

    normalized = normalize_for_bigrams(lowered)
    for run in _CJK_DIGIT_RUN.findall(normalized):
        if len(run) == 1:
            continue
        for i in range(len(run) - 1):
            tokens.append(run[i : i + 2])
    return tokens


def term_frequencies(text: str) -> Counter:
    return Counter(tokenize(text))
