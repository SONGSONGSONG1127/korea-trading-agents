# -*- coding: utf-8 -*-
"""
경고 표시 — 강한 경고(네 표시 중 2개 이상)와 거래대금 급증 주의

보여 주기만 한다. 점수·순위·매수·매도·주문 차단에 쓰지 않는다.
- risk_flags(): 계산 기준 함수. 연구용 기준 함수와 같은 식이며, 하루 한 번 전 종목 계산에만 쓴다.
- load(), view(): 계산해 둔 결과 파일을 읽어 화면 문구로 바꾼다. 화면에서는 새로 계산하지 않는다.
  계산은 scripts/risk_flags_daily.py (GitHub Actions, 평일 오후)가 하고, 결과를 risk-data 브랜치에 올린다.

문구의 숫자는 2011~2026년 과거 자료로 잰 값이다. 같은 자료로 고른 규칙이라 독립 검증 전이다.
"""
import json
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import requests

TOP, SHARE, WINDOW = 700, 0.80, 365
TITLES = {"전환사채": "전환사채권발행결정", "유상증자": "유상증자결정"}
FLAGS = ("급증", "전환사채", "유상증자", "고변동성")

RESULT = Path(__file__).resolve().parent.parent / ".cache" / "risk_flags" / "latest.json"
URL = "https://raw.githubusercontent.com/SONGSONGSONG1127/korea-trading-agents/risk-data/latest.json"
SOURCE = "금융위원회(공공데이터포털), DART"
MAX_AGE_DAYS = 14   # 기준일이 이보다 오래된 결과는 보여 주지 않는다 (긴 연휴에도 넘지 않는 길이)


def risk_flags(close: pd.DataFrame, value: pd.DataFrame, notices: pd.DataFrame) -> pd.DataFrame:
    """
    close, value: 행 = 거래일(오름차순, 최소 250행이면서 달력 366일 이상), 열 = 종목코드.
                  두 시장 보통주 전체. close = 수정종가, value = 거래대금(원, 거래 없던 날 0, 상장 전 NaN)
    notices     : DART 주요사항보고서 목록. 열 code, date(접수일), title(보고서명)
    반환        : 판정 대상만 담은 표. 표에 없는 종목은 '판정 불가'다.
    """
    days = pd.DatetimeIndex(close.index)
    if len(days) < 250 or (days[-1] - days[0]).days <= WINDOW:
        raise ValueError("거래일 250일 이상, 달력 366일 이상이 필요합니다")
    c, v = close.iloc[-250:], value.iloc[-250:]

    # 1) 250일 평균 거래대금 상위 700종목 (250일 모두 상장돼 있던 종목만)
    avg = v.mean(skipna=False).dropna()
    codes = avg.sort_values(ascending=False, kind="stable").head(TOP).index
    c, v = c[codes], v[codes]

    # 2) 최근 거래정지·31% 초과 급변 종목은 판정하지 않는다
    last20, base = v.iloc[-20:], v.iloc[-140:-20]
    ret = c.iloc[-61:].pct_change(fill_method=None).iloc[1:]        # 최근 60거래일 일간 수익률
    ok = ((last20.min() > 0) & (c.iloc[-21:].min(skipna=False) > 0)
          & ~(ret.iloc[-20:].abs() > 0.31).any() & (base.median(skipna=False) > 0))

    # 3) 급증·고변동성: 판정 대상의 80% 분위 이상
    ratio = (last20.median() / base.median(skipna=False))[ok]
    vol = ret.std(skipna=False)[ok]
    out = pd.DataFrame({
        "rank": pd.Series(np.arange(1, len(codes) + 1), index=codes)[ok],
        "ratio": ratio, "ratio_th": float(np.quantile(ratio, SHARE)),
        "vol60": vol, "vol_th": float(np.nanquantile(vol, SHARE)),
    })
    out["급증"], out["고변동성"] = out.ratio >= out.ratio_th, out.vol60 >= out.vol_th

    # 4) 공시: 정정('['로 시작)은 빼고, 접수일 다음 거래일부터 365일 동안 표시
    n = notices[~notices.title.str.startswith("[")]
    when = pd.to_datetime(n.date.astype(str))
    pos = days.searchsorted(when, side="right")
    usable = (pos > 0) & (pos < len(days))
    eff = pd.Series(days[np.minimum(pos, len(days) - 1)], index=n.index)
    for k, word in TITLES.items():
        last = eff[usable & n.title.str.contains(word, regex=False)].groupby(n.code).max()
        out[k] = ((days[-1] - last.reindex(out.index)).dt.days <= WINDOW).to_numpy()

    out["count"] = out[list(FLAGS)].sum(axis=1)
    out["strong"] = out["count"] >= 2
    return out


# ── 화면 문구 ───────────────────────────────────────────────────────────
STRONG = ("2011~2026년에 이런 종목은 60거래일 뒤, 네 표시가 없는 비슷한 종목보다 평균 4.4%p 낮았습니다. "
          "30% 이상 떨어진 비율은 16.4%(비슷한 종목 5.4%)였습니다. 열 번 중 네 번은 오히려 나았습니다. "
          "과거 자료 기준이며 매수·매도 신호가 아닙니다.")
SURGE = ("2011~2026년에 이 표시가 붙은 종목은 60거래일 뒤 비슷한 종목보다 평균 2.1%p 낮았고, "
         "30% 이상 떨어진 비율이 11.4%(비슷한 종목 7.5%)였습니다. 열 번 중 네다섯 번은 오히려 나았습니다. "
         "과거 자료 기준이며 매수·매도 신호가 아닙니다.")
WEAK = "유가증권 거래대금 201~700위에서는 2011~2020년에 이런 차이가 나타나지 않았습니다."
FACTS = {
    "전환사채": "최근 1년 안에 전환사채 발행결정 공시 있음",
    "유상증자": "최근 1년 안에 유상증자 결정 공시 있음",
    "고변동성": "최근 60거래일 주가 변동이 판정 대상의 상위 20%",
}
UNKNOWN = {
    "target": "이 계산의 대상(스팩을 뺀 유가증권·코스닥 보통주)이 아닙니다",
    "listed": "상장한 지 250거래일이 안 됐습니다",
    "rank": "거래대금 상위 700종목 밖입니다",
    "halt": "최근 20거래일 안에 거래가 없던 날이나 31%가 넘는 급변이 있었습니다",
}
NOT_SAFE = "안전하다는 뜻이 아닙니다."
NO_DATA = "경고 표시: 계산 결과 파일이 없어 보여 줄 수 없습니다. 경고가 없다는 뜻이 아닙니다."


_web: dict = {"next": 0.0, "data": None}      # GitHub에서 받은 결과와 다음에 확인할 시각


def _valid(data) -> dict:
    date.fromisoformat(data["asof"]), data["stocks"], data["unknown"]
    return data


def _download() -> dict | None:
    """GitHub Actions가 올려 둔 결과. 한 시간에 한 번 확인하고, 실패하면 앞서 받은 것을 쓰면서 5분 뒤 다시 본다."""
    if time.time() >= _web["next"]:
        _web["next"] = time.time() + 300
        try:
            r = requests.get(URL, timeout=5)
            r.raise_for_status()
            _web.update(data=_valid(r.json()), next=time.time() + 3600)
        except (requests.RequestException, ValueError, KeyError, TypeError):
            pass
    return _web["data"]


def load(path: Path = RESULT, today: date | None = None) -> dict:
    """이 컴퓨터의 결과 파일과 GitHub의 결과 가운데 기준일이 새것을 읽는다. 쓸 수 없으면 {"error": 이유}."""
    found = [_download()] if path == RESULT else []
    try:
        found.append(_valid(json.loads(Path(path).read_text(encoding="utf-8"))))
    except (OSError, ValueError, KeyError, TypeError):
        pass
    found = [d for d in found if d]
    if not found:
        return {"error": NO_DATA}
    data = max(found, key=lambda d: d["asof"])
    asof = date.fromisoformat(data["asof"])
    today = today or (datetime.now(timezone.utc) + timedelta(hours=9)).date()
    if (today - asof).days > MAX_AGE_DAYS:
        return {"error": f"경고 표시: 마지막 계산이 오래돼 보여 주지 않습니다(기준일 {asof}). "
                         "경고가 없다는 뜻이 아닙니다."}
    return data


def view(code: str, data: dict) -> dict:
    """
    종목 하나의 표시. level: strong(강한 경고) · surge(급증 주의) · none(경고 없음) · unknown(판정 불가) · nodata
    label = 목록에 붙이는 짧은 말, brief = 그 종목만의 내용(붙은 표시, 배수, 이유), text = 전체 문구
    """
    if "error" in data:
        return {"level": "nodata", "label": "", "brief": "", "text": data["error"]}
    s = data["stocks"].get(code)
    if s is None:
        why = UNKNOWN[data["unknown"].get(code, "target")]
        return {"level": "unknown", "label": "판정 불가", "brief": why, "text": f"**판정 불가**: {why}. {NOT_SAFE}"}

    flags = [f for f in FLAGS if f in s["flags"]]
    weak = s["market"] == "KOSPI" and s["rank"] > 200
    if len(flags) >= 2:
        level, label, brief = "strong", "강한 경고", ", ".join(flags)
        text = f"**강한 경고** ({brief}): {STRONG}"
    elif flags == ["급증"]:
        level, label, brief = "surge", "급증 주의", f"{s['ratio']:.1f}배"
        text = f"**거래대금 급증 주의**: 최근 20일 거래대금이 그 전 120일의 {brief}입니다. {SURGE}"
    else:
        fact = f"{FACTS[flags[0]]}(하나만으로는 경고할 근거가 부족합니다). " if flags else ""
        return {"level": "none", "label": "", "brief": "", "text": f"경고 표시 없음. {fact}{NOT_SAFE}"}
    if weak:
        label, brief, text = f"{label} · 근거 약함", f"{brief} · 근거 약함", f"{text} **근거 약함**: {WEAK}"
    return {"level": level, "label": label, "brief": brief, "text": text}


def notes(items: list[tuple[str, str]], data: dict) -> list[str]:
    """
    목록 화면 아래에 붙이는 설명. items = [(종목코드, 종목명), ...]
    같은 문구를 종목마다 되풀이하지 않도록 표시별로 종목을 묶고 설명은 한 번만 적는다.
    """
    if "error" in data:
        return [data["error"]]
    group: dict[str, list[str]] = {}
    for code, name in dict(items).items():
        v = view(code, data)
        group.setdefault(v["level"], []).append(f"{name}({v['brief']})")
    out = []
    if "strong" in group:
        out.append(f"**강한 경고** {' · '.join(group['strong'])}: {STRONG}")
    if "surge" in group:
        out.append(f"**거래대금 급증 주의** {' · '.join(group['surge'])}: 괄호 안은 최근 20일 거래대금이 그 전 120일의 몇 배인지입니다. {SURGE}")
    if any("근거 약함" in x for x in group.get("strong", []) + group.get("surge", [])):
        out.append(f"**근거 약함**: {WEAK}")
    if "unknown" in group:
        out.append(f"**판정 불가** {' · '.join(group['unknown'])}")
    out.append(f"표시가 없다고 안전하다는 뜻이 아닙니다. 점수와 순위에는 반영하지 않았습니다. {footer(data)}")
    return out


def footer(data: dict) -> str:
    """기준일과 출처"""
    return "" if "error" in data else f"경고 표시 기준일 {data['asof']} 종가 · 출처: {SOURCE}"
