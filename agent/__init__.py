"""공개용 예시 핸들러 — 게이트웨이 계약 handle_message(session_key, text, received_at) -> list[str].

대회에서 쓴 실제 상담 로직(시스템 프롬프트·도구·정책·지식베이스)은 공개하지 않는다.
이 모듈은 같은 계약 위에서 llm.generate(백엔드 체인)·미디어 첨부·말풍선 포맷터를 연결하는 최소 예시다.
"""
from __future__ import annotations

import os
from collections import OrderedDict

SYSTEM = os.environ.get(
    "AGENT_SYSTEM_PROMPT",
    "당신은 카카오톡 채널의 친절한 상담 챗봇입니다. 짧고 정확하게 한국어로 답하고, 모르는 것은 모른다고 말하세요.")
MAX_TURNS = int(os.environ.get("AGENT_HISTORY_TURNS", "6"))  # 세션별로 기억할 최근 왕복 수
MAX_SESSIONS = 1000
FALLBACK = "죄송합니다. 지금은 답변을 만들지 못했어요. 잠시 후 다시 말씀해 주세요."

_history: "OrderedDict[str, list]" = OrderedDict()


def _text_of(content) -> str:
    """thought 파트를 뺀 텍스트만 모은다."""
    return "".join(p.text for p in (content.parts or [])
                   if getattr(p, "text", None) and not getattr(p, "thought", False)).strip()


async def handle_message(session_key: str, text: str, received_at: str) -> list[str]:
    """말풍선 1~2개(각 450자 이하)를 반환한다. 시간 상한은 게이트웨이의 안전 타이머가 맡는다."""
    from google.genai import types

    from agent import format as fmt
    from agent import llm
    from integ.media import extract_media

    hist = _history.setdefault(session_key, [])
    _history.move_to_end(session_key)
    while len(_history) > MAX_SESSIONS:
        _history.popitem(last=False)

    media = extract_media(text)
    parts = [types.Part.from_text(text=text)]
    if media:
        mparts, failed = await llm.media_parts([u for k, u in media if k == "image"],
                                               [u for k, u in media if k == "audio"])
        parts += mparts
        if failed:
            parts.append(types.Part.from_text(text="(첨부 일부를 열 수 없었습니다)"))
    user = types.Content(role="user", parts=parts)

    resp = await llm.generate(hist + [user], system=SYSTEM, tools=None, timeout=25)
    cand = resp.candidates[0] if resp.candidates else None
    answer = _text_of(cand.content) if cand and cand.content else ""

    hist += [user, types.Content(role="model", parts=[types.Part.from_text(text=answer or FALLBACK)])]
    del hist[:-2 * MAX_TURNS]
    return fmt.to_bubbles(answer, max_bubbles=2) or [FALLBACK]


async def warmup() -> bool:
    """콜드 스타트 제거: 인증·HTTP 연결을 데우는 최소 호출. 게이트웨이가 기동 직후와 유휴 시 주기적으로 부른다."""
    try:
        from google.genai import types

        from agent import llm

        await llm.generate([types.Content(role="user", parts=[types.Part.from_text(text="안녕하세요")])],
                           system=SYSTEM, tools=None, timeout=20, max_tokens=64)
        return True
    except Exception:  # noqa: BLE001
        return False


__all__ = ["handle_message", "warmup"]
