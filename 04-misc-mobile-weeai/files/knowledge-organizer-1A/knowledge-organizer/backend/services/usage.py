from __future__ import annotations

from datetime import datetime, timezone
import sqlite3
import uuid

from backend.core.clock import utc_now


def month_start_iso() -> str:
    n = datetime.now(timezone.utc)
    return n.replace(day=1, hour=0, minute=0, second=0, microsecond=0).isoformat()


def month_total_tokens(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT COALESCE(SUM(input_tokens + output_tokens), 0) FROM llm_usage WHERE created_at >= ?",
                       (month_start_iso(),)).fetchone()
    return int(row[0])


def record_usage(conn: sqlite3.Connection, job_id: str, stage: str, model: str, input_tokens: int, output_tokens: int) -> None:
    conn.execute("INSERT INTO llm_usage(usage_id, job_id, stage, model, input_tokens, output_tokens, created_at) VALUES (?,?,?,?,?,?,?)",
                 (str(uuid.uuid4()), job_id, stage, model, int(input_tokens), int(output_tokens), utc_now()))


def usage_summary(conn: sqlite3.Connection, limit: int) -> dict:
    used = month_total_tokens(conn)
    by_stage = [dict(r) for r in conn.execute(
        "SELECT stage, model, COUNT(*) AS calls, SUM(input_tokens) AS input_tokens, SUM(output_tokens) AS output_tokens "
        "FROM llm_usage WHERE created_at >= ? GROUP BY stage, model", (month_start_iso(),))]
    return {"month_used_tokens": used, "monthly_limit": limit, "remaining": max(0, limit - used) if limit else None, "by_stage": by_stage}
