"""승인 → 안전한 새 파일 생성(CREATE)과 저널.

보장하는 것
  1. 승인 전에는 Vault 에 아무것도 쓰지 않는다.
  2. 기존 파일은 절대 덮어쓰지 않는다 (OS 수준 무덮어쓰기 커밋: POSIX=hard link, Windows=rename).
  3. 새 폴더를 만들지 않는다. 대상 폴더가 없으면 거부한다.
  4. 보호 폴더(Digital Self)·Vault 밖·심볼릭 링크 경로로는 쓰지 않는다.
  5. 각 단계마다 저널을 남기고, 어느 단계에서 중단돼도 recovery 가 디스크의 실제 상태를 보고 안전하게 이어가거나 격리한다.
  6. 같은 Idempotency-Key 의 재요청은 파일을 다시 만들지 않는다.

fault_hook(stage) 는 테스트가 '프로세스 중단'을 흉내 내는 지점이다(운영에서는 아무 일도 하지 않는다).
"""
from __future__ import annotations

import errno
import json
import os
from pathlib import Path
import sqlite3
import uuid
from typing import Callable

from backend.config import AppConfig
from backend.core import states
from backend.core.clock import utc_now
from backend.core.frontmatter import extract_title_and_id
from backend.core.hashing import sha256_file, sha256_text
from backend.core.paths import (
    PathValidationError, assert_not_protected, make_path_key, normalize_relative_path, resolve_inside_vault,
    resolve_temp_inside_vault, temp_relative_path,
)
from backend.core.validator import validate_markdown_draft
from backend.db import database as db
from backend.errors import AppError, Conflict, InvalidState, NotFound

FaultHook = Callable[[str], None]
_ORDER = [states.J_PREPARED, states.J_TEMP_WRITTEN, states.J_TARGET_VALIDATED, states.J_FILE_COMMITTED,
          states.J_DB_COMMITTED, states.J_COMPLETED]


# ------------------------------------------------------------------ 파일 수준 도우미
def write_temp_exclusive(path: Path, data: bytes) -> None:
    with open(path, "xb") as f:          # 'x' = 이미 있으면 실패
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def _fsync_dir(path: Path) -> None:
    if os.name == "nt":
        return
    try:
        fd = os.open(str(path), os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass


def commit_no_overwrite(tmp: Path, target: Path) -> None:
    """임시 파일을 대상 경로로 확정한다. 대상이 이미 있으면 FileExistsError (절대 덮어쓰지 않음)."""
    if os.name == "nt":
        os.rename(tmp, target)           # Windows 의 rename 은 대상이 있으면 FileExistsError
        return
    try:
        os.link(tmp, target)             # 원자적. 대상이 있으면 FileExistsError
    except FileExistsError:
        raise
    except OSError as exc:
        if exc.errno not in (errno.EPERM, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EXDEV, errno.EMLINK, errno.ENOSYS):
            raise
        data = tmp.read_bytes()          # 하드링크 미지원 파일 시스템: 배타적 생성 + 복사 (원자적이지 않음, 저널이 감시)
        fd = os.open(str(target), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
    os.unlink(tmp)
    _fsync_dir(target.parent)


def _dir_has_key(parent: Path, key: str) -> bool:
    """대소문자·유니코드 정규화 차이를 무시하고 같은 이름이 이미 있는지 확인."""
    try:
        with os.scandir(parent) as it:
            return any(make_path_key(e.name) == key for e in it)
    except OSError:
        return False


class CreateEngine:
    def __init__(self, config: AppConfig, fault_hook: FaultHook | None = None):
        self.config = config
        self.db_path = config.db_path
        self._hook: FaultHook = fault_hook or (lambda stage: None)

    # ------------------------------------------------------------ 사전 검사
    def _guard_target(self, vault_root: Path, rel: str) -> tuple[Path, str]:
        """저장 가능한 경로인지 검사(상태를 바꾸지 않음). 잘못된 경로는 AppError."""
        try:
            norm = normalize_relative_path(rel)
            if not norm.lower().endswith(".md"):
                raise PathValidationError("PATH_NOT_MARKDOWN", "대상 경로는 .md 로 끝나야 합니다.")
            assert_not_protected(vault_root, norm, self.config.protected_top_dirs)
            target = resolve_inside_vault(vault_root, norm)
        except PathValidationError as exc:
            status = 403 if exc.code == "PATH_PROTECTED" else 400
            raise AppError(exc.message, code=exc.code, status_code=status) from exc
        parent = target.parent
        if not parent.is_dir():
            raise AppError("대상 폴더가 없습니다. 1-A 는 새 폴더를 만들지 않습니다. 기존 폴더를 선택하세요.", code="PARENT_FOLDER_MISSING")
        if not os.access(parent, os.W_OK | os.X_OK):
            raise AppError("대상 폴더에 쓸 권한이 없습니다.", code="PARENT_NOT_WRITABLE")
        return target, norm

    def _occupied(self, conn: sqlite3.Connection, vault_id: str, target: Path, norm: str) -> str | None:
        key = make_path_key(norm)
        if os.path.lexists(target) or _dir_has_key(target.parent, make_path_key(target.name)):
            return "대상 경로에 이미 같은 이름의 파일이 있습니다."
        if conn.execute("SELECT 1 FROM documents WHERE vault_id = ? AND path_key = ? AND status = 'ACTIVE'", (vault_id, key)).fetchone():
            return "색인된 문서와 경로가 겹칩니다."
        ph = ",".join("?" * len(states.ACTIVE_JOURNAL_STATES))
        if conn.execute(f"SELECT 1 FROM operation_journal WHERE vault_id = ? AND target_path_key = ? AND status IN ({ph})",
                        (vault_id, key, *states.ACTIVE_JOURNAL_STATES)).fetchone():
            return "같은 경로에 대한 다른 저장 작업이 진행 중입니다."
        return None

    @staticmethod
    def _check_idempotency(conn, key: str, request_hash: str) -> dict | None:
        row = conn.execute("SELECT request_hash, operation_id FROM idempotency_keys WHERE key = ?", (key,)).fetchone()
        if not row:
            return None
        if row["request_hash"] != request_hash:
            raise Conflict("같은 Idempotency-Key 로 다른 요청을 보낼 수 없습니다.", code="IDEMPOTENCY_KEY_REUSED")
        return {"operation_id": row["operation_id"]}

    # ------------------------------------------------------------ 안전 검사 (읽기 전용, 상태를 바꾸지 않음)
    def precheck(self, result_id: str) -> dict:
        """승인 직전에 서버가 다시 확인하는 항목을 화면에 미리 보여 주기 위한 읽기 전용 검사. approve 는 이 결과를 신뢰하지 않고 다시 검사한다."""
        checks: list[dict] = []

        def add(key: str, label: str, ok: bool, detail: str = "") -> None:
            checks.append({"key": key, "label": label, "ok": bool(ok), "detail": detail})

        with db.session(self.db_path) as conn:
            res = conn.execute("SELECT * FROM analysis_results WHERE result_id = ?", (result_id,)).fetchone()
            if not res:
                raise NotFound("결과를 찾을 수 없습니다.")
            rev = conn.execute("SELECT * FROM result_revisions WHERE revision_id = ?", (res["current_revision_id"],)).fetchone()
            job = conn.execute("SELECT vault_id FROM jobs WHERE job_id = ?", (res["job_id"],)).fetchone()
            vault = conn.execute("SELECT * FROM vaults WHERE vault_id = ?", (job["vault_id"],)).fetchone()
            add("state", "검토 대기 상태", res["status"] == states.REVIEW_REQUIRED, res["status"])
            if not rev:
                add("revision", "리비전 존재", False)
                return {"checked_at": utc_now(), "ok": False, "checks": checks}
            add("hash", "본문 해시 일치", sha256_text(rev["markdown_content"]) == rev["content_hash"], rev["content_hash"][:12])
            outcome = validate_markdown_draft(rev["proposed_path"], rev["markdown_content"], protected_top_dirs=self.config.protected_top_dirs)
            add("validation", "검증 통과", outcome.passed, "; ".join(outcome.errors))
            connected = bool(vault) and vault["status"] == "CONNECTED"
            add("vault", "Vault 연결", connected, "" if connected else "연결되어 있지 않습니다")
            if connected:
                try:
                    target, norm = self._guard_target(Path(vault["root_path"]), rev["proposed_path"])
                    add("path", "경로 안전 (Vault 내부·보호 폴더 아님·링크 아님·대상 폴더 존재·쓰기 가능)", True, norm)
                    busy = self._occupied(conn, vault["vault_id"], target, norm)
                    add("free", "대상 경로 비점유 (대소문자 무시)", busy is None, busy or "")
                except AppError as exc:
                    add("path", "경로 안전 (Vault 내부·보호 폴더 아님·링크 아님·대상 폴더 존재·쓰기 가능)", False, exc.message)
        return {"checked_at": utc_now(), "ok": all(c["ok"] for c in checks), "checks": checks}

    # ------------------------------------------------------------ 승인
    def approve(self, result_id: str, revision_id: str, approved_path: str, revision_hash: str, idempotency_key: str | None) -> dict:
        if not idempotency_key or len(idempotency_key) > 200:
            raise AppError("Idempotency-Key 헤더가 필요합니다 (200자 이하).", code="MISSING_IDEMPOTENCY_KEY")
        request_hash = sha256_text(json.dumps({"op": "approve", "r": result_id, "v": revision_id, "p": approved_path, "h": revision_hash}, sort_keys=True))
        conflict_msg: str | None = None
        op_id = str(uuid.uuid4())
        now = utc_now()
        with db.session(self.db_path) as conn:
            with db.tx(conn):
                replay = self._check_idempotency(conn, idempotency_key, request_hash)
                if replay:
                    return {**self._summary(conn, replay["operation_id"]), "replayed": True}
                res = conn.execute("SELECT * FROM analysis_results WHERE result_id = ?", (result_id,)).fetchone()
                if not res:
                    raise NotFound("결과를 찾을 수 없습니다.")
                if res["status"] != states.REVIEW_REQUIRED:
                    raise InvalidState(f"검토 대기(REVIEW_REQUIRED) 상태에서만 승인할 수 있습니다. 현재: {res['status']}", code="INVALID_STATE")
                if res["current_revision_id"] != revision_id:
                    raise Conflict("현재 활성 리비전이 아닙니다. 새로고침 후 다시 확인하세요.", code="REVISION_MISMATCH")
                rev = conn.execute("SELECT * FROM result_revisions WHERE revision_id = ? AND result_id = ?", (revision_id, result_id)).fetchone()
                if not rev:
                    raise NotFound("리비전을 찾을 수 없습니다.", code="REVISION_NOT_FOUND")
                if sha256_text(rev["markdown_content"]) != rev["content_hash"]:
                    raise AppError("저장된 리비전의 해시가 일치하지 않습니다.", code="REVISION_INTEGRITY_ERROR", status_code=500)
                if revision_hash != rev["content_hash"]:
                    raise Conflict("화면의 내용이 서버의 리비전과 다릅니다. 새 리비전을 저장한 뒤 승인하세요.", code="HASH_MISMATCH")
                try:
                    norm_approved = normalize_relative_path(approved_path)
                except PathValidationError as exc:
                    raise AppError(exc.message, code=exc.code) from exc
                if norm_approved != rev["proposed_path"]:
                    raise Conflict("승인 경로가 리비전의 경로와 다릅니다. 경로를 바꾸려면 새 리비전을 저장하세요.", code="PATH_CHANGED")
                outcome = validate_markdown_draft(rev["proposed_path"], rev["markdown_content"], protected_top_dirs=self.config.protected_top_dirs)
                if not outcome.passed:
                    raise AppError("검증을 통과하지 못한 리비전은 승인할 수 없습니다: " + "; ".join(outcome.errors), code="VALIDATION_FAILED")
                job = conn.execute("SELECT vault_id FROM jobs WHERE job_id = ?", (res["job_id"],)).fetchone()
                vault = conn.execute("SELECT * FROM vaults WHERE vault_id = ?", (job["vault_id"],)).fetchone()
                if not vault or vault["status"] != "CONNECTED":
                    raise Conflict("Vault 가 연결되어 있지 않습니다.", code="VAULT_NOT_READY")
                target, norm = self._guard_target(Path(vault["root_path"]), rev["proposed_path"])

                approval_id = str(uuid.uuid4())
                conn.execute(
                    """INSERT INTO approval_records(approval_id, result_id, revision_id, action, approved_path, approved_content_hash, created_at)
                       VALUES (?,?,?, 'APPROVE', ?,?,?)""", (approval_id, result_id, revision_id, norm, rev["content_hash"], now))
                states.transition_result(conn, result_id, states.APPROVED, "사용자 승인")
                busy = self._occupied(conn, vault["vault_id"], target, norm)
                if busy:
                    states.transition_result(conn, result_id, states.CONFLICT, busy)
                    conflict_msg = busy
                else:
                    self._insert_journal(conn, op_id, result_id, revision_id, approval_id, vault["vault_id"], norm, rev["content_hash"], now)
                    conn.execute("INSERT INTO idempotency_keys(key, request_hash, operation_id, created_at) VALUES (?,?,?,?)",
                                 (idempotency_key, request_hash, op_id, now))
                    states.transition_result(conn, result_id, states.SAVING, "저장 시작")
        if conflict_msg:
            raise Conflict(conflict_msg + " 다른 경로로 새 리비전을 저장한 뒤 다시 승인하세요.", code="PATH_CONFLICT")
        return self.execute(op_id)

    def retry_save(self, result_id: str, idempotency_key: str | None) -> dict:
        """SAVE_FAILED 결과를, 기존 승인 기록을 그대로 사용해 다시 저장한다."""
        if not idempotency_key or len(idempotency_key) > 200:
            raise AppError("Idempotency-Key 헤더가 필요합니다 (200자 이하).", code="MISSING_IDEMPOTENCY_KEY")
        request_hash = sha256_text(json.dumps({"op": "retry", "r": result_id}, sort_keys=True))
        op_id = str(uuid.uuid4())
        now = utc_now()
        with db.session(self.db_path) as conn:
            with db.tx(conn):
                replay = self._check_idempotency(conn, idempotency_key, request_hash)
                if replay:
                    return {**self._summary(conn, replay["operation_id"]), "replayed": True}
                res = conn.execute("SELECT * FROM analysis_results WHERE result_id = ?", (result_id,)).fetchone()
                if not res:
                    raise NotFound("결과를 찾을 수 없습니다.")
                if res["status"] != states.SAVE_FAILED:
                    raise InvalidState("저장 실패(SAVE_FAILED) 상태에서만 다시 저장할 수 있습니다.", code="INVALID_STATE")
                rev = conn.execute("SELECT * FROM result_revisions WHERE revision_id = ?", (res["current_revision_id"],)).fetchone()
                appr = conn.execute(
                    "SELECT * FROM approval_records WHERE result_id = ? AND revision_id = ? AND action = 'APPROVE' ORDER BY created_at DESC LIMIT 1",
                    (result_id, res["current_revision_id"])).fetchone()
                if not appr or appr["approved_content_hash"] != rev["content_hash"] or sha256_text(rev["markdown_content"]) != rev["content_hash"]:
                    raise InvalidState("이 리비전에 대한 유효한 승인 기록이 없습니다. 다시 승인하세요.", code="NO_VALID_APPROVAL")
                job = conn.execute("SELECT vault_id FROM jobs WHERE job_id = ?", (res["job_id"],)).fetchone()
                vault = conn.execute("SELECT * FROM vaults WHERE vault_id = ?", (job["vault_id"],)).fetchone()
                if not vault or vault["status"] != "CONNECTED":
                    raise Conflict("Vault 가 연결되어 있지 않습니다.", code="VAULT_NOT_READY")
                _target, norm = self._guard_target(Path(vault["root_path"]), rev["proposed_path"])
                self._insert_journal(conn, op_id, result_id, rev["revision_id"], appr["approval_id"], vault["vault_id"], norm, rev["content_hash"], now)
                conn.execute("INSERT INTO idempotency_keys(key, request_hash, operation_id, created_at) VALUES (?,?,?,?)",
                             (idempotency_key, request_hash, op_id, now))
                states.transition_result(conn, result_id, states.SAVING, "저장 재시도")
        return self.execute(op_id)

    @staticmethod
    def _insert_journal(conn, op_id, result_id, revision_id, approval_id, vault_id, norm, content_hash, now) -> None:
        try:
            conn.execute(
                """INSERT INTO operation_journal(operation_id, result_id, revision_id, approval_id, vault_id, operation_type, status,
                                                 target_path, target_path_key, temp_path, expected_new_hash, created_at, updated_at)
                   VALUES (?,?,?,?,?, 'CREATE', 'PREPARED', ?,?,?,?,?,?)""",
                (op_id, result_id, revision_id, approval_id, vault_id, norm, make_path_key(norm),
                 temp_relative_path(norm, op_id), content_hash, now, now))
        except sqlite3.IntegrityError as exc:
            raise Conflict("같은 경로 또는 같은 결과에 대한 저장 작업이 이미 진행 중입니다.", code="OPERATION_IN_PROGRESS") from exc
        states._record(conn, "journal", op_id, None, states.J_PREPARED, "저널 생성")

    # ------------------------------------------------------------ 실행
    def execute(self, operation_id: str, *, recovering: bool = False) -> dict:
        try:
            return self._run(operation_id, recovering)
        except AppError:
            raise
        except Exception as exc:  # noqa: BLE001 - 예상 밖 오류: 디스크의 실제 상태로 판정한다 (BaseException 인 중단 시뮬레이션은 통과)
            return self._settle_unexpected(operation_id, exc)

    def _log(self, conn, op_id: str, stage: str, message: str, level: str = "INFO") -> None:
        conn.execute("INSERT INTO operation_logs(log_id, operation_id, stage, level, message, created_at) VALUES (?,?,?,?,?,?)",
                     (str(uuid.uuid4()), op_id, stage, level, message, utc_now()))

    def _advance(self, conn, op_id: str, to: str, **kw) -> None:
        """저널을 앞으로만 진행시킨다. 이미 그 단계 이후면 아무것도 하지 않는다 (복구 시 중복 실행 안전)."""
        cur = conn.execute("SELECT status FROM operation_journal WHERE operation_id = ?", (op_id,)).fetchone()["status"]
        if cur in _ORDER and _ORDER.index(cur) >= _ORDER.index(to):
            return
        if cur == states.J_NEEDS_RECOVERY and to != states.J_COMPLETED:
            return                      # 복구 중인 저널은 중간 단계를 건너뛰고 바로 완료로 간다
        states.transition_journal(conn, op_id, to, **kw)
        if to == states.J_COMPLETED:
            conn.execute("UPDATE operation_journal SET error_code = NULL, error_message = NULL WHERE operation_id = ?", (op_id,))

    def _load(self, conn, op_id: str):
        row = conn.execute(
            """SELECT j.*, v.root_path, rev.markdown_content, r.status AS result_status
               FROM operation_journal j JOIN vaults v ON v.vault_id = j.vault_id
               JOIN result_revisions rev ON rev.revision_id = j.revision_id
               JOIN analysis_results r ON r.result_id = j.result_id WHERE j.operation_id = ?""", (op_id,)).fetchone()
        if not row:
            raise NotFound("저널을 찾을 수 없습니다.")
        return row

    def _run(self, op_id: str, recovering: bool) -> dict:
        with db.session(self.db_path) as conn:
            j = self._load(conn, op_id)
            if j["status"] not in states.ACTIVE_JOURNAL_STATES:
                return self._summary(conn, op_id)
            root = Path(j["root_path"])
            expected = j["expected_new_hash"]
            try:
                target = resolve_inside_vault(root, j["target_path"])
                temp = resolve_temp_inside_vault(root, j["temp_path"])
                assert_not_protected(root, j["target_path"], self.config.protected_top_dirs)
            except PathValidationError as exc:
                return self._fail(conn, op_id, exc.code, exc.message)
            data = j["markdown_content"].encode("utf-8")
            if sha256_text(j["markdown_content"]) != expected:
                return self._fail(conn, op_id, "REVISION_INTEGRITY_ERROR", "저널의 기대 해시와 리비전 본문이 일치하지 않습니다.")
            self._hook("after_prepared")

            target_exists = os.path.lexists(target)
            if target_exists:
                actual = sha256_file(target) if target.is_file() and not target.is_symlink() else None
                if actual == expected:
                    return self._finish_after_file(conn, op_id, root, target, actual, temp)
                if recovering or j["status"] in (states.J_FILE_COMMITTED, states.J_DB_COMMITTED, states.J_NEEDS_RECOVERY):
                    return self._needs_recovery(conn, op_id, "HASH_MISMATCH", "대상 파일의 내용이 승인한 내용과 다릅니다. 자동으로 덮어쓰지 않습니다.", actual)
                self._cleanup_temp(temp)
                return self._conflict(conn, op_id, "대상 경로에 다른 파일이 이미 있습니다.")
            if j["status"] == states.J_NEEDS_RECOVERY:
                self._cleanup_temp(temp)
                return self._fail(conn, op_id, "RECOVERED_NO_FILE", "저장된 파일이 없어 저장 실패로 처리합니다. 다시 저장할 수 있습니다.")
            if j["status"] in (states.J_FILE_COMMITTED, states.J_DB_COMMITTED):
                return self._needs_recovery(conn, op_id, "FILE_VANISHED", "저장되었다고 기록된 파일이 사라졌습니다.", None)

            # --- 임시 파일 준비 (이미 있으면 해시 확인 후 재사용, 아니면 지우고 다시 쓴다)
            if os.path.lexists(temp):
                if temp.is_file() and not temp.is_symlink() and sha256_file(temp) == expected:
                    pass
                else:
                    self._cleanup_temp(temp)
            if not os.path.lexists(temp):
                try:
                    write_temp_exclusive(temp, data)
                except OSError as exc:
                    self._cleanup_temp(temp)
                    return self._fail(conn, op_id, "TEMP_WRITE_FAILED", f"임시 파일을 쓰지 못했습니다 ({exc.__class__.__name__}).")
            self._hook("after_temp_written")
            with db.tx(conn):
                self._advance(conn, op_id, states.J_TEMP_WRITTEN)
                self._log(conn, op_id, "TEMP_WRITTEN", "임시 파일 기록")
            self._hook("after_temp_journaled")

            # --- 확정 직전 검증
            if sha256_file(temp) != expected:
                self._cleanup_temp(temp)
                return self._fail(conn, op_id, "TEMP_HASH_MISMATCH", "임시 파일 해시가 일치하지 않습니다.")
            if not target.parent.is_dir():
                self._cleanup_temp(temp)
                return self._fail(conn, op_id, "PARENT_FOLDER_MISSING", "대상 폴더가 사라졌습니다.")
            with db.tx(conn):
                self._advance(conn, op_id, states.J_TARGET_VALIDATED)
                self._log(conn, op_id, "TARGET_VALIDATED", "확정 직전 검증 통과")
            self._hook("after_target_validated")

            # --- 확정 (무덮어쓰기)
            try:
                commit_no_overwrite(temp, target)
            except FileExistsError:
                self._cleanup_temp(temp)
                return self._conflict(conn, op_id, "확정 직전에 다른 파일이 같은 경로를 차지했습니다.")
            except OSError as exc:
                self._cleanup_temp(temp)
                if os.path.lexists(target):
                    return self._needs_recovery(conn, op_id, "COMMIT_UNCERTAIN", f"파일 확정 중 오류({exc.__class__.__name__}). 대상 파일을 확인해야 합니다.", None)
                return self._fail(conn, op_id, "COMMIT_FAILED", f"파일을 확정하지 못했습니다 ({exc.__class__.__name__}).")
            self._hook("after_file_committed")
            actual = sha256_file(target)
            if actual != expected:
                return self._needs_recovery(conn, op_id, "HASH_MISMATCH", "확정한 파일의 해시가 기대와 다릅니다.", actual)
            return self._finish_after_file(conn, op_id, root, target, actual, temp)

    def _finish_after_file(self, conn, op_id: str, root: Path, target: Path, actual: str, temp: Path) -> dict:
        with db.tx(conn):
            self._advance(conn, op_id, states.J_FILE_COMMITTED, actual_hash=actual)
            self._log(conn, op_id, "FILE_COMMITTED", "파일 확정")
        self._hook("after_file_journaled")
        self._cleanup_temp(temp)
        with db.tx(conn):
            self._upsert_document(conn, op_id, root, target, actual)
            self._advance(conn, op_id, states.J_DB_COMMITTED)
            self._log(conn, op_id, "DB_COMMITTED", "문서 색인 반영")
        self._hook("after_db_committed")
        with db.tx(conn):
            self._advance(conn, op_id, states.J_COMPLETED)
            row = conn.execute("SELECT result_id, status FROM analysis_results WHERE result_id = (SELECT result_id FROM operation_journal WHERE operation_id = ?)", (op_id,)).fetchone()
            if row["status"] in (states.SAVING, states.NEEDS_RECOVERY):
                states.transition_result(conn, row["result_id"], states.SAVED, "저장 완료")
            self._log(conn, op_id, "COMPLETED", "저장 완료")
        return self._summary(conn, op_id)

    def _upsert_document(self, conn, op_id: str, root: Path, target: Path, actual: str) -> None:
        j = conn.execute("SELECT j.vault_id, j.target_path, rev.markdown_content FROM operation_journal j "
                         "JOIN result_revisions rev ON rev.revision_id = j.revision_id WHERE j.operation_id = ?", (op_id,)).fetchone()
        rel = j["target_path"]
        key = make_path_key(rel)
        parent = rel.rsplit("/", 1)[0] if "/" in rel else ""
        folder = conn.execute("SELECT folder_id FROM folders WHERE vault_id = ? AND path_key = ? AND is_deleted = 0",
                              (j["vault_id"], make_path_key(parent))).fetchone() if parent else None
        title, fm_id = extract_title_and_id(j["markdown_content"], Path(rel).stem)
        st = target.stat()
        from datetime import datetime, timezone
        modified = datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat()
        now = utc_now()
        conn.execute(
            """INSERT INTO documents(document_id, vault_id, folder_id, frontmatter_id, id_conflict, title, path, path_key, content_hash,
                                     file_size, modified_ns, modified_at, indexed_at, status)
               VALUES (?,?,?,?,0,?,?,?,?,?,?,?,?, 'ACTIVE')
               ON CONFLICT(vault_id, path_key) DO UPDATE SET folder_id = excluded.folder_id, frontmatter_id = excluded.frontmatter_id,
                   title = excluded.title, path = excluded.path, content_hash = excluded.content_hash, file_size = excluded.file_size,
                   modified_ns = excluded.modified_ns, modified_at = excluded.modified_at, indexed_at = excluded.indexed_at, status = 'ACTIVE'""",
            (str(uuid.uuid4()), j["vault_id"], folder["folder_id"] if folder else None, fm_id, title, rel, key, actual,
             st.st_size, st.st_mtime_ns, modified, now))
        if folder:
            conn.execute("UPDATE folders SET doc_count = (SELECT COUNT(*) FROM documents d WHERE d.folder_id = ? AND d.status = 'ACTIVE') WHERE folder_id = ?",
                         (folder["folder_id"], folder["folder_id"]))

    # ------------------------------------------------------------ 종료 처리
    @staticmethod
    def _cleanup_temp(temp: Path) -> None:
        """우리가 만든 임시 파일(이름 규칙 검증 통과)만 지운다."""
        try:
            if os.path.lexists(temp) and not temp.is_symlink() and temp.is_file():
                temp.unlink()
        except OSError:
            pass

    def _fail(self, conn, op_id: str, code: str, message: str) -> dict:
        status = conn.execute("SELECT status FROM operation_journal WHERE operation_id = ?", (op_id,)).fetchone()["status"]
        if status in (states.J_FILE_COMMITTED, states.J_DB_COMMITTED):
            # 파일이 이미 확정된 뒤에는 '저장 실패'가 아니라 사람의 확인이 필요한 상태다.
            return self._needs_recovery(conn, op_id, code, message, None)
        with db.tx(conn):
            self._cleanup_temp_for(conn, op_id)
            cur = conn.execute("SELECT status, result_id FROM operation_journal WHERE operation_id = ?", (op_id,)).fetchone()
            if cur["status"] in states.ACTIVE_JOURNAL_STATES:
                states.transition_journal(conn, op_id, states.J_SAVE_FAILED, error_code=code, error_message=message)
                rs = conn.execute("SELECT status FROM analysis_results WHERE result_id = ?", (cur["result_id"],)).fetchone()["status"]
                if rs in (states.SAVING, states.NEEDS_RECOVERY):
                    states.transition_result(conn, cur["result_id"], states.SAVE_FAILED, code)
            self._log(conn, op_id, "SAVE_FAILED", f"{code}: {message}", level="ERROR")
        return self._summary(conn, op_id)

    def _conflict(self, conn, op_id: str, message: str) -> dict:
        with db.tx(conn):
            cur = conn.execute("SELECT status, result_id FROM operation_journal WHERE operation_id = ?", (op_id,)).fetchone()
            states.transition_journal(conn, op_id, states.J_ABORTED, error_code="PATH_OCCUPIED", error_message=message)
            rs = conn.execute("SELECT status FROM analysis_results WHERE result_id = ?", (cur["result_id"],)).fetchone()["status"]
            if rs == states.SAVING:
                states.transition_result(conn, cur["result_id"], states.CONFLICT, message)
            self._log(conn, op_id, "CONFLICT", message, level="WARN")
        return self._summary(conn, op_id)

    def _needs_recovery(self, conn, op_id: str, code: str, message: str, actual: str | None) -> dict:
        with db.tx(conn):
            cur = conn.execute("SELECT status, result_id FROM operation_journal WHERE operation_id = ?", (op_id,)).fetchone()
            if cur["status"] != states.J_NEEDS_RECOVERY:
                states.transition_journal(conn, op_id, states.J_NEEDS_RECOVERY, error_code=code, error_message=message, actual_hash=actual)
            rs = conn.execute("SELECT status FROM analysis_results WHERE result_id = ?", (cur["result_id"],)).fetchone()["status"]
            if rs == states.SAVING:
                states.transition_result(conn, cur["result_id"], states.NEEDS_RECOVERY, code)
            self._log(conn, op_id, "NEEDS_RECOVERY", f"{code}: {message}", level="ERROR")
        return self._summary(conn, op_id)

    def _cleanup_temp_for(self, conn, op_id: str) -> None:
        row = conn.execute("SELECT j.temp_path, v.root_path FROM operation_journal j JOIN vaults v ON v.vault_id = j.vault_id WHERE j.operation_id = ?", (op_id,)).fetchone()
        if row:
            try:
                self._cleanup_temp(resolve_temp_inside_vault(Path(row["root_path"]), row["temp_path"]))
            except PathValidationError:
                pass

    def _settle_unexpected(self, op_id: str, exc: Exception) -> dict:
        with db.session(self.db_path) as conn:
            j = self._load(conn, op_id)
            try:
                target = resolve_inside_vault(Path(j["root_path"]), j["target_path"])
                exists = os.path.lexists(target)
            except PathValidationError:
                exists = False
            if exists:
                return self._needs_recovery(conn, op_id, "UNEXPECTED_AFTER_COMMIT", f"예상하지 못한 오류({type(exc).__name__}). 파일 상태를 확인해야 합니다.", None)
            return self._fail(conn, op_id, "UNEXPECTED_ERROR", f"예상하지 못한 오류({type(exc).__name__})로 저장하지 못했습니다.")

    def _summary(self, conn, op_id: str) -> dict:
        j = conn.execute("SELECT operation_id, result_id, status, target_path, expected_new_hash, actual_file_hash, error_code, error_message "
                         "FROM operation_journal WHERE operation_id = ?", (op_id,)).fetchone()
        r = conn.execute("SELECT status FROM analysis_results WHERE result_id = ?", (j["result_id"],)).fetchone()
        return {"operation_id": j["operation_id"], "result_id": j["result_id"], "operation_status": j["status"],
                "result_status": r["status"], "target_path": j["target_path"], "content_hash": j["expected_new_hash"],
                "actual_file_hash": j["actual_file_hash"], "error_code": j["error_code"], "error_message": j["error_message"]}

    def get_operation(self, op_id: str) -> dict:
        with db.session(self.db_path) as conn:
            op = conn.execute("SELECT * FROM operation_journal WHERE operation_id = ?", (op_id,)).fetchone()
            if not op:
                raise NotFound("작업을 찾을 수 없습니다.")
            logs = conn.execute("SELECT stage, level, message, created_at FROM operation_logs WHERE operation_id = ? ORDER BY created_at", (op_id,)).fetchall()
            d = dict(op)
            return {"operation": d, "logs": [dict(x) for x in logs]}
