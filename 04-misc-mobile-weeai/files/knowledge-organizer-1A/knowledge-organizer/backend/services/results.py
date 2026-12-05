"""결과 조회, 사용자 리비전, 거절·보류·재개.

저장(CREATE) 승인은 create_engine.py 가 담당한다.
리비전과 승인 기록은 DB 트리거로 수정·삭제가 막혀 있다(불변).
"""
from __future__ import annotations

import json
import uuid

from backend.config import AppConfig
from backend.core import states
from backend.core.clock import utc_now
from backend.core.frontmatter import normalize_markdown
from backend.core.hashing import sha256_text
from backend.core.validator import validate_markdown_draft
from backend.db import database as db
from backend.errors import AppError, Conflict, InvalidState, NotFound


def _json(v, default):
    try:
        return json.loads(v) if v else default
    except ValueError:
        return default


class ResultService:
    def __init__(self, config: AppConfig):
        self.config = config
        self.db_path = config.db_path

    # ------------------------------------------------------------ 조회
    def get(self, result_id: str, include_content: bool = True) -> dict:
        with db.session(self.db_path) as conn:
            return self._get(conn, result_id, include_content)

    def _get(self, conn, result_id: str, include_content: bool = True) -> dict:
        r = conn.execute("SELECT * FROM analysis_results WHERE result_id = ?", (result_id,)).fetchone()
        if not r:
            raise NotFound("결과를 찾을 수 없습니다.")
        out = {k: r[k] for k in ("result_id", "job_id", "result_type", "status", "current_revision_id", "target_path",
                                 "validation_status", "created_at", "updated_at")}
        out["validation_errors"] = _json(r["validation_errors"], [])
        out["warnings"] = _json(r["warnings"], [])
        out["basis"] = _json(r["basis"], {})
        rev = conn.execute("SELECT * FROM result_revisions WHERE revision_id = ?", (r["current_revision_id"],)).fetchone() if r["current_revision_id"] else None
        if rev:
            cur = {k: rev[k] for k in ("revision_id", "revision_no", "author_type", "engine", "proposed_path", "content_hash", "created_at")}
            if include_content:
                cur["markdown_content"] = rev["markdown_content"]
            out["current_revision"] = cur
        out["revisions"] = [dict(x) for x in conn.execute(
            "SELECT revision_id, revision_no, author_type, engine, proposed_path, content_hash, created_at FROM result_revisions "
            "WHERE result_id = ? ORDER BY revision_no", (result_id,))]
        out["approvals"] = [dict(x) for x in conn.execute(
            "SELECT approval_id, revision_id, action, approved_path, approved_content_hash, note, created_at FROM approval_records "
            "WHERE result_id = ? ORDER BY created_at", (result_id,))]
        op = conn.execute("SELECT operation_id, status, error_code, error_message, target_path, created_at, updated_at FROM operation_journal "
                          "WHERE result_id = ? ORDER BY created_at DESC LIMIT 1", (result_id,)).fetchone()
        out["operation"] = dict(op) if op else None
        return out

    def get_revision(self, result_id: str, revision_id: str) -> dict:
        with db.session(self.db_path) as conn:
            rev = conn.execute("SELECT * FROM result_revisions WHERE revision_id = ? AND result_id = ?", (revision_id, result_id)).fetchone()
            if not rev:
                raise NotFound("리비전을 찾을 수 없습니다.", code="REVISION_NOT_FOUND")
            return {k: rev[k] for k in ("revision_id", "revision_no", "parent_revision_id", "author_type", "engine", "proposed_path",
                                        "markdown_content", "content_hash", "created_at")}

    def dashboard_stats(self) -> dict:
        from datetime import datetime, timezone
        local_midnight = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
        start = local_midnight.astimezone(timezone.utc).isoformat()
        with db.session(self.db_path) as conn:
            today = conn.execute("SELECT COUNT(*) FROM sources WHERE created_at >= ?", (start,)).fetchone()[0]
            recent = [dict(r) for r in conn.execute(
                "SELECT target_path, updated_at FROM operation_journal WHERE status = 'COMPLETED' ORDER BY updated_at DESC LIMIT 5")]
        return {"today_inputs": today, "recent_saved": recent}

    def list_for_job(self, job_id: str) -> list[dict]:
        with db.session(self.db_path) as conn:
            ids = [x["result_id"] for x in conn.execute("SELECT result_id FROM analysis_results WHERE job_id = ? ORDER BY created_at", (job_id,))]
            return [self._get(conn, i) for i in ids]

    def history(self, limit: int = 100) -> dict:
        limit = max(1, min(int(limit), 500))
        with db.session(self.db_path) as conn:
            approvals = [dict(x) for x in conn.execute(
                "SELECT a.approval_id, a.result_id, a.action, a.approved_path, a.approved_content_hash, a.note, a.created_at "
                "FROM approval_records a ORDER BY a.created_at DESC LIMIT ?", (limit,))]
            ops = [dict(x) for x in conn.execute(
                "SELECT operation_id, result_id, status, target_path, error_code, created_at, updated_at FROM operation_journal "
                "ORDER BY created_at DESC LIMIT ?", (limit,))]
            return {"approvals": approvals, "operations": ops}

    # ------------------------------------------------------------ 사용자 리비전
    def create_revision(self, result_id: str, base_revision_id: str, proposed_path: str, markdown_content: str) -> dict:
        content = normalize_markdown(markdown_content)
        now = utc_now()
        with db.session(self.db_path) as conn:
            with db.tx(conn):
                res = conn.execute("SELECT status, current_revision_id, basis FROM analysis_results WHERE result_id = ?", (result_id,)).fetchone()
                if not res:
                    raise NotFound("결과를 찾을 수 없습니다.")
                if res["status"] not in states.EDITABLE_RESULT_STATES:
                    raise InvalidState(f"{res['status']} 상태의 결과는 편집할 수 없습니다.", code="NOT_EDITABLE")
                if res["current_revision_id"] != base_revision_id:
                    raise Conflict("기준 리비전이 최신 상태와 다릅니다. 새로고침 후 다시 편집하세요.", code="REVISION_CONFLICT")
                cur = conn.execute("SELECT proposed_path, content_hash FROM result_revisions WHERE revision_id = ?", (base_revision_id,)).fetchone()
                new_hash = sha256_text(content)
                if cur and cur["content_hash"] == new_hash and cur["proposed_path"] == proposed_path.strip():
                    raise AppError("변경된 내용이 없습니다.", code="NO_CHANGE")
                basis = _json(res["basis"], {})
                similar = basis.get("similar") or []
                extra = ([f"SIMILAR_DOCS: 유사한 기존 문서 후보가 있습니다 ({', '.join(s['path'] for s in similar[:3])})."] if similar else [])
                outcome = validate_markdown_draft(proposed_path, content, protected_top_dirs=self.config.protected_top_dirs, extra_warnings=extra)
                rev_id = str(uuid.uuid4())
                no = conn.execute("SELECT COALESCE(MAX(revision_no), 0) + 1 FROM result_revisions WHERE result_id = ?", (result_id,)).fetchone()[0]
                stored_path = outcome.normalized_path if outcome.normalized_path else proposed_path
                conn.execute(
                    """INSERT INTO result_revisions(revision_id, result_id, revision_no, parent_revision_id, author_type, engine, proposed_path,
                                                    markdown_content, content_hash, created_at) VALUES (?,?,?,?, 'USER', 'user-edit', ?,?,?,?)""",
                    (rev_id, result_id, no, base_revision_id, stored_path, content, new_hash, now))
                conn.execute(
                    """UPDATE analysis_results SET current_revision_id = ?, target_path = ?, validation_status = ?, validation_errors = ?,
                              warnings = ?, updated_at = ? WHERE result_id = ?""",
                    (rev_id, stored_path, outcome.status, json.dumps(outcome.errors, ensure_ascii=False),
                     json.dumps(outcome.warnings, ensure_ascii=False), now, result_id))
                states.transition_result(conn, result_id, states.EDITED, f"사용자 리비전 v{no}")
                if outcome.passed:
                    states.transition_result(conn, result_id, states.REVIEW_REQUIRED, "리비전 검증 통과")
                status = conn.execute("SELECT status FROM analysis_results WHERE result_id = ?", (result_id,)).fetchone()["status"]
        return {"result_id": result_id, "revision_id": rev_id, "revision_no": no, "proposed_path": stored_path, "content_hash": new_hash,
                "status": status, "validation_status": outcome.status, "validation_errors": outcome.errors, "warnings": outcome.warnings}

    # ------------------------------------------------------------ 결정
    def _record_decision(self, conn, result_id: str, action: str, note: str | None) -> None:
        r = conn.execute("SELECT current_revision_id FROM analysis_results WHERE result_id = ?", (result_id,)).fetchone()
        rev = conn.execute("SELECT proposed_path, content_hash FROM result_revisions WHERE revision_id = ?", (r["current_revision_id"],)).fetchone()
        conn.execute(
            """INSERT INTO approval_records(approval_id, result_id, revision_id, action, approved_path, approved_content_hash, note, created_at)
               VALUES (?,?,?,?,?,?,?,?)""",
            (str(uuid.uuid4()), result_id, r["current_revision_id"], action, rev["proposed_path"] if rev else None,
             rev["content_hash"] if rev else None, (note or "")[:500] or None, utc_now()))

    def reject(self, result_id: str, note: str | None = None) -> dict:
        with db.session(self.db_path) as conn:
            with db.tx(conn):
                states.transition_result(conn, result_id, states.REJECTED, "사용자 거절")
                self._record_decision(conn, result_id, "REJECT", note)
        return {"result_id": result_id, "status": states.REJECTED}

    def defer(self, result_id: str, note: str | None = None) -> dict:
        with db.session(self.db_path) as conn:
            with db.tx(conn):
                states.transition_result(conn, result_id, states.DEFERRED, "사용자 보류")
                self._record_decision(conn, result_id, "DEFER", note)
        return {"result_id": result_id, "status": states.DEFERRED}

    def resume(self, result_id: str) -> dict:
        """보류 해제. 현재 리비전을 다시 검증해 통과하면 REVIEW_REQUIRED, 아니면 EDITED."""
        with db.session(self.db_path) as conn:
            with db.tx(conn):
                res = conn.execute("SELECT status, current_revision_id FROM analysis_results WHERE result_id = ?", (result_id,)).fetchone()
                if not res:
                    raise NotFound("결과를 찾을 수 없습니다.")
                if res["status"] != states.DEFERRED:
                    raise InvalidState("보류 중인 결과만 재개할 수 있습니다.", code="INVALID_STATE")
                rev = conn.execute("SELECT proposed_path, markdown_content FROM result_revisions WHERE revision_id = ?", (res["current_revision_id"],)).fetchone()
                outcome = validate_markdown_draft(rev["proposed_path"], rev["markdown_content"], protected_top_dirs=self.config.protected_top_dirs)
                conn.execute("UPDATE analysis_results SET validation_status = ?, validation_errors = ?, updated_at = ? WHERE result_id = ?",
                             (outcome.status, json.dumps(outcome.errors, ensure_ascii=False), utc_now(), result_id))
                target = states.REVIEW_REQUIRED if outcome.passed else states.EDITED
                states.transition_result(conn, result_id, target, "보류 해제")
        return {"result_id": result_id, "status": target, "validation_status": outcome.status}
