import html as html_lib
import re
from datetime import datetime
from typing import Any

import requests

from notify import send_push

KFB_MAIN_URL = "https://portal.kfb.or.kr/compare/receiving_deposit_3.php"
KFB_SEARCH_URL = "https://portal.kfb.or.kr/compare/receiving_deposit_3_search_result.php"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Referer": KFB_MAIN_URL,
}
MAJOR_BANKS = ("국민은행", "신한은행", "하나은행", "우리은행", "농협은행")


def _clean_cell(raw_html: str) -> str:
    text = html_lib.unescape(re.sub(r"<[^>]+>", "", raw_html))
    return re.sub(r"\s+", " ", text).strip()


def _to_float(val: str) -> float | None:
    s = val.strip().replace("%", "")
    if not s or s == "-":
        return None
    try:
        return float(s)
    except ValueError:
        return None


def fetch_kfb_12m_deposits() -> list[dict[str, Any]]:
    """
    전국은행연합회 소비자포털 공개 공시에서 별도 인증키 없이
    1금융권 전체 은행의 12개월 정기예금(단리) 금리를 조회합니다.
    """
    res_main = requests.get(KFB_MAIN_URL, headers=HEADERS, timeout=15)
    res_main.raise_for_status()
    main_html = res_main.content.decode("euc-kr", "ignore")

    banks = re.findall(r'name="BankSelect"[^>]*value="([^"]+)"', main_html)
    if not banks:
        raise RuntimeError("은행연합회 은행 목록을 불러오지 못했습니다.")

    payload = {
        "BankValue": "|".join(banks),
        "InterestType": "Simple",
        "InterestMonth": "12",
        "OrderByType": "DESC",
    }
    res_list = requests.post(KFB_SEARCH_URL, data=payload, headers=HEADERS, timeout=15)
    res_list.raise_for_status()
    list_html = res_list.content.decode("euc-kr", "ignore")

    items: list[dict[str, Any]] = []
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", list_html, re.S):
        cols = [_clean_cell(c) for c in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)]
        if len(cols) < 14:
            continue
        bank = cols[0]
        product = cols[1]
        base_12m = _to_float(cols[5])
        max_12m = _to_float(cols[11])
        if max_12m is None:
            max_12m = base_12m
        if base_12m is None:
            base_12m = max_12m
        if not bank or not product or max_12m is None or base_12m is None:
            continue

        items.append(
            {
                "bank": bank,
                "product": product,
                "rate": base_12m,
                "rate2": max_12m,
            }
        )

    items.sort(key=lambda x: (x["rate2"], x["rate"]), reverse=True)
    return items


def _format_briefing(items: list[dict[str, Any]]) -> str:
    lines: list[str] = ["[1금융권 전체 TOP 5]"]
    for item in items[:5]:
        lines.append(
            f"• {item['bank']} {item['product']}\n"
            f"  최고 {item['rate2']:.2f}% (기본 {item['rate']:.2f}%)"
        )

    major_best: list[dict[str, Any]] = []
    for kw in MAJOR_BANKS:
        matched = [it for it in items if kw in it["bank"]]
        if matched:
            major_best.append(matched[0])

    if major_best:
        major_best.sort(key=lambda x: (x["rate2"], x["rate"]), reverse=True)
        lines.append("")
        lines.append("[5대 시중은행 대표 최고금리]")
        for item in major_best:
            lines.append(
                f"• {item['bank']}: 최고 {item['rate2']:.2f}% (기본 {item['rate']:.2f}%)"
            )

    lines.append("")
    lines.append("출처: 전국은행연합회 소비자포털 (12개월 단리)")
    return "\n".join(lines).strip()


def send_monthly_bank_rates(notify: bool = True) -> dict[str, Any]:
    """매월 1회 시중은행 1년 정기예금 금리를 조회해 ntfy로 전송합니다."""
    try:
        items = fetch_kfb_12m_deposits()
    except Exception as e:
        print(f"[bank_rates] 은행연합회 조회 실패: {e}")
        return {"ok": False, "error": str(e)}

    if not items:
        return {"ok": False, "error": "조회된 상품이 없습니다."}

    summary = _format_briefing(items)
    month_label = datetime.now().strftime("%Y년 %m월")
    title = f"월간 시중은행 1년 예금 금리 ({month_label})"

    pushed = False
    if notify:
        pushed = send_push(
            title=title,
            message=summary,
            priority=3,
            tags=["bank"],
        )

    return {
        "ok": True,
        "title": title,
        "count": len(items),
        "pushed": pushed,
        "summary": summary,
    }
