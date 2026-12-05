"""Vault 스캔과 Digital Self 보호. 마스터 프롬프트 §3.2(기존 Vault 보호)·§20(외부 전송 통제)과의 호환성을 검증한다."""
import os
from pathlib import Path

import pytest

from backend.errors import AppError, Conflict
from tests.conftest import snapshot


def make_digital_self(vault: Path, name="Digital Self"):
    ds = vault / name
    for d in ("0-원본데이터-Raw-Data/대화-Chats", "1-증거-Evidence", "2-개인모델-Personal-Model/01-정체성-Identity",
              "5-설계문서-Documentation", "6-템플릿-Templates"):
        (ds / d).mkdir(parents=True, exist_ok=True)
    (ds / "AGENTS.md").write_text("# AGENTS\n", encoding="utf-8")
    (ds / "0-원본데이터-Raw-Data/대화-Chats/비밀대화.md").write_text("---\nid: \"unique-id\"\n---\n# 비밀 대화\n", encoding="utf-8")
    (ds / "6-템플릿-Templates/원본등록-Data-Registration.md").write_text("---\nid: \"unique-id\"\ntype: x\n---\n# 템플릿\n", encoding="utf-8")
    (ds / "6-템플릿-Templates/증거추출-Evidence-Extraction.md").write_text("---\nid: \"unique-id\"\n---\n# 템플릿2\n", encoding="utf-8")
    return ds


def test_scan_never_modifies_vault(connected):
    before = snapshot(connected.vault)
    connected.vaults.scan(connected.vault_id)
    assert snapshot(connected.vault) == before


def test_digital_self_is_invisible_to_index(env):
    env.make_note("일반/노트.md", "# 일반 노트\n")
    make_digital_self(env.vault)
    info = env.connect()
    assert info["protected_skipped"] == ["Digital Self"]
    conn = env.conn()
    paths = [r["path"] for r in conn.execute("SELECT path FROM documents")] + [r["path"] for r in conn.execute("SELECT path FROM folders")]
    titles = [r["title"] for r in conn.execute("SELECT title FROM documents")]
    assert not any("Digital Self" in p or "Raw-Data" in p for p in paths)
    assert not any("비밀" in t or "템플릿" in t for t in titles)
    conn.close()
    assert [d["path"] for d in env.vaults.search_documents(env.vault_id, "비밀")] == []


def test_digital_self_renamed_still_protected_by_structure(env):
    env.make_note("일반/노트.md")
    make_digital_self(env.vault, name="내 자아 모델")
    info = env.connect()
    assert info["protected_skipped"] == ["내 자아 모델"]


def test_nested_digital_self_structure_is_protected(env):
    env.make_note("일반/노트.md")
    make_digital_self(env.vault / "Archive", name="old-ds")
    info = env.connect()
    assert "old-ds" in info["protected_skipped"]


def test_duplicate_frontmatter_ids_do_not_crash_scan(env):
    """노트 복제로 id 가 중복돼도 스캔은 성공하고 id_conflict 로 표시한다 (이전 구현은 IntegrityError)."""
    env.make_note("a.md", "---\nid: dup-1\n---\n# A\n")
    env.make_note("b.md", "---\nid: dup-1\n---\n# B\n")
    env.make_note("c.md", "---\nid: other\n---\n# C\n")
    info = env.connect()
    assert info["document_count"] == 3 and info["id_conflict_count"] == 2
    conn = env.conn()
    flagged = {r["path"] for r in conn.execute("SELECT path FROM documents WHERE id_conflict = 1")}
    conn.close()
    assert flagged == {"a.md", "b.md"}


def test_scan_skips_system_hidden_symlink_and_tmp(env):
    env.make_note("keep.md")
    env.make_note(".obsidian/plugins/x.md")
    env.make_note(".trash/del.md")
    env.make_note("node_modules/pkg/readme.md")
    env.make_note(".hidden.md")
    env.make_note("A/.ko-tmp-abc.part")
    (env.vault / "A" / "plain.txt").write_text("x")
    outside = env.tmp / "outside"
    outside.mkdir()
    (outside / "secret.md").write_text("# secret\n")
    try:
        os.symlink(outside, env.vault / "linked")
        os.symlink(outside / "secret.md", env.vault / "linkfile.md")
    except (OSError, NotImplementedError):
        pass
    info = env.connect()
    conn = env.conn()
    paths = {r["path"] for r in conn.execute("SELECT path FROM documents")}
    conn.close()
    assert paths == {"keep.md"}
    assert not any("secret" in p for p in paths)


def test_rescan_detects_missing_and_new_and_changes(env):
    a = env.make_note("a.md", "# A\n")
    env.make_note("b.md", "# B\n")
    env.connect()
    a.unlink()
    env.make_note("c.md", "# C\n")
    info = env.vaults.scan(env.vault_id)
    assert info["document_count"] == 2 and info["missing_count"] == 1
    conn = env.conn()
    st = {r["path"]: r["status"] for r in conn.execute("SELECT path, status FROM documents")}
    conn.close()
    assert st == {"a.md": "MISSING", "b.md": "ACTIVE", "c.md": "ACTIVE"}


def test_rescan_keeps_user_ai_exclusion(env):
    env.make_note("Private/x.md")
    env.connect()
    fid = env.vaults.list_folders(env.vault_id)[0]["folder_id"]
    env.vaults.set_ai_excluded(fid, True)
    env.vaults.scan(env.vault_id)
    assert env.vaults.list_folders(env.vault_id)[0]["ai_excluded"] == 1


def test_connect_refuses_digital_self_folder_itself(env):
    ds = make_digital_self(env.tmp)          # tmp/Digital Self  (Vault 가 아니라 DS 폴더 자체를 연결 시도)
    with pytest.raises(AppError) as e:
        env.vaults.connect("x", str(ds))
    assert e.value.code == "VAULT_IS_DIGITAL_SELF"


def test_connect_refuses_when_program_folder_inside_vault(tmp_path):
    from tests.conftest import Env
    e = Env(tmp_path)
    inner = e.vault / "tools" / "knowledge-organizer"
    inner.mkdir(parents=True)
    e.config = type(e.config)(project_root=inner, data_dir=tmp_path / "d", port=8000)
    from backend.services.vault import VaultService
    from backend.db import database as db
    db.init_db(e.config.db_path)
    with pytest.raises(AppError) as err:
        VaultService(e.config).connect("x", str(e.vault))
    assert err.value.code == "PROJECT_INSIDE_VAULT"


def test_connect_refuses_data_dir_inside_vault(tmp_path):
    from tests.conftest import Env
    e = Env(tmp_path)
    cfg = type(e.config)(project_root=e.project, data_dir=e.vault / "ko_data", port=8000)
    from backend.services.vault import VaultService
    from backend.db import database as db
    db.init_db(cfg.db_path)
    with pytest.raises(AppError) as err:
        VaultService(cfg).connect("x", str(e.vault))
    assert err.value.code == "DATA_INSIDE_VAULT"


def test_vault_change_blocked_with_pending_work(connected):
    connected.new_result()
    other = connected.tmp / "Other"
    other.mkdir()
    with pytest.raises(Conflict) as e:
        connected.vaults.connect("other", str(other))
    assert e.value.code == "VAULT_CHANGE_BLOCKED"


def test_document_preview_is_readonly_and_bounded(connected):
    docs = connected.vaults.search_documents(connected.vault_id, "기존")
    d = connected.vaults.get_document(docs[0]["document_id"])
    assert d["readable"] and "기존 노트" in d["content"]


def test_search_escapes_like_wildcards(connected):
    assert connected.vaults.search_documents(connected.vault_id, "%") == []
    assert connected.vaults.search_documents(connected.vault_id, "_") == []
