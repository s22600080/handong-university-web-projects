# Curriculum Routine Backend API & Rule Engine (FastAPI + PostgreSQL)
# 실행 방법:
#   pip install fastapi uvicorn psycopg[binary] pydantic passlib[argon2] pyjwt
#   DATABASE_URL=postgresql://user:pass@localhost:5432/curriculum uvicorn backend_app:app --reload

import os
import json
from datetime import datetime, date, time, timedelta, timezone
from typing import Optional, List, Dict, Any
from uuid import UUID, uuid4

from fastapi import FastAPI, HTTPException, Depends, Header, status
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
import psycopg
from psycopg.rows import dict_row

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/curriculum_routine")

app = FastAPI(title="Curriculum Routine API v2.1", version="2.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

def get_db():
    with psycopg.connect(DATABASE_URL, row_factory=dict_row) as conn:
        yield conn

# ───────── 인증·소유권 헬퍼 (개발용 헤더 또는 JWT 확장 포인트) ─────────
def get_current_user_id(x_user_id: Optional[str] = Header(None)) -> UUID:
    if not x_user_id:
        raise HTTPException(status_code=401, detail="X-User-Id 또는 Bearer 토큰이 필요합니다.")
    try:
        return UUID(x_user_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="유효하지 않은 사용자 ID 형식입니다.")

# ───────── DTO 스키마 ─────────
class CurriculumCreate(BaseModel):
    name: str = Field(..., max_length=40)
    color: str = "#4c7ef3"
    target_end_date: Optional[date] = None

class TaskCreate(BaseModel):
    curriculum_id: UUID
    segment_id: Optional[UUID] = None
    title: str = Field(..., max_length=40)
    total_minutes: int = Field(..., ge=10, le=3000)
    chunk_minutes: int = Field(30, ge=10, le=240)
    deadline_date: Optional[date] = None

class ExecutionLogCreate(BaseModel):
    slot_id: UUID
    session_id: Optional[UUID] = None
    completion_ratio: float = Field(..., ge=0.0, le=1.0)
    actual_minutes: int = Field(..., ge=0)
    perceived_difficulty: Optional[str] = Field(None, pattern="^(EASY|NORMAL|HARD)$")
    memo: Optional[str] = None

class DryRunRequest(BaseModel):
    from_date: date
    only_task_ids: Optional[List[UUID]] = None

class ApplyPlanRequest(BaseModel):
    from_date: date
    selected_task_ids: List[UUID]

# ───────── 규칙 엔진 핵심 유틸 ─────────
def get_service_date(dt_utc: datetime, boundary_hour: int = 4) -> date:
    shifted = dt_utc - timedelta(hours=boundary_hour)
    return shifted.date()

def verify_total_invariant(cur, user_id: UUID):
    """불변식 검증: total_minutes = PLANNED 슬롯 합 + 실제 완료 합 + remaining_minutes"""
    cur.execute("""
        SELECT t.task_id, t.title, t.total_minutes, t.remaining_minutes,
               COALESCE((SELECT sum(s.planned_minutes) FROM slots s
                         WHERE s.task_id = t.task_id AND s.slot_type = 'STUDY'
                           AND s.status IN ('PLANNED','CONFIRMED','IN_PROGRESS','PENDING_TRIAGE')
                           AND s.deleted_at IS NULL), 0) AS planned_sum,
               COALESCE((SELECT sum(l.actual_minutes) FROM execution_logs l
                         JOIN slots s ON s.slot_id = l.slot_id
                         WHERE s.task_id = t.task_id AND s.slot_type = 'STUDY'
                           AND l.reverted_at IS NULL), 0) AS done_sum
        FROM tasks t
        WHERE t.user_id = %s AND t.deleted_at IS NULL
    """, (user_id,))
    for row in cur.fetchall():
        expected = row["planned_sum"] + row["done_sum"] + row["remaining_minutes"]
        if expected != row["total_minutes"]:
            raise HTTPException(
                status_code=409,
                detail=f"학습량 총량 불변식 위반({row['title']}): 전체 {row['total_minutes']} != 합계 {expected}"
            )

# ───────── API 엔드포인트 ─────────
@app.get("/health")
def health_check():
    return {"status": "ok", "version": "2.1.0"}

@app.post("/api/v1/curricula")
def create_curriculum(body: CurriculumCreate, user_id: UUID = Depends(get_current_user_id), conn=Depends(get_db)):
    with conn.transaction():
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO curricula (user_id, name, color, target_end_date)
                VALUES (%s, %s, %s, %s)
                RETURNING *
            """, (user_id, body.name, body.color, body.target_end_date))
            curriculum = cur.fetchone()
            # 2계층 UI 호환을 위한 기본 단원(Default Segment) 자동 생성
            cur.execute("""
                INSERT INTO segments (user_id, curriculum_id, title, is_default, position)
                VALUES (%s, %s, '기본 단원', true, 0)
                RETURNING segment_id
            """, (user_id, curriculum["curriculum_id"]))
            seg = cur.fetchone()
            curriculum["default_segment_id"] = seg["segment_id"]
            return curriculum

@app.post("/api/v1/tasks")
def create_task(body: TaskCreate, user_id: UUID = Depends(get_current_user_id), conn=Depends(get_db)):
    with conn.transaction():
        with conn.cursor() as cur:
            seg_id = body.segment_id
            if not seg_id:
                cur.execute("""
                    SELECT segment_id FROM segments
                    WHERE curriculum_id = %s AND user_id = %s AND deleted_at IS NULL
                    ORDER BY is_default DESC, position ASC LIMIT 1
                """, (body.curriculum_id, user_id))
                row = cur.fetchone()
                if not row:
                    raise HTTPException(status_code=404, detail="커리큘럼 또는 단원을 찾을 수 없습니다.")
                seg_id = row["segment_id"]

            cur.execute("""
                INSERT INTO tasks (user_id, segment_id, title, total_minutes, chunk_minutes, remaining_minutes, deadline_date)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                RETURNING *
            """, (user_id, seg_id, body.title, body.total_minutes, min(body.chunk_minutes, body.total_minutes),
                   body.total_minutes, body.deadline_date))
            task = cur.fetchone()
            verify_total_invariant(cur, user_id)
            return task

@app.post("/api/v1/execution-logs")
def record_execution_log(
    body: ExecutionLogCreate,
    idempotency_key: str = Header(..., alias="Idempotency-Key"),
    user_id: UUID = Depends(get_current_user_id),
    conn=Depends(get_db),
):
    with conn.transaction():
        with conn.cursor() as cur:
            # 1. 멱등성 검사
            cur.execute("SELECT * FROM execution_logs WHERE user_id = %s AND idempotency_key = %s", (user_id, idempotency_key))
            existing = cur.fetchone()
            if existing:
                return {"idempotent": True, "log": existing}

            # 2. 슬롯 소유권 및 상태 확인
            cur.execute("SELECT * FROM slots WHERE slot_id = %s AND user_id = %s FOR UPDATE", (body.slot_id, user_id))
            slot = cur.fetchone()
            if not slot:
                raise HTTPException(status_code=404, detail="슬롯을 찾을 수 없습니다.")

            # 3. 완료율 및 상태 판정
            result_enum = "COMPLETE" if body.completion_ratio >= 1.0 else ("PARTIAL" if body.completion_ratio > 0 else "FAILED")
            next_status = "DONE" if body.completion_ratio > 0 else "MISSED"

            cur.execute("""
                UPDATE slots SET status = %s WHERE slot_id = %s RETURNING *
            """, (next_status, body.slot_id))

            cur.execute("""
                INSERT INTO execution_logs (slot_id, user_id, session_id, completion_ratio, actual_minutes, result, perceived_difficulty, memo, idempotency_key)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING *
            """, (body.slot_id, user_id, body.session_id, body.completion_ratio, body.actual_minutes,
                   result_enum, body.perceived_difficulty, body.memo, idempotency_key))
            log_row = cur.fetchone()

            # 4. 부분 완료 잔여 분량 처리
            rem = slot["planned_minutes"] - body.actual_minutes
            if slot["slot_type"] == "STUDY" and rem > 0 and slot["task_id"]:
                cur.execute("""
                    UPDATE tasks SET remaining_minutes = remaining_minutes + %s, version = version + 1
                    WHERE task_id = %s
                """, (rem, slot["task_id"]))

            # 5. 100% 완료 시 세이브 적립 (+10분, 사용자 전체 상한 240분)
            if slot["slot_type"] == "STUDY" and body.completion_ratio >= 1.0:
                cur.execute("SELECT COALESCE(sum(amount_minutes), 0) AS bal FROM save_ledger WHERE user_id = %s", (user_id,))
                bal = cur.fetchone()["bal"]
                earn = min(10, max(0, 240 - bal))
                if earn > 0:
                    cur.execute("""
                        INSERT INTO save_ledger (user_id, transaction_type, amount_minutes, related_slot_id, related_log_id, idempotency_key)
                        VALUES (%s, 'EARN', %s, %s, %s, %s)
                    """, (user_id, earn, body.slot_id, log_row["execution_log_id"], f"{idempotency_key}:earn"))

            verify_total_invariant(cur, user_id)
            return {"idempotent": False, "log": log_row}

@app.post("/api/v1/slots/{slot_id}/revert")
def revert_slot_record(
    slot_id: UUID,
    idempotency_key: str = Header(..., alias="Idempotency-Key"),
    user_id: UUID = Depends(get_current_user_id),
    conn=Depends(get_db),
):
    """기록 되돌리기 연쇄 롤백 (파생 슬롯 검증 -> 세이브 REVERT -> 원복)"""
    with conn.transaction():
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM slots WHERE slot_id = %s AND user_id = %s FOR UPDATE", (slot_id, user_id))
            slot = cur.fetchone()
            if not slot or slot["status"] not in ("DONE", "MISSED", "PENDING_TRIAGE"):
                raise HTTPException(status_code=400, detail="되돌릴 수 있는 기록 상태가 아닙니다.")

            # 1. 이미 기록된 파생 슬롯이 있는지 검사
            cur.execute("""
                SELECT title FROM slots
                WHERE origin_slot_id = %s AND status IN ('DONE', 'MISSED') AND deleted_at IS NULL
            """, (slot_id,))
            blocked = cur.fetchall()
            if blocked:
                names = ", ".join(r["title"] for r in blocked)
                raise HTTPException(status_code=409, detail=f"이미 기록된 후속 슬롯({names})을 먼저 되돌려야 합니다.")

            # 2. 유효 실행 기록 조회 및 reverted_at 마킹
            cur.execute("SELECT * FROM execution_logs WHERE slot_id = %s AND reverted_at IS NULL FOR UPDATE", (slot_id,))
            log_row = cur.fetchone()
            if log_row:
                cur.execute("UPDATE execution_logs SET reverted_at = now() WHERE execution_log_id = %s", (log_row["execution_log_id"],))
                # 미실행/부분완료로 remaining_minutes에 환원되었던 분량 회수
                rem = slot["planned_minutes"] - log_row["actual_minutes"]
                if slot["slot_type"] == "STUDY" and rem > 0 and slot["task_id"]:
                    cur.execute("UPDATE tasks SET remaining_minutes = remaining_minutes - %s WHERE task_id = %s", (rem, slot["task_id"]))

                # 3. 세이브 원장 REVERT 보정
                cur.execute("SELECT COALESCE(sum(amount_minutes), 0) AS net FROM save_ledger WHERE related_log_id = %s", (log_row["execution_log_id"],))
                net_save = cur.fetchone()["net"]
                if net_save != 0:
                    cur.execute("""
                        INSERT INTO save_ledger (user_id, transaction_type, amount_minutes, related_slot_id, related_log_id, idempotency_key)
                        VALUES (%s, 'REVERT', %s, %s, %s, %s)
                    """, (user_id, -net_save, slot_id, log_row["execution_log_id"], f"{idempotency_key}:revert"))

            # 4. 미기록 파생 슬롯 삭제
            cur.execute("UPDATE slots SET deleted_at = now() WHERE origin_slot_id = %s AND status = 'PLANNED'", (slot_id,))

            # 5. 슬롯 상태 PLANNED 복귀
            cur.execute("UPDATE slots SET status = 'PLANNED' WHERE slot_id = %s RETURNING *", (slot_id,))
            restored = cur.fetchone()
            verify_total_invariant(cur, user_id)
            return {"status": "reverted", "slot": restored}
