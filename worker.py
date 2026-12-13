import os
from datetime import datetime
from pathlib import Path
from apscheduler.schedulers.blocking import BlockingScheduler


def _load_dotenv(env_path: str = "/app/.env") -> None:
    """컨테이너 재시작 시 최신 .env 값을 항상 반영합니다."""
    p = Path(env_path)
    if not p.is_file():
        return
    for raw_line in p.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key:
            os.environ[key] = val


def _is_enabled(env_name: str, default: bool = False) -> bool:
    raw = os.getenv(env_name, "").strip().lower()
    if not raw:
        return default
    return raw in ("1", "true", "yes", "on")


_load_dotenv()

from push_server import start_push_server
from jobs.nas_log_monitor import check_nas_logs, init_log_monitor, send_weekly_heartbeat
from jobs.monthly_bank_rates import send_monthly_bank_rates


def main():
    tz = os.getenv("TZ", "Asia/Seoul").strip() or "Asia/Seoul"
    scheduler = BlockingScheduler(timezone=tz)

    # 1) 선택 옵션: NAS 이상 로그 감시 (ENABLE_LOG_MONITOR=true 일 때만 활성화)
    if _is_enabled("ENABLE_LOG_MONITOR", default=False):
        init_log_monitor()
        scheduler.add_job(check_nas_logs, "interval", minutes=5, id="nas_log_monitor")
        if _is_enabled("ENABLE_WEEKLY_HEARTBEAT", default=True):
            scheduler.add_job(
                send_weekly_heartbeat,
                "cron",
                day_of_week="fri",
                hour=int(os.getenv("HEARTBEAT_HOUR", "13")),
                minute=0,
                id="weekly_heartbeat",
            )
        print("[worker] NAS 로그 감시 활성화됨")

    # 2) 선택 옵션: 한국 시중은행 1년 예금 금리 월간 브리핑 (ENABLE_BANK_RATES=true 일 때만 활성화)
    if _is_enabled("ENABLE_BANK_RATES", default=False):
        scheduler.add_job(
            send_monthly_bank_rates,
            "cron",
            day=int(os.getenv("BANK_RATES_DAY", "1")),
            hour=int(os.getenv("BANK_RATES_HOUR", "13")),
            minute=5,
            id="monthly_bank_rates",
        )
        print("[worker] 월간 시중은행 예금 금리 브리핑 활성화됨")

    push_server = start_push_server()

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print(f"[worker] Personal NAS AI Assistant 시작 ({now}, TZ={tz})")

    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        push_server.shutdown()
        print("[worker] Personal NAS AI Assistant 종료")


if __name__ == "__main__":
    main()
