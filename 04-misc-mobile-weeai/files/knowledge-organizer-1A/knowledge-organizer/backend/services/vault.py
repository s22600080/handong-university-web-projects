"""Vault 연결과 읽기 전용 스캔.

- Vault 파일은 읽기만 한다. 스캔은 어떤 파일도 만들거나 바꾸지 않는다.
- 보호 폴더(Digital Self)는 이름 기준과 구조 표식 기준으로 스캔 대상에서 통째로 제외한다.
  제목·경로·해시 어느 것도 색인하지 않으므로 목록·검색·AI 전송 어디에도 나타나지 않는다.
- 스캔 결과는 한 번의 트랜잭션으로 반영하므로 중간에 멈춰도 절반만 반영된 상태가 남지 않는다.
- Frontmatter id 가 중복되어도(노트 복제) 스캔은 실패하지 않고 id_conflict 로 표시만 한다.
"""
from __future__ import annotations

from datetime import datetime, timezone
import os
from pathlib import Path
import unicodedata
import uuid

from backend.config import AppConfig
from backend.core.clock import utc_now
from backend.core.frontmatter import extract_title_and_id
from backend.core.hashing import sha256_file
from backend.core.paths import (
    PathValidationError, _is_link, is_digital_self_root, make_path_key, protected_keys, resolve_inside_vault,
    TEMP_PREFIX,
)
from backend.core.states import ACTIVE_JOURNAL_STATES, TERMINAL_RESULT_STATES
from backend.db import database as db
from backend.errors import AppError, Conflict, NotFound

PREVIEW_MAX_BYTES = 200_000
HEAD_READ_BYTES = 65_536


def _nfc(s: str) -> str:
    return unicodedata.normalize("NFC", s)


def _inside(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


def effective_ai_excluded(conn, vault_id: str) -> set[str]:
    """AI 제외는 상위 폴더에서 하위 폴더로 상속된다(나중에 생기는 하위 폴더도 자동으로 제외)."""
    rows = conn.execute("SELECT folder_id, parent_id, ai_excluded FROM folders WHERE vault_id = ? AND is_deleted = 0", (vault_id,)).fetchall()
    by_id = {r["folder_id"]: r for r in rows}
    out: set[str] = set()
    for r in rows:
        cur, hops = r, 0
        while cur is not None and hops < 64:
            if cur["ai_excluded"]:
                out.add(r["folder_id"])
                break
            cur = by_id.get(cur["parent_id"]) if cur["parent_id"] else None
            hops += 1
    return out


class VaultService:
    def __init__(self, config: AppConfig):
        self.config = config
        self.db_path = config.db_path

    # ------------------------------------------------------------ 연결
    def current(self) -> dict | None:
        with db.session(self.db_path) as conn:
            row = conn.execute("SELECT * FROM vaults ORDER BY created_at LIMIT 1").fetchone()
            return dict(row) if row else None

    def connect(self, name: str, root_path: str) -> dict:
        try:
            resolved = Path(root_path).expanduser().resolve(strict=True)
        except (OSError, RuntimeError):
            raise AppError("Vault 폴더를 찾을 수 없습니다. 경로를 확인하세요.", code="VAULT_PATH_NOT_FOUND")
        if not resolved.is_dir():
            raise AppError("Vault 경로가 폴더가 아닙니다.", code="VAULT_PATH_NOT_FOUND")
        if not os.access(resolved, os.R_OK | os.X_OK):
            raise AppError("Vault 폴더를 읽을 권한이 없습니다.", code="VAULT_ACCESS_DENIED")
        if is_digital_self_root(resolved) or make_path_key(resolved.name) in protected_keys(self.config.protected_top_dirs):
            raise AppError("이 폴더는 Digital Self 전용 폴더입니다. 그 상위의 Vault 폴더를 연결하세요.", code="VAULT_IS_DIGITAL_SELF")
        project = self.config.project_root.resolve()
        data = self.config.data_dir.resolve()
        if _inside(project, resolved) or project == resolved:
            raise AppError("이 프로그램 폴더가 Vault 안에 있습니다. Vault는 지식 원본 저장소이며 프로그램 작업 공간이 아닙니다. "
                           "프로그램을 Vault 밖으로 옮기세요.", code="PROJECT_INSIDE_VAULT")
        if _inside(data, resolved):
            raise AppError("프로그램 데이터 폴더가 Vault 안에 있습니다. KO_DATA_DIR 을 Vault 밖으로 지정하세요.", code="DATA_INSIDE_VAULT")

        now = utc_now()
        with db.session(self.db_path) as conn:
            existing = conn.execute("SELECT * FROM vaults ORDER BY created_at LIMIT 1").fetchone()
            if existing and Path(existing["root_path"]) != resolved:
                if self._has_pending_work(conn, existing["vault_id"]):
                    raise Conflict("처리 중이거나 결정 대기 중인 결과가 있어 Vault 를 바꿀 수 없습니다. 먼저 모두 처리하세요.",
                                   code="VAULT_CHANGE_BLOCKED")
            with db.tx(conn):
                if existing:
                    vault_id = existing["vault_id"]
                    conn.execute("UPDATE vaults SET name = ?, root_path = ?, status = 'CONNECTED', updated_at = ? WHERE vault_id = ?",
                                 (name, str(resolved), now, vault_id))
                else:
                    vault_id = str(uuid.uuid4())
                    conn.execute("INSERT INTO vaults(vault_id, name, root_path, status, created_at, updated_at) VALUES (?,?,?,?,?,?)",
                                 (vault_id, name, str(resolved), "CONNECTED", now, now))
        result = self.scan(vault_id)
        result["is_obsidian_vault"] = (resolved / ".obsidian").is_dir()
        return result

    @staticmethod
    def _has_pending_work(conn, vault_id: str) -> bool:
        placeholders = ",".join("?" * len(TERMINAL_RESULT_STATES))
        n = conn.execute(
            f"""SELECT COUNT(*) FROM analysis_results r JOIN jobs j ON j.job_id = r.job_id
                WHERE j.vault_id = ? AND r.status NOT IN ({placeholders})""",
            (vault_id, *TERMINAL_RESULT_STATES)).fetchone()[0]
        m = conn.execute(
            f"SELECT COUNT(*) FROM operation_journal WHERE vault_id = ? AND status IN ({','.join('?' * len(ACTIVE_JOURNAL_STATES))})",
            (vault_id, *ACTIVE_JOURNAL_STATES)).fetchone()[0]
        return (n + m) > 0

    def disconnect(self, vault_id: str) -> dict:
        with db.session(self.db_path) as conn:
            if not conn.execute("SELECT 1 FROM vaults WHERE vault_id = ?", (vault_id,)).fetchone():
                raise NotFound("Vault 를 찾을 수 없습니다.")
            with db.tx(conn):
                conn.execute("UPDATE vaults SET status = 'DISCONNECTED', updated_at = ? WHERE vault_id = ?", (utc_now(), vault_id))
        return {"vault_id": vault_id, "status": "DISCONNECTED"}

    # ------------------------------------------------------------ 스캔
    def scan(self, vault_id: str) -> dict:
        with db.session(self.db_path) as conn:
            vault = conn.execute("SELECT * FROM vaults WHERE vault_id = ?", (vault_id,)).fetchone()
            if not vault:
                raise NotFound("Vault 를 찾을 수 없습니다.")
            if vault["status"] == "DISCONNECTED":
                raise Conflict("연결이 해제된 Vault 입니다. 다시 연결하세요.", code="VAULT_DISCONNECTED")
            root = Path(vault["root_path"])
            if not root.is_dir():
                raise AppError("Vault 폴더를 찾을 수 없습니다.", code="VAULT_PATH_NOT_FOUND")
            prev_docs = {r["path_key"]: dict(r) for r in conn.execute(
                "SELECT path_key, content_hash, file_size, modified_ns, title, frontmatter_id FROM documents WHERE vault_id = ?", (vault_id,))}
            prev_folders = {r["path_key"]: dict(r) for r in conn.execute(
                "SELECT folder_id, path_key, ai_excluded FROM folders WHERE vault_id = ?", (vault_id,))}

        folders, docs, stats = self._walk(root, prev_docs)

        now = utc_now()
        with db.session(self.db_path) as conn:
            with db.tx(conn):
                folder_ids: dict[str, str] = {}
                for rec in sorted(folders, key=lambda r: (r["path"].count("/"), r["path_key"])):
                    prev = prev_folders.get(rec["path_key"])
                    fid = prev["folder_id"] if prev else str(uuid.uuid4())
                    excluded = prev["ai_excluded"] if prev else 0           # 사용자가 정한 AI 제외 설정은 재스캔해도 유지
                    parent_id = folder_ids.get(rec["parent_key"]) if rec["parent_key"] else None
                    conn.execute(
                        """INSERT INTO folders(folder_id, vault_id, parent_id, name, path, path_key, ai_excluded, doc_count, is_deleted, indexed_at)
                           VALUES (?,?,?,?,?,?,?,0,0,?)
                           ON CONFLICT(vault_id, path_key) DO UPDATE SET parent_id = excluded.parent_id, name = excluded.name,
                               path = excluded.path, is_deleted = 0, indexed_at = excluded.indexed_at""",
                        (fid, vault_id, parent_id, rec["name"], rec["path"], rec["path_key"], excluded, now))
                    folder_ids[rec["path_key"]] = fid
                seen_folder_keys = set(folder_ids)
                gone_folders = [(now, vault_id, k) for k in prev_folders if k not in seen_folder_keys]
                conn.executemany("UPDATE folders SET is_deleted = 1, indexed_at = ? WHERE vault_id = ? AND path_key = ?", gone_folders)

                seen_doc_keys: set[str] = set(stats["unreadable_keys"])
                for d in docs:
                    seen_doc_keys.add(d["path_key"])
                    existing = d["path_key"] in prev_docs
                    doc_id = None
                    if existing:
                        r = conn.execute("SELECT document_id FROM documents WHERE vault_id = ? AND path_key = ?", (vault_id, d["path_key"])).fetchone()
                        doc_id = r["document_id"] if r else None
                    conn.execute(
                        """INSERT INTO documents(document_id, vault_id, folder_id, frontmatter_id, id_conflict, title, path, path_key,
                                                 content_hash, file_size, modified_ns, modified_at, indexed_at, status)
                           VALUES (?,?,?,?,0,?,?,?,?,?,?,?,?, 'ACTIVE')
                           ON CONFLICT(vault_id, path_key) DO UPDATE SET folder_id = excluded.folder_id,
                               frontmatter_id = excluded.frontmatter_id, title = excluded.title, path = excluded.path,
                               content_hash = excluded.content_hash, file_size = excluded.file_size, modified_ns = excluded.modified_ns,
                               modified_at = excluded.modified_at, indexed_at = excluded.indexed_at, status = 'ACTIVE'""",
                        (doc_id or str(uuid.uuid4()), vault_id, folder_ids.get(d["folder_key"]) if d["folder_key"] else None,
                         d["frontmatter_id"], d["title"], d["path"], d["path_key"], d["content_hash"], d["size"], d["mtime_ns"],
                         d["modified_at"], now))
                missing = [(now, vault_id, k) for k in prev_docs if k not in seen_doc_keys]
                conn.executemany("UPDATE documents SET status = 'MISSING', indexed_at = ? WHERE vault_id = ? AND path_key = ? AND status = 'ACTIVE'", missing)

                conn.execute("UPDATE documents SET id_conflict = 0 WHERE vault_id = ?", (vault_id,))
                conn.execute(
                    """UPDATE documents SET id_conflict = 1 WHERE vault_id = ? AND status = 'ACTIVE' AND frontmatter_id IN (
                         SELECT frontmatter_id FROM documents WHERE vault_id = ? AND status = 'ACTIVE' AND frontmatter_id IS NOT NULL
                         GROUP BY frontmatter_id HAVING COUNT(*) > 1)""", (vault_id, vault_id))
                conflict_count = conn.execute("SELECT COUNT(*) FROM documents WHERE vault_id = ? AND id_conflict = 1", (vault_id,)).fetchone()[0]
                missing_count = conn.execute("SELECT COUNT(*) FROM documents WHERE vault_id = ? AND status = 'MISSING'", (vault_id,)).fetchone()[0]
                conn.execute(
                    """UPDATE folders SET doc_count = (SELECT COUNT(*) FROM documents d WHERE d.folder_id = folders.folder_id AND d.status = 'ACTIVE')
                       WHERE vault_id = ?""", (vault_id,))
                conn.execute("UPDATE vaults SET status = 'CONNECTED', last_scanned_at = ?, updated_at = ? WHERE vault_id = ?", (now, now, vault_id))

        return {
            "vault_id": vault_id, "status": "CONNECTED",
            "folder_count": len(folders), "document_count": len(docs), "missing_count": missing_count,
            "id_conflict_count": conflict_count,
            "protected_skipped": stats["protected"], "unreadable_count": stats["unreadable"],
            "symlink_skipped": stats["symlinks"], "path_collisions": stats["collisions"],
        }

    def _walk(self, root: Path, prev_docs: dict[str, dict]) -> tuple[list[dict], list[dict], dict]:
        sys_excluded = set(self.config.system_excluded_dirs)
        pkeys = protected_keys(self.config.protected_top_dirs)
        stats = {"protected": [], "unreadable": 0, "unreadable_keys": [], "symlinks": 0, "collisions": 0}
        folders: list[dict] = []
        docs: list[dict] = []
        seen_doc: set[str] = set()
        seen_folder: set[str] = set()

        for current_root, dirnames, filenames in os.walk(root, topdown=True, followlinks=False):
            cur = Path(current_root)
            is_root = cur == root
            kept: list[str] = []
            for d in sorted(dirnames):
                p = cur / d
                if d in sys_excluded or d.startswith("."):
                    continue
                if _is_link(p):
                    stats["symlinks"] += 1
                    continue
                if (is_root and make_path_key(d) in pkeys) or is_digital_self_root(p):
                    stats["protected"].append(_nfc(d))      # 폴더 이름만 기록. 내용은 읽지 않는다.
                    continue
                kept.append(d)
            dirnames[:] = kept

            rel_dir = "" if is_root else _nfc(cur.relative_to(root).as_posix())
            dir_key = make_path_key(rel_dir) if rel_dir else None
            if rel_dir:
                if dir_key in seen_folder:
                    stats["collisions"] += 1
                    dirnames[:] = []
                    continue
                seen_folder.add(dir_key)
                parent = rel_dir.rsplit("/", 1)[0] if "/" in rel_dir else ""
                folders.append({"path": rel_dir, "path_key": dir_key, "name": _nfc(cur.name),
                                "parent_key": make_path_key(parent) if parent else None})

            for fname in sorted(filenames):
                if not fname.lower().endswith(".md") or fname.startswith(".") or fname.startswith(TEMP_PREFIX):
                    continue
                fpath = cur / fname
                rel_file = _nfc(f"{rel_dir}/{fname}" if rel_dir else fname)
                key = make_path_key(rel_file)
                if _is_link(fpath):
                    stats["symlinks"] += 1
                    continue
                if key in seen_doc:
                    stats["collisions"] += 1
                    continue
                seen_doc.add(key)
                try:
                    st = fpath.stat()
                    if not fpath.is_file():
                        continue
                    prev = prev_docs.get(key)
                    if prev and prev["file_size"] == st.st_size and prev["modified_ns"] == st.st_mtime_ns:
                        content_hash, title, fm_id = prev["content_hash"], prev["title"], prev["frontmatter_id"]
                    else:
                        content_hash = sha256_file(fpath)
                        with open(fpath, "rb") as fh:
                            head = fh.read(HEAD_READ_BYTES).decode("utf-8", errors="replace")
                        title, fm_id = extract_title_and_id(head, _nfc(fpath.stem))
                except OSError:
                    stats["unreadable"] += 1
                    stats["unreadable_keys"].append(key)
                    continue
                docs.append({
                    "path": rel_file, "path_key": key, "folder_key": dir_key, "title": title, "frontmatter_id": fm_id,
                    "content_hash": content_hash, "size": st.st_size, "mtime_ns": st.st_mtime_ns,
                    "modified_at": datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat(),
                })
        return folders, docs, stats

    # ------------------------------------------------------------ 조회
    def list_folders(self, vault_id: str) -> list[dict]:
        with db.session(self.db_path) as conn:
            rows = conn.execute(
                "SELECT folder_id, name, path, ai_excluded, doc_count FROM folders WHERE vault_id = ? AND is_deleted = 0 ORDER BY path",
                (vault_id,)).fetchall()
            eff = effective_ai_excluded(conn, vault_id)
            return [{**dict(r), "ai_excluded_effective": r["folder_id"] in eff} for r in rows]

    def set_ai_excluded(self, folder_id: str, excluded: bool) -> dict:
        with db.session(self.db_path) as conn:
            if not conn.execute("SELECT 1 FROM folders WHERE folder_id = ?", (folder_id,)).fetchone():
                raise NotFound("폴더를 찾을 수 없습니다.")
            with db.tx(conn):
                conn.execute("UPDATE folders SET ai_excluded = ? WHERE folder_id = ?", (1 if excluded else 0, folder_id))
        return {"folder_id": folder_id, "ai_excluded": bool(excluded)}

    def search_documents(self, vault_id: str, q: str = "", limit: int = 50) -> list[dict]:
        limit = max(1, min(int(limit), 200))
        like = "%" + q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        with db.session(self.db_path) as conn:
            rows = conn.execute(
                """SELECT document_id, title, path, modified_at, id_conflict FROM documents
                   WHERE vault_id = ? AND status = 'ACTIVE' AND (title LIKE ? ESCAPE '\\' OR path LIKE ? ESCAPE '\\')
                   ORDER BY path LIMIT ?""", (vault_id, like, like, limit)).fetchall()
            return [dict(r) for r in rows]

    def get_document(self, document_id: str) -> dict:
        with db.session(self.db_path) as conn:
            row = conn.execute("SELECT d.*, v.root_path FROM documents d JOIN vaults v ON v.vault_id = d.vault_id WHERE d.document_id = ?",
                               (document_id,)).fetchone()
        if not row:
            raise NotFound("문서를 찾을 수 없습니다.")
        info = {k: row[k] for k in ("document_id", "title", "path", "content_hash", "file_size", "modified_at", "status", "id_conflict")}
        try:
            abs_path = resolve_inside_vault(Path(row["root_path"]), row["path"])
            with open(abs_path, "rb") as fh:
                data = fh.read(PREVIEW_MAX_BYTES + 1)
        except (PathValidationError, OSError):
            info.update(content=None, truncated=False, readable=False)
            return info
        info.update(content=data[:PREVIEW_MAX_BYTES].decode("utf-8", errors="replace"), truncated=len(data) > PREVIEW_MAX_BYTES, readable=True)
        return info
