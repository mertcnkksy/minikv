"""Redis-style glob pattern matching.

Supported syntax (matching Redis ``KEYS``):

* ``*`` matches any sequence of characters, including none.
* ``?`` matches exactly one character.
* ``[abc]`` matches one of the listed characters.
* ``[^abc]`` matches any character not listed.
* ``[a-z]`` matches a character range (reversed ranges are accepted).
* ``\\x`` matches the character ``x`` literally.

An unterminated ``[`` is treated as a literal character.
"""

from __future__ import annotations

import re
from functools import lru_cache


def _read_char(pattern: str, index: int) -> tuple[str, int]:
    """Read one (possibly escaped) character starting at ``index``.

    Returns:
        The character and the index just after it.
    """
    if pattern[index] == "\\" and index + 1 < len(pattern):
        return pattern[index + 1], index + 2
    return pattern[index], index + 1


def _translate_class(pattern: str, start: int) -> tuple[str, int] | None:
    """Translate a ``[...]`` character class beginning after ``[``.

    Returns:
        The regex fragment and the index just after ``]``, or ``None`` if
        the class is not terminated.
    """
    length = len(pattern)
    index = start
    negate = index < length and pattern[index] == "^"
    if negate:
        index += 1

    parts: list[str] = []
    while index < length and pattern[index] != "]":
        first, index = _read_char(pattern, index)
        if index + 1 < length and pattern[index] == "-" and pattern[index + 1] != "]":
            last, index = _read_char(pattern, index + 1)
            low, high = sorted((first, last))
            parts.append(f"{re.escape(low)}-{re.escape(high)}")
        else:
            parts.append(re.escape(first))

    if index >= length or not parts:
        return None
    return f"[{'^' if negate else ''}{''.join(parts)}]", index + 1


@lru_cache(maxsize=256)
def compile_glob(pattern: str) -> re.Pattern[str]:
    """Compile a Redis-style glob pattern into a regular expression.

    The pattern is split at ``*`` into segments that match a fixed number of
    characters. A string matches if the first segment is a prefix, the last a
    suffix, and the others occur in order in between; taking the earliest
    occurrence of each middle segment is always right, because it leaves the
    most room for the rest. Each middle segment is therefore matched lazily
    inside an atomic group, ``(?>.*?segment)``, which the regex engine never
    re-enters. This keeps matching at O(len(text) * len(pattern)) instead of
    the polynomial blow-up of a plain ``.*a.*a.*a...`` translation, where a
    pattern with many ``*`` could block the server for minutes (the issue Redis
    fixed as CVE-2022-36021). The set of matching strings is unchanged.

    Args:
        pattern: The glob pattern.

    Returns:
        A compiled regex; use :meth:`re.Pattern.fullmatch` to test keys.
    """
    segments: list[list[str]] = [[]]
    index = 0
    while index < len(pattern):
        char = pattern[index]
        if char == "*":
            segments.append([])
            index += 1
        elif char == "?":
            segments[-1].append(".")
            index += 1
        elif char == "[":
            translated = _translate_class(pattern, index + 1)
            if translated is None:
                segments[-1].append(re.escape(char))
                index += 1
            else:
                fragment, index = translated
                segments[-1].append(fragment)
        else:
            literal, index = _read_char(pattern, index)
            segments[-1].append(re.escape(literal))
    parts = ["".join(segment) for segment in segments]
    if len(parts) == 1:
        return re.compile(parts[0], re.DOTALL)
    first, *middle, last = parts
    regex = first + "".join(f"(?>.*?{part})" for part in middle if part) + ".*" + last
    return re.compile(regex, re.DOTALL)


def glob_match(pattern: str, text: str) -> bool:
    """Return ``True`` if ``text`` matches the glob ``pattern`` entirely."""
    return compile_glob(pattern).fullmatch(text) is not None
