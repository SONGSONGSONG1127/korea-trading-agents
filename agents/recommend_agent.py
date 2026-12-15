# -*- coding: utf-8 -*-
"""
추천 포트폴리오 생성기 (K·USA 공통) — B1 멀티팩터 랭킹 기반

종목 선정: factors.smart_rank — IC 검증을 통과한 팩터만 가중 편입하는
컴포지트 랭킹 (tech / lowvol / resmom, 가중치 ∝ 최근 1년 IC).
비중 배분: 펀드 엔진 재사용 (균등 / 역변동성 / 점수비례).
"""
from __future__ import annotations

import time
from typing import Callable

import pandas as pd

from . import factors, fund_agent, technical_agent, us_data
from .screener import _market_leaders

ProgressCb = Callable[[int, int, str], None] | None

_CORR_CAP = 0.65     # 이 이상 동행하면 '같은 움직임 클러스터'로 간주
_MAX_PEERS = 1       # 클러스터당 최대 2종목 (기존 동행 종목 1개까지 허용)


def _diversify(ranked: list[dict], data: dict, n_stocks: int,
               ind_of: Callable[[str], str] | None = None, ind_cap: int = 0,
               ind_skipped: list[str] | None = None) -> tuple[list[dict], list[str]]:
    """상관 기반 분산 (B3): 랭킹 순서대로 담되, 이미 담은 종목과
    120일 수익률 상관이 _CORR_CAP을 넘는 종목이 2개 이상이면 건너뛴다.
    (반도체 5개가 상위권이어도 2개까지만 — 가짜 분산 방지)
    반환: (선정 목록, 제외된 종목명 목록)
    """
    rets: dict[str, pd.Series] = {}
    for r in ranked:
        df = data.get(r["code"])
        if df is None:
            continue
        d = df.copy()
        d["date"] = pd.to_datetime(d["date"])
        rets[r["code"]] = d.set_index("date")["close"].pct_change().tail(120)

    def _corr(a: str, b: str) -> float:
        j = pd.concat([rets[a], rets[b]], axis=1, join="inner").dropna()
        if len(j) < 60:
            return 0.0
        c = j.corr().iloc[0, 1]
        return float(c) if pd.notna(c) else 0.0

    picked: list[dict] = []
    skipped: list[str] = []
    ind_count: dict[str, int] = {}
    ind_out: list[str] = []
    for r in ranked:
        if len(picked) >= n_stocks:
            break
        if r["code"] not in rets:
            continue
        peers = sum(1 for p in picked if _corr(r["code"], p["code"]) > _CORR_CAP)
        if peers > _MAX_PEERS:
            skipped.append(r["code"])
            continue
        # 업종 한도: 상관이 낮아 보여도 같은 업종은 충격을 함께 받는다 (은행주 동반 급락)
        ind = ind_of(r["code"]) if (ind_of and ind_cap > 0) else ""
        if ind and ind_count.get(ind, 0) >= ind_cap:
            ind_out.append(r["code"])
            continue
        if ind:
            ind_count[ind] = ind_count.get(ind, 0) + 1
        picked.append(r)
    # 후보 부족 시 제외분으로 채움 (업종 한도 제외분은 마지막에)
    if len(picked) < n_stocks:
        rest = [r for r in ranked if r["code"] not in ind_out] + \
               [r for r in ranked if r["code"] in ind_out]
        for r in rest:
            if len(picked) >= n_stocks:
                break
            if r not in picked and r["code"] in rets:
                picked.append(r)
    if ind_skipped is not None:
        pk = {r["code"] for r in picked}
        ind_skipped[:] = [c for c in ind_out if c not in pk]
    return picked, skipped


def _f(v) -> str:
    return f"{float(v):+.2f}" if v is not None and pd.notna(v) else "—"


def load_market_data(market: str = "KR", progress: ProgressCb = None
                     ) -> tuple[dict, pd.DataFrame, dict]:
    """팩터 계산용 유니버스 가격 데이터 + 벤치마크 + 메타. (추천·라이브펀드 공용)"""
    if market == "US":
        univ = us_data.sp500_universe()
        meta = {u["code"]: {"name": u["name"], "sector": u["sector"]} for u in univ}
        data = us_data.fetch_many([u["code"] for u in univ][:300], days=560,
                                  progress=progress)
        bench = us_data.fetch_benchmark(days=560)
    else:
        leaders = _market_leaders(kospi_pages=6, kosdaq_pages=4)[:150]
        meta = {c.code: {"name": c.name, "sector": ""} for c in leaders}
        data = {}
        for i, c in enumerate(leaders, 1):
            if progress:
                progress(i, len(leaders), f"{c.name}({c.code})")
            try:
                df = technical_agent.fetch_daily_prices_fast(c.code, days=800)
                if len(df) >= 300:
                    data[c.code] = df
            except Exception:
                continue
            time.sleep(0.05)
        bench = technical_agent.fetch_daily_prices_fast("KOSPI", days=800)
    return data, bench, meta


def build(
    market: str = "KR",
    n_stocks: int = 10,
    weighting: str = "equal",
    capital: float = 10_000_000,
    progress: ProgressCb = None,
    regime_adjust: bool = False,
    floor: float = 0.0,
    trap_filter: bool = True,
    news_check: bool = True,
    industry_limit: bool = True,
) -> dict:
    """
    regime_adjust : True면 지수 변동성에 따라 주식 비중 축소 (나머지 현금)
    floor         : 레짐 반영 시 최소 주식 비중 (0~1)
    market    : "KR" | "US"
    n_stocks  : 편입 종목 수
    weighting : "equal" | "inv_vol" | "score" (score = 멀티팩터 컴포지트 비례)
    capital   : 투자금 (KR: 원, US: 달러)
    news_check: True면 최종 후보의 뉴스·공시를 점검 (KR). 공시 베토는 규칙, 뉴스 문맥은 AI(키 있을 때).
    """
    # ── 1. 데이터 로드 (팩터 계산에 550거래일 이상 필요) ─────────────────
    data, bench, meta = load_market_data(market, progress=progress)

    # ── 2. 멀티팩터 랭킹 (IC 검증 통과 팩터만 자동 편입) ──────────────────
    sr = factors.smart_rank(data, bench, n_top=n_stocks * 3)
    if not sr["rows"]:
        raise ValueError("랭킹 결과가 비어 있습니다. 잠시 후 다시 시도해 주세요.")

    # ── 2.5 상관 기반 분산 (B3) + 2.6 이익 점검 (KR) ────────────────────
    # 이익 급감·적자 전환 종목은 빼고 다음 순위로 채운다. 랭킹 팩터가 전부 가격 기반이라
    # 재무가 꺾이는 종목도 모멘텀만으로 들어오던 문제 보완.
    ranked = list(sr["rows"])
    trap_skipped: list[dict] = []

    # 업종 한도 (KR): 10종목 미만 업종당 1개, 이상 2개. US는 섹터 구분이 넓어 미적용.
    ind_codes: list[str] = []
    if industry_limit and market != "US":
        from . import outlook as _ol
        _ind_of, _ind_cap = _ol.industry, _ol.industry_cap(n_stocks)
    else:
        _ind_of, _ind_cap = None, 0

    def _div(rk):
        return _diversify(rk, data, n_stocks, _ind_of, _ind_cap, ind_codes)

    def _select() -> tuple[list[dict], list[str]]:
        nonlocal ranked
        picked, corr_skipped = _div(ranked)
        if trap_filter and market != "US":
            from . import outlook
            for _ in range(4):
                bad = []
                for r in picked:
                    severe, why = outlook.earnings_check(r["code"])
                    if severe:
                        bad.append(r["code"])
                        trap_skipped.append({"code": r["code"],
                                             "name": meta.get(r["code"], {}).get("name", r["code"]),
                                             "reason": why})
                if not bad:
                    break
                ranked = [r for r in ranked if r["code"] not in bad]
                picked, corr_skipped = _div(ranked)
        return picked, corr_skipped

    picked, corr_skipped = _select()

    # ── 2.7 뉴스·공시 점검 (KR): 치명 이슈 종목은 빼고 다음 순위로 ───────
    # 선정은 규칙이 하고, 여기서는 '읽기'만 한다. 공시 베토는 규칙, 뉴스 문맥은 AI.
    # AI 키가 없거나 실패하면 공시 베토만 적용되고 나머지는 그대로다.
    ai_info: dict = {"used": False, "excluded": [], "notes": {}, "error": "", "checked": False}
    if news_check and market != "US":
        from . import llm, news_agent
        rank_of = {r["code"]: i + 1 for i, r in enumerate(sr["rows"])}
        news_of: dict[str, list[str]] = {}
        max_excl = max(2, n_stocks // 3)       # 과잉 제외 방지 상한
        today = str(pd.Timestamp.now().date())
        for rnd in range(4):
            removed: list[str] = []
            for i, r in enumerate(picked, 1):
                code = r["code"]
                if code in news_of:
                    continue
                name = meta.get(code, {}).get("name", code)
                if progress:
                    progress(i, len(picked), f"뉴스·공시 점검 — {name}")
                try:
                    rep = news_agent.run(code, news_pages=1, use_llm=False)
                except Exception:
                    news_of[code] = []
                    continue
                items = [it for it in rep.items if it.age_days <= 14]
                news_of[code] = [f"{it.date[:10]} [{it.kind}] {it.title}" for it in items[:18]]
                ai_info["checked"] = True
                if rep.veto and len(ai_info["excluded"]) + len(removed) < max_excl:
                    ev = next((it for it in rep.events if it.kind == "공시"), None)
                    ai_info["excluded"].append({
                        "code": code, "name": name, "by": "공시",
                        "reason": f"강한 악재 공시 ({ev.matched})" if ev and ev.matched else "강한 악재 공시",
                        "evidence": ev.title if ev else ""})
                    removed.append(code)
            cur = [r for r in picked if r["code"] not in removed]
            todo = [r for r in cur if r["code"] not in ai_info["notes"]]
            if todo:
                res = llm.portfolio_review([{
                    "code": r["code"],
                    "name": meta.get(r["code"], {}).get("name", r["code"]),
                    "facts": [f"멀티팩터 순위 {rank_of.get(r['code'], '?')}위 / {sr['n_ranked']}종목 중",
                              f"종합점수 {float(r['composite']):+.2f} (기술 {_f(r['tech'])}, "
                              f"저변동성 {_f(r['lowvol'])}, 잔차모멘텀 {_f(r['resmom'])})"],
                    "headlines": news_of.get(r["code"], []),
                } for r in todo], day=today)
                if res:
                    ai_info["used"] = True
                    for r in todo:
                        v = res.get(r["code"])
                        if not v:
                            continue
                        can_drop = (rnd < 2 and
                                    len(ai_info["excluded"]) + len(removed) < max_excl)
                        if v["verdict"] == "exclude" and can_drop:
                            ai_info["excluded"].append({
                                "code": r["code"], "by": "AI",
                                "name": meta.get(r["code"], {}).get("name", r["code"]),
                                "reason": v["risk"], "evidence": v["evidence"]})
                            removed.append(r["code"])
                        else:
                            if v["verdict"] == "exclude":   # 상한·마지막 회차 → 빼지 않고 경고로
                                v = {**v, "verdict": "caution"}
                            ai_info["notes"][r["code"]] = v
                else:
                    ai_info["error"] = llm.last_error
            if not removed:
                break
            ranked = [r for r in ranked if r["code"] not in removed]
            picked, corr_skipped = _select()

    rows: list[dict] = []
    for r in picked:
        m = meta.get(r["code"], {})
        # ATR(14)% — 리스크균등(1% 룰) 사이징용
        atr_pct = None
        df = data.get(r["code"])
        if df is not None and len(df) >= 20:
            h, l, c = df["high"], df["low"], df["close"]
            pc = c.shift(1)
            tr = pd.concat([h - l, (h - pc).abs(), (l - pc).abs()], axis=1).max(axis=1)
            a = tr.rolling(14).mean().iloc[-1]
            if pd.notna(a) and c.iloc[-1] > 0:
                atr_pct = float(a / c.iloc[-1])
        rows.append({
            "code":    r["code"],
            "name":    m.get("name", r["code"]),
            "sector":  m.get("sector", ""),
            "score":   float(r["composite"]),
            "tech":    r["tech"],
            "lowvol":  r["lowvol"],
            "resmom":  r["resmom"],
            "price":   float(r["close"]),
            "sigma":   (-r["lowvol"]) if r["lowvol"] is not None else None,
            "atr_pct": atr_pct,
            "ai":      ai_info["notes"].get(r["code"]),
        })

    # ── 3. 비중 배분 → 수량 산출 ──────────────────────────────────────────
    codes = [r["code"] for r in rows]
    scores = {r["code"]: r["score"] for r in rows}
    sigmas = {r["code"]: r["sigma"] for r in rows}
    atr_pcts = {r["code"]: r["atr_pct"] for r in rows if r["atr_pct"]}
    weights = fund_agent._weights(weighting, codes, scores, sigmas, atr_pcts)

    # ── 3.5 레짐 반영: 변동성 타겟팅으로 주식 비중 조절 ──────────────────
    from . import regime
    try:
        regime_vol = regime.realized_vol(bench["close"])
    except Exception:
        regime_vol = None
    expo = regime.exposure(regime_vol, floor=floor) if (regime_adjust and regime_vol) else 1.0

    w = {c: weights[c] * expo for c in codes}
    if expo < 1.0:
        # 비중 축소로 1주도 못 사는 종목은 빼고, 그 몫을 살 수 있는 종목에 재배분
        # (목표 주식 비중을 유지 — 소액 계좌에서 과도한 현금화 방지)
        target_total = sum(w.values())
        price_of = {r["code"]: r["price"] for r in rows}
        live = [c for c in codes if price_of[c] > 0]
        for _ in range(len(codes)):
            tot = sum(weights[c] for c in live)
            if not live or tot <= 0:
                break
            w = {c: (weights[c] / tot * target_total if c in live else 0.0) for c in codes}
            drop = [c for c in live if capital * w[c] < price_of[c]]
            if not drop:
                break
            # 가장 비싼(가장 못 사는) 종목부터 하나씩 제외
            live.remove(max(drop, key=lambda c: price_of[c] / max(w[c], 1e-12)))

    invested = 0.0
    for r in rows:
        r["weight"] = w[r["code"]]
        qty = int(capital * r["weight"] // r["price"]) if r["price"] > 0 else 0
        r["qty"] = max(qty, 0)
        r["amount"] = r["qty"] * r["price"]
        invested += r["amount"]

    # ── 4. AI 총평 (점검이 실제로 이뤄졌을 때만) ─────────────────────────
    ai_summary = None
    if ai_info["used"]:
        try:
            from . import llm
            _vk = {"ok": "특이 악재 없음", "caution": "주의"}
            lines = []
            for r in rows:
                if r["qty"] <= 0:
                    continue
                a = r.get("ai") or {}
                lines.append(f"{r['name']} — 비중 {r['weight']:.0%}, "
                             f"{_vk.get(a.get('verdict'), '점검 안 됨')}"
                             + (f": {a['risk']}" if a.get("risk") else ""))
            ctx = [f"주식 비중 {expo:.0%}, 현금 {1 - expo:.0%}"]
            if regime_vol:
                ctx.append(f"지수 20일 변동성(연율) {regime_vol:.0%}")
            ai_summary = llm.portfolio_summary(lines, ctx, day=str(pd.Timestamp.now().date()))
        except Exception:
            ai_summary = None
    ai_info.pop("notes", None)
    ai_info["summary"] = ai_summary

    return {
        "ai":             ai_info,
        "market":         market,
        "rows":           rows,
        "capital":        capital,
        "invested":       invested,
        "cash":           capital - invested,
        "weighting":      weighting,
        "regime_adjust":  bool(regime_adjust),
        "regime_floor":   float(floor),
        "regime_vol":     regime_vol,
        "exposure":       expo,
        "factor_weights": sr["weights"],
        "factor_ics":     sr["ics"],
        "n_ranked":       sr["n_ranked"],
        "corr_skipped":   corr_skipped,
        "trap_skipped":   trap_skipped,
        "industry_cap":   _ind_cap,
        "industry_skipped": [meta.get(c, {}).get("name", c) for c in ind_codes],
        "run_date":      str(pd.Timestamp.now().date()),
    }
