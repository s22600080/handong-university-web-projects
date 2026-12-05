"""상태 전이의 단일 진입점.

analysis_results.status / operation_journal.status / jobs.status 는 이 모듈의 함수로만 바꾼다.
(tests/test_states.py 가 소스 전체를 검사해 다른 곳의 직접 UPDATE 를 막는다.)

전이표는 설계서 v1.4 §3.3 을 기준으로 하며, 설계서에 없는 전이는 DELTA 로 표시하고
docs/DESIGN_DELTA.md 에 이유를 적는다.
"""
from __future__ import annotations

import sqlite3
from typing import Iterable

from backend.core.clock import utc_now
from backend.errors import InvalidState, NotFound

# ---------------------------------------------------------------- Result
GENERATED = "GENERATED"
EDITED = "EDITED"
REVIEW_REQUIRED = "REVIEW_REQUIRED"
APPROVED = "APPROVED"
SAVING = "SAVING"
SAVED = "SAVED"
REJECTED = "REJECTED"
DEFERRED = "DEFERRED"
CONFLICT = "CONFLICT"
SAVE_FAILED = "SAVE_FAILED"
NEEDS_REANALYSIS = "NEEDS_REANALYSIS"
NEEDS_RECOVERY = "NEEDS_RECOVERY"

RESULT_STATES = (
    GENERATED, EDITED, REVIEW_REQUIRED, APPROVED, SAVING, SAVED, REJECTED,
    DEFERRED, CONFLICT, SAVE_FAILED, NEEDS_REANALYSIS, NEEDS_RECOVERY,
)

RESULT_TRANSITIONS: dict[str, frozenset[str]] = {
    GENERATED: frozenset({REVIEW_REQUIRED, EDITED, NEEDS_REANALYSIS,
                          REJECTED}),                                   # DELTA: REJECTED
    EDITED: frozenset({REVIEW_REQUIRED, NEEDS_REANALYSIS,
                       EDITED,                                          # DELTA: 검증 실패 편집 반복
                       REJECTED}),                                      # DELTA: REJECTED
    REVIEW_REQUIRED: frozenset({APPROVED, REJECTED, DEFERRED,
                                EDITED,                                 # DELTA: 편집은 EDITED 를 거친다
                                NEEDS_REANALYSIS}),                     # DELTA: 검토 중 재분석 요청
    APPROVED: frozenset({SAVING, CONFLICT}),
    SAVING: frozenset({SAVED, SAVE_FAILED, NEEDS_RECOVERY,
                       CONFLICT}),                                      # DELTA: 커밋 시점 경로 점유
    SAVED: frozenset(),
    REJECTED: frozenset(),
    DEFERRED: frozenset({REVIEW_REQUIRED,
                         EDITED,                                        # DELTA: 재개 시 검증 실패
                         REJECTED}),                                    # DELTA: 보류 중 거절
    CONFLICT: frozenset({EDITED, NEEDS_REANALYSIS,
                         REJECTED}),                                    # DELTA: REJECTED
    SAVE_FAILED: frozenset({SAVING, NEEDS_RECOVERY,
                            EDITED, REJECTED}),                         # DELTA: EDITED, REJECTED
    NEEDS_REANALYSIS: frozenset({GENERATED,
                                 REJECTED}),                            # DELTA: REJECTED
    NEEDS_RECOVERY: frozenset({SAVED, REJECTED,
                               SAVE_FAILED}),                           # DELTA: SAVE_FAILED
}

TERMINAL_RESULT_STATES = frozenset({SAVED, REJECTED})
EDITABLE_RESULT_STATES = frozenset({GENERATED, EDITED, REVIEW_REQUIRED, CONFLICT, SAVE_FAILED})

# ---------------------------------------------------------------- Journal
J_PREPARED = "PREPARED"
J_TEMP_WRITTEN = "TEMP_WRITTEN"
J_TARGET_VALIDATED = "TARGET_VALIDATED"
J_FILE_COMMITTED = "FILE_COMMITTED"
J_DB_COMMITTED = "DB_COMMITTED"
J_COMPLETED = "COMPLETED"
J_SAVE_FAILED = "SAVE_FAILED"
J_NEEDS_RECOVERY = "NEEDS_RECOVERY"
J_ABORTED = "ABORTED"

JOURNAL_STATES = (J_PREPARED, J_TEMP_WRITTEN, J_TARGET_VALIDATED, J_FILE_COMMITTED, J_DB_COMMITTED,
                  J_COMPLETED, J_SAVE_FAILED, J_NEEDS_RECOVERY, J_ABORTED)
ACTIVE_JOURNAL_STATES = frozenset({J_PREPARED, J_TEMP_WRITTEN, J_TARGET_VALIDATED,
                                   J_FILE_COMMITTED, J_DB_COMMITTED, J_NEEDS_RECOVERY})

JOURNAL_TRANSITIONS: dict[str, frozenset[str]] = {
    J_PREPARED: frozenset({J_TEMP_WRITTEN, J_TARGET_VALIDATED, J_SAVE_FAILED, J_ABORTED, J_NEEDS_RECOVERY, J_FILE_COMMITTED}),
    J_TEMP_WRITTEN: frozenset({J_TARGET_VALIDATED, J_SAVE_FAILED, J_ABORTED, J_NEEDS_RECOVERY, J_FILE_COMMITTED}),
    J_TARGET_VALIDATED: frozenset({J_FILE_COMMITTED, J_SAVE_FAILED, J_ABORTED, J_NEEDS_RECOVERY}),
    J_FILE_COMMITTED: frozenset({J_DB_COMMITTED, J_COMPLETED, J_NEEDS_RECOVERY}),
    J_DB_COMMITTED: frozenset({J_COMPLETED, J_NEEDS_RECOVERY}),
    J_NEEDS_RECOVERY: frozenset({J_COMPLETED, J_SAVE_FAILED, J_ABORTED}),
    J_COMPLETED: frozenset(),
    J_SAVE_FAILED: frozenset(),
    J_ABORTED: frozenset(),
}

# ---------------------------------------------------------------- Job
JOB_UPLOADED = "UPLOADED"
JOB_ANALYZING = "ANALYZING"
JOB_FAILED = "FAILED"
JOB_CANCELLED = "CANCELLED"
JOB_AWAITING_APPROVAL = "AWAITING_APPROVAL"
JOB_SAVING = "SAVING"
JOB_NEEDS_ATTENTION = "NEEDS_ATTENTION"
JOB_ON_HOLD = "ON_HOLD"
JOB_COMPLETED = "COMPLETED"

_JOB_BASE_STATES = {JOB_UPLOADED, JOB_ANALYZING, JOB_FAILED, JOB_CANCELLED}
_ATTENTION = {CONFLICT, SAVE_FAILED, NEEDS_RECOVERY, NEEDS_REANALYSIS}
_PENDING_DECISION = {GENERATED, EDITED, REVIEW_REQUIRED, APPROVED}


def compute_job_status(base_status: str, result_statuses: Iterable[str]) -> str:
    """Job 상태 계산표 (결과가 하나라도 있으면 결과 상태 집합으로 결정, 위에서부터 첫 일치).

    | 우선 | 조건                                         | Job 상태          |
    |------|----------------------------------------------|-------------------|
    | 0    | 결과 없음                                    | 기존 기본 상태    |
    | 1    | SAVING 이 하나라도 있음                       | SAVING            |
    | 2    | CONFLICT/SAVE_FAILED/NEEDS_RECOVERY/         | NEEDS_ATTENTION   |
    |      | NEEDS_REANALYSIS 가 하나라도 있음             |                   |
    | 3    | GENERATED/EDITED/REVIEW_REQUIRED/APPROVED    | AWAITING_APPROVAL |
    | 4    | DEFERRED 가 하나라도 있음 (나머지는 종료 상태) | ON_HOLD           |
    | 5    | 전부 SAVED 또는 REJECTED                      | COMPLETED         |
    """
    states = set(result_statuses)
    if not states:
        return base_status
    if SAVING in states:
        return JOB_SAVING
    if states & _ATTENTION:
        return JOB_NEEDS_ATTENTION
    if states & _PENDING_DECISION:
        return JOB_AWAITING_APPROVAL
    if DEFERRED in states:
        return JOB_ON_HOLD
    return JOB_COMPLETED


# ---------------------------------------------------------------- 전이 함수
def _record(conn: sqlite3.Connection, entity_type: str, entity_id: str, old: str | None, new: str, reason: str | None) -> None:
    conn.execute(
        "INSERT INTO status_history(entity_type, entity_id, from_status, to_status, reason, created_at) VALUES (?,?,?,?,?,?)",
        (entity_type, entity_id, old, new, reason, utc_now()),
    )


def transition_result(conn: sqlite3.Connection, result_id: str, to_status: str, reason: str = "") -> str:
    """결과 상태를 전이표에 따라 바꾼다. 허용되지 않으면 InvalidState(409). 호출자의 트랜잭션 안에서 실행해야 한다."""
    row = conn.execute("SELECT status, job_id FROM analysis_results WHERE result_id = ?", (result_id,)).fetchone()
    if not row:
        raise NotFound("결과를 찾을 수 없습니다.")
    old = row["status"]
    if to_status not in RESULT_TRANSITIONS.get(old, frozenset()):
        raise InvalidState(f"허용되지 않는 상태 전이입니다: {old} → {to_status}", code="INVALID_TRANSITION")
    conn.execute("UPDATE analysis_results SET status = ?, updated_at = ? WHERE result_id = ?", (to_status, utc_now(), result_id))
    _record(conn, "result", result_id, old, to_status, reason)
    recompute_job_status(conn, row["job_id"])
    return old


def create_result_state(conn: sqlite3.Connection, result_id: str, reason: str = "AI 초안 생성") -> None:
    """새 결과의 최초 상태(GENERATED) 기록. 최초 삽입은 INSERT 로 하고 이력만 남긴다."""
    _record(conn, "result", result_id, None, GENERATED, reason)


def transition_journal(conn: sqlite3.Connection, operation_id: str, to_status: str,
                       error_code: str | None = None, error_message: str | None = None,
                       actual_hash: str | None = None) -> str:
    row = conn.execute("SELECT status FROM operation_journal WHERE operation_id = ?", (operation_id,)).fetchone()
    if not row:
        raise NotFound("저널을 찾을 수 없습니다.")
    old = row["status"]
    if to_status not in JOURNAL_TRANSITIONS.get(old, frozenset()):
        raise InvalidState(f"허용되지 않는 저널 전이입니다: {old} → {to_status}", code="INVALID_JOURNAL_TRANSITION")
    conn.execute(
        """UPDATE operation_journal
           SET status = ?, updated_at = ?,
               error_code = COALESCE(?, error_code),
               error_message = COALESCE(?, error_message),
               actual_file_hash = COALESCE(?, actual_file_hash)
           WHERE operation_id = ?""",
        (to_status, utc_now(), error_code, error_message, actual_hash, operation_id),
    )
    _record(conn, "journal", operation_id, old, to_status, error_code)
    return old


def set_job_base_status(conn: sqlite3.Connection, job_id: str, status: str,
                        stage: str | None = None, progress: int | None = None,
                        error_code: str | None = None, error_message: str | None = None) -> None:
    if status not in _JOB_BASE_STATES:
        raise ValueError(f"Job 기본 상태가 아닙니다: {status}")
    row = conn.execute("SELECT status FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
    if not row:
        raise NotFound("작업을 찾을 수 없습니다.")
    now = utc_now()
    conn.execute(
        """UPDATE jobs SET status = ?, current_stage = COALESCE(?, current_stage), progress = COALESCE(?, progress),
                  error_code = ?, error_message = ?, updated_at = ? WHERE job_id = ?""",
        (status, stage, progress, error_code, error_message, now, job_id),
    )
    if row["status"] != status:
        _record(conn, "job", job_id, row["status"], status, error_code)


def recompute_job_status(conn: sqlite3.Connection, job_id: str) -> str:
    job = conn.execute("SELECT status FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
    if not job:
        raise NotFound("작업을 찾을 수 없습니다.")
    base = job["status"] if job["status"] in _JOB_BASE_STATES else JOB_ANALYZING
    statuses = [r["status"] for r in conn.execute("SELECT status FROM analysis_results WHERE job_id = ?", (job_id,))]
    new = compute_job_status(base, statuses)
    if new != job["status"]:
        now = utc_now()
        done = now if new == JOB_COMPLETED else None
        conn.execute(
            "UPDATE jobs SET status = ?, updated_at = ?, completed_at = COALESCE(?, completed_at), "
            "progress = CASE WHEN ? IN ('AWAITING_APPROVAL','SAVING','NEEDS_ATTENTION','ON_HOLD','COMPLETED') THEN 100 ELSE progress END "
            "WHERE job_id = ?",
            (new, now, done, new, job_id),
        )
        _record(conn, "job", job_id, job["status"], new, "결과 상태 집합으로 재계산")
    return new


def record_job_error(conn: sqlite3.Connection, job_id: str, error_code: str | None, error_message: str | None) -> None:
    """Job 의 오류 정보만 기록한다(상태는 바꾸지 않는다)."""
    conn.execute("UPDATE jobs SET error_code = ?, error_message = ?, updated_at = ? WHERE job_id = ?",
                 (error_code, error_message, utc_now(), job_id))


def record_job_stage(conn: sqlite3.Connection, job_id: str, stage: str, progress: int) -> None:
    """단계가 실제로 끝났을 때만 호출한다(진행률을 미리 올리지 않는다)."""
    conn.execute("UPDATE jobs SET current_stage = ?, progress = ?, updated_at = ? WHERE job_id = ?",
                 (stage, progress, utc_now(), job_id))
