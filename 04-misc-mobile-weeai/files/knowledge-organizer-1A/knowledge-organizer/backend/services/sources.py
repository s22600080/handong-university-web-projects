"""입력 원본 등록. 원본(raw_text)은 정규화·분석 결과와 분리해 보존하고, 같은 원본을 조용히 덮어쓰지 않는다."""
from __future__ import annotations

import uuid
from pathlib import Path

from backend.config import AppConfig
from backend.core.clock import utc_now
from backend.core.hashing import sha256_text
from backend.db import database as db
from backend.errors import AppError, NotFound


def normalize_text(raw: str) -> str:
    return raw.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n").strip()


def decode_txt(data: bytes) -> tuple[str, str]:
    """UTF-8(BOM 허용)을 먼저 시도하고, 실패하면 CP949(한국어 Windows 메모장 기본값)를 시도한다."""
    for enc in ("utf-8-sig", "cp949"):
        try:
            return data.decode(enc), ("utf-8" if enc == "utf-8-sig" else "cp949")
        except UnicodeDecodeError:
            continue
    raise AppError("지원하지 않는 인코딩입니다. UTF-8 또는 CP949(EUC-KR)로 저장한 .txt 만 읽을 수 있습니다.", code="ENCODING_ERROR")


class SourceService:
    def __init__(self, config: AppConfig):
        self.config = config
        self.db_path = config.db_path

    def register_text(self, vault_id: str, input_type: str, filename: str | None, raw_text: str, encoding: str = "utf-8") -> dict:
        if input_type not in ("TXT", "PASTE"):
            raise AppError("입력 유형은 TXT 또는 PASTE 여야 합니다.", code="INVALID_INPUT_TYPE")
        if "\x00" in raw_text:
            raise AppError("바이너리로 보이는 파일입니다 (NUL 문자 포함).", code="BINARY_CONTENT")
        normalized = normalize_text(raw_text)
        if not normalized:
            raise AppError("공백만 있는 본문은 입력할 수 없습니다.", code="EMPTY_TEXT")
        if len(normalized.encode("utf-8")) > self.config.max_source_bytes:
            raise AppError(f"본문이 {self.config.max_source_bytes // (1024 * 1024)}MB를 넘습니다.", code="SOURCE_TOO_LARGE")
        content_hash = sha256_text(normalized)
        safe_name = Path(filename).name[:200] if filename else None
        now = utc_now()
        with db.session(self.db_path) as conn:
            if not conn.execute("SELECT 1 FROM vaults WHERE vault_id = ?", (vault_id,)).fetchone():
                raise NotFound("대상 Vault 를 찾을 수 없습니다.", code="VAULT_NOT_FOUND")
            existing = conn.execute(
                "SELECT source_id, created_at FROM sources WHERE vault_id = ? AND content_hash = ?", (vault_id, content_hash)
            ).fetchone()
            if existing:
                jobs = [r["job_id"] for r in conn.execute(
                    "SELECT job_id FROM jobs WHERE source_id = ? ORDER BY created_at", (existing["source_id"],))]
                return {"source_id": existing["source_id"], "content_hash": content_hash, "is_duplicate": True,
                        "existing_job_ids": jobs, "created_at": existing["created_at"], "encoding": encoding}
            source_id = str(uuid.uuid4())
            with db.tx(conn):
                conn.execute(
                    """INSERT INTO sources(source_id, vault_id, input_type, filename, raw_text, normalized_text,
                                           content_hash, encoding, status, created_at)
                       VALUES (?,?,?,?,?,?,?,?, 'STORED', ?)""",
                    (source_id, vault_id, input_type, safe_name, raw_text, normalized, content_hash, encoding, now),
                )
        return {"source_id": source_id, "content_hash": content_hash, "is_duplicate": False,
                "existing_job_ids": [], "created_at": now, "encoding": encoding}

    def register_txt_bytes(self, vault_id: str, filename: str | None, data: bytes) -> dict:
        if not (filename or "").lower().endswith(".txt"):
            raise AppError(".txt 파일만 지원합니다.", code="UNSUPPORTED_FILE_TYPE")
        if not data:
            raise AppError("빈 파일입니다.", code="EMPTY_TEXT")
        if len(data) > self.config.max_source_bytes:
            raise AppError(f"파일이 {self.config.max_source_bytes // (1024 * 1024)}MB를 넘습니다.", code="SOURCE_TOO_LARGE")
        text, enc = decode_txt(data)
        return self.register_text(vault_id, "TXT", filename, text, encoding=enc)

    def get(self, source_id: str) -> dict:
        with db.session(self.db_path) as conn:
            row = conn.execute(
                "SELECT source_id, vault_id, input_type, filename, content_hash, encoding, status, created_at, "
                "length(normalized_text) AS char_count FROM sources WHERE source_id = ?", (source_id,)).fetchone()
            if not row:
                raise NotFound("원본 자료를 찾을 수 없습니다.")
            return dict(row)
