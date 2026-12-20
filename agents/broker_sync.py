# -*- coding: utf-8 -*-
"""
주문 공통 도구 — 설정 시트(_주문설정: 비상 정지·실전 주문 잠금 등), 주문 기록(_주문기록),
장 시간, 호가 단위, 주문 한도. 실제 판단과 집행은 agents/real_fund.py 가 한다.
"""
from __future__ import annotations

import math
import time
from datetime import datetime

from . import kis as kis_mod

LOG_SHEET = "_주문기록"
LOG_HEADER = ["날짜", "시각", "계좌", "환경", "코드", "종목", "구분", "수량", "기준가", "금액", "주문번호", "결과", "메시지"]
SET_SHEET = "_주문설정"
BUY_SLIP = 0.015      # 매수는 현재가 +1.5% 지정가 (시장가는 상한가 기준 증거금이 잡혀 현금이 모자란다)


def _limit(name: str, default: float) -> float:
    try:
        return float(kis_mod._cred(name) or default)
    except ValueError:
        return default


def tick_up(price: float, etf: bool) -> int:
    if etf:
        t = 1 if price < 2000 else 5
    else:
        t = next(s for lim, s in ((2000, 1), (5000, 5), (20000, 10), (50000, 50), (200000, 100),
                                  (500000, 500), (float("inf"), 1000)) if price < lim)
    return int(math.ceil(price / t) * t)


def market_open(now: datetime | None = None) -> bool:
    now = now or datetime.now(kis_mod.KST)
    t = now.hour * 60 + now.minute
    return now.weekday() < 5 and 9 * 60 + 5 <= t <= 15 * 60 + 15


# ── 시트: 비상 정지 · 주문 기록 ──────────────────────────────────────────

def _sheet(title: str, header: list[str], rows: int = 2000):
    import gspread
    from .portfolio_agent import _spreadsheet
    sh = _spreadsheet()
    try:
        return sh.worksheet(title)
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(title=title, rows=rows, cols=len(header))
        ws.update(values=[header], range_name="A1")
        return ws


_set_cache: dict = {"t": 0.0, "v": None}


def settings(fresh: bool = False) -> dict:
    """_주문설정 시트 전체 (20초 캐시). 읽기 실패는 예외로 올린다."""
    if not fresh and _set_cache["v"] is not None and time.time() - _set_cache["t"] < 20:
        return _set_cache["v"]
    vals = _sheet(SET_SHEET, ["항목", "값"], 20).get_all_values()
    d = {str(r[0]): (str(r[1]) if len(r) > 1 else "") for r in vals[1:] if r and r[0]}
    _set_cache.update(t=time.time(), v=d)
    return d


def setting(name: str, fresh: bool = False) -> str:
    return str(settings(fresh).get(name, "")).strip()


def set_setting(name: str, value: str) -> None:
    ws = _sheet(SET_SHEET, ["항목", "값"], 20)
    vals = ws.get_all_values()
    _set_cache["v"] = None
    for i, r in enumerate(vals, 1):
        if r and r[0] == name:
            ws.update_cell(i, 2, value)
            return
    ws.append_row([name, value], value_input_option="RAW")


def halted() -> bool:
    if kis_mod._cred("KIS_HALT").upper() == "Y":
        return True
    try:
        return setting("비상정지", fresh=True).upper() == "Y"
    except Exception:
        return True      # 상태를 못 읽으면 주문하지 않는다


def set_halt(on: bool) -> None:
    set_setting("비상정지", "Y" if on else "")


def set_live(on: bool) -> None:
    """실전 주문 잠금 스위치. 해제는 관제 화면에서 사용자만 한다."""
    set_setting("실전주문", "Y" if on else "")


def master_lock() -> str:
    """secrets의 주 차단기 상태: "N"(강제 잠금) / "Y"(강제 해제) / ""(스위치를 따름)."""
    v = kis_mod._cred("KIS_LIVE_ORDERS").upper()
    return v if v in ("Y", "N") else ""


def load_orders(account: str | None = None, limit: int = 80) -> list[dict]:
    try:
        rows = _sheet(LOG_SHEET, LOG_HEADER).get_all_records()
    except Exception:
        return []
    if account:
        rows = [r for r in rows if str(r.get("계좌")) == account]
    return rows[::-1][:limit]
