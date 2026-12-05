"""승인 → 저장 흐름. 핵심 보장(무덮어쓰기, 승인 전 무쓰기, 보호 폴더, 새 폴더 금지, 멱등성, 동시성)을 검증한다."""
import threading

import pytest

from backend.core.hashing import sha256_file
from backend.errors import AppError, Conflict, InvalidState
from tests.conftest import snapshot


def test_nothing_is_written_before_approval(connected):
    before = snapshot(connected.vault)
    rid = connected.new_result()
    cur = connected.results.get(rid)["current_revision"]
    connected.results.create_revision(rid, cur["revision_id"], cur["proposed_path"], cur["markdown_content"] + "\n추가 줄\n")
    connected.results.defer(rid)
    connected.results.resume(rid)
    assert snapshot(connected.vault) == before            # 초안·편집·보류·재개 어느 단계에서도 Vault 는 그대로


def test_approve_creates_file_with_exact_hash_and_indexes(connected):
    rid = connected.new_result()
    r = connected.results.get(rid)
    out = connected.approve(rid)
    assert out["operation_status"] == "COMPLETED" and out["result_status"] == "SAVED"
    f = connected.vault / r["target_path"]
    assert f.is_file() and sha256_file(f) == r["current_revision"]["content_hash"] == out["actual_file_hash"]
    assert f.read_text(encoding="utf-8") == r["current_revision"]["markdown_content"]
    assert not list(connected.vault.rglob(".ko-tmp-*")), "임시 파일이 남았다"
    conn = connected.conn()
    doc = conn.execute("SELECT * FROM documents WHERE path = ?", (r["target_path"],)).fetchone()
    job = conn.execute("SELECT status FROM jobs WHERE job_id = ?", (r["job_id"],)).fetchone()
    assert doc and doc["status"] == "ACTIVE" and doc["content_hash"] == out["actual_file_hash"]
    assert job["status"] == "COMPLETED"
    conn.close()


def test_existing_files_are_never_modified(connected):
    before = snapshot(connected.vault)
    rid = connected.new_result()
    connected.approve(rid)
    after = snapshot(connected.vault)
    new = set(after) - set(before)
    assert len(new) == 1
    assert {k: v for k, v in after.items() if k in before} == before


def test_existing_target_is_conflict_and_untouched(connected):
    rid = connected.new_result()
    target = connected.results.get(rid)["target_path"]
    foreign = connected.vault / target
    foreign.parent.mkdir(parents=True, exist_ok=True)
    foreign.write_text("사용자가 직접 만든 파일", encoding="utf-8")
    before = snapshot(connected.vault)
    with pytest.raises(Conflict) as e:
        connected.approve(rid)
    assert e.value.code == "PATH_CONFLICT"
    assert snapshot(connected.vault) == before and foreign.read_text(encoding="utf-8") == "사용자가 직접 만든 파일"
    assert connected.results.get(rid)["status"] == "CONFLICT"
    # CONFLICT → 새 경로 리비전 → 재검증 → 재승인
    cur = connected.results.get(rid)["current_revision"]
    rev = connected.results.create_revision(rid, cur["revision_id"], "Inbox/새이름.md", cur["markdown_content"])
    assert rev["status"] == "REVIEW_REQUIRED"
    out = connected.engine.approve(rid, rev["revision_id"], "Inbox/새이름.md", rev["content_hash"], "k2")
    assert out["result_status"] == "SAVED" and (connected.vault / "Inbox/새이름.md").is_file()


def test_case_insensitive_collision_is_conflict(connected):
    rid = connected.new_result(title_hint="Case Test")
    cur = connected.results.get(rid)["current_revision"]
    (connected.vault / "Inbox" / "CASE TEST.md").write_text("x", encoding="utf-8")
    rev = connected.results.create_revision(rid, cur["revision_id"], "Inbox/case test.md", cur["markdown_content"])
    with pytest.raises(Conflict):
        connected.engine.approve(rid, rev["revision_id"], "Inbox/case test.md", rev["content_hash"], "kc")


def test_missing_parent_folder_is_rejected_no_folder_created(connected):
    rid = connected.new_result()
    cur = connected.results.get(rid)["current_revision"]
    rev = connected.results.create_revision(rid, cur["revision_id"], "없는폴더/노트.md", cur["markdown_content"])
    before = snapshot(connected.vault)
    with pytest.raises(AppError) as e:
        connected.engine.approve(rid, rev["revision_id"], "없는폴더/노트.md", rev["content_hash"], "k")
    assert e.value.code == "PARENT_FOLDER_MISSING"
    assert not (connected.vault / "없는폴더").exists() and snapshot(connected.vault) == before


@pytest.mark.parametrize("path", ["Digital Self/노트.md", "digital self/하위/노트.md"])
def test_cannot_save_into_digital_self(connected, path):
    (connected.vault / "Digital Self" / "하위").mkdir(parents=True)
    rid = connected.new_result()
    cur = connected.results.get(rid)["current_revision"]
    rev = connected.results.create_revision(rid, cur["revision_id"], path, cur["markdown_content"])
    assert rev["validation_status"] == "FAILED" and any("PATH_PROTECTED" in e for e in rev["validation_errors"])
    with pytest.raises(AppError):
        connected.engine.approve(rid, rev["revision_id"], path, rev["content_hash"], "k")      # 검증 실패 리비전은 승인 불가
    assert not list((connected.vault / "Digital Self").rglob("*.md"))


def test_cannot_save_into_renamed_digital_self_by_structure(connected):
    ds = connected.vault / "자아모델"
    (ds / "0-원본데이터-Raw-Data").mkdir(parents=True)
    (ds / "2-개인모델-Personal-Model").mkdir()
    rid = connected.new_result()
    cur = connected.results.get(rid)["current_revision"]
    rev = connected.results.create_revision(rid, cur["revision_id"], "자아모델/노트.md", cur["markdown_content"])
    assert rev["status"] == "REVIEW_REQUIRED"          # 이름 규칙만으로는 통과하지만
    with pytest.raises(AppError) as e:                 # 구조 표식 검사가 승인 단계에서 막는다
        connected.engine.approve(rid, rev["revision_id"], "자아모델/노트.md", rev["content_hash"], "k")
    assert e.value.code == "PATH_PROTECTED"
    assert not (ds / "노트.md").exists()


def test_approve_rejects_failed_validation_stale_revision_and_wrong_hash(connected):
    rid = connected.new_result()
    cur = connected.results.get(rid)["current_revision"]
    with pytest.raises(Conflict) as e:
        connected.engine.approve(rid, cur["revision_id"], cur["proposed_path"], "0" * 64, "k1")
    assert e.value.code == "HASH_MISMATCH"
    with pytest.raises(Conflict) as e:
        connected.engine.approve(rid, "not-current", cur["proposed_path"], cur["content_hash"], "k2")
    assert e.value.code == "REVISION_MISMATCH"
    with pytest.raises(Conflict) as e:
        connected.engine.approve(rid, cur["revision_id"], "Inbox/다른경로.md", cur["content_hash"], "k3")
    assert e.value.code == "PATH_CHANGED"
    with pytest.raises(AppError) as e:
        connected.engine.approve(rid, cur["revision_id"], cur["proposed_path"], cur["content_hash"], None)
    assert e.value.code == "MISSING_IDEMPOTENCY_KEY"
    bad = connected.results.create_revision(rid, cur["revision_id"], "Inbox/x.md", "frontmatter 없는 본문")
    assert bad["status"] == "EDITED"
    with pytest.raises(InvalidState):
        connected.engine.approve(rid, bad["revision_id"], "Inbox/x.md", bad["content_hash"], "k4")


def test_idempotent_replay_does_not_write_twice(connected):
    rid = connected.new_result()
    first = connected.approve(rid, "same-key")
    snap = snapshot(connected.vault)
    again = connected.approve(rid, "same-key")
    assert again["replayed"] and again["operation_id"] == first["operation_id"]
    assert snapshot(connected.vault) == snap
    conn = connected.conn()
    assert conn.execute("SELECT COUNT(*) FROM operation_journal").fetchone()[0] == 1
    conn.close()


def test_idempotency_key_reuse_with_different_request_is_rejected(connected):
    r1 = connected.new_result("첫째 글\n\n내용 하나이다.\n")
    r2 = connected.new_result("둘째 글\n\n내용 둘이다.\n")
    connected.approve(r1, "dup")
    with pytest.raises(Conflict) as e:
        connected.approve(r2, "dup")
    assert e.value.code == "IDEMPOTENCY_KEY_REUSED"


def test_double_approve_with_new_key_is_invalid_state(connected):
    rid = connected.new_result()
    connected.approve(rid, "a")
    with pytest.raises(InvalidState):
        connected.approve(rid, "b")


def test_reject_and_defer_resume_flow_records_decisions(connected):
    r1 = connected.new_result("글 하나\n\n내용 하나이다.\n")
    r2 = connected.new_result("글 둘\n\n내용 둘이다.\n")
    connected.results.reject(r1, "필요 없음")
    connected.results.defer(r2)
    assert connected.results.get(r2)["status"] == "DEFERRED"
    with pytest.raises(InvalidState):
        connected.approve(r2, "x")                      # 보류 중에는 승인 불가
    assert connected.results.resume(r2)["status"] == "REVIEW_REQUIRED"
    acts = [(a["action"], a["note"]) for a in connected.results.history()["approvals"]]
    assert ("REJECT", "필요 없음") in acts and any(a == "DEFER" for a, _ in acts)
    assert not list(connected.vault.rglob("글 하나*")) and not list(connected.vault.rglob("글 둘*"))


def test_rejected_result_cannot_be_approved_or_edited(connected):
    rid = connected.new_result()
    connected.results.reject(rid)
    cur = connected.results.get(rid)["current_revision"]
    with pytest.raises(InvalidState):
        connected.approve(rid, "k")
    with pytest.raises(InvalidState):
        connected.results.create_revision(rid, cur["revision_id"], cur["proposed_path"], cur["markdown_content"] + "x")


def test_edit_requires_latest_base_revision(connected):
    rid = connected.new_result()
    cur = connected.results.get(rid)["current_revision"]
    connected.results.create_revision(rid, cur["revision_id"], cur["proposed_path"], cur["markdown_content"] + "\n수정1\n")
    with pytest.raises(Conflict) as e:
        connected.results.create_revision(rid, cur["revision_id"], cur["proposed_path"], cur["markdown_content"] + "\n수정2\n")
    assert e.value.code == "REVISION_CONFLICT"
    with pytest.raises(AppError) as e2:
        latest = connected.results.get(rid)["current_revision"]
        connected.results.create_revision(rid, latest["revision_id"], latest["proposed_path"], latest["markdown_content"])
    assert e2.value.code == "NO_CHANGE"


def test_concurrent_approvals_of_same_target_write_exactly_one_file(connected):
    r1 = connected.new_result("동시성 글 하나\n\n첫 번째 내용이다.\n", title_hint="동시")
    r2 = connected.new_result("동시성 글 둘\n\n두 번째 내용이다.\n", title_hint="동시")
    revs = {}
    for rid in (r1, r2):
        cur = connected.results.get(rid)["current_revision"]
        revs[rid] = connected.results.create_revision(rid, cur["revision_id"], "Inbox/동시.md", cur["markdown_content"])
    outcomes, barrier = {}, threading.Barrier(2)

    def go(rid, key):
        barrier.wait()
        try:
            out = connected.engine.approve(rid, revs[rid]["revision_id"], "Inbox/동시.md", revs[rid]["content_hash"], key)
            outcomes[rid] = out["result_status"]
        except Conflict as exc:
            outcomes[rid] = exc.code

    ts = [threading.Thread(target=go, args=(r1, "t1")), threading.Thread(target=go, args=(r2, "t2"))]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(outcomes.values()) == ["PATH_CONFLICT", "SAVED"], outcomes
    winner = r1 if outcomes[r1] == "SAVED" else r2
    assert sha256_file(connected.vault / "Inbox/동시.md") == revs[winner]["content_hash"]
    assert not list(connected.vault.rglob(".ko-tmp-*"))


def test_reanalyze_creates_new_ai_revision(connected):
    rid = connected.new_result()
    out = connected.jobs.reanalyze(rid, "다른 제목", None)
    assert out["status"] == "NEEDS_REANALYSIS"
    connected.jobs.run_job(out["job_id"], rid)
    r = connected.results.get(rid)
    assert r["status"] == "REVIEW_REQUIRED" and r["current_revision"]["revision_no"] == 2 and "다른 제목" in r["target_path"]
    assert [x["author_type"] for x in r["revisions"]] == ["AI", "AI"]


def test_job_cancel_before_run_creates_no_result(connected):
    src = connected.sources.register_text(connected.vault_id, "PASTE", None, "취소할 작업\n\n내용이다.\n")
    job = connected.jobs.create_job(src["source_id"], None, None)
    connected.jobs.cancel(job["job_id"])
    connected.jobs.run_job(job["job_id"])
    assert connected.results.list_for_job(job["job_id"]) == []
    assert connected.jobs.get_job(job["job_id"])["status"] == "CANCELLED"


def test_interrupted_jobs_are_marked_failed_and_retryable(connected):
    src = connected.sources.register_text(connected.vault_id, "PASTE", None, "중단된 작업\n\n내용이다.\n")
    job = connected.jobs.create_job(src["source_id"], None, None)
    assert connected.jobs.mark_interrupted() == 1
    j = connected.jobs.get_job(job["job_id"])
    assert j["status"] == "FAILED" and j["error_code"] == "INTERRUPTED"
    connected.jobs.retry(job["job_id"])
    connected.jobs.run_job(job["job_id"])
    assert len(connected.results.list_for_job(job["job_id"])) == 1


def test_server_revalidates_at_approval_even_when_stored_status_says_ok(connected):
    """저장된 상태가 REVIEW_REQUIRED 여도 승인 시점에 서버가 검증을 다시 실행한다.
    (보호 폴더 설정이 리비전 저장 이후에 바뀐 경우를 재현: 이전에는 통과했던 경로가 지금은 금지)"""
    import dataclasses
    from backend.services.create_engine import CreateEngine
    rid = connected.new_result()
    cur = connected.results.get(rid)["current_revision"]
    rev = connected.results.create_revision(rid, cur["revision_id"], "Inbox/나중에-보호됨.md", cur["markdown_content"])
    assert rev["status"] == "REVIEW_REQUIRED"
    stricter = dataclasses.replace(connected.config, protected_top_dirs=("Digital Self", "Inbox"))
    before = snapshot(connected.vault)
    with pytest.raises(AppError) as e:
        CreateEngine(stricter).approve(rid, rev["revision_id"], "Inbox/나중에-보호됨.md", rev["content_hash"], "k")
    assert e.value.code == "VALIDATION_FAILED" and "PATH_PROTECTED" in e.value.message
    assert snapshot(connected.vault) == before and connected.results.get(rid)["status"] == "REVIEW_REQUIRED"
