# -*- coding: utf-8 -*-
"""
경고 표시 계산 (GitHub Actions 크론용, 평일 오후) — 화면에 보여 줄 결과 파일만 만든다. 주문·계좌와 무관.

  1. 공공데이터포털에서 전 종목 일별 시세를 받는다 (최근 270거래일, 이미 받은 날은 다시 받지 않는다)
  2. DART에서 주요사항보고서 목록을 받는다 (시세 기간 전체)
  3. agents/risk_flags.py 의 기준 함수로 계산해 .cache/risk_flags/latest.json 에 저장한다

시세는 기준일 다음 영업일 오후 1시 이후에 올라온다. 아직이면 올라온 날까지로 계산한다.
중간에 실패하면 앞선 결과 파일을 그대로 둔다.
필요한 키: DATA_GO_KR_KEY, DART_API_KEY (환경변수 또는 secrets.toml). 화면·기록·파일에 남기지 않는다.

  python scripts/risk_flags_daily.py
"""
from __future__ import annotations

import gzip
import json
import os
import sys
import time
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from agents import risk_flags as rf          # noqa: E402
from agents.notify import _cred              # noqa: E402

KST = timezone(timedelta(hours=9))
DAYS = 270                                   # 계산에 쓰는 거래일 수
STORE = rf.RESULT.parent / "days"
PRICE_URL = "https://apis.data.go.kr/1160100/GetStockSecuritiesInfoService_V3/getStockPriceInfo_V3"
DART_URL = "https://opendart.fss.or.kr/api/list.json"
HTTP = {401: "인증키가 맞지 않습니다", 403: "활용신청 상태를 확인하세요", 404: "서비스 주소가 바뀌었습니다",
        429: "호출 한도를 넘었습니다"}
WEB = requests.Session()                     # 연결을 이어 써서 해외 서버(GitHub)에서도 빨리 받는다


class Stop(Exception):
    pass


def key(name: str) -> str:
    k = urllib.parse.unquote(_cred(name).strip())      # 포털의 Encoding·Decoding 키를 모두 받는다
    if not k:
        raise Stop(f"{name} 키가 없습니다. GitHub 저장소의 Settings → Secrets and variables → Actions 에 넣으세요")
    return k


def get(url: str, params: dict, what: str) -> dict:
    """JSON 한 번 받기. 주소에 인증키가 들어 있으므로 오류 문장에는 종류만 적는다."""
    why = ""
    for k in range(5):
        try:
            r = WEB.get(url, params=params, timeout=(10, 60), headers={"User-Agent": "Mozilla/5.0"})
            if r.status_code in HTTP:
                raise Stop(f"{what}: {HTTP[r.status_code]} (HTTP {r.status_code})")
            if r.status_code == 200:
                return r.json()
            why = f"HTTP {r.status_code}"
        except ValueError:                             # JSON이 아닌 응답은 대개 키나 한도 문제다
            why = "인증키나 호출 한도를 확인하세요"
        except requests.RequestException as e:
            why = type(e).__name__
        time.sleep(5 * (k + 1))                        # GitHub 서버에서 가끔 연결이 안 된다. 약 2분까지 다시 해 본다
    raise Stop(f"{what}: 받지 못했습니다 ({why})")


# ── 시세 ────────────────────────────────────────────────────────────────

def day_rows(k: str, day: str) -> list[list]:
    """하루치 [종목코드, 종목명, 시장, 종가, 전일 대비, 거래대금]. 휴장일이나 아직 안 올라온 날은 빈 목록."""
    rows, page, size = [], 1, 5000
    while True:
        r = get(PRICE_URL, {"serviceKey": k, "resultType": "json", "numOfRows": size, "pageNo": page, "basDt": day},
                f"{day} 시세").get("response") or {}
        code = str((r.get("header") or {}).get("resultCode"))
        if code != "00":
            raise Stop(f"{day} 시세: 응답 오류 {code}")
        body = r.get("body") or {}
        item = body.get("items") or {}
        item = item.get("item", []) if isinstance(item, dict) else item
        item = [item] if isinstance(item, dict) else item
        rows += item
        total = int(body.get("totalCount") or 0)
        if len(rows) >= total:
            break
        if not item:
            raise Stop(f"{day} 시세: 전체 {total}건인데 {len(rows)}건만 받았습니다")
        page, size = page + 1, len(rows) if page == 1 else size      # 서버가 한 쪽을 더 작게 자르면 그 크기로 이어 받는다
    if any(str(x["basDt"]) != day for x in rows) or len({x["srtnCd"] for x in rows}) != len(rows):
        raise Stop(f"{day} 시세: 다른 날짜나 겹치는 종목이 섞여 있습니다")
    return [[x["srtnCd"][-6:], x["itmsNm"], x["mrktCtg"], int(x["clpr"]), int(x["vs"]), int(x["trPrc"] or 0)]
            for x in rows if x["srtnCd"][-1] == "0"]                  # 끝자리가 0이 아닌 코드(우선주 등)는 뺀다


def prices(k: str) -> dict[str, list]:
    """최근 DAYS 거래일의 시세 {날짜: 행 목록}. 없는 날만 받고, 기간이 지난 파일은 지운다."""
    STORE.mkdir(parents=True, exist_ok=True)
    today = datetime.now(KST).date()
    days: dict[str, list] = {}
    d, got = today, 0
    while len(days) < DAYS:
        d -= timedelta(days=1)
        if (today - d).days > 600:
            raise Stop(f"거래일이 모자랍니다 ({len(days)}일)")
        if d.weekday() > 4:
            continue
        day, p = f"{d:%Y%m%d}", STORE / f"{d:%Y%m%d}.json.gz"
        if p.exists():
            with gzip.open(p, "rt", encoding="utf-8") as f:
                rows = json.load(f)
        else:
            rows = day_rows(k, day)
            got += 1
            time.sleep(0.1)
            if not rows and (today - d).days < 10:
                continue                                              # 아직 안 올라왔을 수 있어 휴장일로 적지 않는다
            tmp = p.with_name(p.name + ".part")
            with gzip.open(tmp, "wt", encoding="utf-8") as f:
                json.dump(rows, f, ensure_ascii=False, separators=(",", ":"))
            tmp.replace(p)
        if rows:
            days[day] = rows
    newest, before = [len(days[x]) for x in sorted(days)[-1:-3:-1]]
    if newest < before * 0.95:
        (STORE / f"{max(days)}.json.gz").unlink()
        raise Stop(f"{max(days)} 시세가 {newest}종목뿐입니다 (전날 {before}종목). 다음 실행에서 다시 받습니다")
    for p in STORE.glob("*.json.gz"):
        if p.name[:8] < min(days):
            p.unlink()
    print(f"시세: {min(days)} ~ {max(days)} {len(days)}거래일 · 새로 요청한 날 {got}일")
    return days


def panel(days: dict[str, list]):
    """수정종가, 거래대금, 시장, 종목명. 기준일에 상장돼 있는 유가증권·코스닥 보통주만(스팩 제외)."""
    long = pd.DataFrame([(d, *r) for d in sorted(days) for r in days[d]],
                        columns=["date", "code", "name", "market", "raw", "vs", "value"])
    last = long[long.date == max(days)].set_index("code")
    last = last[last["market"].isin(["KOSPI", "KOSDAQ"]) & ~last["name"].str.contains("스팩", regex=False)]
    wide = long[long.code.isin(last.index)].pivot(index="date", columns="code", values=["raw", "vs", "value"])
    wide.index = pd.to_datetime(wide.index)
    raw, base, value = wide["raw"], wide["raw"] - wide["vs"], wide["value"]
    if ((raw <= 0) | (base <= 0)).any(axis=None):
        raise Stop("종가나 기준가가 0 이하인 자료가 있습니다")
    # 전일 대비는 기준가(권리락·분할·감자를 반영한 값)와의 차이다. 그 수익률을 마지막 날 종가에서 거꾸로 이어 수정종가를 만든다
    g = np.log(raw / base).fillna(0.0)
    close = (raw.iloc[-1] * np.exp(g.cumsum() - g.sum())).where(raw.notna())
    return close, value, last["market"], last["name"]


# ── 공시 ────────────────────────────────────────────────────────────────

def filings(k: str, first: pd.Timestamp, last: pd.Timestamp) -> pd.DataFrame:
    """first~last 에 접수된 주요사항보고서 목록 (종목코드, 접수일, 보고서명)"""
    got = {}
    for m in pd.period_range(first, last, freq="M"):
        page = 1
        while True:
            r = get(DART_URL, {"crtfc_key": k, "bgn_de": f"{max(m.start_time, first):%Y%m%d}",
                               "end_de": f"{min(m.end_time, last):%Y%m%d}", "pblntf_ty": "B",
                               "page_no": page, "page_count": 100}, f"{m} 공시")
            if str(r.get("status")) not in ("000", "013"):            # 013 = 조회된 자료 없음
                raise Stop(f"{m} 공시: DART 오류 {r.get('status')} {r.get('message', '')}")
            for x in r.get("list") or []:
                got[x["rcept_no"]] = ((x.get("stock_code") or "").strip(), str(x["rcept_dt"]), str(x["report_nm"]))
            if page >= int(r.get("total_page") or 1):
                break
            page += 1
            time.sleep(0.15)
    out = pd.DataFrame([x for x in got.values() if x[0]], columns=["code", "date", "title"])
    if out.empty:
        raise Stop("공시 목록이 비어 있습니다")
    print(f"공시: {out.date.min()} ~ {out.date.max()} {len(out):,}건")
    return out


# ── 계산 ────────────────────────────────────────────────────────────────

def compute(days: dict[str, list], notices: pd.DataFrame) -> dict:
    close, value, market, names = panel(days)
    day = close.index[-1]
    table = rf.risk_flags(close, value, notices[notices.date <= f"{day:%Y%m%d}"])
    stocks = {c: {"name": names[c], "market": market[c], "rank": int(r["rank"]), "ratio": round(float(r["ratio"]), 3),
                  "flags": [f for f in rf.FLAGS if r[f]]} for c, r in table.iterrows()}
    # 판정 대상이 아닌 종목마다 이유 하나 (기준 함수의 1~2단계와 같은 순서)
    avg = value.iloc[-250:].mean(skipna=False)
    top = set(avg.dropna().sort_values(ascending=False, kind="stable").head(rf.TOP).index)
    unknown = {c: "listed" if pd.isna(avg[c]) else "rank" if c not in top else "halt"
               for c in value.columns if c not in stocks}
    return {"asof": str(day.date()), "source": rf.SOURCE, "stocks": stocks, "unknown": unknown}


def main() -> None:
    price_key, dart_key = key("DATA_GO_KR_KEY"), key("DART_API_KEY")
    days = prices(price_key)
    result = compute(days, filings(dart_key, pd.Timestamp(min(days)), pd.Timestamp(max(days))))
    tmp = rf.RESULT.with_name(rf.RESULT.name + ".part")
    tmp.write_text(json.dumps(result, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    tmp.replace(rf.RESULT)
    flags = [s["flags"] for s in result["stocks"].values()]
    print(f"저장: 기준일 {result['asof']} · 판정 대상 {len(flags)}종목 · 강한 경고 {sum(len(f) >= 2 for f in flags)} · "
          f"급증만 {sum(f == ['급증'] for f in flags)} · 판정 불가 {len(result['unknown'])}")


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        main()
    except Stop as e:
        print(("::error::" if os.getenv("GITHUB_ACTIONS") else "") + f"멈춤: {e}")   # GitHub 실행 화면 위쪽에 이유가 보인다
        sys.exit(1)
