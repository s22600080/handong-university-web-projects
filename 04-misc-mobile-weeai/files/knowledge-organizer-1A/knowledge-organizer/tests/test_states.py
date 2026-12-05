"""상태 전이 전수 검사, Job 상태 계산표, 상태가 전이 함수 밖에서 바뀌지 않는다는 정적 검사, 불변 테이블."""
import itertools
from pathlib import Path
import re
import sqlite3

import pytest

from backend.core import states
from backend.errors import InvalidState

ROOT = Path(__file__).resolve().parent.parent


def test_every_pair_matches_table(connected):
    """12x12 모든 (from,to) 쌍에 대해 허용 여부가 전이표와 정확히 일치한다."""
    env = connected
    rid = env.new_result()
    conn = env.conn()
    jid = conn.execute("SELECT job_id FROM analysis_results WHERE result_id = ?", (rid,)).fetchone()[0]
    for frm, to in itertools.product(states.RESULT_STATES, repeat=2):
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("UPDATE analysis_results SET status = ? WHERE result_id = ?", (frm, rid))   # 테스트용 강제 설정
        allowed = to in states.RESULT_TRANSITIONS[frm]
        try:
            states.transition_result(conn, rid, to, "test")
            ok = True
        except InvalidState:
            ok = False
        conn.execute("ROLLBACK")
        assert ok == allowed, f"{frm} -> {to}: 허용={allowed}, 실제={ok}"
    conn.close()


def test_terminal_states_have_no_exit():
    assert states.RESULT_TRANSITIONS[states.SAVED] == frozenset()
    assert states.RESULT_TRANSITIONS[states.REJECTED] == frozenset()
    for j in (states.J_COMPLETED, states.J_SAVE_FAILED, states.J_ABORTED):
        assert states.JOURNAL_TRANSITIONS[j] == frozenset()


def test_every_state_is_reachable_from_generated():
    seen, stack = {states.GENERATED}, [states.GENERATED]
    while stack:
        for nxt in states.RESULT_TRANSITIONS[stack.pop()]:
            if nxt not in seen:
                seen.add(nxt)
                stack.append(nxt)
    assert seen == set(states.RESULT_STATES)


def test_edited_stays_edited_when_validation_fails_T06_fix(connected):
    """사용자 리비전이 검증에 실패하면 NEEDS_REANALYSIS 가 아니라 EDITED 로 남는다."""
    env = connected
    rid = env.new_result()
    cur = env.results.get(rid)["current_revision"]
    out = env.results.create_revision(rid, cur["revision_id"], "A/x.txt", cur["markdown_content"])    # .md 아님
    assert out["status"] == states.EDITED and out["validation_status"] == "FAILED"


@pytest.mark.parametrize("results,base,expected", [
    ([], "UPLOADED", "UPLOADED"),
    ([], "ANALYZING", "ANALYZING"),
    ([], "FAILED", "FAILED"),
    ([], "CANCELLED", "CANCELLED"),
    (["REVIEW_REQUIRED"], "ANALYZING", "AWAITING_APPROVAL"),
    (["GENERATED"], "ANALYZING", "AWAITING_APPROVAL"),
    (["EDITED"], "ANALYZING", "AWAITING_APPROVAL"),
    (["APPROVED"], "ANALYZING", "AWAITING_APPROVAL"),
    (["SAVING"], "ANALYZING", "SAVING"),
    (["SAVING", "CONFLICT"], "ANALYZING", "SAVING"),
    (["CONFLICT"], "ANALYZING", "NEEDS_ATTENTION"),
    (["SAVE_FAILED", "REVIEW_REQUIRED"], "ANALYZING", "NEEDS_ATTENTION"),
    (["NEEDS_RECOVERY"], "ANALYZING", "NEEDS_ATTENTION"),
    (["NEEDS_REANALYSIS", "SAVED"], "ANALYZING", "NEEDS_ATTENTION"),
    (["DEFERRED"], "ANALYZING", "ON_HOLD"),
    (["DEFERRED", "SAVED", "REJECTED"], "ANALYZING", "ON_HOLD"),
    (["DEFERRED", "REVIEW_REQUIRED"], "ANALYZING", "AWAITING_APPROVAL"),
    (["SAVED"], "ANALYZING", "COMPLETED"),
    (["REJECTED"], "ANALYZING", "COMPLETED"),
    (["SAVED", "REJECTED"], "ANALYZING", "COMPLETED"),
])
def test_job_status_table(results, base, expected):
    assert states.compute_job_status(base, results) == expected


def test_status_updates_only_inside_states_module():
    """analysis_results / operation_journal / jobs 의 status 컬럼은 states.py 밖에서 UPDATE 하지 않는다."""
    pat = re.compile(r'UPDATE\s+(analysis_results|operation_journal|jobs)\s+SET\s+[^"]*?(?<![\w])status\s*=', re.S)
    offenders = []
    for py in (ROOT / "backend").rglob("*.py"):
        if py.name == "states.py":
            continue
        if pat.search(py.read_text(encoding="utf-8")):
            offenders.append(py.relative_to(ROOT).as_posix())
    assert offenders == [], f"상태를 직접 바꾸는 코드: {offenders}"


def test_revisions_and_approvals_are_immutable(connected):
    env = connected
    rid = env.new_result()
    env.results.reject(rid, "테스트")
    conn = env.conn()
    for sql in ("UPDATE result_revisions SET markdown_content = 'x'", "DELETE FROM result_revisions",
                "UPDATE approval_records SET action = 'APPROVE'", "DELETE FROM approval_records"):
        with pytest.raises(sqlite3.DatabaseError, match="immutable"):
            conn.execute(sql)
    conn.close()


def test_status_history_records_transitions(connected):
    env = connected
    rid = env.new_result()
    env.results.reject(rid)
    conn = env.conn()
    seq = [r["to_status"] for r in conn.execute(
        "SELECT to_status FROM status_history WHERE entity_type='result' AND entity_id=? ORDER BY history_id", (rid,))]
    assert seq == ["GENERATED", "REVIEW_REQUIRED", "REJECTED"]
    conn.close()
