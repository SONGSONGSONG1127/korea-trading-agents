# -*- coding: utf-8 -*-
"""
텔레그램 리모컨 — 등록된 채팅방(TELEGRAM_CHAT_ID)에서 온 명령만 처리한다.

텔레그램으로 할 수 있는 것은 "멈추는 쪽"뿐이다 (계정이 털려도 주문이 열리지 않도록):
  상태 · 정지(비상 정지) · 잠금(실전 주문 잠금) · 도움말
잠금 해제, 비상 정지 해제, 자동집행 시작은 앱의 관제 화면에서만 한다.

실행: 주문 실행기가 주문 직전에 한 번 호출하고, PC 작업 스케줄러(KTA-remote)가 몇 분마다 호출한다.
"""
from __future__ import annotations

import requests

from . import broker_sync, kis as kis_mod
from .notify import _cred, send_telegram

HELP = ("🎛️ *리모컨 명령*\n상태 — 현재 스위치·계좌 상태\n정지 — 비상 정지 (모든 주문 중단)\n"
        "잠금 — 실전 주문 잠금\n\n해제·재개·자동집행 시작은 앱의 관제 화면에서만 됩니다.")
_OFFSET = "텔레그램오프셋"


def status_text() -> str:
    """스위치와 운용 상태 요약 (금액은 넣지 않는다 — 채팅 기록에 남으므로)."""
    from . import etf_alloc, real_fund
    try:
        c = real_fund.cfg(fresh=True)
        live = kis_mod.live_orders_enabled()
    except Exception:
        return "🎛️ 상태를 읽지 못했습니다 — 안전을 위해 주문은 나가지 않습니다."
    return "\n".join([
        "🏢 *실전투자 상태*",
        f"비상 정지: {'🛑 켜짐' if c['halt'] else '꺼짐'}",
        f"실전 주문: {'🔓 열림' if live else '🔒 잠김'}",
        f"자동집행: {'🟢 중' if c['auto'] else '⏸️ 정지'}",
        f"운용 규칙: {etf_alloc.RULES.get(c['rule'], '미설정')}",
        f"다음 점검: {real_fund.next_check(c['rule'], c['last']) if c['rule'] else '—'}",
        f"장 시간: {'열림' if broker_sync.market_open() else '닫힘'}"])


def handle(text: str) -> str:
    t = text.strip().lstrip("/").split("@")[0].strip().lower()
    if t in ("정지", "stop", "비상정지", "멈춰"):
        broker_sync.set_halt(True)
        return "🛑 비상 정지를 켰습니다. 모든 주문이 나가지 않습니다.\n해제는 앱의 관제 화면에서 하세요."
    if t in ("잠금", "lock"):
        broker_sync.set_live(False)
        return "🔒 실전 주문을 잠갔습니다. 해제는 앱의 관제 화면에서 하세요."
    if t in ("상태", "status", "start"):
        return status_text()
    if t in ("해제", "재개", "unlock", "시작", "resume"):
        return "이 명령은 텔레그램에서 받지 않습니다. 앱의 관제 화면에서 직접 켜 주세요."
    return HELP


def process() -> int:
    """새 메시지를 읽어 처리. 반환: 처리한 명령 수."""
    token, chat = _cred("TELEGRAM_BOT_TOKEN"), str(_cred("TELEGRAM_CHAT_ID")).strip()
    if not token or not chat:
        return 0
    try:
        off = int(broker_sync.setting(_OFFSET, fresh=True) or 0)
    except Exception:
        off = 0
    r = requests.get(f"https://api.telegram.org/bot{token}/getUpdates",
                     params={"offset": off + 1 if off else None, "timeout": 0,
                             "allowed_updates": '["message"]'}, timeout=20)
    ups = (r.json() or {}).get("result") or [] if r.ok else []
    n, last = 0, off
    for u in ups:
        last = max(last, int(u.get("update_id", 0)))
        m = u.get("message") or {}
        if str((m.get("chat") or {}).get("id")) != chat or not m.get("text"):
            continue      # 다른 채팅방에서 온 것은 무시
        try:
            send_telegram(handle(str(m["text"])))
            n += 1
        except Exception as e:
            send_telegram(f"명령 처리 실패: {type(e).__name__}")
    if last != off:
        broker_sync.set_setting(_OFFSET, str(last))
    return n
