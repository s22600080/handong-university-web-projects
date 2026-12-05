"""저장 도중 프로세스가 죽는 상황을 단계마다 재현하고, 재시작 후 복구가 안전한지 검증한다.

fault 지점(SimulatedCrash)에서 예외를 던지면 엔진은 아무 정리도 하지 못한 채 중단된다 (프로세스 사망과 동일).
이후 '새 엔진 인스턴스'로 inspect → AUTO_SAFE 복구를 실행하고 불변식을 확인한다.

불변식
  I1. 승인 이전부터 있던 모든 파일은 바이트 단위로 그대로다.
  I2. 대상 경로의 파일은 없거나, 승인한 내용과 정확히 일치한다 (절반만 쓴 파일이 남지 않는다).
  I3. 복구가 끝나면 .ko-tmp-* 임시 파일이 없다.
  I4. 문서 색인에는 같은 경로가 한 번만 있다.
  I5. 최종 상태는 SAVED(성공)이다 — 이 시나리오들은 모두 안전하게 이어갈 수 있는 경우다.
"""
import os

import pytest

from backend.core.hashing import sha256_file
from backend.core.paths import resolve_temp_inside_vault
from backend.services.create_engine import CreateEngine
from backend.services.recovery import RecoveryService
from tests.conftest import SimulatedCrash, snapshot

STAGES = ["after_prepared", "after_temp_written", "after_temp_journaled", "after_target_validated",
          "after_file_committed", "after_file_journaled", "after_db_committed"]


def crash_at(env, stage):
    def hook(s):
        if s == stage:
            raise SimulatedCrash(stage)
    env.fault = hook


@pytest.mark.parametrize("stage", STAGES)
def test_crash_at_every_stage_then_auto_safe_recovery(connected, stage):
    env = connected
    rid = env.new_result()
    before = snapshot(env.vault)
    expected = env.results.get(rid)["current_revision"]
    crash_at(env, stage)
    with pytest.raises(SimulatedCrash):
        env.approve(rid)

    # --- 재시작: 훅 없는 새 엔진
    env.fault = None
    engine = CreateEngine(env.config)
    recovery = RecoveryService(env.config, engine)
    pending = recovery.inspect()
    assert len(pending) == 1, pending
    item = pending[0]
    assert item["target_path"] == expected["proposed_path"]
    target = env.vault / expected["proposed_path"]

    # 점검 단계에서는 어떤 파일도 바뀌지 않는다
    mid = snapshot(env.vault)
    assert {k: v for k, v in mid.items() if k in before} == before

    out = recovery.execute(item["operation_id"], "AUTO_SAFE")
    assert out["result_status"] == "SAVED" and out["operation_status"] == "COMPLETED", (stage, out)

    after = snapshot(env.vault)
    assert {k: v for k, v in after.items() if k in before} == before                                   # I1
    assert target.is_file() and sha256_file(target) == expected["content_hash"]                       # I2
    assert not list(env.vault.rglob(".ko-tmp-*"))                                                     # I3
    conn = env.conn()
    assert conn.execute("SELECT COUNT(*) FROM documents WHERE path = ?", (expected["proposed_path"],)).fetchone()[0] == 1   # I4
    assert conn.execute("SELECT status FROM jobs WHERE job_id = (SELECT job_id FROM analysis_results WHERE result_id=?)", (rid,)).fetchone()[0] == "COMPLETED"
    assert conn.execute("SELECT COUNT(*) FROM operation_journal WHERE status NOT IN ('COMPLETED','SAVE_FAILED','ABORTED')").fetchone()[0] == 0
    conn.close()
    assert recovery.inspect() == []


@pytest.mark.parametrize("stage", ["after_prepared", "after_temp_written", "after_temp_journaled", "after_target_validated"])
def test_crash_before_commit_leaves_no_target_file(connected, stage):
    """확정 이전 중단: 대상 경로에는 아무것도 없고, 임시 파일만 있을 수 있다."""
    env = connected
    rid = env.new_result()
    target = env.vault / env.results.get(rid)["target_path"]
    crash_at(env, stage)
    with pytest.raises(SimulatedCrash):
        env.approve(rid)
    assert not target.exists()


def test_restart_does_not_auto_execute_recovery(connected):
    """서버가 다시 시작돼도 복구는 사용자가 누를 때까지 실행되지 않는다."""
    env = connected
    rid = env.new_result()
    target = env.vault / env.results.get(rid)["target_path"]
    crash_at(env, "after_temp_journaled")
    with pytest.raises(SimulatedCrash):
        env.approve(rid)
    env.fault = None
    from backend.main import create_app
    from fastapi.testclient import TestClient
    with TestClient(create_app(env.config), base_url="http://127.0.0.1:8000") as c:       # lifespan 시작 훅 실행
        assert not target.exists()
        assert len(RecoveryService(env.config, CreateEngine(env.config)).inspect()) == 1


def test_foreign_file_at_target_is_never_overwritten_on_recovery(connected):
    """중단 후 복구 전에 사용자가 같은 경로에 다른 파일을 만들었다 → NEEDS_RECOVERY, 파일은 그대로."""
    env = connected
    rid = env.new_result()
    expected = env.results.get(rid)["current_revision"]
    crash_at(env, "after_temp_journaled")
    with pytest.raises(SimulatedCrash):
        env.approve(rid)
    target = env.vault / expected["proposed_path"]
    target.write_text("사용자가 그 사이에 만든 파일", encoding="utf-8")
    env.fault = None
    recovery = RecoveryService(env.config, CreateEngine(env.config))
    item = recovery.inspect()[0]
    assert item["recommended_action"] == "MANUAL_REVIEW"
    out = recovery.execute(item["operation_id"], "AUTO_SAFE")
    assert out["result_status"] == "NEEDS_RECOVERY" and out["error_code"] == "HASH_MISMATCH"
    assert target.read_text(encoding="utf-8") == "사용자가 그 사이에 만든 파일"

    # 격리 선택: 임시 파일만 정리하고 거절. 대상 파일은 그대로.
    out2 = recovery.execute(item["operation_id"], "REJECT_ISOLATE")
    assert out2["result_status"] == "REJECTED" and out2["operation_status"] == "ABORTED"
    assert target.read_text(encoding="utf-8") == "사용자가 그 사이에 만든 파일"
    assert not list(env.vault.rglob(".ko-tmp-*"))
    conn = env.conn()
    assert conn.execute("SELECT COUNT(*) FROM approval_records WHERE action='REJECT' AND note LIKE '%격리%'").fetchone()[0] == 1
    conn.close()


def test_user_fixes_foreign_file_then_recovery_completes(connected):
    """NEEDS_RECOVERY 상태에서 사용자가 충돌 파일을 직접 치우면 같은 승인 내용으로 마무리할 수 있다 → 재시도 저장."""
    env = connected
    rid = env.new_result()
    expected = env.results.get(rid)["current_revision"]
    crash_at(env, "after_temp_journaled")
    with pytest.raises(SimulatedCrash):
        env.approve(rid)
    target = env.vault / expected["proposed_path"]
    target.write_text("다른 파일", encoding="utf-8")
    env.fault = None
    recovery = RecoveryService(env.config, CreateEngine(env.config))
    op = recovery.inspect()[0]["operation_id"]
    recovery.execute(op, "AUTO_SAFE")                       # → NEEDS_RECOVERY
    target.unlink()                                         # 사용자가 직접 정리
    out = recovery.execute(op, "AUTO_SAFE")                 # 파일 없음 → SAVE_FAILED (안전하게 재시도 가능)
    assert out["result_status"] == "SAVE_FAILED" and out["error_code"] == "RECOVERED_NO_FILE"
    retry = CreateEngine(env.config).retry_save(rid, "retry-1")
    assert retry["result_status"] == "SAVED" and sha256_file(target) == expected["content_hash"]


def test_file_modified_after_commit_goes_to_needs_recovery_not_overwritten(connected):
    """FILE_COMMITTED 직후 중단되고, 그 사이 파일 내용이 바뀌었다."""
    env = connected
    rid = env.new_result()
    expected = env.results.get(rid)["current_revision"]
    crash_at(env, "after_file_committed")
    with pytest.raises(SimulatedCrash):
        env.approve(rid)
    target = env.vault / expected["proposed_path"]
    target.write_text("확정 직후 사용자가 고친 내용", encoding="utf-8")
    env.fault = None
    recovery = RecoveryService(env.config, CreateEngine(env.config))
    out = recovery.execute(recovery.inspect()[0]["operation_id"], "AUTO_SAFE")
    assert out["result_status"] == "NEEDS_RECOVERY"
    assert target.read_text(encoding="utf-8") == "확정 직후 사용자가 고친 내용"


def test_corrupted_temp_file_is_rewritten_from_immutable_revision(connected):
    """임시 파일이 절반만 쓰인 채로 남았다 → 해시가 다르므로 버리고, 불변 리비전에서 다시 쓴다."""
    env = connected
    rid = env.new_result()
    expected = env.results.get(rid)["current_revision"]
    crash_at(env, "after_prepared")
    with pytest.raises(SimulatedCrash):
        env.approve(rid)
    env.fault = None
    conn = env.conn()
    row = conn.execute("SELECT temp_path FROM operation_journal").fetchone()
    conn.close()
    temp = resolve_temp_inside_vault(env.vault, row["temp_path"])
    temp.write_bytes("---\ntitle: 절반만".encode("utf-8"))          # 손상된 임시 파일
    recovery = RecoveryService(env.config, CreateEngine(env.config))
    out = recovery.execute(recovery.inspect()[0]["operation_id"], "AUTO_SAFE")
    assert out["result_status"] == "SAVED"
    assert sha256_file(env.vault / expected["proposed_path"]) == expected["content_hash"]
    assert not temp.exists()


def test_recovery_refuses_to_delete_files_that_are_not_ours(connected):
    """저널이 가리키는 임시 경로가 규칙에 맞지 않으면(조작된 저널) 삭제하지 않는다."""
    env = connected
    rid = env.new_result()
    crash_at(env, "after_prepared")
    with pytest.raises(SimulatedCrash):
        env.approve(rid)
    env.fault = None
    victim = env.make_note("Inbox/중요한노트.md", "# 지우면 안 됨\n")
    conn = env.conn()
    conn.execute("UPDATE operation_journal SET temp_path = 'Inbox/중요한노트.md'")
    conn.close()
    recovery = RecoveryService(env.config, CreateEngine(env.config))
    op = recovery.inspect()[0]["operation_id"]
    out = recovery.execute(op, "REJECT_ISOLATE")
    assert victim.exists() and victim.read_text(encoding="utf-8") == "# 지우면 안 됨\n"
    assert out["result_status"] == "REJECTED"


def test_unexpected_error_after_commit_is_needs_recovery_not_failed(connected, monkeypatch):
    """파일 확정 뒤 DB 단계에서 예상 밖 오류 → '저장 실패'가 아니라 NEEDS_RECOVERY (파일은 이미 있다)."""
    env = connected
    rid = env.new_result()
    expected = env.results.get(rid)["current_revision"]

    def boom(self, *a, **k):
        raise RuntimeError("disk exploded")
    monkeypatch.setattr(CreateEngine, "_upsert_document", boom)
    out = env.approve(rid)
    assert out["result_status"] == "NEEDS_RECOVERY" and out["error_code"] == "UNEXPECTED_AFTER_COMMIT"
    monkeypatch.undo()
    rec = RecoveryService(env.config, CreateEngine(env.config))
    item = rec.inspect()[0]
    assert item["recommended_action"] == "COMPLETE_DB"
    fixed = rec.execute(item["operation_id"], "AUTO_SAFE")
    assert fixed["result_status"] == "SAVED" and fixed["error_code"] is None
    assert sha256_file(env.vault / expected["proposed_path"]) == expected["content_hash"]


def test_unexpected_error_before_commit_is_save_failed_and_retryable(connected, monkeypatch):
    env = connected
    rid = env.new_result()
    import backend.services.create_engine as ce

    def boom(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(ce, "write_temp_exclusive", boom)
    out = env.approve(rid)
    assert out["result_status"] == "SAVE_FAILED" and out["error_code"] == "TEMP_WRITE_FAILED"
    assert not list(env.vault.rglob(".ko-tmp-*"))
    monkeypatch.undo()
    retry = env.engine.retry_save(rid, "retry-key")
    assert retry["result_status"] == "SAVED"
    assert env.engine.retry_save(rid, "retry-key")["replayed"]        # 재시도도 멱등


def test_no_overwrite_primitive_on_posix_and_windows_semantics(tmp_path):
    """commit_no_overwrite 는 대상이 있으면 어떤 경우에도 덮어쓰지 않는다."""
    from backend.services.create_engine import commit_no_overwrite
    tmp = tmp_path / "tmp.part"
    tgt = tmp_path / "target.md"
    tmp.write_text("new")
    tgt.write_text("old")
    with pytest.raises(FileExistsError):
        commit_no_overwrite(tmp, tgt)
    assert tgt.read_text() == "old" and tmp.exists()
    tgt.unlink()
    commit_no_overwrite(tmp, tgt)
    assert tgt.read_text() == "new" and not tmp.exists()
