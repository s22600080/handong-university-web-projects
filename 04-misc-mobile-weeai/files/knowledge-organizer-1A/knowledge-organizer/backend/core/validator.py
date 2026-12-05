"""Markdown 초안 검증. AI 초안과 사용자 리비전이 같은 검증기를 쓴다.

서버가 저장된 본문으로 직접 다시 실행한다. 클라이언트가 보낸 검증 결과는 신뢰하지 않는다.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

from backend.core.frontmatter import parse_frontmatter
from backend.core.paths import PathValidationError, is_protected_relative, normalize_relative_path

MAX_CONTENT_BYTES = 1_000_000
PROVENANCE_KEY = "ko_generated_by"


@dataclass(frozen=True)
class ValidationOutcome:
    status: str  # PASSED | PASSED_WITH_WARNINGS | FAILED
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    normalized_path: str = ""

    @property
    def passed(self) -> bool:
        return self.status in ("PASSED", "PASSED_WITH_WARNINGS")


def validate_markdown_draft(
    proposed_path: str,
    markdown_content: str,
    *,
    protected_top_dirs: Iterable[str] = (),
    extra_warnings: Iterable[str] = (),
) -> ValidationOutcome:
    errors: list[str] = []
    warnings: list[str] = list(extra_warnings)

    try:
        norm = normalize_relative_path(proposed_path)
        if not norm.lower().endswith(".md"):
            errors.append("PATH_NOT_MARKDOWN: 대상 경로는 .md로 끝나야 합니다.")
        if is_protected_relative(norm, protected_top_dirs):
            errors.append("PATH_PROTECTED: Digital Self 보호 폴더에는 저장할 수 없습니다.")
    except PathValidationError as exc:
        norm = proposed_path
        errors.append(f"{exc.code}: {exc.message}")

    if not markdown_content.strip():
        errors.append("EMPTY_CONTENT: Markdown 본문이 비어 있습니다.")
    if "\x00" in markdown_content:
        errors.append("CONTENT_HAS_NUL: 본문에 NUL 문자가 있습니다.")
    if len(markdown_content.encode("utf-8", errors="replace")) > MAX_CONTENT_BYTES:
        errors.append("CONTENT_TOO_LARGE: 본문이 1MB를 넘습니다.")

    fm = parse_frontmatter(markdown_content)
    if not fm.present:
        errors.append("YAML_MISSING: YAML Frontmatter가 없습니다.")
    elif not fm.closed:
        errors.append("YAML_UNCLOSED: Frontmatter 종료 구분자(---)가 없습니다.")
    elif fm.error:
        errors.append(f"{fm.error.split(':')[0]}: {fm.error}")
    else:
        assert fm.data is not None
        title = fm.data.get("title")
        if not isinstance(title, str) or not title.strip():
            errors.append("YAML_MISSING_TITLE: Frontmatter에 문자열 title이 필요합니다.")
        if PROVENANCE_KEY not in fm.data:
            warnings.append("PROVENANCE_REMOVED: 자동 생성 표식(ko_generated_by)이 없습니다. 출처 추적이 어려워집니다.")
        if not fm.body.strip():
            errors.append("EMPTY_BODY: Frontmatter 뒤 본문이 비어 있습니다.")

    if errors:
        return ValidationOutcome("FAILED", errors, warnings, norm)
    if warnings:
        return ValidationOutcome("PASSED_WITH_WARNINGS", [], warnings, norm)
    return ValidationOutcome("PASSED", [], [], norm)
