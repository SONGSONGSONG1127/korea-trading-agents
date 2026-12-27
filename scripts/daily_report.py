# -*- coding: utf-8 -*-
"""
일일 브리핑 (GitHub Actions 크론용, 매일 아침 07:00 KST)

  1. 모든 포트폴리오 계좌의 신호 점검 → 손절/익절/익절 고려 발생 시 강조
  2. K 스크리너 top5 + USA 스크리너 top5 요약
  3. 트랙레코드: 오늘의 top 종목을 _트랙레코드 시트에 자동 기록 (성과 검증용)
  4. 텔레그램 발송

로컬 테스트: python scripts/daily_report.py --dry  (발송·기록 없이 출력만)
"""
from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

KST = timezone(timedelta(hours=9))

TRACK_SHEET = "_트랙레코드"
TRACK_HEADER = ["날짜", "시장", "순위", "코드", "종목", "점수", "종가"]


def portfolio_section(dry: bool = False) -> tuple[str, int]:
    """전 계좌 신호 요약. '모의' 계좌는 손절/익절 신호를 자동 집행. (텍스트, 경보 수)"""
    from agents import portfolio_agent
    lines, n_alerts = [], 0
    sold: dict[str, list[dict]] = {}
    from agents import decision_log, etf_alloc, live_fund
    try:
        cfg_by = {str(c.get("계좌")): c for c in live_fund.load_configs()}
    except Exception:
        cfg_by = {}
    alloc_pfs = {a for a, c in cfg_by.items() if etf_alloc.is_alloc(c)}
    try:
        for pf in portfolio_agent.list_portfolios():
            positions = portfolio_agent.load_positions(pf)
            if not positions:
                continue
            sigs = portfolio_agent.calc_all_signals(positions)
            alerts = [s for s in sigs if s.signal in ("손절", "익절", "익절 고려")]
            total_inv = sum(s.buy_price * s.quantity for s in sigs)
            total_ev = sum(s.eval_amount for s in sigs)
            pl_pct = (total_ev / total_inv - 1) * 100 if total_inv else 0
            if pf in alloc_pfs or pf.startswith("배분"):   # 이름 확인은 설정 조회 실패 대비
                # ETF 배분 계좌: 손절·익절 규칙 없음 (검증에 없던 규칙) — 경보도 내지 않는다
                lines.append(f"*{pf}* — 보유분 수익률 {pl_pct:+.1f}% (ETF 배분 · 손절·익절 없음)")
                continue
            lines.append(f"*{pf}* — 수익률 {pl_pct:+.1f}% ({len(sigs)}종목)")
            # 자동집행: 설정의 스위치(Y/N)가 우선, 없으면 종전처럼 이름(모의/펀드)으로 판단
            is_paper = live_fund.auto_on(cfg_by.get(pf), pf)
            for s in alerts:
                n_alerts += 1
                if is_paper and s.signal in ("손절", "익절") and not s.error:
                    # 모의계좌: 자동 청산 + 매매이력 기록 (실계좌는 알림만)
                    if dry:
                        lines.append(f"  🤖[dry] 자동 {s.signal} 예정: {s.name}")
                        sold.setdefault(pf, []).append({
                            "code": s.code, "name": s.name, "signal": s.signal,
                            "proceeds": s.current_price * 0.997 * s.quantity})
                    else:
                        try:
                            t = portfolio_agent.close_position(s, portfolio=pf)
                            sold.setdefault(pf, []).append({
                                "code": s.code, "name": s.name, "signal": s.signal,
                                "proceeds": t["sell_px"] * s.quantity})
                            # 매도 대금은 계좌 현금으로 보존 (NAV·리밸 예산에 반영).
                            # 이름이 아니라 펀드설정 유무로 판단 — '모의-'로 시작하는 펀드 계좌는
                            # 대금이 사라져 기준가가 깎이던 문제. 설정 없는 계좌는 아무 일도 없다.
                            try:
                                from agents import live_fund
                                live_fund.add_cash(pf, t["sell_px"] * s.quantity)
                            except Exception:
                                pass
                            lines.append(f"  🤖 자동 {t['signal']} 집행: {t['name']} "
                                         f"→ 손익 {t['ret']:+.1f}% ({s.signal_reason})")
                            decision_log.add(pf, s.signal, s.name, f"매도 {s.quantity}주",
                                             f"{s.signal_reason} · 손익 {t['ret']:+.1f}%")
                        except Exception as e:
                            lines.append(f"  🚨 {s.signal}: {s.name} (자동 집행 실패: {e})")
                else:
                    lines.append(f"  🚨 {s.signal}: {s.name} — {s.signal_reason}")
                    if pf in cfg_by and s.signal in ("손절", "익절") and not s.error:
                        decision_log.add(pf, s.signal, s.name, "알림만 (자동집행 정지 중)", s.signal_reason)
    except Exception as e:
        lines.append(f"(포트폴리오 점검 실패: {e})")
    # 손절·익절로 빈 자리는 같은 날 바로 채운다 (펀드설정 있는 계좌만)
    if sold:
        try:
            from agents import live_fund
            lines.extend(live_fund.refill_after_exits(sold, dry=dry))
        except Exception as e:
            lines.append(f"(대체 편입 실패: {e})")
    return "\n".join(lines), n_alerts


def screener_section(track_rows: list) -> str:
    """K/USA 스크리너 top5 + 트랙레코드 행 축적."""
    today = datetime.now(KST).strftime("%Y-%m-%d")
    lines = []
    # K 스크리너 — Actions 서버에서 네이버 차단이 잦아 3회 재시도
    import time as _time
    from agents import screener
    for attempt in range(1, 4):
        try:
            top = screener.stage1(liquidity_top=120)[:5]
            if not top:
                raise ValueError("결과 0건")
            lines.append("*🇰🇷 오늘의 기술점수 top5*")
            for i, c in enumerate(top, 1):
                lines.append(f"  {i}. {c.name} ({c.code}) {c.quick_score:+.2f} · {c.close:,.0f}원")
                track_rows.append([today, "KR", i, c.code, c.name, c.quick_score, c.close])
            break
        except Exception as e:
            if attempt == 3:
                lines.append(f"(K 스크리너 3회 실패: {e})")
            else:
                _time.sleep(60)
    try:
        from agents import us_screener
        res = us_screener.run(liquidity_top=100, n_top=5)
        lines.append("*🇺🇸 S&P500 기술점수 top5*")
        for i, r in enumerate(res["rows"], 1):
            lines.append(f"  {i}. {r['name']} ({r['code']}) {r['score']:+.2f} · ${r['close']:,.2f}")
            track_rows.append([today, "US", i, r["code"], r["name"], r["score"], r["close"]])
    except Exception as e:
        lines.append(f"(US 스크리너 실패: {e})")
    return "\n".join(lines)


def regime_section() -> str:
    """양 시장 레짐 판정 + 전략 조언."""
    from agents import regime
    lines = ["*🧭 시장 레짐*"]
    for mkt, flag in (("KR", "🇰🇷"), ("US", "🇺🇸")):
        try:
            r = regime.analyze(mkt)
            lines.append(f"  {flag} {regime.summary_line(r)}")
            lines.append(f"     → {r['advice']}")
        except Exception as e:
            lines.append(f"  {flag} 판정 실패: {e}")
    return "\n".join(lines)


def save_track(track_rows: list) -> bool:
    """트랙레코드 시트에 오늘의 top 종목 기록."""
    if not track_rows:
        return False
    try:
        import gspread
        from agents.portfolio_agent import _spreadsheet
        sh = _spreadsheet()
        try:
            ws = sh.worksheet(TRACK_SHEET)
        except gspread.WorksheetNotFound:
            ws = sh.add_worksheet(title=TRACK_SHEET, rows=5000, cols=10)
            ws.update(values=[TRACK_HEADER], range_name="A1")
        ws.append_rows(track_rows)
        return True
    except Exception:
        return False


RUN_SHEET = "_브리핑기록"
RUN_HEADER = ["날짜", "시각", "경보수"]


def _run_ws():
    import gspread
    from agents.portfolio_agent import _spreadsheet
    sh = _spreadsheet()
    try:
        return sh.worksheet(RUN_SHEET)
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(title=RUN_SHEET, rows=1000, cols=4)
        ws.update(values=[RUN_HEADER], range_name="A1")
        return ws


def already_sent(today: str) -> bool:
    """오늘 브리핑이 이미 나갔는지. (PC 예약 실행 + GitHub 지연 실행이 겹쳐도 하루 1회만)
    확인 실패 시 False — 중복 발송이 누락보다 낫다."""
    try:
        return today in {str(v).strip() for v in _run_ws().col_values(1)}
    except Exception:
        return False


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry", action="store_true", help="발송·기록 없이 출력만")
    ap.add_argument("--force", action="store_true", help="오늘 이미 보냈어도 다시 실행")
    args = ap.parse_args()

    now = datetime.now(KST)
    if now.weekday() == 6:  # 일요일 아침은 스킵 (토요일 아침 = 미 금요장 마감 브리핑)
        print("일요일 — 스킵")
        return
    today = now.strftime("%Y-%m-%d")
    if not args.dry and not args.force and already_sent(today):
        print(f"{today} 브리핑은 이미 발송됨 — 스킵")
        return
    if not args.dry:
        # yfinance는 조회에 실패한 종목 코드를 찍는다. 공개 저장소의 실행 로그에 남지 않게 끈다
        logging.getLogger("yfinance").setLevel(logging.CRITICAL)
        # 시작 시점에 먼저 표시 — 실행 중(수 분) 겹쳐 들어온 두 번째 실행도 막는다
        try:
            _run_ws().append_row([today, now.strftime("%H:%M"), ""])
        except Exception:
            pass

    track_rows: list = []
    rg_text = regime_section()

    # 시황: 지수 등락 + 주요뉴스 헤드라인 + 이슈 키워드 (하락/상승 이유)
    try:
        from agents import market_brief
        mb_text = market_brief.telegram_section()
    except Exception as e:
        mb_text = f"(시황 수집 실패: {e})"

    # 오늘의 운세 — 브리핑 맨 위에 표시
    try:
        from agents import fortune
        ft_text = fortune.telegram_section()
    except Exception:
        ft_text = ""

    pf_text, n_alerts = portfolio_section(dry=args.dry)

    # 라이브 펀드 리밸런싱 (주기 도래 시에만 실행됨)
    try:
        from agents import live_fund
        fund_lines = live_fund.process_rebalances(dry=args.dry)
    except Exception as e:
        fund_lines = [f"(펀드 리밸런싱 실패: {e})"]
    # ETF 배분 계좌 비중 맞춤 (반반: 해가 바뀔 때 / 강한 쪽: 달이 바뀔 때만 실행됨)
    try:
        from agents import etf_alloc
        fund_lines = fund_lines + etf_alloc.process(dry=args.dry)
    except Exception as e:
        fund_lines = fund_lines + [f"(ETF 배분 점검 실패: {e})"]
    fund_text = "\n".join(fund_lines)

    # 펀드 기준가(NAV) 일별 기록 — 신호 집행·리밸런싱 반영 후 스냅샷
    try:
        from agents import live_fund as _lf
        nav_text = "\n".join(_lf.record_navs(dry=args.dry))
    except Exception as e:
        nav_text = f"(기준가 기록 실패: {e})"

    # 판단 기록 저장 (앱의 "왜 이렇게 판단했나"가 읽는다)
    try:
        from agents import decision_log
        decision_log.flush(dry=args.dry)
    except Exception:
        pass

    sc_text = screener_section(track_rows)

    # 보유 종목 점수·전망 스냅샷 (사후 검증용) + 실적 경고
    try:
        from agents import snapshot
        snap_text = "\n".join(snapshot.record(dry=args.dry))
    except Exception as e:
        snap_text = f"(스냅샷 실패: {e})"
    if snap_text:
        pf_text = (pf_text + "\n" + snap_text).strip()

    head =f"📈 *TradingAgents 브리핑* — {now.strftime('%m/%d %a')}"
    if n_alerts:
        head += f"\n⚠️ *신호 {n_alerts}건 발생 — 포트폴리오 확인 필요*"
    msg = "\n\n".join(x for x in [ft_text, head, rg_text, mb_text, pf_text, fund_text, nav_text, sc_text] if x.strip())

    if args.dry:
        print(msg)
        print("\n[dry] 트랙레코드", len(track_rows), "행 (기록 생략)")
        return

    tracked = save_track(track_rows)
    from agents.notify import send_telegram
    sent = send_telegram(msg)
    if not sent:
        # 발송 실패 시 표시를 지워 다음 실행(백업 예약)이 다시 시도하게 한다
        try:
            ws = _run_ws()
            col = ws.col_values(1)
            for i in range(len(col), 1, -1):
                if str(col[i - 1]).strip() == today:
                    ws.delete_rows(i)
                    break
        except Exception:
            pass
    print(f"sent={sent} tracked={tracked} alerts={n_alerts}")


if __name__ == "__main__":
    main()
