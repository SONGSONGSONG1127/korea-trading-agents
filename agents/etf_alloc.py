# -*- coding: utf-8 -*-
"""
ETF 배분 — 국내 지수 ETF와 미국 지수 ETF를 나눠 드는 방식.

종목 고르기 규칙 7종이 검증(2008~2020 설계, 2021~2026 확인)을 통과하지 못해 추가한 방식.
실제 ETF 가격·분배금, 매매 비용 0.1%, 세금 15.4% 반영 검증(2007~2026)에서
'반반 보유'는 국내 지수만 보유한 것보다 수익이 높고 낙폭이 작았다.

규칙:
  half  — 두 ETF를 반반. 해가 바뀐 첫 브리핑에서 비중을 다시 반반으로 맞춘다.
  mom12 — 최근 12개월 수익률이 높은 쪽 하나만 보유, 둘 다 마이너스면 현금. 달이 바뀐 첫 브리핑에서 점검.
          (기준 기간을 바꾸면 성과가 크게 달라지는 규칙 — 선택 사항)

손절·익절은 적용하지 않는다 (검증에 없던 규칙). 설정은 _펀드설정 시트의 '비중방식' 칸에
"배분:half" 꼴로 저장한다. 모의 장부는 분배금 입금을 반영하지 않는다 (연 1.5~2% 과소 표시).
"""
from __future__ import annotations

from datetime import datetime

import pandas as pd

ASSETS = [("069500", "KODEX 200"), ("360750", "TIGER 미국S&P500")]
CODES = {c for c, _ in ASSETS}
TAXED = {"360750"}          # 해외지수 ETF: 매매차익 15.4% (국내주식형은 매매차익 비과세)
RULES = {
    "half": "반반 보유 (연 1회 비중 맞춤)",
    "mom12": "12개월 강한 쪽 보유 (둘 다 마이너스면 현금)",
}
COST = 0.001
TAX = 0.154
PREFIX = "배분:"


def is_alloc(cfg: dict) -> bool:
    return str(cfg.get("비중방식") or "").startswith(PREFIX)


def rule_of(cfg: dict) -> str:
    r = str(cfg.get("비중방식") or "")[len(PREFIX):]
    return r if r in RULES else "half"


def alloc_accounts() -> set[str]:
    """ETF 배분 계좌 이름. 조회 실패 시 빈 집합 (그 경우 일반 계좌처럼 취급된다)."""
    from . import live_fund
    try:
        return {str(c.get("계좌")) for c in live_fund.load_configs() if is_alloc(c)}
    except Exception:
        return set()


def market_data() -> dict:
    """{코드: {"price": 최근 종가, "mom": 12개월 수익률(분배금 포함 수정주가 기준), "date": 기준일}}"""
    from . import technical_agent
    out = {}
    for code, _ in ASSETS:
        df = technical_agent.fetch_daily_prices_fast(code, days=300)
        c = df["close"].astype(float)
        if len(c) < 200:
            raise ValueError(f"{code} 시세가 부족합니다 ({len(c)}일)")
        base = c.iloc[-253] if len(c) >= 253 else c.iloc[0]
        out[code] = {"price": float(c.iloc[-1]), "mom": float(c.iloc[-1] / base - 1),
                     "date": df["date"].iloc[-1].strftime("%Y-%m-%d")}
    return out


def target(rule: str, md: dict) -> dict[str, float]:
    """목표 비중 {코드: 비중}. 빈 dict = 전액 현금."""
    if rule == "mom12":
        best = max(CODES, key=lambda c: md[c]["mom"])
        return {best: 1.0} if md[best]["mom"] > 0 else {}
    return {c: 1.0 / len(ASSETS) for c, _ in ASSETS}


def build(capital: float, rule: str = "half") -> dict:
    """투자금 → 매수 표. recommend_agent.build와 같은 꼴의 rows를 돌려준다."""
    md = market_data()
    tw = target(rule, md)
    rows, invested = [], 0.0
    for code, name in ASSETS:
        w = tw.get(code, 0.0)
        px = md[code]["price"]
        qty = int(capital * w // (px * (1 + COST))) if w > 0 else 0
        amount = qty * px
        invested += amount * (1 + COST)
        rows.append({"code": code, "name": name, "weight": w, "price": px,
                     "qty": qty, "amount": amount, "mom": md[code]["mom"]})
    return {"rule": rule, "rows": rows, "capital": float(capital), "invested": invested,
            "cash": float(capital) - invested, "run_date": datetime.now().strftime("%Y-%m-%d"),
            "price_date": max(v["date"] for v in md.values())}


def due(rule: str, last: str, today: str) -> bool:
    try:
        a, b = pd.Timestamp(str(last)), pd.Timestamp(str(today))
    except (TypeError, ValueError):
        return False
    if pd.isna(a) or pd.isna(b):
        return False
    return b.year > a.year if rule == "half" else (b.year, b.month) > (a.year, a.month)


def next_check(rule: str, last: str) -> str:
    try:
        a = pd.Timestamp(str(last))
        return f"{a.year + 1}년 1월 첫 브리핑" if rule == "half" else \
            f"{(a + pd.offsets.MonthBegin(1)).strftime('%Y년 %m월')} 첫 브리핑"
    except Exception:
        return "—"


def _sell(account: str, p, qty: int, px: float, reason: str) -> tuple[float, float]:
    """일부 또는 전량 매도 기록. (입금액, 세금) 반환 — 입금액은 비용·세금 차감 후."""
    from . import portfolio_agent
    sell_px = px * (1 - COST)
    pl = (sell_px - p.buy_price) * qty
    tax = TAX * pl if (p.code in TAXED and pl > 0) else 0.0
    portfolio_agent._trade_ws().append_row([
        datetime.now().strftime("%Y-%m-%d"), account, p.code, p.name,
        round(p.buy_price, 2), round(sell_px, 2), qty, round(pl - tax, 2),
        round((sell_px / p.buy_price - 1) * 100, 2) if p.buy_price else 0.0,
        (reason + (f" (세금 {tax:,.0f} 차감)" if tax else ""))[:200], "KR",
    ])
    left = p.quantity - qty
    if left > 0:
        portfolio_agent.add_position(
            portfolio_agent.Position(p.code, p.name, p.buy_price, left, p.buy_date, "KR"),
            portfolio=account)
    else:
        portfolio_agent.remove_position(p.code, portfolio=account)
    return sell_px * qty - tax, tax


def process(dry: bool = False) -> list[str]:
    """점검일이 된 ETF 배분 계좌를 목표 비중으로 맞춘다. 텔레그램용 라인 반환."""
    from . import live_fund, portfolio_agent

    try:
        cfgs = [c for c in live_fund.load_configs() if is_alloc(c)]
    except Exception as e:
        return [f"(ETF 배분 설정 로드 실패: {e})"]
    today = datetime.now().strftime("%Y-%m-%d")
    due_all = [c for c in cfgs
               if due(rule_of(c), str(c.get("최종리밸일") or c.get("개시일") or today), today)]
    todo = [c for c in due_all if live_fund.auto_on(c, str(c.get("계좌", "")))]
    off = [f"📦 *{c.get('계좌')}* ETF 배분 점검일 — 자동집행 정지 중이라 실행하지 않음"
           for c in due_all if c not in todo]
    if not todo:
        return off
    try:
        md = market_data()
    except Exception as e:
        return [f"📦 ETF 배분: 시세 조회 실패 — {e} (다음 브리핑에서 다시 시도)"]

    names = dict(ASSETS)
    from . import decision_log
    lines: list[str] = off
    tag = "[dry] " if dry else ""
    for cfg in todo:
        account, rule = str(cfg.get("계좌", "")), rule_of(cfg)
        try:
            positions = [p for p in portfolio_agent.load_positions(account) if p.code in CODES]
            cash = float(cfg.get("현금") or 0)
        except Exception as e:
            lines.append(f"📦 {account}: 점검 실패 — {e}")
            continue
        held = {p.code: p for p in positions}
        nav = cash + sum(p.quantity * md[p.code]["price"] for p in positions)
        tw = target(rule, md)
        want = {c: int(nav * tw.get(c, 0.0) // (md[c]["price"] * (1 + COST))) for c in CODES}
        if rule == "mom12" and len(tw) == 1:
            c0 = next(iter(tw))
            if set(held) == {c0}:
                want[c0] = held[c0].quantity      # 같은 쪽 유지 — 매매 없음

        acts: list[str] = []
        why = f"ETF 배분 비중 맞춤 ({RULES[rule]})"
        for c, p in held.items():
            q = p.quantity - want[c]
            if q <= 0:
                continue
            if dry:
                acts.append(f"매도 {p.name} x{q}")
                cash += q * md[c]["price"] * (1 - COST)
                continue
            got, tax = _sell(account, p, q, md[c]["price"], why)
            cash += got
            acts.append(f"매도 {p.name} x{q}" + (f" (세금 {tax:,.0f})" if tax else ""))
        for c in CODES:
            have = held[c].quantity if c in held else 0
            px = md[c]["price"]
            q = min(want[c] - have, int(cash // (px * (1 + COST))))
            if q <= 0:
                continue
            cost = q * px * (1 + COST)
            if not dry:
                old = held.get(c)
                avg = ((old.buy_price * have + cost) / (have + q)) if old else px * (1 + COST)
                portfolio_agent.add_position(
                    portfolio_agent.Position(c, names[c], round(avg), have + q,
                                             old.buy_date if old else today, "KR"),
                    portfolio=account)
            cash -= cost
            acts.append(f"매수 {names[c]} x{q}")
        if not dry:
            try:
                live_fund.set_cash(account, cash)
                live_fund._update_last_rebal(account, today)
            except Exception as e:
                lines.append(f"📦 {account}: 현금·점검일 기록 실패 — {e}")
        mom_txt = " · ".join(f"{names[c]} {md[c]['mom']:+.1%}" for c, _ in ASSETS)
        lines.append(f"📦 *{account}* {tag}ETF 배분 점검 — {RULES[rule]}")
        lines.append(f"   12개월 수익률: {mom_txt}")
        lines.append(f"   {', '.join(acts) if acts else '매매 없음 (목표 비중 그대로)'} · 현금 {cash:,.0f}")
        decision_log.add(account, "ETF 배분", RULES[rule], ", ".join(acts) if acts else "매매 없음",
                         f"12개월 수익률 {mom_txt} → 목표 비중 "
                         + (" / ".join(f"{names[c]} {w:.0%}" for c, w in tw.items()) or "전액 현금"))
    return lines
