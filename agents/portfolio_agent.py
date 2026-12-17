# -*- coding: utf-8 -*-
"""
포트폴리오 관리 에이전트

Google Sheets 탭(워크시트) 하나 = 계좌(포트폴리오) 하나.
각 탭 컬럼 (1행 = 헤더):
    A:code  B:name  C:buy_price  D:quantity  E:buy_date

신호 판단 기준 (ATR + 기술점수 복합):
  score_series() 반환값 -1~+1 × 100 = -100~+100 스케일
  강한 상승: 40~70, 보통: 10~30, 중립: -10~+10, 약세: -30 이하
"""
from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd

SCOPES = [
    "https://spreadsheets.google.com/feeds",
    "https://www.googleapis.com/auth/drive",
]
HEADER = ["code", "name", "buy_price", "quantity", "buy_date", "market"]
DEFAULT_PORTFOLIO = "기본 계좌"


def _norm_code(code: str) -> str:
    """국장 6자리는 zfill, 미장 티커는 대문자 그대로."""
    c = str(code).strip()
    return c.zfill(6) if c.isdigit() else c.upper()


# ── 데이터 모델 ───────────────────────────────────────────────────────────

@dataclass
class Position:
    code: str
    name: str
    buy_price: float
    quantity: int
    buy_date: str
    market: str = "KR"   # "KR" | "US"


@dataclass
class PositionSignal:
    code: str
    name: str
    buy_price: float
    quantity: int
    buy_date: str
    market: str = "KR"

    current_price: float = 0.0
    atr: float = 0.0
    stop_loss: float = 0.0
    target1: float = 0.0       # 매수가 + 2.0 × ATR
    target2: float = 0.0       # 매수가 + 3.0 × ATR

    return_pct: float = 0.0    # %
    profit_loss: float = 0.0   # 원
    eval_amount: float = 0.0   # 평가금액
    dividends: float = 0.0     # 보유 기간 배당 수령액 (US만 계산)

    strategy_score: int = 0    # -100 ~ +100 (score_series × 100)
    signal: str = "확인중"     # 손절 / 익절 / 익절 고려 / 보유 / 오류
    signal_reason: str = ""
    error: str = ""


# ── Google Sheets 연결 ────────────────────────────────────────────────────

def _spreadsheet():
    """스프레드시트 객체 반환."""
    import gspread
    from google.oauth2.service_account import Credentials
    import streamlit as st

    creds = Credentials.from_service_account_info(
        dict(st.secrets["gcp_service_account"]),
        scopes=SCOPES,
    )
    gc = gspread.authorize(creds)
    return gc.open_by_key(st.secrets["GSHEET_ID"])


def _get_worksheet(portfolio: str = DEFAULT_PORTFOLIO, create: bool = True):
    """포트폴리오 이름으로 워크시트 반환. 없으면 새로 생성 (create=False면 오류).

    읽기만 하는 경로는 create=False — 구글 시트에서 탭 이름을 직접 바꾼 계좌를 설정에 남은
    옛 이름으로 읽다가 빈 탭을 새로 만들어, 보유 종목이 사라진 것처럼 보이던 문제를 막는다."""
    import gspread
    sh = _spreadsheet()
    try:
        ws = sh.worksheet(portfolio)
    except gspread.WorksheetNotFound:
        if not create:
            raise
        ws = sh.add_worksheet(title=portfolio, rows=500, cols=10)
        ws.update(values=[HEADER], range_name="A1")
        return ws

    # 헤더 없으면 초기화
    if ws.row_values(1) != HEADER:
        ws.update(values=[HEADER], range_name="A1")
    return ws


# ── 포트폴리오(계좌) 관리 ─────────────────────────────────────────────────

def list_portfolios() -> list[str]:
    """스프레드시트 탭 이름 목록 반환. 없으면 기본 계좌 생성.

    "_"로 시작하는 탭은 시스템 탭(예: _펀드시뮬로그)이므로 계좌 목록에서 제외.
    """
    sh = _spreadsheet()
    titles = [ws.title for ws in sh.worksheets() if not ws.title.startswith("_")]
    if not titles:
        _get_worksheet(DEFAULT_PORTFOLIO)
        return [DEFAULT_PORTFOLIO]
    return titles


def add_portfolio(name: str) -> None:
    """새 계좌(탭) 추가."""
    import gspread
    sh = _spreadsheet()
    try:
        sh.worksheet(name)
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(title=name, rows=500, cols=10)
        ws.update(values=[HEADER], range_name="A1")


def rename_portfolio(old_name: str, new_name: str) -> None:
    """계좌 이름 변경. 펀드설정·기준가·매매이력·장중알림에 적힌 계좌명도 함께 바꾼다
    (안 바꾸면 리밸런싱 설정·기준가 기록·매매 이력이 옛 이름에 남아 끊긴다)."""
    sh = _spreadsheet()
    ws = sh.worksheet(old_name)
    ws.update_title(new_name)
    for ws2 in sh.worksheets():
        if not ws2.title.startswith("_"):
            continue
        try:
            head = ws2.row_values(1)
            if "계좌" not in head:
                continue
            col = head.index("계좌") + 1
            vals = ws2.col_values(col)
            cells = [{"range": gspread_a1(i, col), "values": [[new_name]]}
                     for i, v in enumerate(vals, 1) if i > 1 and str(v) == old_name]
            if cells:
                ws2.batch_update(cells)
        except Exception:
            continue


def gspread_a1(row: int, col: int) -> str:
    from gspread.utils import rowcol_to_a1
    return rowcol_to_a1(row, col)


def delete_portfolio(name: str) -> None:
    """계좌(탭) 삭제. 마지막 계좌면 삭제 불가. (시스템 탭은 계좌 수에서 제외)"""
    sh = _spreadsheet()
    visible = [ws for ws in sh.worksheets() if not ws.title.startswith("_")]
    if len(visible) <= 1:
        raise ValueError("마지막 계좌는 삭제할 수 없습니다.")
    ws = sh.worksheet(name)
    sh.del_worksheet(ws)


# ── 포지션 CRUD ───────────────────────────────────────────────────────────

def load_positions(portfolio: str = DEFAULT_PORTFOLIO) -> list[Position]:
    """해당 계좌의 포지션 목록 로드. 탭이 없으면 만들지 않고 오류를 낸다."""
    ws = _get_worksheet(portfolio, create=False)
    records = ws.get_all_records()
    positions = []
    for r in records:
        try:
            positions.append(Position(
                code=_norm_code(r["code"]),
                name=str(r["name"]),
                buy_price=float(r["buy_price"]),
                quantity=int(r["quantity"]),
                buy_date=str(r["buy_date"]),
                market=str(r.get("market") or "KR"),
            ))
        except (KeyError, ValueError):
            continue
    return positions


def add_position(pos: Position, portfolio: str = DEFAULT_PORTFOLIO) -> None:
    """포지션 추가 (같은 종목 코드가 있으면 덮어씀)."""
    ws = _get_worksheet(portfolio)
    _delete_by_code(ws, pos.code)
    ws.append_row([pos.code, pos.name, pos.buy_price, pos.quantity, pos.buy_date, pos.market])


def remove_position(code: str, portfolio: str = DEFAULT_PORTFOLIO) -> bool:
    """종목코드로 포지션 삭제. 성공 여부 반환."""
    ws = _get_worksheet(portfolio)
    return _delete_by_code(ws, _norm_code(code))


def _delete_by_code(ws, code: str) -> bool:
    col = ws.col_values(1)
    for i, val in enumerate(col[1:], start=2):
        if _norm_code(val) == _norm_code(code):
            ws.delete_rows(i)
            return True
    return False


# ── 매매 이력 (모의계좌 자동 집행 기록) ──────────────────────────────────

TRADE_SHEET = "_매매이력"
TRADE_HEADER = ["날짜", "계좌", "코드", "종목", "매수가", "매도가", "수량",
                "손익", "수익률(%)", "사유", "시장"]


def _trade_ws():
    import gspread
    sh = _spreadsheet()
    try:
        ws = sh.worksheet(TRADE_SHEET)
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(title=TRADE_SHEET, rows=2000, cols=12)
        ws.update(values=[TRADE_HEADER], range_name="A1")
    return ws


def close_position(sig: "PositionSignal", portfolio: str,
                   cost_rate: float = 0.003) -> dict:
    """신호에 따라 포지션 청산: 매매이력 기록 후 포트폴리오에서 제거.

    매도가 = 현재가 × (1 − cost_rate)  (수수료·세금·슬리피지 반영)
    """
    from datetime import datetime
    sell_px = sig.current_price * (1 - cost_rate)
    pl = (sell_px - sig.buy_price) * sig.quantity
    ret = (sell_px / sig.buy_price - 1) * 100 if sig.buy_price else 0.0
    _trade_ws().append_row([
        datetime.now().strftime("%Y-%m-%d"),
        portfolio, sig.code, sig.name,
        round(sig.buy_price, 2), round(sell_px, 2), sig.quantity,
        round(pl, 2), round(ret, 2),
        f"{sig.signal} — {sig.signal_reason}"[:200],
        sig.market,
    ])
    remove_position(sig.code, portfolio=portfolio)
    return {"code": sig.code, "name": sig.name, "signal": sig.signal,
            "sell_px": sell_px, "pl": pl, "ret": ret}


def load_trades(portfolio: str | None = None) -> list[dict]:
    """매매 이력 조회 (계좌 필터 선택)."""
    import gspread
    sh = _spreadsheet()
    try:
        ws = sh.worksheet(TRADE_SHEET)
    except gspread.WorksheetNotFound:
        return []
    rows = ws.get_all_records()
    if portfolio:
        rows = [r for r in rows if str(r.get("계좌")) == portfolio]
    return rows


# ── ATR 계산 ──────────────────────────────────────────────────────────────

def _atr(df: pd.DataFrame, period: int = 14) -> float:
    hi, lo, cl = df["high"], df["low"], df["close"]
    prev_cl = cl.shift(1)
    tr = pd.concat([
        hi - lo,
        (hi - prev_cl).abs(),
        (lo - prev_cl).abs(),
    ], axis=1).max(axis=1)
    return float(tr.rolling(period).mean().iloc[-1])


# ── 신호 계산 ─────────────────────────────────────────────────────────────

def calc_signal(pos: Position) -> PositionSignal:
    """포지션 한 건의 신호 계산."""
    from . import technical_agent, backtest

    sig = PositionSignal(
        code=pos.code, name=pos.name,
        buy_price=pos.buy_price, quantity=pos.quantity, buy_date=pos.buy_date,
        market=pos.market,
    )

    try:
        if pos.market == "US":
            from . import us_data
            df = us_data.fetch_daily_prices(pos.code, days=90)
            if pos.buy_date:
                sig.dividends = us_data.dividends_since(pos.code, pos.buy_date) * pos.quantity
        else:
            df = technical_agent.fetch_daily_prices_fast(pos.code, days=60)
        if len(df) < 20:
            sig.signal = "오류"
            sig.error = "시세 데이터 부족"
            return sig

        current_price = float(df["close"].iloc[-1])
        atr = _atr(df)

        _r = (lambda v: round(v, 2)) if pos.market == "US" else (lambda v: round(v))
        sig.current_price = current_price
        sig.atr           = atr
        sig.stop_loss     = _r(pos.buy_price - 1.5 * atr)
        sig.target1       = _r(pos.buy_price + 2.0 * atr)
        sig.target2       = _r(pos.buy_price + 3.0 * atr)
        sig.return_pct    = (current_price - pos.buy_price) / pos.buy_price * 100
        sig.profit_loss   = (current_price - pos.buy_price) * pos.quantity
        sig.eval_amount   = current_price * pos.quantity

        enriched = technical_agent.enrich(df.copy())
        raw_score = backtest.score_series(enriched).iloc[-1]
        # score_series 반환값은 -1~+1. ×100 해서 정수 표현
        sig.strategy_score = int(raw_score * 100) if not pd.isna(raw_score) else 0

    except Exception as e:
        sig.signal = "오류"
        sig.error  = str(e)
        return sig

    # ── 신호 판단 ─────────────────────────────────────────────────────────
    # strategy_score: 강세 ≥ 30, 중립 -10~30, 약세 < -10, 하락 < -30
    p, bp, sl, t1, t2 = (
        sig.current_price, sig.buy_price,
        sig.stop_loss, sig.target1, sig.target2,
    )
    sc = sig.strategy_score
    rp = sig.return_pct

    if p <= sl:
        # ATR 손절: 명확한 추세 이탈
        sig.signal        = "손절"
        sig.signal_reason = f"현재가({p:,.0f})가 손절선({sl:,.0f}) 하회 — ATR 기준 추세 이탈"

    elif p >= t2 and sc < 10:
        # 2차 목표가 도달 + 모멘텀 중립 이하 → 익절
        sig.signal        = "익절"
        sig.signal_reason = f"2차 목표가({t2:,.0f}) 도달, 기술점수 {sc:+d} 모멘텀 소멸"

    elif p >= t1 and sc < -10:
        # 1차 목표가 도달 + 점수가 약세권 → 익절
        sig.signal        = "익절"
        sig.signal_reason = f"1차 목표가({t1:,.0f}) 도달, 기술점수 {sc:+d} 하락 전환"

    elif rp >= 8 and sc < -25:
        # 수익 확보됐는데 기술 점수가 명확히 하락 전환
        sig.signal        = "익절 고려"
        sig.signal_reason = f"수익률 {rp:.1f}%, 기술점수 {sc:+d} 약세 — 일부 익절 고려"

    else:
        sig.signal = "보유"
        if p <= sl * 1.05:
            # 손절선 근처 경고
            sig.signal_reason = f"손절선({sl:,.0f}) 근접 주의 — 기술점수 {sc:+d}"
        elif rp < 0:
            sig.signal_reason = f"손절선 위 보유 유지 — 수익률 {rp:+.1f}%, 기술점수 {sc:+d}"
        elif sc >= 30:
            sig.signal_reason = f"기술점수 {sc:+d} 강세 — 상승 추세 유지"
        else:
            sig.signal_reason = f"수익률 {rp:+.1f}%, 기술점수 {sc:+d} 중립 — 손절선 위 보유"

    return sig


def calc_all_signals(positions: list[Position]) -> list[PositionSignal]:
    return [calc_signal(p) for p in positions]
