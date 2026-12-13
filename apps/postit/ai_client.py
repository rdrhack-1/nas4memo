import json
import os
from typing import Any

import requests


def get_ai_provider() -> str:
    """활성 AI 제공자 반환: gemini | openai | claude | none"""
    return os.getenv("AI_PROVIDER", "gemini").strip().lower() or "none"


def get_ai_display_name(provider: str | None = None) -> str:
    p = (provider or get_ai_provider()).lower()
    return {
        "gemini": "Gemini",
        "openai": "GPT",
        "claude": "Claude",
    }.get(p, "AI")


def _extract_json_block(text: str) -> dict[str, Any] | None:
    s = text.strip()
    if s.startswith("```"):
        s = s.split("\n", 1)[-1]
        if s.endswith("```"):
            s = s[:-3]
        s = s.strip()
    try:
        parsed = json.loads(s)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        start = s.find("{")
        end = s.rfind("}")
        if start != -1 and end > start:
            try:
                parsed = json.loads(s[start : end + 1])
                return parsed if isinstance(parsed, dict) else None
            except Exception:
                return None
    return None


def _call_gemini(
    prompt: str,
    json_mode: bool = False,
    image_mime: str | None = None,
    image_b64: str | None = None,
    temperature: float = 0.2,
) -> str | None:
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key or api_key.startswith("your-"):
        return None

    parts: list[dict[str, Any]] = [{"text": prompt}]
    if image_b64 and image_mime:
        parts.append({"inline_data": {"mime_type": image_mime, "data": image_b64}})

    preferred = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip()
    models: list[str] = []
    for m in (preferred, "gemini-2.5-flash", "gemini-2.5-flash-lite"):
        if m and m not in models:
            models.append(m)

    gen_cfg: dict[str, Any] = {"temperature": temperature}
    if json_mode:
        gen_cfg["responseMimeType"] = "application/json"

    payload = {"contents": [{"parts": parts}], "generationConfig": gen_cfg}
    for model in models:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        try:
            res = requests.post(
                url,
                headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
                json=payload,
                timeout=30,
            )
            if res.status_code != 200:
                print(f"[ai:gemini] {model} HTTP {res.status_code}")
                continue
            cand_parts = (res.json().get("candidates") or [{}])[0].get("content", {}).get("parts") or []
            text = "\n".join(str(p.get("text", "")) for p in cand_parts if p.get("text")).strip()
            if text:
                return text
        except Exception as e:
            print(f"[ai:gemini] {model} error: {e}")
    return None


def _call_openai(
    prompt: str,
    json_mode: bool = False,
    image_mime: str | None = None,
    image_b64: str | None = None,
    temperature: float = 0.2,
) -> str | None:
    """OpenAI API 및 OpenAI 호환 엔드포인트(Ollama, Groq, OpenRouter 등) 지원"""
    api_key = os.getenv("OPENAI_API_KEY", "").strip()
    base_url = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    model = os.getenv("OPENAI_MODEL", "gpt-4o-mini").strip() or "gpt-4o-mini"

    # 로컬 Ollama 등은 api_key가 비어 있어도 호출 가능하므로 base_url이 기본 OpenAI일 때만 키 체크
    if base_url == "https://api.openai.com/v1" and (not api_key or api_key.startswith("your-")):
        return None

    content: Any = prompt
    if image_b64 and image_mime:
        content = [
            {"type": "text", "text": prompt},
            {"type": "image_url", "image_url": {"url": f"data:{image_mime};base64,{image_b64}"}},
        ]

    payload: dict[str, Any] = {
        "model": model,
        "messages": [{"role": "user", "content": content}],
        "temperature": temperature,
    }
    if json_mode:
        payload["response_format"] = {"type": "json_object"}

    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    try:
        res = requests.post(f"{base_url}/chat/completions", headers=headers, json=payload, timeout=35)
        if res.status_code != 200:
            print(f"[ai:openai] {model} HTTP {res.status_code}")
            return None
        choices = res.json().get("choices") or []
        if choices:
            return str(choices[0].get("message", {}).get("content", "")).strip() or None
    except Exception as e:
        print(f"[ai:openai] error: {e}")
    return None


def _call_claude(
    prompt: str,
    json_mode: bool = False,
    image_mime: str | None = None,
    image_b64: str | None = None,
    temperature: float = 0.2,
) -> str | None:
    """Anthropic Claude Messages API 지원"""
    api_key = os.getenv("ANTHROPIC_API_KEY", "").strip()
    if not api_key or api_key.startswith("your-"):
        return None

    model = os.getenv("ANTHROPIC_MODEL", "claude-3-5-haiku-latest").strip() or "claude-3-5-haiku-latest"
    content: list[dict[str, Any]] = []
    if image_b64 and image_mime:
        content.append(
            {
                "type": "image",
                "source": {"type": "base64", "media_type": image_mime, "data": image_b64},
            }
        )
    final_prompt = prompt + ("\n\n반드시 순수 JSON 객체만 출력하세요." if json_mode else "")
    content.append({"type": "text", "text": final_prompt})

    payload = {
        "model": model,
        "max_tokens": 1024,
        "temperature": temperature,
        "messages": [{"role": "user", "content": content}],
    }
    headers = {
        "x-api-key": api_key,
        "anthropic-version": "2023-06-01",
        "Content-Type": "application/json",
    }
    try:
        res = requests.post("https://api.anthropic.com/v1/messages", headers=headers, json=payload, timeout=35)
        if res.status_code != 200:
            print(f"[ai:claude] {model} HTTP {res.status_code}")
            return None
        blocks = res.json().get("content") or []
        text = "\n".join(str(b.get("text", "")) for b in blocks if b.get("type") == "text").strip()
        return text or None
    except Exception as e:
        print(f"[ai:claude] error: {e}")
    return None


def analyze_json_with_ai(
    prompt: str,
    image_mime: str | None = None,
    image_b64: str | None = None,
) -> tuple[dict[str, Any] | None, str]:
    """설정된 AI_PROVIDER로 JSON 분석 결과를 반환합니다."""
    provider = get_ai_provider()
    if provider == "none":
        return None, "rule"

    dispatch = {
        "gemini": _call_gemini,
        "openai": _call_openai,
        "claude": _call_claude,
    }
    fn = dispatch.get(provider)
    if not fn:
        return None, "rule"

    raw = fn(prompt, json_mode=True, image_mime=image_mime, image_b64=image_b64, temperature=0.1)
    if not raw:
        return None, "rule"

    parsed = _extract_json_block(raw)
    if not parsed:
        return None, "rule"
    return parsed, provider


def generate_chat_reply(prompt: str) -> tuple[str, str] | None:
    """설정된 AI_PROVIDER로 메모/댓글용 간결한 답변을 생성합니다."""
    provider = get_ai_provider()
    if provider == "none":
        return None

    dispatch = {
        "gemini": _call_gemini,
        "openai": _call_openai,
        "claude": _call_claude,
    }
    fn = dispatch.get(provider)
    if not fn:
        return None

    raw = fn(prompt, json_mode=False, temperature=0.4)
    if not raw:
        return None
    cleaned = raw.replace("**", "").replace("__", "").strip()
    return (get_ai_display_name(provider), cleaned)
