"""미완료 CREATE 저널의 진단과 복구.

원칙: 디스크의 실제 상태를 관찰해서 판단하고, 대상 파일은 어떤 경우에도 덮어쓰거나 지우지 않는다.
복구는 사용자가 버튼을 눌렀을 때만 실행한다(서버 시작 시 자동 실행하지 않는다).
"""
from __future__ import annotations

import os
from pathlib import Path
import uuid

from backend.config import AppConfig
from backend.core import states
from backend.core.clock import utc_now
from backend.core.hashing import sha256_file
from backend.core.paths import PathValidationError, resolve_inside_vault, resolve_temp_inside_vault
from backend.db import database as db
from backend.errors import AppError, InvalidState, NotFound
from backend.services.create_engine import CreateEngine


class RecoveryService:
    def __init__(self, config: AppConfig, engine: CreateEngine):
        self.config = config
        self.db_path = config.db_path
        self.engine = engine

    def inspect(self) -> list[dict]:
        ph = ",".join("?" * len(states.ACTIVE_JOURNAL_STATES))
        items: list[dict] = []
        with db.session(self.db_path) as conn:
            rows = conn.execute(
                f"""SELECT j.*, v.root_path, r.status AS result_status FROM operation_journal j
                    JOIN vaults v ON v.vault_id = j.vault_id JOIN analysis_results r ON r.result_id = j.result_id
                    WHERE j.status IN ({ph}) ORDER BY j.created_at""", tuple(states.ACTIVE_JOURNAL_STATES)).fetchall()
        for row in rows:
            root = Path(row["root_path"])
            item = {"operation_id": row["operation_id"], "result_id": row["result_id"], "journal_status": row["status"],
                    "result_status": row["result_status"], "target_path": row["target_path"], "created_at": row["created_at"],
                    "error_code": row["error_code"], "expected_hash": row["expected_new_hash"][:12]}
            try:
                target = resolve_inside_vault(root, row["target_path"])
                temp = resolve_temp_inside_vault(root, row["temp_path"])
            except PathValidationError as exc:
                item.update(target_exists=False, temp_exists=False, recommended_action="MANUAL_REVIEW", note=f"경로 검증 실패: {exc.code}")
                items.append(item)
                continue
            t_exists = os.path.lexists(target)
            t_hash = sha256_file(target) if t_exists and target.is_file() and not target.is_symlink() else None
            tmp_exists = os.path.lexists(temp)
            item.update(target_exists=t_exists, temp_exists=tmp_exists, actual_hash=(t_hash or "")[:12] or None)
            if t_exists and t_hash == row["expected_new_hash"]:
                item.update(recommended_action="COMPLETE_DB", note="이미 저장된 파일이 승인한 내용과 일치합니다. 색인과 상태만 완료합니다.")
            elif t_exists:
                item.update(recommended_action="MANUAL_REVIEW",
                            note="대상 경로의 파일이 승인한 내용과 다릅니다. 이 파일은 절대 덮어쓰지 않습니다. 직접 확인하거나 '임시파일 정리 및 거절 격리'를 선택하세요.")
            else:
                item.update(recommended_action="RESUME_SAVE", note="대상 파일이 아직 없습니다. 승인한 내용으로 저장을 이어갑니다.")
            items.append(item)
        return items

    def execute(self, operation_id: str, action: str) -> dict:
        if action not in ("AUTO_SAFE", "REJECT_ISOLATE"):
            raise AppError("action 은 AUTO_SAFE 또는 REJECT_ISOLATE 여야 합니다.", code="INVALID_ACTION")
        with db.session(self.db_path) as conn:
            row = conn.execute("SELECT j.status, j.result_id, j.revision_id, j.temp_path, v.root_path FROM operation_journal j "
                               "JOIN vaults v ON v.vault_id = j.vault_id WHERE j.operation_id = ?", (operation_id,)).fetchone()
            if not row:
                raise NotFound("저널을 찾을 수 없습니다.")
            if row["status"] not in states.ACTIVE_JOURNAL_STATES:
                raise InvalidState("이미 종료된 작업입니다.", code="OPERATION_ALREADY_FINISHED")
            if action == "AUTO_SAFE":
                return self.engine.execute(operation_id, recovering=True)
            # REJECT_ISOLATE: 임시 파일만 정리하고 결과를 거절로 격리한다. 대상 파일은 건드리지 않는다.
            try:
                temp = resolve_temp_inside_vault(Path(row["root_path"]), row["temp_path"])
                self.engine._cleanup_temp(temp)
            except PathValidationError:
                pass
            with db.tx(conn):
                states.transition_journal(conn, operation_id, states.J_ABORTED, error_code="ISOLATED_REJECTED",
                                          error_message="사용자가 복구 화면에서 거절·격리했습니다.")
                rs = conn.execute("SELECT status FROM analysis_results WHERE result_id = ?", (row["result_id"],)).fetchone()["status"]
                if rs == states.SAVING:
                    states.transition_result(conn, row["result_id"], states.NEEDS_RECOVERY, "복구 격리 준비")
                    rs = states.NEEDS_RECOVERY
                if rs == states.NEEDS_RECOVERY:
                    states.transition_result(conn, row["result_id"], states.REJECTED, "복구 화면에서 거절·격리")
                conn.execute(
                    """INSERT INTO approval_records(approval_id, result_id, revision_id, action, approved_path, approved_content_hash, note, created_at)
                       SELECT ?, j.result_id, j.revision_id, 'REJECT', j.target_path, j.expected_new_hash, '복구 화면에서 거절·격리', ?
                       FROM operation_journal j WHERE j.operation_id = ?""", (str(uuid.uuid4()), utc_now(), operation_id))
                conn.execute("INSERT INTO operation_logs(log_id, operation_id, stage, level, message, created_at) VALUES (?,?,?,?,?,?)",
                             (str(uuid.uuid4()), operation_id, "RECOVERY", "WARN", "임시 파일 정리 후 거절 격리 (대상 파일은 건드리지 않음)", utc_now()))
            return self.engine._summary(conn, operation_id)
