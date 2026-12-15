"""Exam scope can include several reference files without losing exact-source filters."""
from __future__ import annotations

from pathlib import PurePosixPath

CANONICAL = {"GENERAL": "exam_rubrics/general.md", "IELTS": "exam_rubrics/ielts.md", "TOEFL": "exam_rubrics/toefl.md"}


def source_exam(source: str) -> str | None:
    stem = PurePosixPath(source).stem.lower()
    for exam in CANONICAL:
        if stem == exam.lower() or stem.startswith(exam.lower() + "_"):
            return exam
    return None


def matches_source(actual: str, scope: str | tuple[str, ...] | None) -> bool:
    if scope is None:
        return True
    return actual == scope if isinstance(scope, str) else actual in scope


def expand_scope(source: str | tuple[str, ...] | None, sources: list[str]):
    """Only canonical exam selectors expand; an explicit auxiliary file stays exact."""
    if not isinstance(source, str) or source not in CANONICAL.values():
        return source
    exam = source_exam(source)
    selected = tuple(sorted({candidate for candidate in sources if source_exam(candidate) == exam}))
    return selected if len(selected) > 1 else source
