from __future__ import annotations

import ast
import io
import tokenize

from .analyzers import template_ranges
from .lab2_models import Feature, LocatedToken, Occurrence

SKIP = {
    tokenize.COMMENT,
    tokenize.NL,
    tokenize.NEWLINE,
    tokenize.INDENT,
    tokenize.DEDENT,
    tokenize.ENDMARKER,
    tokenize.ENCODING,
}


class InvalidSource(ValueError):
    """Исходник не может быть надёжно разобран tokenize."""


def source_tokens(source: str) -> list[LocatedToken]:
    try:
        ast.parse(source)
    except (SyntaxError, IndentationError) as exc:
        raise InvalidSource(f"Некорректный Python: {exc}") from exc
    try:
        result: list[LocatedToken] = []
        for token in tokenize.generate_tokens(io.StringIO(source).readline):
            if token.type in SKIP:
                continue
            if token.type == tokenize.ERRORTOKEN:
                raise InvalidSource("Недопустимый токен")
            result.append(
                LocatedToken(
                    (tokenize.tok_name[token.type], token.string),
                    token.start[0],
                    token.end[0],
                )
            )
        return result
    except (tokenize.TokenError, IndentationError, SyntaxError) as exc:
        raise InvalidSource(f"Некорректный Python: {exc}") from exc


def template_line_set(source: str, allowed_template: str) -> frozenset[int]:
    return frozenset(
        line
        for start, end in template_ranges(source, allowed_template)
        for line in range(start, end + 1)
    )


def overlaps(start: int, end: int, excluded: frozenset[int]) -> bool:
    return any(line in excluded for line in range(start, end + 1))


def ngram_occurrences(tokens: list[LocatedToken], n: int = 3) -> list[Occurrence]:
    if n < 1:
        raise ValueError("n должен быть положительным")
    return [
        Occurrence(
            tuple(token.value for token in tokens[index : index + n]),
            tokens[index].start_line,
            tokens[index + n - 1].end_line,
        )
        for index in range(max(0, len(tokens) - n + 1))
    ]


def occurrences(
    source: str,
    allowed_template: str,
    n: int = 3,
    *,
    exclude_template: bool = True,
) -> list[Occurrence]:
    excluded = template_line_set(source, allowed_template) if exclude_template else frozenset()
    return [
        occurrence
        for occurrence in ngram_occurrences(source_tokens(source), n)
        if not overlaps(occurrence.start_line, occurrence.end_line, excluded)
    ]


def features(
    source: str,
    allowed_template: str,
    n: int = 3,
    *,
    exclude_template: bool = True,
) -> frozenset[Feature]:
    return frozenset(
        occurrence.feature
        for occurrence in occurrences(
            source,
            allowed_template,
            n,
            exclude_template=exclude_template,
        )
    )
