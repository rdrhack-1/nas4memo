import ipaddress
import json
import os
import re
import time
from datetime import datetime
from pathlib import Path

from notify import send_push

HOST_LOG_DIR = Path(os.getenv("HOST_LOG_DIR", "/host_log"))
STATE_FILE = Path("/app/state/log_offsets.json")

# 시놀로지 NAS 주요 텍스트 로그 경로 (존재하는 파일만 자동 감시)
TARGET_LOG_FILES = [
    "auth.log",
    "messages",
    "kern.log",
    "syslog.log",
    "synolog/synosys.log",
    "synolog/synoconn.log",
]

# 이상 현상 감지 규칙 (카테고리별 정규식)
ANOMALY_RULES = [
    (
        "disk",
        "디스크/RAID 이상",
        5,
        re.compile(
            r"(I/O error|blk_update_request|degraded|SMART\s+error|bad\s+sector|"
            r"ata\d+\.\d+:.*error|md\d+.*fail|volume.*crashed|read\s+error|write\s+error)",
            re.IGNORECASE,
        ),
    ),
    (
        "system",
        "시스템/메모리/온도 이상",
        5,
        re.compile(
            r"(Out of memory|oom-killer|Killed process|Kernel panic|Call Trace|"
            r"segfault at|critical temperature|overheat|thermal shutdown|power failure)",
            re.IGNORECASE,
        ),
    ),
    (
        "security",
        "내 계정 로그인 실패 감지",
        5,
        re.compile(
            r"(Failed password|authentication failure|Failed to log in|failed to sign in|"
            r"Too many authentication failures)",
            re.IGNORECASE,
        ),
    ),
]

CATEGORY_META = {key: (label, prio) for key, label, prio, _ in ANOMALY_RULES}

# 오탐(노이즈) 제외 패턴
IGNORE_PATTERN = re.compile(
    r"(nas-worker|push_api|CRON\[|pam_unix\(cron:session\)|ntfy)",
    re.IGNORECASE,
)

# auth.log에서 IP(rhost/from)와 계정명(user/for/[...]) 추출용
IP_PATTERN = re.compile(r"(?:rhost=|from\s+\[?)([0-9a-fA-F.:]+)")
USER_PATTERN = re.compile(r"(?:user=|for\s+(?:invalid\s+user\s+)?|User\s+\[)([A-Za-z0-9._-]+)")

# 한 번 실행 시 파일당 최대 읽기 바이트 (초과 시 최신 구간만 읽기)
MAX_READ_BYTES = 512 * 1024
MAX_PENDING_SAMPLES_PER_CAT = 10


def _get_watch_users() -> list[str]:
    raw = os.getenv("WATCH_USERS", "")
    return [u.strip().lower() for u in raw.split(",") if u.strip()]


def _get_alert_window() -> tuple[int, int]:
    """알림 허용 시간대 (시작 시, 종료 시). 기본값: 13시 ~ 16시 (13:00 ~ 15:59)."""
    start_h = int(os.getenv("ALERT_START_HOUR", "13"))
    end_h = int(os.getenv("ALERT_END_HOUR", "16"))
    return start_h, end_h


def _get_cooldown_seconds() -> int:
    """허용 시간대 내 같은 카테고리 재알림 쿨다운 (초). 기본값: 60분."""
    minutes = int(os.getenv("ALERT_COOLDOWN_MINUTES", "60"))
    return max(0, minutes * 60)


def _is_within_alert_window(now: datetime) -> bool:
    start_h, end_h = _get_alert_window()
    if start_h <= end_h:
        return start_h <= now.hour < end_h
    return now.hour >= start_h or now.hour < end_h


def _matches_watched_user(line: str, watch_users: list[str]) -> str | None:
    """보안 로그 줄에 감시 대상 계정명이 포함되어 있으면 해당 계정명을 반환합니다."""
    if not watch_users:
        return None
    m = USER_PATTERN.search(line)
    if m and m.group(1).lower() in watch_users:
        return m.group(1)
    lowered = line.lower()
    for user in watch_users:
        if re.search(rf"(?<![a-z0-9._-]){re.escape(user)}(?![a-z0-9._-])", lowered):
            return user
    return None


def _is_internal_ip(line: str) -> bool:
    """로그의 접속 IP가 내부 사설망(192.168.x.x, 10.x.x.x, 172.16~31.x.x, localhost)인지 확인합니다."""
    m = IP_PATTERN.search(line)
    if not m:
        return False
    try:
        ip_obj = ipaddress.ip_address(m.group(1))
        return ip_obj.is_private or ip_obj.is_loopback
    except ValueError:
        return False


def _format_security_line(rel_name: str, line: str, matched_user: str) -> str:
    ip_match = IP_PATTERN.search(line)
    ip_str = ip_match.group(1) if ip_match else "IP 미상"
    ts_match = re.match(r"^(\S+)", line)
    ts_str = ts_match.group(1) if ts_match else ""
    return f"[{rel_name}] 계정={matched_user}, IP={ip_str} ({ts_str})"


def _load_state() -> dict:
    if not STATE_FILE.exists():
        return {"files": {}, "last_sent": {}, "pending": {}}
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        # 구버전 상태 파일 호환
        if "files" not in data:
            return {"files": data, "last_sent": {}, "pending": {}}
        data.setdefault("last_sent", {})
        data.setdefault("pending", {})
        return data
    except Exception:
        return {"files": {}, "last_sent": {}, "pending": {}}


def _save_state(state: dict) -> None:
    try:
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        STATE_FILE.write_text(
            json.dumps(state, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception as e:
        print(f"[nas_log_monitor] 상태 저장 실패: {e}")


def _is_text_file(path: Path) -> bool:
    try:
        with path.open("rb") as f:
            sample = f.read(512)
        return b"\x00" not in sample
    except Exception:
        return False


def _discover_log_files() -> list[Path]:
    if not HOST_LOG_DIR.exists():
        return []
    found = []
    for rel in TARGET_LOG_FILES:
        p = HOST_LOG_DIR / rel
        if p.is_file() and _is_text_file(p):
            found.append(p)
    return found


def init_log_monitor() -> None:
    """워커 시작 시 감시 대상 로그를 확인하고, 처음 보는 파일은 현재 끝 위치로 초기화합니다."""
    if not HOST_LOG_DIR.exists():
        print(f"[nas_log_monitor] 경고: {HOST_LOG_DIR} 경로가 마운트되지 않았습니다.")
        return

    files = _discover_log_files()
    state = _load_state()
    file_state = state["files"]
    changed = False

    for path in files:
        key = str(path)
        if key not in file_state:
            try:
                st = path.stat()
                file_state[key] = {"inode": st.st_ino, "offset": st.st_size}
                changed = True
            except Exception as e:
                print(f"[nas_log_monitor] 초기화 실패 ({path}): {e}")

    if changed:
        _save_state(state)

    names = [str(p.relative_to(HOST_LOG_DIR)) for p in files]
    watch_users = _get_watch_users()
    start_h, end_h = _get_alert_window()
    cooldown_min = _get_cooldown_seconds() // 60
    print(
        f"[nas_log_monitor] 감시 대상 로그 ({len(names)}개): "
        f"{', '.join(names) if names else '없음'} | "
        f"감시 계정: {', '.join(watch_users)} | "
        f"알림 허용: {start_h:02d}:00~{end_h:02d}:00 (쿨다운 {cooldown_min}분)"
    )


def _merge_pending(pending: dict, new_findings: dict[str, list[str]]) -> None:
    """새로 감지된 이상 로그를 보류 큐(pending)에 누적합니다."""
    for cat_key, lines in new_findings.items():
        bucket = pending.setdefault(cat_key, {"count": 0, "samples": []})
        bucket["count"] += len(lines)
        for item in lines:
            if len(bucket["samples"]) < MAX_PENDING_SAMPLES_PER_CAT:
                bucket["samples"].append(item)


def check_nas_logs() -> None:
    """마지막 확인 이후 새로 기록된 NAS 로그에서 이상 현상을 탐지해 허용 시간대에만 ntfy로 알립니다."""
    if not HOST_LOG_DIR.exists():
        return

    files = _discover_log_files()
    if not files:
        return

    state = _load_state()
    file_state = state["files"]
    last_sent = state["last_sent"]
    pending = state["pending"]

    watch_users = _get_watch_users()
    new_findings: dict[str, list[str]] = {}

    for path in files:
        key = str(path)
        rel_name = str(path.relative_to(HOST_LOG_DIR))
        try:
            st = path.stat()
        except Exception:
            continue

        prev = file_state.get(key)
        if prev is None:
            file_state[key] = {"inode": st.st_ino, "offset": st.st_size}
            continue

        offset = prev.get("offset", 0)
        if prev.get("inode") != st.st_ino or st.st_size < offset:
            offset = 0

        if st.st_size == offset:
            continue

        read_start = offset
        if st.st_size - read_start > MAX_READ_BYTES:
            read_start = st.st_size - MAX_READ_BYTES

        try:
            with path.open("rb") as f:
                f.seek(read_start)
                chunk = f.read()
                new_offset = f.tell()
        except Exception as e:
            print(f"[nas_log_monitor] 읽기 실패 ({rel_name}): {e}")
            continue

        file_state[key] = {"inode": st.st_ino, "offset": new_offset}

        text = chunk.decode("utf-8", errors="replace")
        for line in text.splitlines():
            clean = line.strip()
            if not clean or IGNORE_PATTERN.search(clean):
                continue

            for cat_key, _, _, pattern in ANOMALY_RULES:
                if not pattern.search(clean):
                    continue

                if cat_key == "security":
                    if _is_internal_ip(clean):
                        break
                    matched_user = _matches_watched_user(clean, watch_users)
                    if not matched_user:
                        break
                    entry = _format_security_line(rel_name, clean, matched_user)
                else:
                    entry = f"[{rel_name}] {clean[:140]}"

                new_findings.setdefault(cat_key, []).append(entry)
                break

    # 새로 감지된 내역을 보류 큐에 합침
    if new_findings:
        _merge_pending(pending, new_findings)

    if not pending:
        _save_state(state)
        return

    now_dt = datetime.now()
    start_h, end_h = _get_alert_window()

    # 허용 시간대(13:00 ~ 16:00) 밖이면 발송하지 않고 보류 유지
    if not _is_within_alert_window(now_dt):
        pending_total = sum(b.get("count", 0) for b in pending.values())
        if new_findings:
            print(
                f"[nas_log_monitor] 알림 시간 외({start_h:02d}~{end_h:02d}시 외) "
                f"→ 누적 {pending_total}건 보류 중"
            )
        _save_state(state)
        return

    # 허용 시간대 내라도 카테고리별 쿨다운(기본 60분) 체크
    now_ts = time.time()
    cooldown_sec = _get_cooldown_seconds()
    ready_cats: dict[str, dict] = {}

    for cat_key, bucket in list(pending.items()):
        last_ts = float(last_sent.get(cat_key, 0))
        if now_ts - last_ts >= cooldown_sec:
            ready_cats[cat_key] = bucket

    if not ready_cats:
        _save_state(state)
        return

    total_count = sum(b.get("count", 0) for b in ready_cats.values())
    now_str = now_dt.strftime("%Y-%m-%d %H:%M:%S")
    max_priority = 4

    summary_lines = [f"알림 시각: {now_str}", f"총 {total_count}건의 이상 로그 감지", ""]
    sample_budget = 6

    for cat_key, bucket in ready_cats.items():
        label, prio = CATEGORY_META.get(cat_key, (cat_key, 4))
        if prio > max_priority:
            max_priority = prio
        cnt = bucket.get("count", 0)
        samples = bucket.get("samples", [])
        summary_lines.append(f"■ {label} ({cnt}건)")
        if sample_budget > 0:
            take = min(len(samples), max(2, sample_budget))
            for item in samples[:take]:
                summary_lines.append(f"  - {item}")
            sample_budget -= take

    tags = ["rotating_light"] if max_priority >= 5 else ["shield"]
    title = f"NAS 이상 로그 감지 ({total_count}건)"

    print(f"[nas_log_monitor] {title} → 푸시 전송")
    ok = send_push(
        title=title,
        message="\n".join(summary_lines),
        priority=max_priority,
        tags=tags,
    )

    if ok:
        for cat_key in ready_cats:
            last_sent[cat_key] = now_ts
            pending.pop(cat_key, None)

    _save_state(state)


def send_weekly_heartbeat() -> None:
    """매주 금요일 오후 1시 NAS 감시기 정상 동작(생존 신고) 알림을 보냅니다."""
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    files = _discover_log_files()
    names = [str(p.relative_to(HOST_LOG_DIR)) for p in files]
    state = _load_state()
    pending_count = sum(b.get("count", 0) for b in state.get("pending", {}).values())

    msg = (
        f"NAS 로그 감시기가 정상 동작 중입니다.\n"
        f"• 점검 시각: {now}\n"
        f"• 감시 로그 ({len(names)}개): {', '.join(names) if names else '없음'}\n"
        f"• 보류 중인 이상 알림: {pending_count}건"
    )
    print(f"[nas_log_monitor] 주간 생존 신고 전송 ({now})")
    send_push(
        title="NAS 주간 정상 감시 보고",
        message=msg,
        priority=3,
        tags=["white_check_mark"],
    )
