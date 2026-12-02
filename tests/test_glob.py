"""Tests for Redis-style glob matching."""

from __future__ import annotations

import pytest

from minikv.utils import glob_match


@pytest.mark.parametrize(
    ("pattern", "text", "expected"),
    [
        ("*", "anything", True),
        ("*", "", True),
        ("user:*", "user:42", True),
        ("user:*", "order:42", False),
        ("h?llo", "hello", True),
        ("h?llo", "hllo", False),
        ("h*llo", "heeeello", True),
        ("h[ae]llo", "hallo", True),
        ("h[ae]llo", "hillo", False),
        ("h[^e]llo", "hallo", True),
        ("h[^e]llo", "hello", False),
        ("h[a-c]llo", "hbllo", True),
        ("h[a-c]llo", "hdllo", False),
        ("h[c-a]llo", "hbllo", True),
        ("user:\\*", "user:*", True),
        ("user:\\*", "user:1", False),
        ("[abc", "[abc", True),
        ("a.b", "a.b", True),
        ("a.b", "axb", False),
        ("a+b", "a+b", True),
        ("", "", True),
        ("", "a", False),
        ("line*", "line1\nline2", True),
    ],
)
def test_glob_match(pattern: str, text: str, expected: bool) -> None:
    assert glob_match(pattern, text) is expected


def _reference_match(pattern: str, text: str) -> bool:
    """Straightforward recursive glob matcher, the specification for the tests below."""
    from functools import cache

    @cache
    def match(p: int, t: int) -> bool:
        if p == len(pattern):
            return t == len(text)
        char = pattern[p]
        if char == "*":
            return match(p + 1, t) or (t < len(text) and match(p, t + 1))
        if t == len(text):
            return False
        if char == "?":
            return match(p + 1, t + 1)
        if char == "[":
            end, negate, chars = p + 1, False, []
            if end < len(pattern) and pattern[end] == "^":
                negate, end = True, end + 1
            while end < len(pattern) and pattern[end] != "]":
                escaped = pattern[end] == "\\" and end + 1 < len(pattern)
                first = pattern[end + 1] if escaped else None
                low = first if first is not None else pattern[end]
                end += 2 if first is not None else 1
                if end + 1 < len(pattern) and pattern[end] == "-" and pattern[end + 1] != "]":
                    esc = pattern[end + 1] == "\\" and end + 2 < len(pattern)
                    high = pattern[end + 2] if esc else pattern[end + 1]
                    end += 3 if esc else 2
                    chars.append(tuple(sorted((low, high))))
                else:
                    chars.append((low, low))
            if end < len(pattern) and chars:
                hit = any(lo <= text[t] <= hi for lo, hi in chars)
                return hit != negate and match(end + 1, t + 1)
            return text[t] == "[" and match(p + 1, t + 1)  # unterminated: a literal '['
        if char == "\\" and p + 1 < len(pattern):
            return text[t] == pattern[p + 1] and match(p + 2, t + 1)
        return text[t] == char and match(p + 1, t + 1)

    return match(0, 0)


def test_matches_the_reference_on_random_patterns() -> None:
    import random

    rng = random.Random(2026)
    for _ in range(5_000):
        pattern = "".join(rng.choice("ab*?[]^-\\") for _ in range(rng.randint(0, 8)))
        text = "".join(rng.choice("ab[]*?-\\") for _ in range(rng.randint(0, 8)))
        assert glob_match(pattern, text) == _reference_match(pattern, text), (pattern, text)


def test_many_stars_do_not_blow_up() -> None:
    """Regression: '*a*a...*b' used to take seconds per key (2 s for 13 stars on 30
    characters) and grew polynomially, blocking the server's event loop during KEYS."""
    import time

    pattern = "*a" * 99 + "*b"
    started = time.perf_counter()
    assert not glob_match(pattern, "a" * 1_000)
    assert glob_match(pattern, "a" * 1_000 + "b")
    assert time.perf_counter() - started < 1.0  # milliseconds now; centuries before the fix
