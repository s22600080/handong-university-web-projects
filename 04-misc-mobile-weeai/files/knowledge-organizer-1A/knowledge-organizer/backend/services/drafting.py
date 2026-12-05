"""초안 생성: 컨텍스트 구성, 유사 문서·폴더 후보, 규칙 기반(추출형) 초안 엔진.

규칙 기반 엔진은 의미를 요약하거나 추론하지 않는다. 원문의 문장을 구조(제목·개조식 목록)로 재배치할 뿐이며,
그 사실을 노트 안에 명시한다. (AI 추론과 원문을 섞어 쓰지 않는다는 원칙)
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
import re
import sqlite3
import unicodedata
import uuid

from backend.core.frontmatter import build_frontmatter
from backend.core.paths import MAX_SEGMENT_BYTES, MAX_SEGMENT_LEN

ENGINE_HEURISTIC = "heuristic-extractive-v1"
INFERENCE_HEADING = "## AI 추론 (원문에 없는 내용)"


@dataclass
class FolderCandidate:
    folder_id: str | None       # None = Vault 루트
    path: str                   # "" = Vault 루트
    ai_excluded: bool = False


@dataclass
class SimilarDoc:
    path: str
    title: str
    score: int


@dataclass
class DraftContext:
    source_text: str
    source_hash: str
    title_hint: str | None
    folders: list[FolderCandidate]
    target_folder_id: str | None
    similar: list[SimilarDoc]
    for_llm: bool = False


@dataclass
class DraftOutput:
    title: str
    folder_path: str            # "" = Vault 루트
    body_markdown: str          # Frontmatter 와 H1 제목을 제외한 본문
    engine: str
    folder_basis: list[str] = field(default_factory=list)
    analysis: dict = field(default_factory=dict)


# ------------------------------------------------------------------ 토큰·유사도
_TOKEN_RE = re.compile(r"[A-Za-z0-9]{2,}|[가-힣]{2,}")
_STOP = {"그리고", "그러나", "하지만", "때문에", "있는", "있다", "없는", "한다", "합니다", "입니다", "the", "and", "for", "with", "that", "this", "are", "was"}


def tokenize(text: str) -> list[str]:
    toks = [t.lower() for t in _TOKEN_RE.findall(unicodedata.normalize("NFC", text))]
    return [t for t in toks if t not in _STOP]


def top_tokens(text: str, n: int = 40) -> list[str]:
    return [t for t, _ in Counter(tokenize(text)).most_common(n)]


def _stem_match(a: str, b: str) -> bool:
    """한국어 조사 때문에 완전 일치만으로는 놓친다. 공통 접두 2자 이상(한글) 또는 완전 일치."""
    if a == b:
        return True
    if re.match(r"^[가-힣]+$", a) and re.match(r"^[가-힣]+$", b):
        n = min(len(a), len(b))
        return n >= 3 and a[:n - 1] == b[:n - 1] if abs(len(a) - len(b)) <= 2 else False
    return False


def _overlap(tokens: set[str], words: list[str]) -> list[str]:
    hit: list[str] = []
    for w in words:
        if any(_stem_match(w, t) for t in tokens):
            hit.append(w)
    return hit


def rank_folders(source_text: str, folders: list[FolderCandidate], doc_titles_by_folder: dict[str, list[str]] | None = None) -> list[tuple[FolderCandidate, int, list[str]]]:
    tokens = set(top_tokens(source_text))
    ranked: list[tuple[FolderCandidate, int, list[str]]] = []
    for f in folders:
        words = tokenize(f.path.replace("/", " "))
        if doc_titles_by_folder and f.folder_id:
            for t in doc_titles_by_folder.get(f.folder_id, [])[:30]:
                words += tokenize(t)
        hit = _overlap(tokens, words)
        ranked.append((f, len(set(hit)), sorted(set(hit))[:6]))
    ranked.sort(key=lambda x: (-x[1], x[0].path))
    return ranked


def find_similar(conn: sqlite3.Connection, vault_id: str, source_text: str, *, excluded_folder_ids: set[str] | None, limit: int = 5) -> list[SimilarDoc]:
    """excluded_folder_ids 가 주어지면(외부 전송용) 그 폴더들의 문서는 후보에서 뺀다."""
    tokens = set(top_tokens(source_text))
    if not tokens:
        return []
    sql = "SELECT d.path, d.title, d.folder_id FROM documents d WHERE d.vault_id = ? AND d.status = 'ACTIVE'"
    out: list[SimilarDoc] = []
    for r in conn.execute(sql, (vault_id,)):
        if excluded_folder_ids and r["folder_id"] in excluded_folder_ids:
            continue
        hit = _overlap(tokens, tokenize(r["title"] + " " + r["path"].replace("/", " ")))
        if hit:
            out.append(SimilarDoc(r["path"], r["title"], len(set(hit))))
    out.sort(key=lambda d: (-d.score, d.path))
    return out[:limit]


# ------------------------------------------------------------------ 제목·파일명
_FILENAME_BAD = re.compile(r'[<>:"/\\|?*#^\[\]\x00-\x1f]')


def derive_title_with_kind(text: str, hint: str | None) -> tuple[str, str]:
    """(제목, 출처 종류). 종류: hint | heading | first_line | date"""
    if hint and hint.strip():
        return re.sub(r"\s+", " ", hint.strip())[:100], "hint"
    in_fence = False
    first_line = ""
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("```") or s.startswith("~~~"):
            in_fence = not in_fence
            continue
        if in_fence or not s:
            continue
        m = re.match(r"^#{1,6}\s+(.+?)\s*#*$", s)
        if m:
            return m.group(1).strip()[:100], "heading"
        if not first_line:
            first_line = s
    if first_line:
        s = re.sub(r"^([-*+•]|\d+[.)])\s+", "", first_line)
        cut = re.split(r"(?<=[.!?。])\s", s, maxsplit=1)[0]
        title = cut.strip(" .:;,-")[:60] or s[:60]
        return title, ("first_line" if title == first_line.strip() else "date_free")
    return datetime.now().strftime("새 노트 %Y-%m-%d %H%M"), "date"


def derive_title(text: str, hint: str | None) -> str:
    return derive_title_with_kind(text, hint)[0]


def safe_filename(title: str) -> str:
    name = unicodedata.normalize("NFC", title)
    name = _FILENAME_BAD.sub("-", name)
    name = re.sub(r"\s+", " ", name).strip(" .-")
    name = name[: min(80, MAX_SEGMENT_LEN - 3)]
    while len((name + " (99).md").encode("utf-8")) > MAX_SEGMENT_BYTES:     # 번호·확장자까지 포함해 바이트 한도 안에 둔다
        name = name[:-1]
    name = name.strip(" .-")
    if not name or name.split(".")[0].upper() in {"CON", "PRN", "AUX", "NUL"} | {f"COM{i}" for i in range(1, 10)} | {f"LPT{i}" for i in range(1, 10)}:
        name = datetime.now().strftime("새 노트 %Y-%m-%d %H%M")
    return name + ".md"


# ------------------------------------------------------------------ 규칙 기반 구조화
_BULLET = re.compile(r"^(\s*)([-*+•]|\d+[.)])\s+(.*)$")
_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_FENCE = re.compile(r"^\s*(```|~~~)")
_SENT_SPLIT = re.compile(r"(?<=[.!?。！？])\s+(?=\S)")
_NOMINAL_END = ("다", "요", "음", "함", "임", "됨", "것", "니다")


def _shape_ok(s: str) -> bool:
    return 2 <= len(s) <= 40 and not re.search(r"[.!?。,;]$", s) and not s.endswith(_NOMINAL_END) and not _BULLET.match(s)


def _looks_like_heading(lines: list[str], i: int) -> bool:
    """짧고 문장부호·서술 어미가 없으며 앞이 빈 줄이고, 뒤따르는 줄이 (긴 문장·목록처럼) 다른 모양일 때만 제목으로 본다."""
    s = lines[i].strip()
    if not _shape_ok(s) or s.startswith(("|", ">")):
        return False
    if i > 0 and lines[i - 1].strip():
        return False
    j = i + 1
    while j < len(lines) and not lines[j].strip():
        j += 1
    if j >= len(lines):
        return False
    nxt = lines[j].strip()
    return bool(_BULLET.match(lines[j])) or not _shape_ok(nxt)


def structure_text(text: str, title: str, *, title_from_first_line: bool = False) -> tuple[str, list[str]]:
    """원문을 개조식 Markdown 본문으로 재배치. 반환: (본문, 목차에 쓸 제목 목록)"""
    lines = text.split("\n")
    has_md_heading = any(_HEADING.match(l) for l in lines if not _FENCE.match(l))
    out: list[str] = []
    headings: list[str] = []
    i, n = 0, len(lines)
    skipped_title = False
    if title_from_first_line:                 # 첫 줄이 제목으로 쓰였으면 본문에서 중복하지 않는다
        while i < n and not lines[i].strip():
            i += 1
        if i < n and lines[i].strip() == title:
            i += 1
    started_section = False

    def emit_heading(level: int, txt: str) -> None:
        nonlocal started_section
        started_section = True
        if out and out[-1] != "":
            out.append("")
        out.append(f"{'#' * min(max(level, 2), 6)} {txt}")
        out.append("")
        headings.append(txt)

    def ensure_section() -> None:
        nonlocal started_section
        if not started_section:
            emit_heading(2, "본문")

    while i < n:
        line = lines[i]
        stripped = line.strip()
        if not stripped:
            i += 1
            continue
        if _FENCE.match(line):               # 코드 블록은 그대로 보존
            ensure_section()
            if out and out[-1] != "":
                out.append("")
            fence = _FENCE.match(line).group(1)
            block = [line]
            i += 1
            while i < n:
                block.append(lines[i])
                if lines[i].strip().startswith(fence):
                    i += 1
                    break
                i += 1
            out += [*block, ""]
            continue
        if stripped.startswith("|") or stripped.startswith(">"):   # 표·인용은 그대로 보존
            ensure_section()
            if out and out[-1] != "":
                out.append("")
            while i < n and lines[i].strip().startswith(stripped[0]):
                out.append(lines[i])
                i += 1
            out.append("")
            continue
        m = _HEADING.match(line)
        if m:
            level, txt = len(m.group(1)), m.group(2).strip()
            if level == 1 and not skipped_title and txt == title:
                skipped_title = True        # 제목으로 이미 쓴 H1 은 중복하지 않는다
            else:
                emit_heading(level, txt)
            i += 1
            continue
        b = _BULLET.match(line)
        if b:
            ensure_section()
            indent = len(b.group(1).replace("\t", "    "))
            lvl = min(indent // 2, 6)
            marker = "-" if b.group(2) in "-*+•" else b.group(2)
            out.append(f"{'  ' * lvl}{marker} {b.group(3).strip()}")
            i += 1
            continue
        if not has_md_heading and _looks_like_heading(lines, i):
            emit_heading(2, stripped)
            i += 1
            continue
        # 일반 문단: 하드랩으로 보이는 긴 줄은 다음 줄과 합친다
        para = stripped
        while (len(para) >= 60 and not re.search(r"[.!?。]$", para) and i + 1 < n and lines[i + 1].strip()
               and not _BULLET.match(lines[i + 1]) and not _HEADING.match(lines[i + 1]) and not _FENCE.match(lines[i + 1])):
            i += 1
            para += " " + lines[i].strip()
        ensure_section()
        sents = [s.strip() for s in _SENT_SPLIT.split(para) if s.strip()]
        out.append(f"- {sents[0]}")
        for s in sents[1:]:
            out.append(f"  - {s}")
        i += 1

    body = "\n".join(out).strip("\n")
    return body, headings


def _toc(headings: list[str]) -> str:
    safe = [h for h in headings if not re.search(r"[#|^\[\]]", h)]
    if len(safe) < 3:
        return ""
    return "## 목차\n\n" + "\n".join(f"- [[#{h}]]" for h in safe) + "\n\n"


class HeuristicProvider:
    engine = ENGINE_HEURISTIC

    def generate(self, ctx: DraftContext, doc_titles_by_folder: dict[str, list[str]] | None = None) -> DraftOutput:
        title, kind = derive_title_with_kind(ctx.source_text, ctx.title_hint)
        body, headings = structure_text(ctx.source_text, title, title_from_first_line=(kind == "first_line"))
        notice = ("> [!info] 규칙 기반 정리 노트\n"
                  "> 원문의 문장을 구조(제목·개조식 목록)로 재배치한 초안입니다. 요약이나 추론은 포함하지 않았습니다.\n\n")
        basis: list[str] = []
        chosen = next((f for f in ctx.folders if f.folder_id == ctx.target_folder_id), None) if ctx.target_folder_id else None
        if chosen:
            folder_path = chosen.path
            basis.append("사용자가 선택한 폴더를 사용했습니다.")
        else:
            ranked = rank_folders(ctx.source_text, [f for f in ctx.folders if f.folder_id], doc_titles_by_folder)
            if ranked and ranked[0][1] > 0:
                top = ranked[0]
                folder_path = top[0].path
                basis.append(f"폴더 이름·문서 제목과 겹치는 단어: {', '.join(top[2])}")
                alts = [r[0].path for r in ranked[1:4] if r[1] > 0]
                if alts:
                    basis.append("대안 폴더: " + ", ".join(alts))
            else:
                folder_path = ""
                basis.append("겹치는 단어가 없어 Vault 루트를 제안합니다. 승인 전에 경로를 직접 확인하세요.")
        return DraftOutput(title=title, folder_path=folder_path, body_markdown=notice + _toc(headings) + body,
                           engine=self.engine, folder_basis=basis, analysis={"headings": len(headings)})


def assemble_markdown(out: DraftOutput, ctx: DraftContext, created_at: str) -> str:
    """Frontmatter 는 항상 서버가 만든다. 모델 출력이 출처 표식을 덮어쓸 수 없다."""
    fm = {
        "title": out.title,
        "ko_id": str(uuid.uuid4()),
        "ko_generated_by": "knowledge-organizer",
        "ko_engine": out.engine,
        "ko_source_hash": f"sha256:{ctx.source_hash}",
        "ko_created_at": created_at,
        "ko_authorship": "원문=사용자 제공 / 구조화=자동 처리 / 저장=사용자 승인",
        "tags": ["ko-generated"],
    }
    body = out.body_markdown.strip("\n")
    return build_frontmatter(fm) + f"\n# {out.title}\n\n" + body + "\n"
