# -*- coding: utf-8 -*-
"""
장중 손절 와처 — 장중 30분~1시간 주기로 전 계좌 포지션의 손절/익절 신호를 점검해
즉시 텔레그램 통보한다. (운용사의 리스크 데스크 역할)

원칙:
  - 알림 전용, 집행 없음 — 자동 청산은 아침 브리핑(전일 종가 기준)이 담당.
    장중가는 네이버/야후 일봉의 당일 미확정 캔들 종가를 사용 (30분 지연 수준이면 충분).
  - 같은 날 같은 (계좌, 종목, 신호)는 1회만 알림 (_장중알림 시트로 중복 차단).
  - 장 시간 밖의 시장은 포지션 단위로 건너뜀 (KR 09:00~15:40 KST, US 09:30~16:10 ET).
"""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

ALERT_SHEET = "_장중알림"
ALERT_HEADER = ["날짜", "시각", "계좌", "코드", "종목", "신호", "현재가"]

_WATCH_SIGNALS = ("손절", "익절")
_CRASH_PCT = -2.0   # 지수 급락 알림 임계 (전일 종가 대비)


def market_open(market: str) -> bool:
    """해당 시장이 장중인지 (마감 직후 10분 여유 포함)."""
    if market == "US":
        now = datetime.now(ZoneInfo("America/New_York"))
        if now.weekday() >= 5:
            return False
        t = now.hour * 60 + now.minute
        return 9 * 60 + 30 <= t <= 16 * 60 + 10
    now = datetime.now(ZoneInfo("Asia/Seoul"))
    if now.weekday() >= 5:
        return False
    t = now.hour * 60 + now.minute
    return 9 * 60 <= t <= 15 * 60 + 40


def _alert_ws():
    import gspread
    from .portfolio_agent import _spreadsheet
    sh = _spreadsheet()
    try:
        ws = sh.worksheet(ALERT_SHEET)
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(title=ALERT_SHEET, rows=2000, cols=8)
        ws.update(values=[ALERT_HEADER], range_name="A1")
    return ws


def _crash_lines(today: str, sent: set, rows: list) -> list[str]:
    """지수가 전일 대비 _CRASH_PCT 이하로 밀리면 시황 헤드라인과 함께 1회 알림."""
    from . import market_brief

    lines: list[str] = []
    for market in ("KR", "US"):
        if not market_open(market):
            continue
        try:
            moves = market_brief.index_moves(market)
        except Exception:
            continue
        hit = [m for m in moves if m["chg_pct"] <= _CRASH_PCT]
        if not hit:
            continue
        name = hit[0]["name"]
        key = (today, "시장", name, "지수급락")
        if key in sent:
            continue
        sent.add(key)
        rows.append([today, datetime.now(ZoneInfo("Asia/Seoul")).strftime("%H:%M"),
                     "시장", name, name, "지수급락", hit[0]["close"]])
        idx_txt = " · ".join(f"{m['name']} {m['chg_pct']:+.2f}%" for m in moves)
        lines.append(f"📉 *지수 급락* — {idx_txt}")
        if market == "KR":
            try:
                arts = market_brief.fetch_mainnews(4)
                kw = market_brief.keywords(arts)
                if kw:
                    lines.append(f"   🏷️ 이슈: {' · '.join(kw)}")
                for a in arts[:3]:
                    lines.append(f"   · [{a['title']}]({a['url']})")
                if arts:
                    lines.append(f"   _{arts[0]['lead'][:150]}_")
            except Exception:
                pass
    return lines


def run(dry: bool = False) -> tuple[str, int]:
    """전 계좌 장중 점검. (텔레그램 메시지, 신규 경보 수) 반환 — 경보 없으면 ("", 0)."""
    from . import portfolio_agent

    kst_now = datetime.now(ZoneInfo("Asia/Seoul"))
    today = kst_now.strftime("%Y-%m-%d")

    try:
        ws = _alert_ws()
        # 시트가 코드를 숫자로 저장(010120→10120)하므로 _norm_code로 양쪽 정규화
        sent = {(str(r.get("날짜")), str(r.get("계좌")),
                 portfolio_agent._norm_code(str(r.get("코드"))), str(r.get("신호")))
                for r in ws.get_all_records()}
    except Exception as e:
        return f"(장중알림 시트 실패: {e})", 0

    lines: list[str] = []
    rows: list[list] = []
    n_checked = 0
    from . import etf_alloc
    alloc_pfs = etf_alloc.alloc_accounts()
    try:
        for pf in portfolio_agent.list_portfolios():
            if pf in alloc_pfs or pf.startswith("배분"):   # 이름 확인은 설정 조회 실패 대비
                continue   # ETF 배분 계좌는 손절·익절 규칙이 없다
            positions = [p for p in portfolio_agent.load_positions(pf)
                         if market_open(p.market)]
            for p in positions:
                n_checked += 1
                try:
                    sig = portfolio_agent.calc_signal(p)
                except Exception:
                    continue
                if sig.error or sig.signal not in _WATCH_SIGNALS:
                    continue
                key = (today, pf, sig.code, sig.signal)
                if key in sent:
                    continue
                sent.add(key)
                rows.append([today, kst_now.strftime("%H:%M"), pf, sig.code,
                             sig.name, sig.signal, sig.current_price])
                lines.append(f"🚨 [{pf}] *{sig.signal}*: {sig.name} — {sig.signal_reason}")
    except Exception as e:
        return f"(장중 점검 실패: {e})", 0

    # 지수 급락 감지 (시황 헤드라인 포함)
    try:
        lines = _crash_lines(today, sent, rows) + lines
    except Exception:
        pass

    if not lines:
        print(f"장중 점검 {n_checked}포지션 — 신규 경보 없음")
        return "", 0

    if not dry:
        try:
            ws.append_rows(rows)
        except Exception:
            pass

    head = (f"⚡ *장중 신호* — {kst_now.strftime('%m/%d %H:%M')} KST\n"
            f"(자동 집행은 내일 아침 브리핑 — 즉시 대응은 직접 판단)")
    return head + "\n" + "\n".join(lines), len(lines)
