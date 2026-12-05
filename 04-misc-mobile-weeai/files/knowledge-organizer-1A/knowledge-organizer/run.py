"""Knowledge Organizer 실행기. 127.0.0.1 에서만 듣는다(외부 바인딩 옵션 없음)."""
from __future__ import annotations

import logging
import os
import sys
import threading
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import uvicorn  # noqa: E402

from backend.config import AppConfig  # noqa: E402
from backend.main import create_app   # noqa: E402


def main() -> None:
    cfg = AppConfig.from_env(ROOT)
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    (cfg.data_dir / "logs").mkdir(exist_ok=True)
    logging.basicConfig(filename=str(cfg.data_dir / "logs" / "app.log"), level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s %(message)s", encoding="utf-8")
    app = create_app(cfg)
    url = f"http://127.0.0.1:{cfg.port}/"
    print("=" * 60)
    print(" Knowledge Organizer 1-A")
    print(f" 주소      : {url}")
    print(f" 데이터    : {cfg.data_dir}")
    print(f" 보호 폴더 : {', '.join(cfg.protected_top_dirs)} (읽기·쓰기·AI 전송 모두 제외)")
    print(f" 외부 LLM  : {'사용 가능(전송 전 동의 필요)' if cfg.llm_available else '꺼짐'}")
    print(" 종료: Ctrl+C")
    print("=" * 60)
    if os.getenv("KO_NO_BROWSER") != "1":
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    uvicorn.run(app, host="127.0.0.1", port=cfg.port, log_level="warning")


if __name__ == "__main__":
    main()
