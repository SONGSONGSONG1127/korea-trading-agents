"""
이익 방향·전망 에이전트 (KR) — "과거 실적으론 싼데 이익이 꺾이는 중"을 잡는다.

배경: 펀더멘탈 점수가 지난 12개월 PER·ROE만 보던 탓에
  - 한국전력(3분기 영업이익 −71%, 4분기 적자 전망)을 86점으로 과대평가,
  - 셀트리온(영업이익 +74%)을 29점으로 과소평가했다.
이 모듈은 분기 추세·컨센서스(올해/다음 분기)·배당 추세·수급을 가져와
가감점(direction)과 경고 딱지(flags)를 만든다.

데이터: 네이버 금융 모바일 API (무료). 내년 컨센서스는 제공되지 않는다 —
"내년에 꺾인다"는 유형(해운 사이클 등)은 '이익 몰림' 경고로만 간접 표시.
과거 시점의 전망치 기록이 없어 백테스트 검증은 불가 → 순위 팩터가 아니라
필터·가감점으로만 쓰고, 스냅샷을 쌓아 사후 검증한다.
"""
from __future__ import annotations

import re

import requests

HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                         "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"}
_BASE = "https://m.stock.naver.com/api/stock"


def _f(v) -> float | None:
    if v is None:
        return None
    t = re.sub(r"[,\s%배원+]", "", str(v))
    if t in ("", "-", "N/A"):
        return None
    try:
        return float(t)
    except ValueError:
        return None


def _table(code: str, kind: str) -> list[dict]:
    """finance/{annual|quarter} → 기간 오름차순 [{key, est, 영업이익, ...}]"""
    j = requests.get(f"{_BASE}/{code}/finance/{kind}", headers=HEADERS, timeout=10).json()
    fi = j.get("financeInfo") or {}
    cols = [{"key": t.get("key"), "est": t.get("isConsensus") == "Y"}
            for t in fi.get("trTitleList") or []]
    for row in fi.get("rowList") or []:
        title = row.get("title")
        vals = row.get("columns") or {}
        for c in cols:
            c[title] = _f((vals.get(c["key"]) or {}).get("value"))
    return sorted(cols, key=lambda c: str(c["key"]))


def fetch(code: str, light: bool = False) -> dict:
    """원자료 수집. 실패 항목은 빈 값 (예외를 던지지 않는다).
    light=True: 실적 표 2건만 (스크리너처럼 여러 종목을 도는 경우)."""
    code = re.sub(r"\D", "", str(code)).zfill(6)
    out: dict = {"code": code, "annual": [], "quarter": [], "target": None,
                 "recomm": None, "flow": None, "reports": [], "error": None}
    try:
        out["annual"] = _table(code, "annual")
        out["quarter"] = _table(code, "quarter")
    except Exception as e:
        out["error"] = f"실적 수집 실패: {e}"
    if light:
        return out
    try:
        j = requests.get(f"{_BASE}/{code}/integration", headers=HEADERS, timeout=10).json()
        cns = j.get("consensusInfo") or {}
        out["target"] = _f(cns.get("priceTargetMean"))
        out["recomm"] = _f(cns.get("recommMean"))
        out["industry"] = j.get("industryCode")
        out["reports"] = [f"{r.get('bnm')} ({str(r.get('wdt'))[:8]}): {r.get('tit')}"
                          for r in (j.get("researches") or [])[:4]]
        info = {i.get("code"): i.get("value") for i in (j.get("totalInfos") or [])
                if isinstance(i, dict)}
        out["cns_per"] = _f(info.get("cnsPer"))
        out["hi52"] = _f(info.get("highPriceOf52Weeks"))
        out["close"] = _f(info.get("lastClosePrice"))
    except Exception:
        pass
    try:
        t = requests.get(f"{_BASE}/{code}/trend", params={"pageSize": 20},
                         headers=HEADERS, timeout=10).json()
        if isinstance(t, list) and t:
            fo = sum(_f(d.get("foreignerPureBuyQuant")) or 0 for d in t)
            org = sum(_f(d.get("organPureBuyQuant")) or 0 for d in t)
            out["flow"] = {"days": len(t), "foreign": fo, "inst": org,
                           "foreign_ratio": _f(t[0].get("foreignerHoldRatio"))}
    except Exception:
        pass
    return out


def _yoy(cur: float | None, prev: float | None) -> float | None:
    """전년 대비 증감률. 전년이 0 이하이면 비율이 무의미 → None."""
    if cur is None or prev is None or prev <= 0:
        return None
    return cur / prev - 1


def assess(o: dict, per: float | None = None, price: float | None = None) -> dict:
    """원자료 → 가감점·경고.

    direction : −20 ~ +12 (펀더멘탈 점수에 더함)
    holder    : 0 ~ +5   (배당 증가 추세)
    flags     : [(level, 딱지, 설명)]  level: "danger" | "warn" | "good"
    trap      : True면 '과거 실적 착시' — 추천·할인찬스에서 기본 제외
    """
    res = {"direction": 0, "holder": 0, "flags": [], "trap": False, "notes": [],
           "q_yoy": None, "next_q_yoy": None, "year_chg": None, "upside": None}
    q_act = [q for q in o.get("quarter") or [] if not q["est"] and q.get("영업이익") is not None]
    q_est = [q for q in o.get("quarter") or [] if q["est"] and q.get("영업이익") is not None]
    a_act = [a for a in o.get("annual") or [] if not a["est"] and a.get("영업이익") is not None]
    a_est = [a for a in o.get("annual") or [] if a["est"] and a.get("영업이익") is not None]
    by_key = {str(q["key"]): q for q in (o.get("quarter") or [])}

    def _prev_year(q):
        k = str(q["key"])
        return by_key.get(f"{int(k[:4]) - 1}{k[4:]}")

    d = 0
    severe = False
    explosive = False

    # ① 최근 분기 영업이익 YoY
    if q_act:
        last = q_act[-1]
        py = _prev_year(last)
        yoy = _yoy(last["영업이익"], py.get("영업이익") if py else None)
        res["q_yoy"] = yoy
        lbl = f"{str(last['key'])[:4]}.{str(last['key'])[4:]} 분기"
        if yoy is not None:
            if yoy <= -0.5:
                d -= 8; severe = True
                res["flags"].append(("danger", "이익 급감", f"{lbl} 영업이익 전년 대비 {yoy:+.0%}"))
            elif yoy <= -0.25:
                d -= 5
                res["flags"].append(("warn", "이익 감소", f"{lbl} 영업이익 전년 대비 {yoy:+.0%}"))
            elif yoy >= 1.5:
                # 폭증은 지속 성장보다 업황 급등(사이클)일 가능성이 큼 → 가점을 제한하고 경고
                explosive = True
                res["flags"].append(("warn", "이익 폭증",
                                     f"{lbl} 영업이익 전년 대비 {yoy:+.0%} — 업황 급등 효과일 수 있어 "
                                     "정점 여부 확인 필요 (가점 +3으로 제한)"))
            elif yoy >= 0.5:
                d += 6
                res["flags"].append(("good", "이익 급증", f"{lbl} 영업이익 전년 대비 {yoy:+.0%}"))
            elif yoy >= 0.2:
                d += 3
                res["flags"].append(("good", "이익 성장", f"{lbl} 영업이익 전년 대비 {yoy:+.0%}"))
        ni = last.get("당기순이익")
        if ni is not None and ni < 0:
            pni = py.get("당기순이익") if py else None
            if pni is None or pni > 0:
                d -= 6; severe = True
                res["flags"].append(("danger", "적자 전환", f"{lbl} 순손실 {ni:,.0f}억원"))
            else:
                d -= 3
                res["flags"].append(("warn", "적자 지속", f"{lbl} 순손실 {ni:,.0f}억원"))

    # ② 다음 분기 전망 (컨센서스)
    if q_est:
        nq = q_est[-1]
        py = _prev_year(nq)
        lbl = f"{str(nq['key'])[:4]}.{str(nq['key'])[4:]} 분기 전망"
        if nq["영업이익"] < 0:
            d -= 8; severe = True
            res["flags"].append(("danger", "적자 전망", f"{lbl} 영업손실 {nq['영업이익']:,.0f}억원"))
        else:
            yoy = _yoy(nq["영업이익"], py.get("영업이익") if py else None)
            res["next_q_yoy"] = yoy
            if yoy is not None:
                if yoy <= -0.4:
                    d -= 5
                    res["flags"].append(("warn", "전망 악화", f"{lbl} 영업이익 전년 대비 {yoy:+.0%}"))
                elif yoy >= 0.3:
                    d += 3
                    res["flags"].append(("good", "전망 개선", f"{lbl} 영업이익 전년 대비 {yoy:+.0%}"))

    # ③ 올해 연간 전망 vs 작년 실적
    if a_est and a_act:
        chg = _yoy(a_est[-1]["영업이익"], a_act[-1]["영업이익"])
        res["year_chg"] = chg
        yl = f"{str(a_est[-1]['key'])[:4]}년 영업이익 전망"
        if a_est[-1]["영업이익"] < 0:
            d -= 6
            res["flags"].append(("danger", "연간 적자 전망", f"{yl} {a_est[-1]['영업이익']:,.0f}억원"))
        elif chg is not None:
            if chg <= -0.3:
                d -= 6
                res["flags"].append(("warn", "연간 이익 감소", f"{yl} 작년 대비 {chg:+.0%}"))
            elif chg >= 0.3:
                d += 3
                res["flags"].append(("good", "연간 이익 증가", f"{yl} 작년 대비 {chg:+.0%}"))

    # ④ 이익 몰림: 최근 4개 분기 이익이 한 분기에 집중 (사이클 정점 의심)
    last4 = [q["영업이익"] for q in q_act[-4:]]
    if len(last4) == 4 and all(v is not None for v in last4):
        tot = sum(v for v in last4 if v > 0)
        if tot > 0 and max(last4) / tot >= 0.55:
            res["flags"].append(("warn", "이익 몰림",
                                 f"최근 4개 분기 영업이익의 {max(last4) / tot:.0%}가 한 분기에 집중 — "
                                 "일시적 호황(사이클 정점)일 수 있어 PER을 액면 그대로 믿기 어려움"))

    # ⑤ 부채
    debts = [a.get("부채비율") for a in a_act if a.get("부채비율") is not None]
    if debts and debts[-1] >= 300:
        res["notes"].append(f"부채비율 {debts[-1]:.0f}% — 금융업이 아니라면 이자 부담 확인 필요")

    # ⑥ 주주환원: 배당 증가 추세
    dps = [a.get("주당배당금") for a in a_act]
    dps = [v for v in dps if v is not None]
    if len(dps) >= 2 and dps[-1] > 0:
        if len(dps) >= 3 and dps[-1] > dps[-2] > dps[-3] > 0:
            res["holder"] = 5
            res["flags"].append(("good", "배당 연속 증가",
                                 f"주당배당금 {dps[-3]:,.0f} → {dps[-2]:,.0f} → {dps[-1]:,.0f}원"))
        elif dps[-1] > dps[-2] > 0:
            res["holder"] = 3
            res["flags"].append(("good", "배당 증가", f"주당배당금 {dps[-2]:,.0f} → {dps[-1]:,.0f}원"))
        elif dps[-1] < dps[-2] * 0.8:
            res["notes"].append(f"배당 축소: 주당 {dps[-2]:,.0f} → {dps[-1]:,.0f}원")

    # ⑦ 증권사 평균 목표가 대비
    px = price or o.get("close")
    if o.get("target") and px:
        res["upside"] = o["target"] / px - 1

    if explosive:
        d = min(d, 3)
    res["direction"] = max(-20, min(12, d))
    # 함정: 이익이 심하게 꺾이는데 과거 지표로는 싸 보이는 경우
    cheap = per is not None and 0 < per <= 10
    res["trap"] = bool(severe and (cheap or per is None))
    res["severe"] = severe
    if res["trap"]:
        res["flags"].insert(0, ("danger", "과거 실적 착시",
                                "PER·ROE는 지난 12개월 기준 — 이익이 급감 중이라 실제로는 싸지 않을 수 있음"))
    return res


def run(code: str, per: float | None = None, price: float | None = None,
        light: bool = False, extra: dict | None = None) -> dict:
    o = fetch(code, light=light)
    for k, v in (extra or {}).items():
        if o.get(k) is None or o.get(k) == []:
            o[k] = v
    a = assess(o, per=per, price=price)
    a["raw"] = o
    return a


def add_flow(a: dict) -> dict:
    """light 결과에 최근 20거래일 수급을 덧붙인다 (요청 1건)."""
    o = a.get("raw") or {}
    if o.get("flow") or not o.get("code"):
        return a
    try:
        t = requests.get(f"{_BASE}/{o['code']}/trend", params={"pageSize": 20},
                         headers=HEADERS, timeout=10).json()
        if isinstance(t, list) and t:
            o["flow"] = {"days": len(t),
                         "foreign": sum(_f(d.get("foreignerPureBuyQuant")) or 0 for d in t),
                         "inst": sum(_f(d.get("organPureBuyQuant")) or 0 for d in t),
                         "foreign_ratio": _f(t[0].get("foreignerHoldRatio"))}
    except Exception:
        pass
    return a


def quarter_rows(a: dict) -> list[dict]:
    """화면용 분기 실적 표."""
    rows = []
    for q in (a.get("raw") or {}).get("quarter") or []:
        if q.get("영업이익") is None and q.get("매출액") is None:
            continue
        k = str(q["key"])
        rows.append({"분기": f"{k[:4]}.{k[4:]}" + (" (전망)" if q["est"] else ""),
                     "매출액(억)": q.get("매출액"), "영업이익(억)": q.get("영업이익"),
                     "순이익(억)": q.get("당기순이익"), "영업이익률(%)": q.get("영업이익률")})
    return rows


_CHECK_CACHE: dict[tuple[str, str], tuple[bool, str]] = {}


def earnings_check(code: str) -> tuple[bool, str]:
    """추천·리밸런싱 편입 전 점검: (이익 급감/적자 전환 여부, 사유). 당일 캐시.
    수집 실패 시 (False, "") — 데이터가 없다고 종목을 막지는 않는다."""
    from datetime import date
    key = (str(code), str(date.today()))
    if key not in _CHECK_CACHE:
        try:
            a = run(code, light=True)
            why = "; ".join(d for lv, t, d in a["flags"]
                            if lv == "danger" and t != "과거 실적 착시")
            _CHECK_CACHE[key] = (bool(a.get("severe")), why)
        except Exception:
            return False, ""
    return _CHECK_CACHE[key]


_IND_CACHE: dict[str, str] = {}


def industry(code: str) -> str:
    """네이버 업종 코드 (은행·반도체 등 세부 업종 단위). 실패 시 "" — 업종 한도에서 제외된다."""
    code = re.sub(r"\D", "", str(code)).zfill(6)
    if code not in _IND_CACHE:
        try:
            j = requests.get(f"{_BASE}/{code}/integration", headers=HEADERS, timeout=10).json()
            _IND_CACHE[code] = str(j.get("industryCode") or "")
        except Exception:
            return ""
    return _IND_CACHE[code]


def industry_cap(n_stocks: int) -> int:
    """같은 업종 최대 종목 수: 10종목 미만 1개, 10종목 이상 2개.
    (2026-12-15 은행주 동반 급락 — 6종목 중 2종목이 은행이라 손실이 겹쳤다)"""
    return 1 if n_stocks < 10 else 2


def one_line(a: dict) -> str:
    """경고·호재 딱지를 한 줄로."""
    icon = {"danger": "🚨", "warn": "⚠️", "good": "✅"}
    return " · ".join(f"{icon.get(lv, '')}{tag}" for lv, tag, _ in a.get("flags", [])) or "특이사항 없음"


def prompt_lines(a: dict) -> list[str]:
    """심층리서치 프롬프트에 넣을 실적·전망 요약 (리서치가 같은 숫자를 다시 찾지 않게)."""
    o = a.get("raw") or {}
    lines: list[str] = []
    q = [x for x in o.get("quarter") or [] if x.get("영업이익") is not None]
    if q:
        lines.append("- 분기 영업이익(억원, 네이버 금융): " + ", ".join(
            f"{str(x['key'])[2:4]}.{str(x['key'])[4:]}{'(전망)' if x['est'] else ''} {x['영업이익']:,.0f}"
            for x in q))
    an = [x for x in o.get("annual") or [] if x.get("영업이익") is not None]
    if an:
        lines.append("- 연간 영업이익(억원): " + ", ".join(
            f"{str(x['key'])[:4]}{'(전망)' if x['est'] else ''} {x['영업이익']:,.0f}" for x in an))
    if o.get("target"):
        s = f"- 증권사 평균 목표가: {o['target']:,.0f}원"
        if a.get("upside") is not None:
            s += f" (현재가 대비 {a['upside']:+.0%})"
        lines.append(s)
    fl = o.get("flow")
    if fl:
        lines.append(f"- 최근 {fl['days']}거래일 순매수(주): 외국인 {fl['foreign']:+,.0f}, 기관 {fl['inst']:+,.0f}"
                     + (f", 외국인 보유율 {fl['foreign_ratio']:.2f}%" if fl.get("foreign_ratio") else ""))
    if a.get("flags"):
        lines.append("- 내 시스템 경고: " + "; ".join(f"{t}({d})" for _, t, d in a["flags"]))
    if o.get("reports"):
        lines.append("- 최근 증권사 리포트 제목: " + " / ".join(o["reports"][:3]))
    return lines
