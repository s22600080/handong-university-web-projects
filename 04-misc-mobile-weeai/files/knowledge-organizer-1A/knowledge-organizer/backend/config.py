from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path

from backend.core.paths import DEFAULT_PROTECTED_TOP_DIRS

SYSTEM_EXCLUDED_DIRS = (".obsidian", ".trash", ".git", "node_modules", "__pycache__")


def _int_env(name: str, default: int, lo: int, hi: int) -> int:
    raw = os.getenv(name, "").strip()
    if raw.isdigit() and lo <= int(raw) <= hi:
        return int(raw)
    return default


@dataclass(frozen=True)
class AppConfig:
    project_root: Path
    data_dir: Path
    host: str = "127.0.0.1"          # 외부 네트워크 바인딩 금지: 변경 불가
    port: int = 8000
    protected_top_dirs: tuple[str, ...] = DEFAULT_PROTECTED_TOP_DIRS
    system_excluded_dirs: tuple[str, ...] = SYSTEM_EXCLUDED_DIRS
    max_source_bytes: int = 5 * 1024 * 1024
    backup_keep_days: int = 7
    # 외부 LLM (기본 꺼짐). 아래 네 값이 모두 갖춰져야 사용할 수 있다.
    llm_enabled: bool = False
    llm_api_key: str | None = field(default=None, repr=False)   # 환경변수에서만 읽고 응답·로그에 노출하지 않는다
    llm_model_analyze: str = ""
    llm_model_draft: str = ""
    llm_monthly_token_limit: int = 0
    llm_max_source_chars: int = 60_000

    @property
    def db_path(self) -> Path:
        return self.data_dir / "organizer.db"

    @property
    def backup_dir(self) -> Path:
        return self.data_dir / "backups"

    @property
    def frontend_dir(self) -> Path:
        return self.project_root / "frontend"

    @property
    def allowed_hosts(self) -> set[str]:
        return {f"127.0.0.1:{self.port}", f"localhost:{self.port}"}

    @property
    def allowed_origins(self) -> set[str]:
        return {f"http://127.0.0.1:{self.port}", f"http://localhost:{self.port}"}

    def llm_unavailable_reasons(self) -> list[str]:
        reasons: list[str] = []
        if not self.llm_enabled:
            reasons.append("KO_LLM_ENABLED=1 이 설정되지 않았습니다.")
        if not self.llm_api_key:
            reasons.append("ANTHROPIC_API_KEY 환경변수가 없습니다.")
        if not self.llm_model_analyze or not self.llm_model_draft:
            reasons.append("KO_LLM_MODEL_ANALYZE / KO_LLM_MODEL_DRAFT 모델 이름이 설정되지 않았습니다.")
        if self.llm_monthly_token_limit <= 0:
            reasons.append("KO_LLM_MONTHLY_TOKEN_LIMIT(월 토큰 한도)이 설정되지 않았습니다.")
        return reasons

    @property
    def llm_available(self) -> bool:
        return not self.llm_unavailable_reasons()

    @classmethod
    def from_env(cls, project_root: Path) -> "AppConfig":
        data_dir = Path(os.getenv("KO_DATA_DIR", "").strip() or (project_root / "data"))
        extra = tuple(x.strip() for x in os.getenv("KO_PROTECTED_TOP_DIRS", "").split(",") if x.strip())
        # 기본 보호 폴더는 환경변수로 제거할 수 없다 (추가만 가능).
        protected = tuple(dict.fromkeys(DEFAULT_PROTECTED_TOP_DIRS + extra))
        return cls(
            project_root=project_root,
            data_dir=data_dir,
            port=_int_env("KO_PORT", 8000, 1024, 65535),
            protected_top_dirs=protected,
            backup_keep_days=_int_env("KO_BACKUP_KEEP_DAYS", 7, 1, 365),
            llm_enabled=os.getenv("KO_LLM_ENABLED", "").strip() == "1",
            llm_api_key=os.getenv("ANTHROPIC_API_KEY", "").strip() or None,
            llm_model_analyze=os.getenv("KO_LLM_MODEL_ANALYZE", "").strip(),
            llm_model_draft=os.getenv("KO_LLM_MODEL_DRAFT", "").strip(),
            llm_monthly_token_limit=_int_env("KO_LLM_MONTHLY_TOKEN_LIMIT", 0, 0, 2_000_000_000),
        )
