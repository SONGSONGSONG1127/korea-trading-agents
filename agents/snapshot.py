"""
일별 스냅샷 — 보유 종목의 점수·전망치를 매일 기록해 사후 검증에 쓴다.

과거 시점의 컨센서스는 무료로 구할 수 없어 '이익 방향' 가감점을 백테스트할 수 없다.
그래서 오늘부터 기록을 쌓아, 몇 달 뒤 "경고가 붙은 종목이 실제로 더 나빴는가"를 확인한다.
(아침 브리핑이 호출 — 같은 날 중복 기록하지 않음)
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

SHEET = "_스냅샷"
HEADER = ["날짜", "코드", "종목", "종가", "펀더멘탈", "가감전", "이익방향", "배당추세",
          "착시", "다음분기전망", "올해전망", "목표가", "딱지"]
KST = timezone(timedelta(hours=9))


def _ws():
    import gspread
    from .portfolio_agent import _spreadsheet
    sh = _spreadsheet()
    try:
        return sh.worksheet(SHEET)
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(title=SHEET, rows=2000, cols=len(HEADER))
        ws.update(values=[HEADER], range_name="A1")
        return ws


def record(dry: bool = False) -> list[str]:
    """전 계좌 KR 보유 종목 스냅샷 기록. 반환: 브리핑용 경고 라인."""
    from . import etf_alloc, fundamental_agent, portfolio_agent

    today = datetime.now(KST).strftime("%Y-%m-%d")
    held: dict[str, str] = {}
    for pf in portfolio_agent.list_portfolios():
        for p in portfolio_agent.load_positions(pf):
            if getattr(p, "market", "KR") == "US":
                continue
            code = str(p.code).zfill(6)
            if code.isdigit() and code not in etf_alloc.CODES:
                held.setdefault(code, p.name)
    if not held:
        return []

    rows, warn = [], []
    for code, name in held.items():
        try:
            rep = fundamental_agent.run(code, stock_name=name)
        except Exception:
            continue
        if rep.error or not rep.outlook:
            continue
        ol = rep.outlook
        raw = ol.get("raw") or {}
        q_est = [q for q in raw.get("quarter") or [] if q["est"] and q.get("영업이익") is not None]
        a_est = [a for a in raw.get("annual") or [] if a["est"] and a.get("영업이익") is not None]
        tags = ", ".join(t for _, t, _ in ol.get("flags", []))
        rows.append([today, code, name, raw.get("close") or "", rep.fund_score, rep.base_score,
                     rep.direction_adj, rep.holder_adj, "Y" if rep.trap else "",
                     q_est[-1]["영업이익"] if q_est else "",
                     a_est[-1]["영업이익"] if a_est else "",
                     raw.get("target") or "", tags])
        danger = [t for lv, t, _ in ol.get("flags", []) if lv == "danger" and t != "과거 실적 착시"]
        if danger:
            warn.append(f"{name}({', '.join(danger)})")

    if rows and not dry:
        try:
            ws = _ws()
            if today not in set(ws.col_values(1)[-len(rows) - 5:]):
                ws.append_rows(rows, value_input_option="RAW")
        except Exception as e:
            return [f"(스냅샷 기록 실패: {e})"]

    if not warn:
        return []
    return ["🚨 *보유 종목 실적 경고* — " + " · ".join(warn[:8]),
            "   과거 PER·ROE로는 싸 보여도 이익이 꺾이는 중입니다. 종목분석에서 분기 추이를 확인하세요."]
