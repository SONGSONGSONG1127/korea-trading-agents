# -*- coding: utf-8 -*-
"""
판단 기록 — 자동 프로그램이 내린 모든 판단(매도·매수·보류)을 사유와 함께 남긴다.

_판단기록 시트: [날짜, 시각, 계좌, 구분, 대상, 판단, 사유]
브리핑 한 번에 여러 건이 쌓이므로 add()로 모았다가 flush()에서 한 번에 기록한다 (시트 호출 절약).
계좌 화면의 "왜 이렇게 판단했나"가 이 시트를 읽는다.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

SHEET = "_판단기록"
HEADER = ["날짜", "시각", "계좌", "구분", "대상", "판단", "사유"]
_KST = timezone(timedelta(hours=9))
_buf: list[list] = []


def add(account: str, kind: str, subject: str, action: str, reason: str = "") -> None:
    now = datetime.now(_KST)
    _buf.append([now.strftime("%Y-%m-%d"), now.strftime("%H:%M"), str(account), kind,
                 str(subject), action, str(reason)[:300]])


def _ws():
    import gspread
    from .portfolio_agent import _spreadsheet
    sh = _spreadsheet()
    try:
        return sh.worksheet(SHEET)
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(title=SHEET, rows=5000, cols=8)
        ws.update(values=[HEADER], range_name="A1")
        return ws


def flush(dry: bool = False) -> int:
    """모아 둔 판단을 시트에 기록. dry면 버리기만 한다. 기록한 건수 반환."""
    rows = list(_buf)
    _buf.clear()
    if dry or not rows:
        return 0
    try:
        _ws().append_rows(rows, value_input_option="RAW")
        return len(rows)
    except Exception:
        return 0


def load(account: str | None, limit: int = 60) -> list[dict]:
    """계좌의 최근 판단 기록 (최신이 먼저)."""
    import gspread
    from .portfolio_agent import _spreadsheet
    try:
        rows = _spreadsheet().worksheet(SHEET).get_all_records()
    except gspread.WorksheetNotFound:
        return []
    if account:
        rows = [r for r in rows if str(r.get("계좌")) == account]
    return rows[::-1][:limit]
