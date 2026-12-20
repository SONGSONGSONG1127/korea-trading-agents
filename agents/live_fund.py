# -*- coding: utf-8 -*-
"""
라이브 펀드 — 시뮬 엔진의 규칙(버퍼 리밸런싱)을 실계좌(모의)에 미래 방향으로 적용

구조:
  _펀드설정 시트: [계좌, 시장, 종목수, 리밸주기(거래일), 비중방식, 개시일, 최종리밸일]
  매일 아침 브리핑에서 process_rebalances() 호출:
    리밸 주기 도래한 펀드 계좌 → 멀티팩터 스마트랭킹 재실행 →
    버퍼 규칙(보유 종목은 랭크 3×N 밖으로 밀릴 때만 편출) →
    편출 대금으로 신규 상위 종목 편입(상관 분산 적용) → _매매이력 기록

원칙: 펀드 시뮬에서 검증된 규칙 그대로 — 새 규칙 발명 없음.
"""
from __future__ import annotations

from datetime import datetime

import pandas as pd

CONFIG_SHEET = "_펀드설정"
CONFIG_HEADER = ["계좌", "시장", "종목수", "리밸주기", "비중방식", "개시일", "최종리밸일",
                "초기자본", "현금", "레짐반영", "최소비중", "자동집행"]
NAV_SHEET = "_기준가"
NAV_HEADER = ["날짜", "계좌", "평가액", "현금", "NAV", "기준가"]
_COST = 0.003
_CORR_CAP = 0.65


def _config_ws():
    import gspread
    from .portfolio_agent import _spreadsheet
    sh = _spreadsheet()
    try:
        ws = sh.worksheet(CONFIG_SHEET)
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(title=CONFIG_SHEET, rows=100, cols=len(CONFIG_HEADER))
        ws.update(values=[CONFIG_HEADER], range_name="A1")
        return ws
    if ws.row_values(1) != CONFIG_HEADER:
        if ws.col_count < len(CONFIG_HEADER):
            ws.add_cols(len(CONFIG_HEADER) - ws.col_count)
        ws.update(values=[CONFIG_HEADER], range_name="A1")
    return ws


def save_config(account: str, market: str, n_stocks: int,
                rebalance_days: int, weighting: str, start_date: str,
                capital: float = 0, cash: float = 0,
                regime: bool = False, floor: float = 0.0, auto: bool = True) -> None:
    _config_ws().append_row([account, market, n_stocks, rebalance_days,
                             weighting, start_date, start_date,
                             round(float(capital), 2), round(float(cash), 2),
                             "Y" if regime else "", round(float(floor), 2),
                             "Y" if auto else "N"])


def auto_on(cfg: dict | None, account: str = "") -> bool:
    """자동집행 여부. 설정의 '자동집행' 칸(Y/N)이 우선 — 계좌 이름과 무관.
    칸이 비어 있는 예전 계좌와 설정이 없는 계좌는 종전 규칙(이름이 모의/펀드로 시작)."""
    v = str((cfg or {}).get("자동집행") or "").strip().upper()
    if v in ("Y", "N"):
        return v == "Y"
    return str(account or (cfg or {}).get("계좌") or "").startswith(("모의", "펀드"))


def set_field(account: str, column: str, value) -> bool:
    """펀드설정의 한 칸을 바꾼다 (column은 CONFIG_HEADER의 이름)."""
    ws = _config_ws()
    i = _find_account_row(ws, account)
    if not i:
        return False
    ws.update_cell(i, CONFIG_HEADER.index(column) + 1, value)
    return True


def set_auto(account: str, on: bool) -> bool:
    ws = _config_ws()
    i = _find_account_row(ws, account)
    if not i:
        return False
    ws.update_cell(i, CONFIG_HEADER.index("자동집행") + 1, "Y" if on else "N")
    return True


def regime_setting(cfg: dict) -> tuple[bool, float]:
    """펀드 설정 → (레짐 반영 여부, 최소 주식 비중)."""
    on = str(cfg.get("레짐반영") or "").strip().upper() == "Y"
    try:
        floor = float(cfg.get("최소비중") or 0)
    except (TypeError, ValueError):
        floor = 0.0
    return on, floor


def set_regime(account: str, on: bool, floor: float = 0.0) -> None:
    ws = _config_ws()
    i = _find_account_row(ws, account)
    if i:
        ws.update_cell(i, 10, "Y" if on else "")
        ws.update_cell(i, 11, round(float(floor), 2))


def load_configs() -> list[dict]:
    return _config_ws().get_all_records()


def _find_account_row(ws, account: str) -> int:
    col = ws.col_values(1)
    for i, val in enumerate(col[1:], start=2):
        if str(val) == account:
            return i
    return 0


def _update_last_rebal(account: str, date_str: str) -> None:
    ws = _config_ws()
    i = _find_account_row(ws, account)
    if i:
        ws.update_cell(i, 7, date_str)


# ── 현금 잔고 (NAV = 평가액 + 현금) ──────────────────────────────────────

def get_cash(account: str) -> float:
    for cfg in load_configs():
        if str(cfg.get("계좌")) == account:
            try:
                return float(cfg.get("현금") or 0)
            except (TypeError, ValueError):
                return 0.0
    return 0.0


def set_cash(account: str, value: float) -> None:
    ws = _config_ws()
    i = _find_account_row(ws, account)
    if i:
        ws.update_cell(i, 9, round(float(value), 2))


def add_cash(account: str, delta: float) -> None:
    set_cash(account, get_cash(account) + float(delta))


def _trading_days_since(date_str: str, bench: pd.DataFrame) -> int:
    try:
        d0 = pd.Timestamp(str(date_str))
    except ValueError:
        return 0
    dates = pd.to_datetime(bench["date"])
    return int((dates > d0).sum())


# ── 신규 편입 공통 로직 (리밸런싱·손절 후 대체 편입 공용) ───────────────

_REENTRY_DAYS = 28   # 손절 종목 재매수 금지 기간 (달력일 ≈ 20거래일)


def recent_stops(account: str, days: int = _REENTRY_DAYS) -> set[str]:
    """최근 손절된 종목 코드. 순위가 여전히 높다고 다음 날 그대로 다시 사는 것을 막는다."""
    from . import portfolio_agent
    out: set[str] = set()
    try:
        cut = pd.Timestamp.now().normalize() - pd.Timedelta(days=days)
        for t in portfolio_agent.load_trades(account):
            if not str(t.get("사유", "")).startswith("손절"):
                continue
            try:
                if pd.Timestamp(str(t.get("날짜"))) >= cut:
                    out.add(portfolio_agent._norm_code(str(t.get("코드"))))
            except Exception:
                continue
    except Exception:
        pass
    return out


def _buy_new(account: str, market: str, n_stocks: int, n_new: int, budget: float,
             held: set, exclude: set, data: dict, meta: dict, sr: dict,
             today: str, dry: bool) -> dict:
    """랭킹 상위 미보유 종목을 n_new개까지 편입. 관문: 동행 종목 제한 → 업종 한도 →
    이익 급감 제외 → 예산으로 1주 이상 살 수 있을 것. budget = 종목당 예산.
    반환: {"entries": [표시용], "spent": 지출, "trap": [...], "ind": [...]}"""
    from . import portfolio_agent

    entries: list[str] = []
    trap: list[str] = []
    ind_out: list[str] = []
    spent = 0.0
    rets = {c: d.copy().assign(date=lambda x: pd.to_datetime(x["date"]))
            .set_index("date")["close"].pct_change().tail(120)
            for c, d in data.items()}

    def _corr(a: str, b: str) -> float:
        if a not in rets or b not in rets:
            return 0.0
        j = pd.concat([rets[a], rets[b]], axis=1, join="inner").dropna()
        if len(j) < 60:
            return 0.0
        c = j.corr().iloc[0, 1]
        return float(c) if pd.notna(c) else 0.0

    held = set(held)
    # 업종 한도 (KR): 유지 종목 포함해 같은 업종 최대 1개(10종목 이상 2개)
    ind_count: dict[str, int] = {}
    ind_cap = 0
    _ol = None
    if market != "US":
        from . import outlook as _ol
        ind_cap = _ol.industry_cap(n_stocks)
        for h in held:
            _i = _ol.industry(h)
            if _i:
                ind_count[_i] = ind_count.get(_i, 0) + 1
    from . import decision_log
    for _rk, r in enumerate(sr["rows"], 1):
        if len(entries) >= n_new:
            break
        c = r["code"]
        if c in held or c in exclude or c not in data:
            continue
        name = meta.get(c, {}).get("name", c)
        if sum(1 for h in held if _corr(c, h) > _CORR_CAP) > 1:
            decision_log.add(account, "편입 보류", name, "제외",
                             f"순위 {_rk}위지만 보유 종목 2개 이상과 같이 움직임(상관 {_CORR_CAP} 초과)")
            continue
        _ind = _ol.industry(c) if ind_cap else ""
        if _ind and ind_count.get(_ind, 0) >= ind_cap:
            ind_out.append(name)
            decision_log.add(account, "편입 보류", name, "제외",
                             f"순위 {_rk}위지만 같은 업종 보유 한도({ind_cap}개) 초과")
            continue
        if _ol is not None:
            # 이익 급감·적자 전환 종목은 신규 편입하지 않는다 (추천 생성기와 동일 규칙)
            _sev, _why = _ol.earnings_check(c)
            if _sev:
                trap.append(name)
                decision_log.add(account, "편입 보류", name, "제외", f"순위 {_rk}위지만 이익 급감 — {_why}")
                continue
        price = float(data[c]["close"].iloc[-1])
        if dry and budget <= 0:
            qty = 0
        else:
            qty = int(budget // (price * (1 + _COST)))
            if qty < 1:
                continue
        if not dry:
            portfolio_agent.add_position(
                portfolio_agent.Position(
                    code=c, name=name,
                    buy_price=round(price * (1 + _COST), 2 if market == "US" else 0),
                    quantity=qty, buy_date=today, market=market,
                ),
                portfolio=account,
            )
            spent += qty * price * (1 + _COST)
        entries.append(f"{name} x{qty}" if qty else name)
        decision_log.add(account, "편입", name, f"매수 {qty}주" if qty else "매수 후보",
                         f"순위 {_rk}위 (종합점수 {float(r.get('composite') or 0):+.2f}) · 종가 {price:,.0f}"
                         " · 동행·업종·이익 관문 통과")
        held.add(c)
        if _ind:
            ind_count[_ind] = ind_count.get(_ind, 0) + 1
    return {"entries": entries, "spent": spent, "trap": trap, "ind": ind_out}


def refill_after_exits(sold: dict[str, list[dict]], dry: bool = False) -> list[str]:
    """손절·익절로 빈 자리를 같은 날 바로 채운다 (펀드설정이 있는 계좌만).
    sold: {계좌: [{"code", "name", "signal", "proceeds"}]}
    예산 = 매도 대금 (현금 한도 내). 레짐 반영 계좌는 목표 주식 비중을 넘지 않게 제한.
    손절된 종목은 _REENTRY_DAYS 동안 다시 사지 않는다. 지수 급락일에도 그대로 집행
    (급락일을 따로 취급해도 이득이 확인되지 않음 — 2026-12-15 검증)."""
    from . import factors, portfolio_agent, recommend_agent

    if not sold:
        return []
    try:
        configs = {str(c.get("계좌", "")): c for c in load_configs()}
    except Exception as e:
        return [f"(대체 편입 실패 — 펀드설정 로드: {e})"]
    lines: list[str] = []
    today = datetime.now().strftime("%Y-%m-%d")
    cache: dict[str, tuple] = {}
    for account, items in sold.items():
        cfg = configs.get(account)
        if not cfg or not items or str(cfg.get("비중방식") or "").startswith("배분:"):
            continue
        if not auto_on(cfg, account):
            continue
        market = str(cfg.get("시장", "KR"))
        try:
            n_stocks = int(cfg.get("종목수", 10))
        except (TypeError, ValueError):
            continue
        try:
            if market not in cache:
                data, bench, meta = recommend_agent.load_market_data(market)
                cache[market] = (data, bench, meta)
            data, bench, meta = cache[market]
            sr = factors.smart_rank(data, bench, n_top=n_stocks * 4)
            positions = portfolio_agent.load_positions(account)
        except Exception as e:
            lines.append(f"🔁 {account}: 대체 편입 실패 — {e}")
            continue

        sold_codes = {str(x["code"]) for x in items}
        held_pos = [p for p in positions if p.code not in sold_codes]
        n_new = min(len(items), max(0, n_stocks - len(held_pos)))
        if n_new <= 0:
            continue
        proceeds = sum(float(x.get("proceeds") or 0) for x in items)
        cash = get_cash(account) + (proceeds if dry else 0.0)   # dry: 아직 입금 전
        budget_total = min(proceeds, cash)
        note = ""
        reg_on, reg_floor = regime_setting(cfg)
        if reg_on:
            try:
                from . import regime as _regime
                rv = _regime.realized_vol(bench["close"])
                expo = _regime.exposure(rv, floor=reg_floor)
                held_val = 0.0
                for p in held_pos:
                    d = data.get(p.code)
                    px = float(d["close"].iloc[-1]) if d is not None and len(d) else float(p.buy_price)
                    held_val += px * p.quantity
                cap = max(0.0, expo * (held_val + cash) - held_val)
                if cap < budget_total:
                    note = f" (레짐 한도로 {cap:,.0f}까지만 매수)"
                    budget_total = cap
            except Exception:
                pass
        banned = recent_stops(account) | {str(x["code"]) for x in items if x.get("signal") == "손절"}
        res = _buy_new(account, market, n_stocks, n_new, budget_total / n_new,
                       {p.code for p in held_pos}, sold_codes | banned,
                       data, meta, sr, today, dry)
        if not dry and res["spent"]:
            try:
                set_cash(account, get_cash(account) - res["spent"])
            except Exception:
                pass
        tag = "[dry] " if dry else ""
        out_txt = ", ".join(f"{x['name']}({x['signal']})" for x in items)
        if res["entries"]:
            lines.append(f"🔁 *{account}* {tag}대체 편입: {out_txt} → {', '.join(res['entries'])}{note}")
        else:
            lines.append(f"🔁 *{account}* {tag}대체 편입 없음: {out_txt} — 예산·조건에 맞는 종목 없음{note}")
        if res["trap"]:
            lines.append(f"   이익 급감으로 제외: {', '.join(res['trap'][:5])}")
        if res["ind"]:
            lines.append(f"   업종 한도로 제외: {', '.join(res['ind'][:5])}")
    return lines



def process_rebalances(dry: bool = False) -> list[str]:
    """리밸 주기 도래한 펀드 계좌들을 처리. 텔레그램용 메시지 라인 반환."""
    from . import factors, portfolio_agent, recommend_agent

    try:
        configs = load_configs()
    except Exception as e:
        return [f"(펀드설정 로드 실패: {e})"]
    if not configs:
        return []

    lines: list[str] = []
    today = datetime.now().strftime("%Y-%m-%d")
    data_cache: dict[str, tuple] = {}  # market -> (data, bench, meta, ranked)

    for cfg in configs:
        if str(cfg.get("비중방식") or "").startswith("배분:"):
            continue   # ETF 배분 계좌 — etf_alloc.process가 따로 관리
        account = str(cfg.get("계좌", ""))
        market = str(cfg.get("시장", "KR"))
        try:
            n_stocks = int(cfg.get("종목수", 10))
            rebal_days = int(cfg.get("리밸주기", 20))
        except (TypeError, ValueError):
            continue
        last = str(cfg.get("최종리밸일") or cfg.get("개시일") or today)

        # 주기 도래 판정 (벤치마크 거래일 기준)
        try:
            if market not in data_cache:
                data, bench, meta = recommend_agent.load_market_data(market)
                sr = factors.smart_rank(data, bench, n_top=n_stocks * 4)
                data_cache[market] = (data, bench, meta, sr)
            data, bench, meta, sr = data_cache[market]
        except Exception as e:
            lines.append(f"🏦 {account}: 데이터 로드 실패 — {e}")
            continue

        elapsed = _trading_days_since(last, bench)
        if elapsed < rebal_days:
            continue  # 아직 주기 미도래
        if not auto_on(cfg, account):
            lines.append(f"🏦 *{account}* 리밸런싱 주기 도래 ({elapsed}거래일) — 자동집행 정지 중이라 실행하지 않음")
            continue

        try:
            positions = portfolio_agent.load_positions(account)
        except Exception as e:
            lines.append(f"🏦 {account}: 포지션 로드 실패 — {e}")
            continue
        if not positions:
            continue

        rank_pos = {r["code"]: i for i, r in enumerate(sr["rows"])}
        buffer_rank = 3 * n_stocks

        # ── 편출: 버퍼 밖으로 밀린 보유 종목 ─────────────────────────────
        exits = [p for p in positions
                 if rank_pos.get(p.code, 10 ** 9) >= buffer_rank]
        keep_codes = {p.code for p in positions} - {p.code for p in exits}

        proceeds = 0.0
        exit_names = []
        for p in exits:
            if dry:
                exit_names.append(f"{p.name}(랭크 {rank_pos.get(p.code, '유니버스밖')})")
                continue
            try:
                sig = portfolio_agent.calc_signal(p)
                if sig.error or not sig.current_price:
                    exit_names.append(f"{p.name}(시세 실패, 보류)")
                    keep_codes.add(p.code)
                    continue
                sig.signal = "리밸런싱 편출"
                sig.signal_reason = f"랭크 {rank_pos.get(p.code, '유니버스 밖')} — 버퍼({buffer_rank}) 이탈"
                t = portfolio_agent.close_position(sig, portfolio=account, cost_rate=_COST)
                from . import decision_log
                decision_log.add(account, "리밸런싱", p.name, f"매도 {p.quantity}주",
                                 f"순위가 {rank_pos.get(p.code, '종목군 밖')}위로 밀려 유지 기준({buffer_rank}위 이내) 이탈"
                                 f" · 손익 {t['ret']:+.1f}%")
                proceeds += t["sell_px"] * p.quantity
                exit_names.append(f"{p.name} {t['ret']:+.1f}%")
            except Exception as e:
                exit_names.append(f"{p.name}(실패: {e})")
                keep_codes.add(p.code)

        # ── 편입: 상위 랭킹 미보유 종목 (상관 분산) ──────────────────────
        # 예산 = 계좌 현금 + 편출 대금 (남는 돈은 현금으로 보존 → NAV에 포함)
        try:
            cash0 = get_cash(account)
        except Exception:
            cash0 = 0.0
        avail = cash0 + proceeds
        spent = 0.0
        n_new = max(0, n_stocks - len(keep_codes))
        entry_names = []
        trap_names: list[str] = []
        ind_names: list[str] = []
        # 레짐 반영 펀드: 신규 매수 한도 = 목표 주식 비중 × NAV − 유지 종목 평가액
        # (기존 보유분을 강제로 줄이지는 않음 — 신규 편입만 제한)
        buy_cap = avail
        regime_note = ""
        reg_on, reg_floor = regime_setting(cfg)
        if reg_on:
            try:
                from . import regime as _regime
                rv = _regime.realized_vol(bench["close"])
                expo = _regime.exposure(rv, floor=reg_floor)
                kept_val = 0.0
                for p in positions:
                    if p.code in keep_codes:
                        d = data.get(p.code)
                        px = float(d["close"].iloc[-1]) if d is not None and len(d) else float(p.buy_price)
                        kept_val += px * p.quantity
                buy_cap = min(avail, max(0.0, expo * (kept_val + avail) - kept_val))
                regime_note = (f"   레짐 반영: 변동성 {rv:.0%} → 목표 주식 비중 {expo:.0%}"
                               f" (신규 매수 한도 {buy_cap:,.0f})")
            except Exception as e:
                regime_note = f"   레짐 반영 실패(미적용): {e}"
        if n_new > 0 and (dry or avail > 0):
            banned = recent_stops(account)
            res = _buy_new(account, market, n_stocks, n_new,
                           (buy_cap / n_new) if not dry else 0.0,
                           set(keep_codes), {p.code for p in exits} | banned,
                           data, meta, sr, today, dry)
            entry_names, spent = res["entries"], res["spent"]
            trap_names, ind_names = res["trap"], res["ind"]

        if not dry:
            try:
                set_cash(account, avail - spent)
            except Exception:
                pass
            _update_last_rebal(account, today)

        tag = "[dry] " if dry else ""
        if keep_codes:
            from . import decision_log
            decision_log.add(account, "리밸런싱", f"{len(keep_codes)}종목", "유지",
                             f"순위가 유지 기준({buffer_rank}위 이내)에 있음")
        lines.append(f"🏦 *{account}* {tag}리밸런싱 ({elapsed}거래일 경과)")
        lines.append(f"   편출: {', '.join(exit_names) or '없음 (전원 버퍼 내 유지)'}")
        if entry_names:
            lines.append(f"   편입: {', '.join(entry_names)}")
        if trap_names:
            lines.append(f"   이익 급감으로 편입 제외: {', '.join(trap_names[:5])}")
        if ind_names:
            lines.append(f"   업종 한도로 편입 제외: {', '.join(ind_names[:5])}")
        if regime_note:
            lines.append(regime_note)
        if not dry and (proceeds or spent):
            lines.append(f"   현금 잔고: {avail - spent:,.0f}")

    return lines


# ── 기준가(NAV) 일별 기록 ────────────────────────────────────────────────

def _nav_ws():
    import gspread
    from .portfolio_agent import _spreadsheet
    sh = _spreadsheet()
    try:
        ws = sh.worksheet(NAV_SHEET)
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(title=NAV_SHEET, rows=5000, cols=8)
        ws.update(values=[NAV_HEADER], range_name="A1")
    return ws


def _current_price(code: str, market: str) -> float | None:
    try:
        if market == "US":
            from . import us_data
            df = us_data.fetch_daily_prices(code, days=10)
        else:
            from . import technical_agent
            df = technical_agent.fetch_daily_prices_fast(code, days=10)
        return float(df["close"].iloc[-1])
    except Exception:
        return None


def benchmark_return(market: str, start_date: str) -> float | None:
    """개시일 종가 → 현재까지 벤치마크(KR: KOSPI, US: S&P500) 수익률. 실패 시 None."""
    try:
        d0 = pd.Timestamp(str(start_date))
        days = max(30, int((pd.Timestamp.now() - d0).days * 0.75) + 30)
        if market == "US":
            from . import us_data
            df = us_data.fetch_benchmark(days=days)
        else:
            from . import technical_agent
            df = technical_agent.fetch_daily_prices_fast("KOSPI", days=days)
        dates = pd.to_datetime(df["date"])
        base = df.loc[dates <= d0, "close"]
        if base.empty:
            return None
        return float(df["close"].iloc[-1] / base.iloc[-1] - 1)
    except Exception:
        return None


def days_running(start_date: str) -> int | None:
    """개시일로부터 경과 일수 (달력 기준)."""
    try:
        return int((pd.Timestamp.now().normalize() - pd.Timestamp(str(start_date))).days)
    except Exception:
        return None


def record_navs(dry: bool = False) -> list[str]:
    """_펀드설정의 모든 펀드 계좌 NAV를 _기준가 시트에 하루 1회 기록.
    기준가 = NAV / 초기자본 × 1000 (설정일 1,000원 시작 — 펀드 시뮬과 동일 규약)."""
    from . import portfolio_agent

    try:
        configs = load_configs()
    except Exception as e:
        return [f"(기준가 기록 실패: {e})"]
    if not configs:
        return []

    today = datetime.now().strftime("%Y-%m-%d")
    try:
        ws = _nav_ws()
        done = {(str(r.get("날짜")), str(r.get("계좌"))) for r in ws.get_all_records()}
    except Exception as e:
        return [f"(기준가 시트 실패: {e})"]

    lines: list[str] = []
    rows: list[list] = []
    for cfg in configs:
        account = str(cfg.get("계좌", ""))
        if not account or (today, account) in done:
            continue
        try:
            capital = float(cfg.get("초기자본") or 0)
        except (TypeError, ValueError):
            capital = 0.0
        try:
            cash = float(cfg.get("현금") or 0)
        except (TypeError, ValueError):
            cash = 0.0
        try:
            positions = portfolio_agent.load_positions(account)
        except Exception as e:
            lines.append(f"  {account}: 계좌 탭을 읽지 못해 건너뜀 ({type(e).__name__}) — "
                         "시트에서 탭 이름을 직접 바꿨다면 앱의 ⚙️ 계좌 관리에서 바꿔 주세요")
            continue

        ev, n_miss = 0.0, 0
        for p in positions:
            px = _current_price(p.code, p.market)
            if px is None:
                px, n_miss = p.buy_price, n_miss + 1
            ev += px * p.quantity

        nav = ev + cash
        unit = nav / capital * 1000 if capital > 0 else None
        rows.append([today, account, round(ev, 2), round(cash, 2), round(nav, 2),
                     round(unit, 2) if unit else ""])
        line = f"  {account}: NAV {nav:,.0f}"
        if unit:
            line += f" · 기준가 {unit:,.1f} ({nav / capital - 1:+.2%})"
        start = str(cfg.get("개시일") or "")
        if start:
            dr = days_running(start)
            line += f"\n     개시 {start}" + (f" (D+{dr})" if dr is not None else "")
            if capital > 0:
                bm = benchmark_return(str(cfg.get("시장", "KR")), start)
                if bm is not None:
                    line += f" · 같은 기간 지수 {bm:+.1%} → 초과 {(nav / capital - 1 - bm) * 100:+.1f}%p"
        if n_miss:
            line += f" · 시세 실패 {n_miss}종목 매수가 대체"
        lines.append(line)

    if rows and not dry:
        try:
            ws.append_rows(rows)
        except Exception as e:
            lines.append(f"  (시트 기록 실패: {e})")
    if lines:
        lines.insert(0, "*📊 펀드 기준가*")
    return lines


def load_nav(account: str) -> list[dict]:
    """계좌의 일별 기준가 이력."""
    try:
        return [r for r in _nav_ws().get_all_records()
                if str(r.get("계좌")) == account]
    except Exception:
        return []
