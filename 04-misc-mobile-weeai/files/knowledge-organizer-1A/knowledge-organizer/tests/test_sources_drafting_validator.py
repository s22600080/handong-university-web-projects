import pytest

from backend.core.frontmatter import parse_frontmatter
from backend.core.validator import validate_markdown_draft
from backend.errors import AppError
from backend.services.drafting import derive_title, safe_filename, structure_text


# ---------------------------------------------------------------- sources
def test_source_dedupe_by_hash_and_crlf_normalization(connected):
    a = connected.sources.register_text(connected.vault_id, "PASTE", None, "안녕\r\n세계\r\n")
    b = connected.sources.register_text(connected.vault_id, "PASTE", None, "안녕\n세계")
    assert a["source_id"] == b["source_id"] and b["is_duplicate"] and not a["is_duplicate"]


def test_source_rejects_empty_binary_and_oversize(connected):
    for bad, code in (("   \n ", "EMPTY_TEXT"), ("abc\x00def", "BINARY_CONTENT")):
        with pytest.raises(AppError) as e:
            connected.sources.register_text(connected.vault_id, "PASTE", None, bad)
        assert e.value.code == code
    with pytest.raises(AppError) as e:
        connected.sources.register_txt_bytes(connected.vault_id, "x.txt", b"a" * (connected.config.max_source_bytes + 1))
    assert e.value.code == "SOURCE_TOO_LARGE"


def test_txt_utf8_bom_and_cp949(connected):
    s1 = connected.sources.register_txt_bytes(connected.vault_id, "a.txt", "\ufeff한글 UTF-8".encode("utf-8"))
    s2 = connected.sources.register_txt_bytes(connected.vault_id, "b.txt", "한글 윈도우 메모장".encode("cp949"))
    assert s1["encoding"] == "utf-8" and s2["encoding"] == "cp949"
    with pytest.raises(AppError) as e:
        connected.sources.register_txt_bytes(connected.vault_id, "c.md", b"x")
    assert e.value.code == "UNSUPPORTED_FILE_TYPE"


# ---------------------------------------------------------------- validator
GOOD = "---\ntitle: 제목\nko_generated_by: knowledge-organizer\n---\n# 제목\n본문\n"


def test_validator_passes_good_draft():
    o = validate_markdown_draft("A/제목.md", GOOD)
    assert o.status == "PASSED" and o.errors == []


@pytest.mark.parametrize("path,content,needle", [
    ("A/x.txt", GOOD, "PATH_NOT_MARKDOWN"),
    ("../x.md", GOOD, "PATH_TRAVERSAL"),
    ("Digital Self/x.md", GOOD, "PATH_PROTECTED"),
    ("A/x.md", "", "EMPTY_CONTENT"),
    ("A/x.md", "# 제목만\n", "YAML_MISSING"),
    ("A/x.md", "---\ntitle: a\n# 닫힘 없음\n", "YAML_UNCLOSED"),
    ("A/x.md", "---\ntitle: [unclosed\n---\nbody\n", "YAML_SYNTAX_ERROR"),
    ("A/x.md", "---\n- a\n- b\n---\nbody\n", "YAML_NOT_MAPPING"),
    ("A/x.md", "---\nauthor: me\n---\nbody\n", "YAML_MISSING_TITLE"),
    ("A/x.md", "---\ntitle: a\n---\n\n", "EMPTY_BODY"),
    ("A/x.md", "---\ntitle: a\n---\nbody\x00\n", "CONTENT_HAS_NUL"),
])
def test_validator_rejects(path, content, needle):
    o = validate_markdown_draft(path, content, protected_top_dirs=("Digital Self",))
    assert o.status == "FAILED" and any(needle in e for e in o.errors), o.errors


def test_validator_warns_when_provenance_removed():
    o = validate_markdown_draft("A/x.md", "---\ntitle: a\n---\nbody\n")
    assert o.status == "PASSED_WITH_WARNINGS" and any("PROVENANCE_REMOVED" in w for w in o.warnings)


def normalize_ok(name):
    from backend.core.paths import normalize_relative_path
    return normalize_relative_path("폴더/" + name)


# ---------------------------------------------------------------- drafting
def test_title_and_filename_rules():
    assert derive_title("# 큰 제목\n내용", None) == "큰 제목"
    assert derive_title("첫 문장입니다. 둘째 문장.", None) == "첫 문장입니다"
    assert derive_title("내용", "  힌트   제목 ") == "힌트 제목"
    name = safe_filename('A: b/c?*"<>|#^[]d')
    assert name.endswith(".md") and not any(ch in name[:-3] for ch in ':/?*"<>|#^[]')
    assert safe_filename("CON").startswith("새 노트")
    long_name = safe_filename("가" * 300)
    assert normalize_ok(long_name) and normalize_ok(long_name[:-3] + " (99).md")     # 번호를 붙여도 OS 바이트 한도 이내


def test_structure_preserves_code_tables_and_nesting():
    src = "# 문서\n\n## 섹션\n- 항목1\n  - 하위\n1. 순서1\n\n```py\nx = 1\n```\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n> 인용\n"
    body, heads = structure_text(src, "문서")
    assert "```py\nx = 1\n```" in body
    assert "| a | b |\n|---|---|\n| 1 | 2 |" in body
    assert "> 인용" in body
    assert "  - 하위" in body and "1. 순서1" in body
    assert heads == ["섹션"]
    assert "# 문서" not in body.replace("## ", "")      # 제목 H1 중복 제거


def test_structure_never_drops_text():
    """모든 원문 문장이 결과에 남아 있다 (요약·삭제 없음)."""
    src = "회의 안건\n\n오늘은 예산을 논의했다. 결론은 다음 주에 정한다. 담당자는 김 대리다.\n\n- 하나\n- 둘\n\n마지막 줄\n"
    body, _ = structure_text(src, "회의 안건", title_from_first_line=True)
    for frag in ("오늘은 예산을 논의했다.", "결론은 다음 주에 정한다.", "담당자는 김 대리다.", "하나", "둘", "마지막 줄"):
        assert frag in body


def test_heuristic_draft_has_provenance_and_validates(connected):
    rid = connected.new_result("프로젝트 회의록\n\n예산 논의\n- 인건비\n")
    r = connected.results.get(rid)
    md = r["current_revision"]["markdown_content"]
    fm = parse_frontmatter(md).data
    assert fm["ko_generated_by"] == "knowledge-organizer" and fm["ko_engine"].startswith("heuristic")
    assert fm["ko_source_hash"].startswith("sha256:") and "ko-generated" in fm["tags"]
    assert "id" not in fm                          # Digital Self 스키마의 id 키와 충돌하지 않는다
    assert r["status"] == "REVIEW_REQUIRED" and r["validation_status"] in ("PASSED", "PASSED_WITH_WARNINGS")
    assert "요약이나 추론은 포함하지 않았습니다" in md


def test_draft_filename_avoids_existing_notes(connected):
    connected.make_note("Inbox/회의.md", "# 회의\n")
    connected.vaults.scan(connected.vault_id)
    folder = [f for f in connected.vaults.list_folders(connected.vault_id) if f["path"] == "Inbox"][0]
    rid = connected.new_result("회의\n\n내용이다.\n", title_hint="회의", folder_id=folder["folder_id"])
    assert connected.results.get(rid)["target_path"] == "Inbox/회의 (2).md"


def test_folder_suggestion_by_keyword(connected):
    rid = connected.new_result("AI 모델 학습 정리\n\nAI 연구 메모이다.\n")
    r = connected.results.get(rid)
    assert r["target_path"].startswith("Projects/AI/")
    assert "겹치는 단어" in r["basis"]["folder_basis"][0]


def test_similar_doc_warning_is_shown(connected):
    rid = connected.new_result("기존 노트 내용 정리\n\n기존 노트와 비슷한 내용이다.\n")
    r = connected.results.get(rid)
    assert r["validation_status"] == "PASSED_WITH_WARNINGS" and any("SIMILAR_DOCS" in w for w in r["warnings"])
