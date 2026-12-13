import os
import requests


def send_push(
    message: str,
    title: str = "Personal NAS Assistant",
    priority: int = 3,
    tags: list[str] | None = None,
) -> bool:
    """선택된 알림 제공자(NOTIFY_PROVIDER=ntfy|none)로 푸시 알림을 전송합니다."""
    provider = os.getenv("NOTIFY_PROVIDER", "ntfy").strip().lower()
    if provider == "none":
        return False

    if provider != "ntfy":
        print(f"[notify] 지원하지 않는 NOTIFY_PROVIDER: {provider}")
        return False

    topic = os.getenv("NTFY_TOPIC", "").strip()
    server = os.getenv("NTFY_SERVER", "https://ntfy.sh").rstrip("/")

    if not topic or topic.startswith("your-"):
        print("[notify] NTFY_TOPIC이 설정되지 않아 알림을 건너뜁니다.")
        return False

    payload = {
        "topic": topic,
        "title": title,
        "message": message,
        "priority": priority,
    }
    if tags:
        payload["tags"] = tags

    try:
        res = requests.post(server, json=payload, timeout=10)
        res.raise_for_status()
        print(f"[notify] 푸시 전송 완료: {title}")
        return True
    except Exception as e:
        print(f"[notify] 푸시 전송 실패: {e}")
        return False
