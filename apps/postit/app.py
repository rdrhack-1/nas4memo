import base64
import json
import os
import re
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import quote

import requests

from notify import send_push
from apps.postit.ai_client import (
    analyze_json_with_ai,
    generate_chat_reply,
    get_ai_display_name,
    get_ai_provider,
)

DB_PATH = Path(os.getenv("POSTIT_DB_PATH", "/app/state/postits.db"))
NOTES_DIR = Path(os.getenv("NOTES_DIR", "/app/notes"))
IMAGES_DIR = NOTES_DIR / "_images"
STATIC_DIR = Path(__file__).resolve().parent / "static"


def get_postit_profile() -> str:
    """카테고리 프리셋: general (업무/일정/아이디어/생활) | medical (환자/일정/아이디어/생활)"""
    p = os.getenv("POSTIT_PROFILE", "general").strip().lower()
    return "medical" if p == "medical" else "general"


def get_map_provider() -> str:
    """지도 제공자: naver | google | none"""
    m = os.getenv("MAP_PROVIDER", "naver").strip().lower()
    return m if m in ("naver", "google", "none") else "naver"


def _build_categories() -> dict[str, dict[str, str]]:
    if get_postit_profile() == "medical":
        return {
            "patient": {"label": "환자", "icon": "🏥", "folder": "환자"},
            "todo": {"label": "일정/할일", "icon": "📅", "folder": "일정"},
            "idea": {"label": "아이디어", "icon": "💡", "folder": "아이디어"},
            "life": {"label": "생활", "icon": "📝", "folder": "생활"},
        }
    return {
        "patient": {"label": "업무", "icon": "💼", "folder": "업무"},
        "todo": {"label": "일정/할일", "icon": "📅", "folder": "일정"},
        "idea": {"label": "아이디어", "icon": "💡", "folder": "아이디어"},
        "life": {"label": "생활", "icon": "📝", "folder": "생활"},
    }


CATEGORIES = _build_categories()
DEFAULT_FOLDERS = [CATEGORIES["patient"]["folder"], "일정", "아이디어", "생활", "영수증"]


def get_public_config() -> dict:
    """프론트엔드가 현재 서버 옵션(프리셋/AI/지도)에 맞춰 UI를 자동 조정할 수 있도록 반환합니다."""
    cats = _build_categories()
    return {
        "profile": get_postit_profile(),
        "ai_provider": get_ai_provider(),
        "ai_name": get_ai_display_name(),
        "map_provider": get_map_provider(),
        "categories": cats,
    }

WEEKDAY_MAP = {"월": 0, "화": 1, "수": 2, "목": 3, "금": 4, "토": 5, "일": 6}

PATIENT_KEYWORDS = re.compile(
    r"(\d{2,4}\s*호|f/u|팔로업|회진|입원|퇴원|외래|환자|처방|증량|감량|항생제|"
    r"수액|혈압|\bBP\b|\bCRP\b|\bCBC\b|\bMRI\b|\bCT\b|x-?ray|초음파|lab|검사|"
    r"발열|열\s*떨|통증|어지럼|수술|시술|경구|주사|약\s*변경|결과\s*확인)",
    re.IGNORECASE,
)

IDEA_KEYWORDS = re.compile(
    r"(아이디어|구상|만들어|자동화|나중에\s*해|해보자|생각남|기획|컨셉|테스트\s*해)",
    re.IGNORECASE,
)

TODO_KEYWORDS = re.compile(
    r"(해야|필요|마감|갱신|예약|약속|미팅|회의|결제|납부|신청|제출|연락|전화|보내기|사기|주문)",
    re.IGNORECASE,
)

AI_TRIGGER_PATTERN = re.compile(
    r"(?:^|\s)(@ai|@gemini|@제미나이)(?=\s|$|[,:：?!.])|(?:^|\s)(제미나이|제미니|지미나이|지미니|gemini|ai야)(?:야|한테|에게|에|가|는|은)?(?:[\s,:：?!.]|$)",
    re.IGNORECASE,
)


def _get_conn() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    return conn


def init_postit_db() -> None:
    NOTES_DIR.mkdir(parents=True, exist_ok=True)
    IMAGES_DIR.mkdir(parents=True, exist_ok=True)
    for folder in DEFAULT_FOLDERS:
        (NOTES_DIR / folder).mkdir(parents=True, exist_ok=True)

    with _get_conn() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS postits (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                raw_text TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT 'life',
                folder TEXT NOT NULL DEFAULT '생활',
                file_path TEXT NOT NULL DEFAULT '',
                image_path TEXT NOT NULL DEFAULT '',
                target TEXT NOT NULL DEFAULT '',
                summary TEXT NOT NULL DEFAULT '',
                due_date TEXT NOT NULL DEFAULT '',
                due_time TEXT NOT NULL DEFAULT '',
                tags TEXT NOT NULL DEFAULT '[]',
                analyzed_by TEXT NOT NULL DEFAULT 'rule',
                calendar_synced INTEGER NOT NULL DEFAULT 0,
                calendar_event_id TEXT NOT NULL DEFAULT '',
                calendar_title TEXT NOT NULL DEFAULT '',
                location TEXT NOT NULL DEFAULT '',
                map_url TEXT NOT NULL DEFAULT '',
                is_done INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL DEFAULT ''
            )
            """
        )
        cols = {row["name"] for row in conn.execute("PRAGMA table_info(postits)").fetchall()}
        if "folder" not in cols:
            conn.execute("ALTER TABLE postits ADD COLUMN folder TEXT NOT NULL DEFAULT '생활'")
        if "file_path" not in cols:
            conn.execute("ALTER TABLE postits ADD COLUMN file_path TEXT NOT NULL DEFAULT ''")
        if "image_path" not in cols:
            conn.execute("ALTER TABLE postits ADD COLUMN image_path TEXT NOT NULL DEFAULT ''")
        if "calendar_synced" not in cols:
            conn.execute("ALTER TABLE postits ADD COLUMN calendar_synced INTEGER NOT NULL DEFAULT 0")
        if "calendar_event_id" not in cols:
            conn.execute("ALTER TABLE postits ADD COLUMN calendar_event_id TEXT NOT NULL DEFAULT ''")
        if "calendar_title" not in cols:
            conn.execute("ALTER TABLE postits ADD COLUMN calendar_title TEXT NOT NULL DEFAULT ''")
        if "due_time" not in cols:
            conn.execute("ALTER TABLE postits ADD COLUMN due_time TEXT NOT NULL DEFAULT ''")
        if "location" not in cols:
            conn.execute("ALTER TABLE postits ADD COLUMN location TEXT NOT NULL DEFAULT ''")
        if "map_url" not in cols:
            conn.execute("ALTER TABLE postits ADD COLUMN map_url TEXT NOT NULL DEFAULT ''")
        if "updated_at" not in cols:
            conn.execute("ALTER TABLE postits ADD COLUMN updated_at TEXT NOT NULL DEFAULT ''")
            conn.execute("UPDATE postits SET updated_at = created_at WHERE updated_at = ''")
        conn.commit()


def _sanitize_name(name: str, fallback: str = "기타", max_len: int = 30) -> str:
    """폴더명/파일명에서 위험한 특수문자 및 경로 탐색 문자를 제거합니다."""
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", name.strip())
    cleaned = re.sub(r"\s+", "_", cleaned).strip("._ ")
    if not cleaned or cleaned in (".", ".."):
        return fallback
    return cleaned[:max_len]


def _list_existing_folders() -> list[str]:
    NOTES_DIR.mkdir(parents=True, exist_ok=True)
    folders = list(DEFAULT_FOLDERS)
    for p in sorted(NOTES_DIR.iterdir()):
        if p.is_dir() and not p.name.startswith((".", "_")) and p.name not in folders:
            folders.append(p.name)
    return folders


def _extract_due_date(text: str, base_dt: datetime | None = None) -> str:
    now = base_dt or datetime.now()

    m = re.search(r"(202[5-9])\s*[.\-/년]\s*(\d{1,2})\s*[.\-/월]\s*(\d{1,2})", text)
    if m:
        try:
            return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3))).strftime("%Y-%m-%d")
        except ValueError:
            pass

    m = re.search(r"(\d{1,2})\s*(?:월\s*|/)(\d{1,2})\s*일?", text)
    if m:
        month, day = int(m.group(1)), int(m.group(2))
        if 1 <= month <= 12 and 1 <= day <= 31:
            try:
                dt = datetime(now.year, month, day)
                if dt.date() < now.date():
                    dt = datetime(now.year + 1, month, day)
                return dt.strftime("%Y-%m-%d")
            except ValueError:
                pass

    m = re.search(r"(\d+)\s*주\s*(?:뒤|후|있다가)", text)
    if m:
        return (now + timedelta(weeks=int(m.group(1)))).strftime("%Y-%m-%d")

    m = re.search(r"(\d+)\s*일\s*(?:뒤|후|있다가)", text)
    if m:
        return (now + timedelta(days=int(m.group(1)))).strftime("%Y-%m-%d")

    if "모레" in text:
        return (now + timedelta(days=2)).strftime("%Y-%m-%d")
    if "내일" in text:
        return (now + timedelta(days=1)).strftime("%Y-%m-%d")

    m = re.search(r"(다음\s*주\s*)?([월화수목금토일])(?:요일|욜)", text)
    if m:
        is_next = bool(m.group(1))
        target_wd = WEEKDAY_MAP[m.group(2)]
        days_ahead = (target_wd - now.weekday()) % 7
        if days_ahead == 0 or is_next:
            days_ahead = (target_wd - now.weekday()) % 7 + 7
        return (now + timedelta(days=days_ahead)).strftime("%Y-%m-%d")

    if "오늘" in text and ("f/u" in text.lower() or "확인" in text or "까지" in text):
        return now.strftime("%Y-%m-%d")

    return ""


def _extract_due_time(text: str) -> str:
    """메모 본문에서 약속 시각을 추출합니다 (HH:MM 24시간 형식, 없으면 '')."""
    # 1) 오전/오후/점심/저녁/밤 + 시/분 (단, '1시간', '2시간' 같은 기간 표현은 제외)
    m = re.search(
        r"(오전|오후|아침|점심|저녁|밤|새벽)?\s*(\d{1,2})\s*시(?!간)(?:\s*(\d{1,2})\s*분|\s*(반))?",
        text,
    )
    if m:
        period = (m.group(1) or "").strip()
        hour = int(m.group(2))
        minute = 30 if m.group(4) else (int(m.group(3)) if m.group(3) else 0)
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            if period in ("오후", "저녁", "밤") and 1 <= hour <= 11:
                hour += 12
            elif period == "오전" and hour == 12:
                hour = 0
            elif period == "점심" and 1 <= hour <= 3:
                hour += 12
            return f"{hour:02d}:{minute:02d}"

    # 2) HH:MM 형식 (예: 14:30, 09:00)
    m = re.search(r"\b([01]?\d|2[0-3]):([0-5]\d)\b", text)
    if m:
        return f"{int(m.group(1)):02d}:{int(m.group(2)):02d}"

    return ""


def _extract_patient_target(text: str) -> tuple[str, list[tuple[str, str]]]:
    """'502호 홍길동' 같은 병실+이름 패턴을 추출하고, AI 마스킹용 치환표도 반환합니다."""
    replacements: list[tuple[str, str]] = []
    m = re.search(r"(\d{2,4}\s*호?)\s+([가-힣]{2,4})(?=\s|$|,|\.|님|환자)", text)
    if m:
        room = m.group(1).strip()
        name = m.group(2).strip()
        room_disp = room if room.endswith("호") else room + "호"
        replacements.append((m.group(1), "[병실1]"))
        replacements.append((name, "[환자A]"))
        return f"{room_disp} {name}", replacements

    m_room = re.search(r"(\d{2,4}\s*호)", text)
    if m_room:
        replacements.append((m_room.group(1), "[병실1]"))
        return m_room.group(1).strip(), replacements

    return "", replacements


def _save_image_from_data_url(image_data: str) -> tuple[str, str, str] | None:
    """data:image/...;base64,... 문자열을 notes/_images/에 저장하고 (파일명, mime, raw_b64)를 반환합니다."""
    if not image_data or not image_data.startswith("data:image/"):
        return None
    m = re.match(r"^data:(image/[a-zA-Z0-9.+-]+);base64,(.+)$", image_data, re.DOTALL)
    if not m:
        return None

    mime = m.group(1).lower()
    b64 = m.group(2).strip()
    ext_map = {
        "image/jpeg": ".jpg",
        "image/jpg": ".jpg",
        "image/png": ".png",
        "image/webp": ".webp",
    }
    ext = ext_map.get(mime, ".jpg")
    raw_bytes = base64.b64decode(b64)
    if len(raw_bytes) > 5 * 1024 * 1024:
        raise ValueError("이미지가 너무 큽니다 (5MB 이하만 가능).")

    IMAGES_DIR.mkdir(parents=True, exist_ok=True)
    filename = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:19] + ext
    (IMAGES_DIR / filename).write_bytes(raw_bytes)
    return filename, mime, b64


def get_image_file(filename: str) -> tuple[bytes, str] | None:
    """notes/_images/ 안의 이미지 파일을 안전하게 읽어 반환합니다."""
    safe = Path(filename).name
    if not safe or safe != filename or safe.startswith("."):
        return None
    path = IMAGES_DIR / safe
    if not path.is_file():
        return None
    ext = path.suffix.lower()
    mime = {
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png": "image/png",
        ".webp": "image/webp",
    }.get(ext, "application/octet-stream")
    return path.read_bytes(), mime


def _analyze_by_rule(raw_text: str, has_image: bool = False) -> dict:
    """API 키 없이도 즉시 동작하는 로컬 한국어 규칙 기반 분석기"""
    due_date = _extract_due_date(raw_text)
    due_time = _extract_due_time(raw_text)
    target = ""
    tags: list[str] = []

    if "영수증" in raw_text:
        category = "life"
        folder = "영수증"
        tags.append("영수증")
    elif PATIENT_KEYWORDS.search(raw_text):
        category = "patient"
        folder = "환자"
        target, _ = _extract_patient_target(raw_text)
        if re.search(r"f/u|팔로업", raw_text, re.IGNORECASE):
            tags.append("F/U")
        if re.search(r"lab|CRP|CBC|혈액|검사", raw_text, re.IGNORECASE):
            tags.append("검사")
        if re.search(r"x-?ray|CT|MRI|초음파", raw_text, re.IGNORECASE):
            tags.append("영상")
        if re.search(r"약|처방|증량|감량|항생제|경구", raw_text):
            tags.append("처방")
    elif IDEA_KEYWORDS.search(raw_text):
        category = "idea"
        folder = "아이디어"
        tags.append("아이디어")
    elif due_date or TODO_KEYWORDS.search(raw_text):
        category = "todo"
        folder = "일정"
        if due_date:
            tags.append("예정일")
    else:
        category = "life"
        folder = "생활"

    if has_image and "사진" not in tags:
        tags.append("사진")

    first_line = raw_text.splitlines()[0].strip() if raw_text else "사진 메모"
    summary = first_line[:60] + ("..." if len(first_line) > 60 else "")
    cal_title = _make_clean_calendar_title(first_line, target)

    return {
        "category": category,
        "folder": folder,
        "target": target,
        "summary": summary,
        "calendar_title": cal_title,
        "extracted_text": "",
        "due_date": due_date,
        "due_time": due_time,
        "location": _extract_location_by_rule(raw_text),
        "tags": tags[:3],
        "analyzed_by": "rule",
    }


def _build_naver_map_url(location: str) -> str:
    clean = location.strip()
    provider = get_map_provider()
    if not clean or provider == "none":
        return ""
    if provider == "google":
        return f"https://www.google.com/maps/search/?api=1&query={quote(clean)}"
    return f"https://map.naver.com/p/search/{quote(clean)}"


def _extract_location_by_rule(text: str) -> str:
    """로컬 규칙 폴백용 간단한 장소 추출 (병원 내부 병실/치료실 제외)."""
    m = re.search(
        r"([가-힣A-Za-z0-9]{2,15}(?:역|식당|카페|커피|병원|의원|치과|약국|호텔|마트|백화점|센터|공원|공항|터미널|맛집|스시|갈비|횟집))",
        text,
    )
    if not m:
        return ""
    loc = m.group(1).strip()
    if re.match(r"^(우리|저희|해당|그|이|저)?병원$", loc):
        return ""
    return loc


def _make_clean_calendar_title(text: str, target: str = "") -> str:
    """날짜 표현과 군더더기 어미를 걷어내 깔끔한 캘린더 제목을 만듭니다 (규칙 폴백용)."""
    s = text.strip()
    s = re.sub(r"(202[5-9]\s*[.\-/년]\s*\d{1,2}\s*[.\-/월]\s*\d{1,2}\s*일?)", "", s)
    s = re.sub(r"(\d{1,2}\s*(?:월\s*|/)\d{1,2}\s*일?)", "", s)
    s = re.sub(r"(다음\s*주\s*)?[월화수목금토일](?:요일|욜)(?:에)?", "", s)
    s = re.sub(r"\b(\d+\s*[일주]\s*(?:뒤|후|있다가)(?:에)?)\b", "", s)
    s = re.sub(r"(오늘|내일|모레)(?:에)?", "", s)
    s = re.sub(r"(되어\s*있음|돼\s*있음|해야\s*함|해야\s*됨|필요함|예정임|예정입니다|있음)\.?$", "", s)
    s = re.sub(r"\s+", " ", s).strip(" ,.-")
    if target and target not in s:
        s = f"{target} {s}".strip()
    return (s or text.strip())[:30]


def _analyze_with_gemini(
    raw_text: str,
    rule_result: dict,
    image_mime: str | None = None,
    image_b64: str | None = None,
    parent_context: dict | None = None,
) -> dict | None:
    """AI_PROVIDER(gemini|openai|claude)가 설정되어 있으면 텍스트+사진 멀티모달로 정밀 분석 및 폴더를 결정합니다."""
    if get_ai_provider() == "none":
        return None

    masked_text = raw_text
    target, replacements = _extract_patient_target(raw_text)
    masked_parent = ""
    if parent_context:
        parent_raw = str(parent_context.get("raw_text", "") or "")
        parent_target, parent_repls = _extract_patient_target(parent_raw)
        if not target and parent_target:
            target = parent_target
        for pair in parent_repls:
            if pair not in replacements:
                replacements.append(pair)
        masked_parent = parent_raw
        for orig, token in replacements:
            masked_parent = masked_parent.replace(orig, token)

    for orig, token in replacements:
        masked_text = masked_text.replace(orig, token)

    existing_folders = _list_existing_folders()
    today_str = datetime.now().strftime("%Y-%m-%d (%a)")

    image_instruction = ""
    if image_b64:
        image_instruction = (
            "- 첨부된 사진의 내용을 정확히 읽고 핵심 정보를 extracted_text에 정리하세요.\n"
            "- 영수증 사진이라면 folder를 '영수증'으로 하고, extracted_text에 '상호 / 결제일시 / 총 금액 / 주요 품목'을 보기 좋게 정리하세요.\n"
            "- 학회 포스터·안내문·명함·문서라면 핵심 내용과 날짜를 extracted_text와 due_date에 추출하세요.\n"
        )

    if parent_context:
        p_date = parent_context.get("due_date") or "없음"
        p_time = parent_context.get("due_time") or "없음"
        body_section = (
            "아래는 [기존 메모 본문]에 사용자가 새로 추가한 [새 댓글]입니다.\n"
            "반드시 [기존 메모 본문]과 기존 날짜/시간의 맥락을 최우선으로 고려해서 [새 댓글]을 분석하세요.\n"
            "- 댓글에 '하루 미룸', '30분 늦춤', '오후 1시로 변경' 같은 변경 표현이 있으면 기존 날짜/시간 기준으로 새 due_date/due_time을 계산하세요.\n"
            "- 댓글에 날짜 변경 언급이 전혀 없으면 due_date는 기존 날짜(없으면 '')를 그대로 유지하세요 (절대 오늘 날짜를 임의로 채우지 마세요).\n"
            "- 댓글에 시간 언급이 전혀 없으면 due_time은 기존 시간(없으면 '')을 그대로 유지하세요.\n\n"
            f"[기존 메모 본문] (기존 날짜: {p_date}, 기존 시간: {p_time}):\n{masked_parent}\n\n"
            f"[새 댓글]:\n{masked_text}"
        )
    else:
        body_section = f"사용자 메모:\n{masked_text or '(사진만 첨부됨)'}"

    prompt = (
        f"오늘은 {today_str} 입니다.\n"
        f"현재 존재하는 폴더 목록: {', '.join(existing_folders)}\n\n"
        "아래 메모(및 첨부 사진)를 분석해서 JSON으로만 응답하세요.\n"
        "- category: 'patient'(환자/진료/병실/F/U), 'todo'(일정/할일/약속/마감), 'idea'(아이디어/구상), 'life'(영수증/일반 생활/기타) 중 하나\n"
        "- folder: 위 기존 폴더 목록 중 가장 잘 어울리는 폴더명을 선택하세요. "
        "기존 폴더 어디에도 전혀 안 맞는 완전히 새로운 주제(예: 독서, 여행, 투자, 학회, 레시피 등)일 때만 2~6자의 깔끔한 새 한국어 폴더명을 제안하세요.\n"
        "- target: 핵심 대상 (예: '[병실1] [환자A]', '스타벅스', '자동차 보험' 등, 없으면 '')\n"
        "- summary: 한 줄 핵심 요약 (35자 이내, 영수증이면 '상호 금액원' 형식)\n"
        "- calendar_title: Google 캘린더에 등록할 깔끔한 짧은 제목 (20자 이내 명사형). "
        "'내일', '다음주 수요일', '12/20' 같은 날짜 표현과 '~되어 있음', '~해야 함' 같은 서술어를 빼고 핵심만 적으세요. "
        "시간이 언급되면 괄호로 넣으세요 (예: '내일 점심 12시에 스시오쿠 예약 되어 있음' -> '스시오쿠 점심 예약 (12:00)', "
        "'자동차 보험 다음주 수요일 만기 갱신 필요' -> '자동차 보험 만기 갱신', "
        "'[병실1] [환자A] 금요일 퇴원 전 X-ray f/u' -> '[병실1] 퇴원 전 X-ray F/U').\n"
        "- extracted_text: 사진이 첨부된 경우 사진에서 읽어낸 핵심 정리 텍스트 (사진이 없으면 '')\n"
        "- due_date: 메모에 명시적인 날짜('내일', '금요일', '12/20', '2주 뒤' 등)가 있을 때만 YYYY-MM-DD 형식으로 작성하세요. 날짜 언급이 전혀 없으면 반드시 빈 문자열 ''로 하세요 (오늘 날짜를 임의로 채우지 마세요).\n"
        "- due_time: 약속/일정 시작 시각 (24시간 HH:MM 형식, 예: '점심 12시'->'12:00', '저녁 7시 반'->'19:30', '1시간' 같은 기간은 제외하고 시간 언급 없으면 '')\n"
        "- location: 메모에 식당, 카페, 병원, 건물, 역, 주소 등 실제 찾아갈 장소나 상호명이 있으면 네이버 지도에서 검색하기 좋은 깔끔한 장소명 (예: '스시오쿠', '강남역 스타벅스', '서울아산병원'). "
        "단순 병실 번호('301호', 'PT실 2층')나 일반 대명사('병원', '집', '회사')만 있거나 장소 언급이 없으면 빈 문자열 ''로 하세요.\n"
        "- tags: 핵심 키워드 배열 (최대 3개)\n"
        f"{image_instruction}\n"
        f"{body_section}"
    )

    parsed, used_provider = analyze_json_with_ai(prompt, image_mime=image_mime, image_b64=image_b64)
    if not parsed:
        return None

    try:
        cat = str(parsed.get("category", rule_result["category"])).strip()
        if cat not in CATEGORIES:
            cat = rule_result["category"]

        raw_folder = str(parsed.get("folder", "") or CATEGORIES[cat]["folder"]).strip()
        folder = _sanitize_name(raw_folder, fallback=CATEGORIES[cat]["folder"], max_len=16)

        res_target = str(parsed.get("target", "") or target).strip()
        res_summary = str(parsed.get("summary", "") or rule_result["summary"]).strip()
        res_cal_title = str(parsed.get("calendar_title", "") or "").strip()
        extracted_text = str(parsed.get("extracted_text", "") or "").strip()
        for orig, token in replacements:
            res_target = res_target.replace(token, orig)
            res_summary = res_summary.replace(token, orig)
            res_cal_title = res_cal_title.replace(token, orig)
            extracted_text = extracted_text.replace(token, orig)

        due_date = str(parsed.get("due_date", "") or rule_result["due_date"]).strip()
        if due_date and not re.match(r"^\d{4}-\d{2}-\d{2}$", due_date):
            due_date = rule_result["due_date"]

        due_time = str(parsed.get("due_time", "") or rule_result.get("due_time", "")).strip()
        if due_time and not re.match(r"^([01]\d|2[0-3]):[0-5]\d$", due_time):
            due_time = rule_result.get("due_time", "")

        raw_tags = parsed.get("tags", [])
        tags = [str(t).strip()[:12] for t in raw_tags if str(t).strip()][:3] if isinstance(raw_tags, list) else []

        res_location = str(parsed.get("location", "") or "").strip()[:60]
        for orig, token in replacements:
            res_location = res_location.replace(token, orig)

        return {
            "category": cat,
            "folder": folder,
            "target": res_target,
            "summary": res_summary,
            "calendar_title": res_cal_title or _make_clean_calendar_title(res_summary, res_target),
            "extracted_text": extracted_text,
            "due_date": due_date,
            "due_time": due_time,
            "location": res_location,
            "tags": tags or rule_result["tags"],
            "analyzed_by": used_provider,
        }
    except Exception as e:
        print(f"[postit] AI 응답 파싱 실패({e})")
        return None


def _extract_ai_question(text: str) -> str | None:
    """메모/댓글에 @ai, @gemini, 제미나이 등 AI 호출어가 있으면 질문 텍스트를 반환합니다."""
    raw = str(text or "").strip()
    if not raw or not AI_TRIGGER_PATTERN.search(raw):
        return None
    cleaned = AI_TRIGGER_PATTERN.sub(" ", raw, count=1).strip(" ,:：")
    return cleaned or raw


def ask_ai_reply(full_context: str, question: str) -> tuple[str, str] | None:
    """설정된 AI_PROVIDER(gemini|openai|claude)로 메모 문맥을 반영한 댓글 답변을 생성합니다."""
    if get_ai_provider() == "none":
        return None

    replacements: list[tuple[str, str]] = []
    if get_postit_profile() == "medical":
        _, replacements = _extract_patient_target(full_context + "\n" + question)

    masked_ctx = full_context
    masked_q = question
    for orig, token in replacements:
        masked_ctx = masked_ctx.replace(orig, token)
        masked_q = masked_q.replace(orig, token)

    today_str = datetime.now().strftime("%Y-%m-%d")
    prompt = (
        f"당신은 사용자의 개인 포스트잇 메모장 안의 친절하고 실용적인 AI 비서입니다. 오늘은 {today_str}입니다.\n"
        "아래 [메모 전체 맥락]을 참고해 [질문]에 대해 메모 댓글로 읽기 좋게 한국어로 간결하게 답해 주세요.\n"
        "- 핵심만 3~10줄 이내로 정리하세요.\n"
        "- 마크다운 강조 기호(**, ##)는 쓰지 말고 일반 텍스트와 • 불릿만 사용하세요.\n"
        "- 불확실하거나 최신 실시간 확인이 필요한 내용은 솔직히 한 줄로 알려주세요.\n\n"
        f"[메모 전체 맥락]\n{masked_ctx}\n\n"
        f"[질문]\n{masked_q}"
    )

    pair = generate_chat_reply(prompt)
    if not pair:
        return None
    ai_name, answer = pair
    for orig, token in replacements:
        answer = answer.replace(token, orig)
    return (ai_name, answer)


def _save_to_markdown(raw_text: str, result: dict, created_at: str, image_filename: str = "") -> str:
    """분류된 폴더 안에 마크다운(.md) 파일로 자동 누적 저장하고 상대 경로를 반환합니다."""
    folder = _sanitize_name(result.get("folder", "생활"), fallback="생활", max_len=16)
    folder_dir = NOTES_DIR / folder
    folder_dir.mkdir(parents=True, exist_ok=True)

    target = result.get("target", "").strip()
    if folder == "환자" and target:
        filename = _sanitize_name(target, fallback="환자메모", max_len=32) + ".md"
        header_title = target
    else:
        ym = datetime.now().strftime("%Y-%m")
        filename = f"{ym}.md"
        header_title = f"{folder} ({ym})"

    file_path = folder_dir / filename
    is_new = not file_path.exists()

    due_str = f" | F/U: {result['due_date']}" if result.get("due_date") else ""
    tags = result.get("tags") or []
    tag_str = " " + " ".join(f"#{t}" for t in tags) if tags else ""
    target_line = f"**대상**: {target}\n" if target and folder != "환자" else ""
    loc = result.get("location", "").strip()
    map_url = result.get("map_url", "").strip() or _build_naver_map_url(loc)
    loc_line = f"**장소**: [{loc} (네이버 지도)]({map_url})\n" if loc and map_url else ""
    img_line = f"![첨부이미지](../_images/{image_filename})\n\n" if image_filename else ""

    entry = (
        f"## {created_at}{due_str}\n"
        f"{target_line}"
        f"{loc_line}"
        f"- [ ] {result.get('summary', '')}{tag_str}\n\n"
        f"{img_line}"
        f"{raw_text}\n\n---\n\n"
    )

    try:
        with file_path.open("a", encoding="utf-8") as f:
            if is_new:
                f.write(f"# {header_title}\n\n")
            f.write(entry)
    except Exception as e:
        print(f"[postit] 마크다운 저장 실패({file_path}): {e}")
        return ""

    return f"{folder}/{filename}"


def _sync_to_google_calendar(
    raw_text: str,
    result: dict,
    reminder_minutes: int = 4320,
) -> tuple[bool, str, str]:
    """예정일(due_date)이 있으면 Apps Script 웹훅을 통해 Google 캘린더에 자동 등록합니다."""
    if os.getenv("ENABLE_CALENDAR_SYNC", "true").strip().lower() in ("0", "false", "no"):
        return False, "", ""
    webhook_url = os.getenv("CALENDAR_WEBHOOK_URL", "").strip()
    due_date = result.get("due_date", "").strip()
    if not webhook_url or not due_date:
        return False, "", ""

    secret = os.getenv("CALENDAR_WEBHOOK_SECRET", "").strip()
    mask_patient = os.getenv("CALENDAR_MASK_PATIENT", "true").strip().lower() not in ("0", "false", "no")
    # Google 캘린더 팝업 알림 최대치(4주 = 40320분) 범위로 보정
    reminder_minutes = max(0, min(int(reminder_minutes), 40320))

    folder = result.get("folder", "메모")
    cal_base = (
        result.get("calendar_title", "").strip()
        or _make_clean_calendar_title(result.get("summary", "").strip() or raw_text.splitlines()[0][:40])
    )
    desc = raw_text
    loc = result.get("location", "").strip()
    if loc:
        # 삼성 캘린더 앱은 HTML <a> 태그를 지원하지 않으므로 평문 한글 URL(공백만 %20) 사용
        readable_map_url = f"https://map.naver.com/p/search/{loc.replace(' ', '%20')}"
        if readable_map_url not in desc:
            desc = f"{desc}\n\n📍 장소: {loc}\n네이버 지도: {readable_map_url}"

    # 환자 메모는 기본으로 실명을 가리고(병실/요약만) 캘린더에 등록
    if result.get("category") == "patient" and mask_patient:
        _, replacements = _extract_patient_target(raw_text)
        for orig, token in replacements:
            if token == "[환자A]":
                cal_base = cal_base.replace(orig, "").strip()
                desc = desc.replace(orig, "[환자]")

    cal_base = re.sub(r"\s+", " ", cal_base).strip(" -:")
    title = f"[{folder}] {cal_base}".strip()

    try:
        res = requests.post(
            webhook_url,
            json={
                "action": "create",
                "secret": secret,
                "title": title,
                "date": due_date,
                "time": result.get("due_time", "").strip(),
                "location": loc,
                "description": desc,
                "reminderMinutes": reminder_minutes,
            },
            timeout=12,
        )
        if res.status_code == 200:
            data = res.json()
            if data.get("ok"):
                event_id = str(data.get("eventId", "") or "").strip()
                print(f"[postit] 구글 캘린더 자동 등록 완료: {title} ({due_date})")
                return True, event_id, title
            print(f"[postit] 구글 캘린더 등록 거절: {data}")
        else:
            print(f"[postit] 구글 캘린더 웹훅 HTTP {res.status_code}")
    except Exception as e:
        print(f"[postit] 구글 캘린더 등록 실패: {e}")
    return False, "", ""


def _delete_from_google_calendar(event_id: str, due_date: str, title: str) -> bool:
    """Apps Script 웹훅으로 Google 캘린더 일정을 삭제합니다."""
    if os.getenv("ENABLE_CALENDAR_SYNC", "true").strip().lower() in ("0", "false", "no"):
        return False, "", ""
    webhook_url = os.getenv("CALENDAR_WEBHOOK_URL", "").strip()
    if not webhook_url:
        return False
    if not event_id and not (due_date and title):
        return False

    secret = os.getenv("CALENDAR_WEBHOOK_SECRET", "").strip()
    try:
        res = requests.post(
            webhook_url,
            json={
                "action": "delete",
                "secret": secret,
                "eventId": event_id,
                "date": due_date,
                "title": title,
            },
            timeout=12,
        )
        if res.status_code == 200:
            data = res.json()
            if data.get("ok") and data.get("deleted"):
                print(f"[postit] 구글 캘린더 일정 삭제 완료: {title or event_id}")
                return True
            print(f"[postit] 구글 캘린더 삭제 응답: {data}")
        else:
            print(f"[postit] 구글 캘린더 삭제 웹훅 HTTP {res.status_code}")
    except Exception as e:
        print(f"[postit] 구글 캘린더 삭제 실패: {e}")
    return False


def create_postit(
    raw_text: str,
    image_data: str = "",
    reminder_minutes: int = 4320,
    manual_time: str = "",
) -> dict:
    init_postit_db()
    clean = raw_text.strip()
    saved_img = _save_image_from_data_url(image_data) if image_data else None

    if not clean and not saved_img:
        raise ValueError("메모 내용이나 사진을 입력해 주세요.")

    image_filename = saved_img[0] if saved_img else ""
    image_mime = saved_img[1] if saved_img else None
    image_b64 = saved_img[2] if saved_img else None

    result = _analyze_by_rule(clean, has_image=bool(saved_img))
    ai_result = _analyze_with_gemini(clean, result, image_mime=image_mime, image_b64=image_b64)
    if ai_result:
        result = ai_result

    # 사용자가 하단 시간칸에 직접 시간을 지정했으면 최우선 적용
    manual_time = manual_time.strip()
    if manual_time and re.match(r"^([01]\d|2[0-3]):[0-5]\d$", manual_time):
        result["due_time"] = manual_time
    else:
        result.setdefault("due_time", "")

    # 사진에서 인식한 텍스트가 있으면 본문에 자연스럽게 결합
    display_text = clean
    extracted = result.get("extracted_text", "").strip()
    if extracted:
        display_text = f"{clean}\n\n[사진 인식]\n{extracted}" if clean else extracted
    elif not display_text:
        display_text = result.get("summary") or "사진 메모"

    now_dt = datetime.now()
    created_at = now_dt.strftime("%Y-%m-%d %H:%M")
    updated_at = now_dt.strftime("%Y-%m-%d %H:%M:%S")
    location = result.get("location", "").strip()
    map_url = _build_naver_map_url(location)
    result["location"] = location
    result["map_url"] = map_url

    # 메모 본문에 AI 호출어(@ai, 제미나이 등)가 있으면 바로 AI 댓글 답변 생성
    ai_replied_name = ""
    ai_question = _extract_ai_question(clean)
    if ai_question:
        ai_pair = ask_ai_reply(display_text, ai_question)
        if ai_pair:
            ai_name, ai_answer = ai_pair
            ai_stamp = datetime.now().strftime("%m/%d %H:%M")
            display_text = f"{display_text.rstrip()}\n\n[{ai_stamp}] [AI:{ai_name}] {ai_answer}"
            updated_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            ai_replied_name = ai_name

    rel_file_path = _save_to_markdown(display_text, result, created_at, image_filename=image_filename)
    cal_ok, cal_event_id, cal_title = _sync_to_google_calendar(
        display_text,
        result,
        reminder_minutes=reminder_minutes,
    )
    cal_synced = 1 if cal_ok else 0

    with _get_conn() as conn:
        cur = conn.execute(
            """
            INSERT INTO postits (
                raw_text, category, folder, file_path, image_path,
                target, summary, due_date, due_time, tags, analyzed_by,
                calendar_synced, calendar_event_id, calendar_title,
                location, map_url, is_done, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
            """,
            (
                display_text,
                result["category"],
                result["folder"],
                rel_file_path,
                image_filename,
                result["target"],
                result["summary"],
                result["due_date"],
                result["due_time"],
                json.dumps(result["tags"], ensure_ascii=False),
                result["analyzed_by"],
                cal_synced,
                cal_event_id,
                cal_title,
                location,
                map_url,
                created_at,
                updated_at,
            ),
        )
        row = conn.execute("SELECT * FROM postits WHERE id = ?", (cur.lastrowid,)).fetchone()
        conn.commit()
    out = _row_to_dict(row)
    out["ai_replied"] = ai_replied_name
    return out


def _row_to_dict(row: sqlite3.Row) -> dict:
    d = dict(row)
    try:
        d["tags"] = json.loads(d.get("tags") or "[]")
    except Exception:
        d["tags"] = []
    return d


def list_postits(category: str = "all", show_done: bool = False, query: str = "") -> list[dict]:
    init_postit_db()
    sql = "SELECT * FROM postits WHERE is_done = ?"
    params: list = [1 if show_done else 0]

    if category in CATEGORIES:
        sql += " AND category = ?"
        params.append(category)

    if query:
        like = f"%{query}%"
        sql += " AND (raw_text LIKE ? OR target LIKE ? OR summary LIKE ? OR tags LIKE ? OR folder LIKE ? OR location LIKE ?)"
        params.extend([like, like, like, like, like, like])

    sql += " ORDER BY COALESCE(NULLIF(updated_at, ''), created_at) DESC, id DESC"

    with _get_conn() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [_row_to_dict(r) for r in rows]


def update_postit(postit_id: int, category: str | None = None, is_done: int | None = None) -> bool:
    init_postit_db()
    updates = []
    params = []
    if category in CATEGORIES:
        updates.append("category = ?")
        params.append(category)
    if is_done is not None:
        updates.append("is_done = ?")
        params.append(1 if is_done else 0)
    if not updates:
        return False
    params.append(postit_id)
    with _get_conn() as conn:
        cur = conn.execute(f"UPDATE postits SET {', '.join(updates)} WHERE id = ?", params)
        conn.commit()
        return cur.rowcount > 0


def append_postit(postit_id: int, extra_text: str, ask_ai: bool | None = None) -> dict | None:
    """기존 포스트잇 원문을 보존한 채 댓글을 본문과 똑같이 AI/규칙 분석해 추가하고 캘린더·마크다운에 반영합니다."""
    clean_extra = extra_text.strip()
    if not clean_extra:
        raise ValueError("댓글 내용을 입력해 주세요.")

    init_postit_db()
    with _get_conn() as conn:
        row = conn.execute("SELECT * FROM postits WHERE id = ?", (postit_id,)).fetchone()
    if not row:
        return None

    # 기존 본문과 기존 날짜/시간 맥락을 함께 넘겨 Gemini AI가 문맥을 최우선 고려해 분석
    rule_res = _analyze_by_rule(clean_extra, has_image=False)
    parent_ctx = {
        "raw_text": row["raw_text"] or "",
        "due_date": row["due_date"] or "",
        "due_time": row["due_time"] or "",
        "folder": row["folder"] or "",
    }
    ai_res = _analyze_with_gemini(clean_extra, rule_res, parent_context=parent_ctx)
    parsed = ai_res or rule_res

    stamp = datetime.now().strftime("%m/%d %H:%M")
    combined_text = f"{row['raw_text'].rstrip()}\n\n[{stamp}] {clean_extra}"

    # 댓글에 AI 호출어가 있거나, ask_ai=True이거나, 이미 AI 대화가 진행 중인 메모(ask_ai가 명시적 False가 아닐 때)면 AI 답변 추가
    ai_replied_name = ""
    ai_answer_for_md = ""
    has_ai_history = "[AI:" in (row["raw_text"] or "")
    ai_question = _extract_ai_question(clean_extra)
    if ai_question is None:
        if ask_ai is True or (ask_ai is None and has_ai_history):
            ai_question = clean_extra
    if ask_ai is False:
        ai_question = None

    if ai_question:
        ai_pair = ask_ai_reply(combined_text, ai_question)
        if ai_pair:
            ai_name, ai_answer = ai_pair
            ai_stamp = datetime.now().strftime("%m/%d %H:%M")
            combined_text = f"{combined_text.rstrip()}\n\n[{ai_stamp}] [AI:{ai_name}] {ai_answer}"
            ai_replied_name = ai_name
            ai_answer_for_md = f"### ✨ {ai_name} 답변 ({datetime.now().strftime('%Y-%m-%d %H:%M')})\n{ai_answer}\n\n"

    # 댓글에 날짜/상대변경 표현('내일', '하루 미룸', '연기', '앞당', '12/20' 등)이 있으면 AI 계산 날짜 적용,
    # 날짜 언급이 전혀 없으면 기존 메모의 due_date를 그대로 유지!
    date_change_hint = bool(
        _extract_due_date(clean_extra)
        or re.search(r"(미룸|미뤄|연기|앞당|하루|이틀|사흘|다음\s*주|이번\s*주|날짜)", clean_extra)
    )
    parsed_date = parsed.get("due_date", "").strip() if date_change_hint else ""
    parsed_time = parsed.get("due_time", "").strip()
    parsed_loc = parsed.get("location", "").strip()
    new_due_date = parsed_date or (row["due_date"] or "")
    new_due_time = parsed_time or (row["due_time"] or "")
    new_location = parsed_loc or (row["location"] or "")
    new_map_url = _build_naver_map_url(new_location)

    # 태그 병합 (최대 5개)
    try:
        old_tags = json.loads(row["tags"] or "[]")
    except Exception:
        old_tags = []
    merged_tags = list(old_tags)
    for t in parsed.get("tags") or []:
        if t and t not in merged_tags:
            merged_tags.append(t)
    merged_tags = merged_tags[:5]

    cal_synced = row["calendar_synced"]
    cal_event_id = row["calendar_event_id"] or ""
    cal_title = row["calendar_title"] or ""

    # 기존 캘린더 일정이 있거나, 댓글에서 새 날짜가 생겼으면 캘린더 동기화
    if cal_synced or cal_event_id or new_due_date:
        if cal_synced or cal_event_id:
            fallback_title = cal_title or ""
            if not fallback_title and row["summary"]:
                t = row["target"] or ""
                s = row["summary"] or ""
                core = f"{t} - {s}" if t and t not in s else s
                fallback_title = f"[{row['folder'] or '메모'}] {core}".strip()
            _delete_from_google_calendar(cal_event_id, row["due_date"] or "", fallback_title)
            cal_synced = 0
            cal_event_id = ""

        if new_due_date:
            base_title = cal_title
            if base_title.startswith("[") and "] " in base_title:
                base_title = base_title.split("] ", 1)[1]
            if not base_title:
                base_title = parsed.get("calendar_title") or _make_clean_calendar_title(
                    row["summary"] or clean_extra, row["target"] or ""
                )
            res_obj = {
                "category": row["category"],
                "folder": row["folder"],
                "target": row["target"] or parsed.get("target", ""),
                "summary": row["summary"] or parsed.get("summary", ""),
                "calendar_title": base_title,
                "due_date": new_due_date,
                "due_time": new_due_time,
                "location": new_location,
                "map_url": new_map_url,
            }
            ok, new_ev_id, new_title = _sync_to_google_calendar(combined_text, res_obj)
            if ok:
                cal_synced = 1
                cal_event_id = new_ev_id
                cal_title = new_title

    updated_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with _get_conn() as conn:
        conn.execute(
            """
            UPDATE postits
            SET raw_text = ?, due_date = ?, due_time = ?, tags = ?,
                calendar_synced = ?, calendar_event_id = ?, calendar_title = ?,
                location = ?, map_url = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                combined_text,
                new_due_date,
                new_due_time,
                json.dumps(merged_tags, ensure_ascii=False),
                cal_synced,
                cal_event_id,
                cal_title,
                new_location,
                new_map_url,
                updated_at,
                postit_id,
            ),
        )
        updated = conn.execute("SELECT * FROM postits WHERE id = ?", (postit_id,)).fetchone()
        conn.commit()

    # 마크다운 파일에도 댓글 이력 누적
    rel_file = row["file_path"] or ""
    if rel_file:
        md_path = NOTES_DIR / rel_file
        if md_path.is_file():
            try:
                now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
                due_info = (
                    f" | F/U: {new_due_date}" + (f" {new_due_time}" if new_due_time else "")
                    if new_due_date
                    else ""
                )
                with md_path.open("a", encoding="utf-8") as f:
                    f.write(f"### 댓글 ({now_str}){due_info}\n{clean_extra}\n\n{ai_answer_for_md}---\n\n")
            except Exception as e:
                print(f"[postit] 마크다운 댓글 저장 실패: {e}")

    out = _row_to_dict(updated)
    out["ai_replied"] = ai_replied_name
    return out


def delete_postit(postit_id: int) -> tuple[bool, bool]:
    init_postit_db()
    with _get_conn() as conn:
        row = conn.execute(
            """
            SELECT image_path, calendar_synced, calendar_event_id, calendar_title,
                   due_date, folder, target, summary
            FROM postits WHERE id = ?
            """,
            (postit_id,),
        ).fetchone()
        cur = conn.execute("DELETE FROM postits WHERE id = ?", (postit_id,))
        conn.commit()

    cal_deleted = False
    if row:
        if row["image_path"]:
            try:
                img = IMAGES_DIR / Path(row["image_path"]).name
                if img.is_file():
                    img.unlink()
            except Exception:
                pass
        if row["calendar_synced"] or row["calendar_event_id"]:
            fallback_title = row["calendar_title"] or ""
            if not fallback_title and row["summary"]:
                target = row["target"] or ""
                summary = row["summary"] or ""
                core = f"{target} - {summary}" if target and target not in summary else summary
                fallback_title = f"[{row['folder'] or '메모'}] {core}".strip()
            cal_deleted = _delete_from_google_calendar(
                row["calendar_event_id"] or "",
                row["due_date"] or "",
                fallback_title,
            )

    return cur.rowcount > 0, cal_deleted


def push_postit_summary() -> tuple[bool, int]:
    """미완료 포스트잇을 분류별로 요약해 ntfy로 푸시합니다."""
    init_postit_db()
    with _get_conn() as conn:
        rows = conn.execute(
            """
            SELECT * FROM postits
            WHERE is_done = 0
            ORDER BY CASE WHEN due_date = '' THEN 1 ELSE 0 END ASC, due_date ASC, id DESC
            LIMIT 10
            """
        ).fetchall()

    if not rows:
        return True, 0

    lines = []
    for r in rows:
        meta = CATEGORIES.get(r["category"], {"icon": "📝", "label": "메모"})
        due = f" [{r['due_date']}]" if r["due_date"] else ""
        head = f"{r['target']} - " if r["target"] else ""
        folder = f"({r['folder']}) " if r["folder"] else ""
        lines.append(f"{meta['icon']} {folder}{head}{r['summary']}{due}")

    ok = send_push(
        title=f"NAS 메모 요약 ({len(rows)}건)",
        message="\n".join(lines),
        priority=4,
        tags=["memo"],
    )
    return ok, len(rows)


MANIFEST_JSON = json.dumps(
    {
        "name": "NAS 메모",
        "short_name": "NAS 메모",
        "start_url": "/memo",
        "display": "standalone",
        "background_color": "#f5f5f4",
        "theme_color": "#ca8a04",
    },
    ensure_ascii=False,
)


def get_static_file(filename: str) -> tuple[bytes, str] | None:
    """static/ 폴더의 HTML·CSS·JS 파일을 요청 시마다 읽어 반환합니다 (재시작 없이 UI 수정 반영)."""
    safe = Path(filename).name
    if not safe or safe != filename or safe.startswith("."):
        return None
    path = STATIC_DIR / safe
    if not path.is_file():
        return None
    mime = {
        ".html": "text/html; charset=utf-8",
        ".css": "text/css; charset=utf-8",
        ".js": "application/javascript; charset=utf-8",
        ".json": "application/json; charset=utf-8",
    }.get(path.suffix.lower(), "application/octet-stream")
    return path.read_bytes(), mime
