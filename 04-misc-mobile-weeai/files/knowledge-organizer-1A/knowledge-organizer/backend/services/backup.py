"""SQLite 백업. sqlite3 백업 API 로 일관된 사본을 만들고 integrity_check 로 검증한다."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import re
import sqlite3

from backend.config import AppConfig
from backend.errors import AppError

_NAME = re.compile(r"^organizer-(\d{8})-(\d{6})\.db$")


def select_backups_to_delete(names: list[str], keep_days: int, keep_weeks: int = 4) -> list[str]:
    """보존 규칙: 날짜별로 가장 최근 백업 하나만 남기고 최근 keep_days 일을 유지(일 단위),
    그보다 오래된 것은 ISO 주 단위로 가장 최근 하나씩 최근 keep_weeks 주만 유지(주 단위)."""
    by_day: dict[str, list[str]] = {}
    for n in names:
        m = _NAME.match(n)
        if m:
            by_day.setdefault(m.group(1), []).append(n)
    days = sorted(by_day, reverse=True)
    keep: set[str] = set()
    for day in days[:keep_days]:
        keep.add(sorted(by_day[day])[-1])
    weeks: dict[tuple[int, int], str] = {}
    for day in days[keep_days:]:
        d = datetime.strptime(day, "%Y%m%d")
        iso = d.isocalendar()
        key = (iso[0], iso[1])
        newest = sorted(by_day[day])[-1]
        if key not in weeks or newest > weeks[key]:
            weeks[key] = newest
    for key in sorted(weeks, reverse=True)[:keep_weeks]:
        keep.add(weeks[key])
    return sorted(n for n in names if _NAME.match(n) and n not in keep)


def backup_database(config: AppConfig) -> dict:
    config.backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    dest = config.backup_dir / f"organizer-{stamp}.db"
    src = sqlite3.connect(str(config.db_path))
    try:
        dst = sqlite3.connect(str(dest))
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()
    check = sqlite3.connect(str(dest))
    try:
        ok = check.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        check.close()
    if ok != "ok":
        dest.unlink(missing_ok=True)
        raise AppError("백업 파일 무결성 검사에 실패했습니다. 백업을 폐기했습니다.", code="BACKUP_INTEGRITY_FAILED", status_code=500)
    names = [p.name for p in config.backup_dir.iterdir() if p.is_file()]
    removed = select_backups_to_delete(names, config.backup_keep_days, 4)
    for n in removed:
        (config.backup_dir / n).unlink(missing_ok=True)
    return {"backup_file": dest.name, "integrity": ok, "removed_old": removed}
