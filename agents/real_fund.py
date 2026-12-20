# -*- coding: utf-8 -*-
"""
실전투자 — 실제 증권 계좌 하나를 독립적으로 운용한다 (모의 계좌·아침 브리핑과 무관).

장부를 따로 두지 않는다. 기준은 항상 증권사의 실제 잔고다:
    운용자산 = 예수금(D+2) + 운용 ETF 평가액        ← 금액은 늘 현재 평가액에 맞춘다
    목표 수량 = 운용자산 × 목표 비중 ÷ 현재가
    주문     = 목표 수량 − (실제 보유 + 미체결 매수 − 미체결 매도)

하루 흐름 (평일 09:12, scripts/broker_sync.py):
    설계(규칙) → 판단(judge) → 집행(execute) → 보고(텔레그램) → 기준가 기록

판단이 주문으로 이어지는 경우는 셋뿐이다:
    최초 편입 · 정기 점검(half: 해가 바뀜 / mom12: 달이 바뀜) · 여유 현금 편입(예수금이 운용자산의 5% 초과)
그 밖의 날은 "보유 유지"다. 손절·익절은 없다 (검증에 없던 규칙).

안전장치: 비상 정지 · 실전 주문 잠금 · 자동집행 스위치 · 장 시간 · 1건/하루 한도 · 미체결 차감 ·
운용 ETF 외 보유 종목은 건드리지 않음.
"""
from __future__ import annotations

import time
from datetime import datetime

from . import broker_sync, etf_alloc, kis as kis_mod

ENV = "real"
ACCOUNT = "실전펀드"                      # 주문기록·판단기록에 남는 이름
K_RULE, K_AUTO, K_START, K_START_NAV, K_LAST = "실전규칙", "실전자동집행", "실전개시일", "실전개시자산", "실전최종점검"
NAV_SHEET = "_실전기준가"
NAV_HEADER = ["날짜", "운용자산", "예수금", "KODEX200", "미국S&P500"]
BUFFER = 0.02                             # 매수 지정가 여유(+1.5%)와 수수료 몫으로 남겨 두는 비율
CASH_TRIGGER = 0.05                       # 예수금이 운용자산의 이 비율을 넘으면 추가 편입
NAMES = dict(etf_alloc.ASSETS)
SIDE = {"buy": "매수", "sell": "매도"}


def cfg(fresh: bool = False) -> dict:
    s = broker_sync.settings(fresh)
    rule = str(s.get(K_RULE, "")).strip()
    return {"rule": rule if rule in etf_alloc.RULES else "", "auto": str(s.get(K_AUTO, "")).upper() == "Y",
            "start": str(s.get(K_START, "")).strip(), "start_nav": kis_mod._num(s.get(K_START_NAV)),
            "last": str(s.get(K_LAST, "")).strip(),
            "halt": str(s.get("비상정지", "")).upper() == "Y" or kis_mod._cred("KIS_HALT").upper() == "Y"}


def set_rule(rule: str) -> None:
    if rule not in etf_alloc.RULES:
        raise ValueError("알 수 없는 규칙")
    broker_sync.set_setting(K_RULE, rule)


def set_auto(on: bool) -> None:
    broker_sync.set_setting(K_AUTO, "Y" if on else "")


def next_check(rule: str, last: str) -> str:
    if not last:
        return "다음 실행 때 최초 편입"
    return etf_alloc.next_check(rule, last).replace("첫 브리핑", "첫 거래일")


# ── 판단 ────────────────────────────────────────────────────────────────

def judge(client=None, now: datetime | None = None, md: dict | None = None, conf: dict | None = None) -> dict:
    """실제 잔고를 읽어 오늘 할 일을 정한다. 주문은 내지 않는다."""
    now = now or datetime.now(kis_mod.KST)
    today = now.strftime("%Y-%m-%d")
    out = {"today": today, "blocked": [], "orders": [], "skipped": [], "notes": [], "rows": [],
           "trigger": "", "why": "", "base": 0.0, "cash": 0.0, "others": [], "error": ""}
    try:
        c = conf or cfg(fresh=True)
    except Exception as e:
        out["error"] = f"설정을 읽지 못함 — {type(e).__name__}"
        out["blocked"].append(out["error"])
        return out
    out["cfg"] = c
    rule = c["rule"]
    if not rule:
        out["blocked"].append("운용 규칙이 정해지지 않음 (설계 탭)")
    if not c["auto"]:
        out["blocked"].append("자동집행 정지 중")
    if not kis_mod.live_orders_enabled():
        out["blocked"].append("실전 주문 잠금")
    if c["halt"]:
        out["blocked"].append("비상 정지 중")
    if not broker_sync.market_open(now):
        out["blocked"].append("장 시간 외 (평일 09:05~15:15)")
    try:
        k = client or kis_mod.Kis(ENV)
        bal = k.balance()
        pend = [o for o in k.today_orders() if not o["cancelled"] and o["remain"] > 0]
        md = md or etf_alloc.market_data()
    except Exception as e:
        out["error"] = f"조회 실패 — {str(e)[:150]}"
        out["blocked"].append(out["error"])
        return out

    hold, cash = bal["holdings"], bal["cash_d2"]
    px = {}
    for code in etf_alloc.CODES:
        h = hold.get(code)
        px[code] = h["price"] if h and h["price"] > 0 else md[code]["price"]
    managed = sum(hold[c_]["qty"] * px[c_] for c_ in etf_alloc.CODES if c_ in hold)
    base = cash + managed
    out.update(base=base, cash=cash, balance=bal)
    out["others"] = [f"{h['name']} {h['qty']}주" for c_, h in hold.items() if c_ not in etf_alloc.CODES]
    if out["others"]:
        out["notes"].append("운용 대상이 아닌 보유 종목은 건드리지 않음: " + ", ".join(out["others"]))

    tw = etf_alloc.target(rule or "half", md) if rule else {}
    # 오늘 주문으로 이어지는 사유
    if rule:
        if not c["last"]:
            out["trigger"], out["why"] = "최초 편입", "운용을 처음 시작 — 목표 비중대로 매수"
        elif etf_alloc.due(rule, c["last"], today):
            out["trigger"] = "정기 점검"
            out["why"] = ("해가 바뀌어 두 ETF 비중을 다시 반반으로 맞춤" if rule == "half" else
                          "달이 바뀌어 12개월 수익률을 다시 비교")
        elif base > 0 and tw and cash / base > CASH_TRIGGER:
            out["trigger"] = "여유 현금 편입"
            out["why"] = f"예수금이 운용자산의 {cash / base:.0%} — 목표 비중대로 추가 매수 (매도 없음)"
        else:
            out["why"] = f"점검일이 아님 — 보유 유지 (다음 점검: {next_check(rule, c['last'])})"
    if rule == "mom12":
        out["notes"].append("12개월 수익률 — " + ", ".join(
            f"{NAMES[c_]} {md[c_]['mom']:+.1%}" for c_ in sorted(etf_alloc.CODES)))

    logged = []
    try:
        logged = broker_sync.load_orders(None, limit=2000)
    except Exception:
        pass
    used = sum(kis_mod._num(r.get("금액")) for r in logged
               if str(r.get("날짜")) == today and str(r.get("환경")) == ENV and str(r.get("결과")) == "접수")
    cap1, cap_day = broker_sync._limit("KIS_MAX_ORDER", 3_000_000), broker_sync._limit("KIS_MAX_DAILY", 10_000_000)
    out["limits"] = {"order": cap1, "daily": cap_day, "used": used}

    cand = []
    for code, name in etf_alloc.ASSETS:
        h = hold.get(code)
        q = h["qty"] if h else 0
        pb = sum(o["remain"] for o in pend if o["code"] == code and o["side"] == "buy")
        ps = sum(o["remain"] for o in pend if o["code"] == code and o["side"] == "sell")
        w = tw.get(code, 0.0)
        tq = int(base * (1 - BUFFER) * w // px[code]) if (w > 0 and px[code] > 0) else 0
        diff = tq - (q + pb - ps) if out["trigger"] else 0
        if out["trigger"] == "여유 현금 편입" and diff < 0:
            diff = 0
        out["rows"].append({"코드": code, "종목": name, "현재가": round(px[code]), "보유": q,
                            "평가액": round(q * px[code]), "현재 비중%": round(q * px[code] / base * 100, 1) if base else 0.0,
                            "목표 비중%": round(w * 100, 1), "목표 수량": tq, "미체결": pb - ps, "주문": diff,
                            "평균단가": round(h["avg"]) if h else 0,
                            "수익률%": round((px[code] / h["avg"] - 1) * 100, 2) if h and h["avg"] else 0.0})
        if diff > 0:
            cand.append(("buy", code, name, diff, px[code]))
        elif diff < 0:
            n = min(-diff, h["sellable"] if h else 0)
            if n > 0:
                cand.append(("sell", code, name, n, px[code]))

    for side, code, name, q, p in sorted(cand, key=lambda x: x[0] != "sell"):       # 매도 먼저
        o = {"side": side, "code": code, "name": name, "qty": q, "ref": p, "amount": q * p}
        if o["amount"] > cap1:
            out["skipped"].append({**o, "why": f"1건 한도 {cap1:,.0f} 초과"})
        elif used + o["amount"] > cap_day:
            out["skipped"].append({**o, "why": f"하루 한도 {cap_day:,.0f} 초과"})
        else:
            if side == "buy":
                o["limit"] = broker_sync.tick_up(p * (1 + broker_sync.BUY_SLIP), True)
            out["orders"].append(o)
            used += o["amount"]
    return out


# ── 집행 ────────────────────────────────────────────────────────────────

def execute(j: dict, client=None, wait: float = 8.0) -> list[str]:
    """판단 결과대로 주문한다. 막힌 사유가 있으면 아무것도 하지 않는다. 반환: 결과 라인."""
    from . import decision_log
    if j["blocked"] or not j["orders"]:
        return []
    k = client or kis_mod.Kis(ENV)
    lines, rows, placed, failed = [], [], [], 0
    day = j["today"]
    sells = [o for o in j["orders"] if o["side"] == "sell"]
    for o in j["orders"]:
        qty = o["qty"]
        try:
            if o["side"] == "buy":
                bp = k.buying_power(o["code"])
                qty = min(qty, int(bp // o["limit"]))
                if qty <= 0:
                    raise kis_mod.KisError(f"주문가능금액 부족 ({bp:,.0f})")
                r = k.order("buy", o["code"], qty, price=o["limit"])
            else:
                r = k.order("sell", o["code"], qty)
            placed.append({**o, "qty": qty, "no": r["no"]})
            res, msg = "접수", ""
            lines.append(f"✅ {SIDE[o['side']]} {o['name']} {qty}주 접수"
                         + (f" (계획 {o['qty']}주 — 주문가능금액 한도)" if qty != o["qty"] else ""))
            decision_log.add(ACCOUNT, "집행", o["name"], f"{SIDE[o['side']]} {qty}주",
                             f"{j['trigger']} — {j['why']} · 기준가 {o['ref']:,.0f}")
        except Exception as e:
            failed += 1
            res, msg, r = "실패", str(e)[:150], {"no": ""}
            lines.append(f"🚨 {SIDE[o['side']]} {o['name']} {qty}주 실패 — {msg}")
        rows.append([day, datetime.now(kis_mod.KST).strftime("%H:%M:%S"), ACCOUNT, ENV, o["code"], o["name"],
                     SIDE[o["side"]], qty, round(o["ref"]), round(qty * o["ref"]), r["no"], res, msg])
        if sells and o is sells[-1]:
            time.sleep(min(wait, 3))          # 매도 대금이 주문가능금액에 잡힐 시간
    try:
        broker_sync._sheet(broker_sync.LOG_SHEET, broker_sync.LOG_HEADER).append_rows(rows, value_input_option="RAW")
    except Exception as e:
        lines.append(f"(주문 기록 저장 실패: {type(e).__name__})")
    if placed:
        time.sleep(wait)
        try:
            st = {o["no"]: o for o in k.today_orders()}
            for o in placed:
                s = st.get(o["no"])
                if s:
                    lines.append(f"   {o['name']}: 체결 {s['filled']}/{s['qty']}주"
                                 + (f" · 평균 {s['avg']:,.0f}" if s["filled"] else " · 미체결"))
        except Exception as e:
            lines.append(f"(체결 확인 실패: {str(e)[:80]})")
    if not failed and j["trigger"] in ("최초 편입", "정기 점검"):
        _mark_checked(j)
    return lines


def _mark_checked(j: dict) -> None:
    c = j.get("cfg") or {}
    broker_sync.set_setting(K_LAST, j["today"])
    if not c.get("start"):
        broker_sync.set_setting(K_START, j["today"])
        broker_sync.set_setting(K_START_NAV, str(round(j["base"])))


# ── 기준가 ──────────────────────────────────────────────────────────────

def record_nav(j: dict) -> None:
    """하루 한 줄 — 운용자산과 두 ETF 가격(지수 대비 성과 비교용)."""
    if j.get("error") or not j.get("rows"):
        return
    ws = broker_sync._sheet(NAV_SHEET, NAV_HEADER, 3000)
    px = {r["코드"]: r["현재가"] for r in j["rows"]}
    row = [j["today"], round(j["base"]), round(j["cash"]), px.get("069500", 0), px.get("360750", 0)]
    dates = ws.col_values(1)
    if dates and dates[-1] == j["today"]:
        ws.update(values=[row], range_name=f"A{len(dates)}")
    else:
        ws.append_row(row, value_input_option="RAW")


def load_nav() -> list[dict]:
    try:
        return broker_sync._sheet(NAV_SHEET, NAV_HEADER, 3000).get_all_records()
    except Exception:
        return []


# ── 하루 실행 ───────────────────────────────────────────────────────────

def report(j: dict, results: list[str]) -> str:
    c = j.get("cfg") or {}
    lines = ["🏢 *실전투자 일일 보고*"]
    if j.get("error"):
        return "\n".join(lines + [f"🚨 {j['error']}"])
    lines.append(f"운용자산 {j['base']:,.0f}원 (예수금 {j['cash']:,.0f})")
    if c.get("start_nav"):
        lines.append(f"개시({c['start']}) 대비 {j['base'] / c['start_nav'] - 1:+.2%} — 입출금이 있었다면 그만큼 어긋남")
    for r in j["rows"]:
        if r["보유"] or r["목표 비중%"]:
            lines.append(f"· {r['종목']} {r['보유']}주 · 비중 {r['현재 비중%']}% (목표 {r['목표 비중%']}%)"
                         + (f" · {r['수익률%']:+.1f}%" if r["보유"] else ""))
    lines.append(f"판단: {j['trigger'] or '보유 유지'} — {j['why']}" if j["why"] else "판단: —")
    for n in j["notes"]:
        lines.append(f"ℹ️ {n}")
    for s in j["skipped"]:
        lines.append(f"⛔ {SIDE[s['side']]} {s['name']} {s['qty']}주 보류 — {s['why']}")
    if j["orders"] and j["blocked"]:
        lines.append("주문 안 함 — " + " · ".join(j["blocked"]))
        lines.append("(계획: " + ", ".join(f"{SIDE[o['side']]} {o['name']} {o['qty']}주" for o in j["orders"]) + ")")
    lines += results
    return "\n".join(lines)


def run(dry: bool = False) -> str:
    """판단 → 집행 → 기록. 반환: 텔레그램 보고문 (설정이 없으면 빈 문자열)."""
    from . import decision_log
    if not kis_mod.configured(ENV):
        return ""
    if not dry:
        try:      # 주문 전에 텔레그램으로 온 정지·잠금 명령부터 반영한다
            from . import remote
            remote.process()
        except Exception:
            pass
    j = judge()
    if not (j.get("cfg") or {}).get("rule") and not j.get("error"):
        return ""          # 아직 설계 전 — 조용히 넘어간다
    results: list[str] = []
    if not dry and not j.get("error"):
        decision_log.add(ACCOUNT, "판단", j["trigger"] or "보유 유지",
                         ", ".join(f"{SIDE[o['side']]} {o['name']} {o['qty']}주" for o in j["orders"]) or "주문 없음",
                         j["why"] + (" · 주문 안 함: " + " · ".join(j["blocked"]) if j["blocked"] and j["orders"] else ""))
        results = execute(j)
        if not j["blocked"] and not j["orders"] and j["trigger"] in ("최초 편입", "정기 점검") and not j["skipped"]:
            _mark_checked(j)          # 점검했고 바꿀 것이 없었다
        try:
            record_nav(j)
        except Exception:
            results.append("(기준가 기록 실패)")
        decision_log.flush()
    return report(j, results)
