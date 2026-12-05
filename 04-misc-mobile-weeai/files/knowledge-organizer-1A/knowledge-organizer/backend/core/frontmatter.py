"""YAML Frontmatter 파싱·생성. 정규식으로 YAML을 흉내 내지 않고 yaml.safe_load를 사용한다."""
from __future__ import annotations

from dataclasses import dataclass
import re
import unicodedata

import yaml


@dataclass(frozen=True)
class Frontmatter:
    present: bool
    closed: bool
    data: dict | None
    error: str | None
    body: str


def parse_frontmatter(text: str) -> Frontmatter:
    t = text.lstrip("\ufeff")
    lines = t.split("\n")
    if not lines or lines[0].rstrip("\r").strip() != "---":
        return Frontmatter(False, False, None, None, text)
    end = None
    for i in range(1, len(lines)):
        if lines[i].rstrip("\r").strip() in ("---", "..."):
            end = i
            break
    if end is None:
        return Frontmatter(True, False, None, "YAML_UNCLOSED", "")
    block = "\n".join(lines[1:end])
    body = "\n".join(lines[end + 1:])
    try:
        data = yaml.safe_load(block) if block.strip() else {}
    except yaml.YAMLError as exc:
        return Frontmatter(True, True, None, f"YAML_SYNTAX_ERROR: {str(exc).splitlines()[0] if str(exc) else 'invalid'}", body)
    if not isinstance(data, dict):
        return Frontmatter(True, True, None, "YAML_NOT_MAPPING", body)
    return Frontmatter(True, True, data, None, body)


def _first_h1(body: str) -> str | None:
    in_fence = False
    for line in body.splitlines():
        s = line.strip()
        if s.startswith("```") or s.startswith("~~~"):
            in_fence = not in_fence
            continue
        if not in_fence and s.startswith("# "):
            return s[2:].strip()
    return None


def extract_title_and_id(text: str, fallback_stem: str) -> tuple[str, str | None]:
    """문서 제목과 Frontmatter 식별자(ko_id > document_id > id 우선순위)."""
    fm = parse_frontmatter(text)
    body = fm.body if fm.present and fm.closed else text
    fm_id: str | None = None
    title: str | None = None
    if fm.data:
        for key in ("ko_id", "document_id", "id"):
            v = fm.data.get(key)
            if v is not None and str(v).strip():
                fm_id = str(v).strip()
                break
        t = fm.data.get("title")
        if isinstance(t, str) and t.strip():
            title = t.strip()
    if not title:
        title = _first_h1(body)
    if not title:
        title = fallback_stem
    return unicodedata.normalize("NFC", title), fm_id


def build_frontmatter(data: dict) -> str:
    dumped = yaml.safe_dump(data, allow_unicode=True, sort_keys=False, default_flow_style=False, width=10_000)
    return f"---\n{dumped}---\n"


_WS = re.compile(r"[ \t]+")


def normalize_markdown(text: str) -> str:
    """저장용 정규화: BOM 제거, 개행을 LF로 통일, 끝에 개행 하나."""
    t = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    return t.rstrip("\n") + "\n"
