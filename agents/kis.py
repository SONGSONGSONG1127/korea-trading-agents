# -*- coding: utf-8 -*-
"""
한국투자증권 Open API 클라이언트 (국내주식: 잔고·주문가능금액·현재가·당일 주문체결·현금 주문).

환경: "mock"(모의투자) / "real"(실전). 키는 secrets.toml 또는 환경변수에서만 읽는다:
  KIS_MOCK_APP_KEY / KIS_MOCK_APP_SECRET / KIS_MOCK_ACCOUNT   (계좌는 "12345678-01" 꼴)
  KIS_REAL_APP_KEY / KIS_REAL_APP_SECRET / KIS_REAL_ACCOUNT
  KIS_LIVE_ORDERS = "Y"   ← 이 값이 있어야만 실전 주문이 나간다 (사용자가 직접 넣는다)

규격 출처: github.com/koreainvestment/open-trading-api (2026-12 확인 — TR ID가 바뀌면 여기만 고친다).
키·토큰·계좌번호는 로그·오류 메시지·시트에 남기지 않는다.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

KST = timezone(timedelta(hours=9))
BASE = {"mock": "https://openapivts.koreainvestment.com:29443",
        "real": "https://openapi.koreainvestment.com:9443"}
TR = {
    "balance": {"real": "TTTC8434R", "mock": "VTTC8434R"},
    "psbl":    {"real": "TTTC8908R", "mock": "VTTC8908R"},
    "ccld":    {"real": "TTTC0081R", "mock": "VTTC0081R"},
    "buy":     {"real": "TTTC0012U", "mock": "VTTC0012U"},
    "sell":    {"real": "TTTC0011U", "mock": "VTTC0011U"},
    "price":   {"real": "FHKST01010100", "mock": "FHKST01010100"},
}
_GAP = {"mock": 0.6, "real": 0.6}       # 호출 간격 — 계좌(원장) 조회는 초당 허용 건수가 더 낮다
_LAST = {"mock": 0.0, "real": 0.0}     # 마지막 호출 시각 (클라이언트를 여러 개 만들어도 함께 지킨다)
_TOKEN_DIR = Path(__file__).resolve().parent.parent / ".cache"


class KisError(Exception):
    pass


def _cred(name: str) -> str:
    from .notify import _cred as c
    try:
        return str(c(name) or "").strip()
    except Exception:
        return ""


def configured(env: str) -> bool:
    p = "KIS_MOCK_" if env == "mock" else "KIS_REAL_"
    return all(_cred(p + k) for k in ("APP_KEY", "APP_SECRET", "ACCOUNT"))


def live_orders_enabled() -> bool:
    """실전 주문 잠금 해제 여부.
    secrets의 KIS_LIVE_ORDERS 가 "N"이면 무조건 잠금(주 차단기), "Y"면 해제,
    비어 있으면 관제 화면의 스위치(_주문설정 시트 '실전주문')를 따른다. 못 읽으면 잠금."""
    v = _cred("KIS_LIVE_ORDERS").upper()
    if v in ("Y", "N"):
        return v == "Y"
    try:
        from . import broker_sync
        return broker_sync.setting("실전주문").upper() == "Y"
    except Exception:
        return False


def _num(v) -> float:
    try:
        return float(str(v).replace(",", "") or 0)
    except (TypeError, ValueError):
        return 0.0


class Kis:
    def __init__(self, env: str = "mock", session=None):
        if env not in BASE:
            raise KisError(f"알 수 없는 환경: {env}")
        if not configured(env):
            raise KisError(f"한국투자증권 {'모의투자' if env == 'mock' else '실전'} 키·계좌가 설정되지 않았습니다")
        p = "KIS_MOCK_" if env == "mock" else "KIS_REAL_"
        self.env = env
        self._key, self._secret = _cred(p + "APP_KEY"), _cred(p + "APP_SECRET")
        acct = _cred(p + "ACCOUNT").replace(" ", "")
        self._cano, _, self._prdt = acct.partition("-")
        self._prdt = self._prdt or "01"
        if len(self._cano) != 8 or not self._cano.isdigit():
            raise KisError("계좌번호 형식이 올바르지 않습니다 (예: 12345678-01)")
        self._s = session or requests.Session()
        self._token = ""
        self._last = 0.0

    # ── 인증 ────────────────────────────────────────────────────────────
    def _token_file(self) -> Path:
        return _TOKEN_DIR / f"kis_token_{self.env}.json"

    def _auth(self) -> str:
        if self._token:
            return self._token
        f = self._token_file()
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
            if d.get("key_tail") == self._key[-6:] and d.get("exp", 0) > time.time() + 600:
                self._token = d["token"]
                return self._token
        except Exception:
            pass
        r = self._s.post(BASE[self.env] + "/oauth2/tokenP", timeout=15,
                         json={"grant_type": "client_credentials", "appkey": self._key, "appsecret": self._secret})
        try:
            j = r.json()
        except Exception:
            j = {}
        tok = j.get("access_token")
        if not tok:
            raise KisError(f"토큰 발급 실패 (HTTP {r.status_code}) {str(j.get('error_description') or '')[:120]}")
        self._token = tok
        try:
            _TOKEN_DIR.mkdir(exist_ok=True)
            f.write_text(json.dumps({"token": tok, "key_tail": self._key[-6:],
                                     "exp": time.time() + float(j.get("expires_in") or 80000)}), encoding="utf-8")
        except Exception:
            pass
        return tok

    def _call(self, method: str, path: str, tr: str, params: dict) -> dict:
        for attempt in range(4):
            try:
                return self._call_once(method, path, tr, params)
            except KisError as e:
                # 초당 건수 초과만 다시 시도한다. 주문(POST)은 중복 위험이 있어 재시도하지 않는다.
                busy = any(c in str(e) for c in ("EGW00201", "EGW00215"))
                if not busy or method == "POST" or attempt == 3:
                    raise
                time.sleep(1.5 * (attempt + 1))
        raise KisError("요청 실패")

    def _call_once(self, method: str, path: str, tr: str, params: dict) -> dict:
        wait = _GAP[self.env] - (time.time() - _LAST[self.env])
        if wait > 0:
            time.sleep(wait)
        h = {"content-type": "application/json; charset=utf-8", "authorization": f"Bearer {self._auth()}",
             "appkey": self._key, "appsecret": self._secret, "tr_id": tr, "custtype": "P", "tr_cont": ""}
        url = BASE[self.env] + path
        try:
            r = (self._s.post(url, headers=h, data=json.dumps(params), timeout=15) if method == "POST"
                 else self._s.get(url, headers=h, params=params, timeout=15))
        finally:
            _LAST[self.env] = time.time()
        try:
            j = r.json()
        except Exception:
            raise KisError(f"응답 해석 실패 (HTTP {r.status_code})")
        if str(j.get("rt_cd")) != "0":
            raise KisError(f"{j.get('msg_cd', '')} {str(j.get('msg1', '')).strip()}".strip()
                           or f"요청 실패 (HTTP {r.status_code})")
        return j

    def _acct(self) -> dict:
        return {"CANO": self._cano, "ACNT_PRDT_CD": self._prdt}

    # ── 조회 ────────────────────────────────────────────────────────────
    def balance(self) -> dict:
        """{"holdings": {코드: {name, qty, sellable, avg, price, value, pl}}, "cash": 예수금,
            "cash_d2": D+2 예수금, "total": 총평가금액}"""
        j = self._call("GET", "/uapi/domestic-stock/v1/trading/inquire-balance", TR["balance"][self.env], {
            **self._acct(), "AFHR_FLPR_YN": "N", "OFL_YN": "", "INQR_DVSN": "02", "UNPR_DVSN": "01",
            "FUND_STTL_ICLD_YN": "N", "FNCG_AMT_AUTO_RDPT_YN": "N", "PRCS_DVSN": "00",
            "CTX_AREA_FK100": "", "CTX_AREA_NK100": ""})
        hold = {}
        for r in j.get("output1") or []:
            q = int(_num(r.get("hldg_qty")))
            if q <= 0:
                continue
            hold[str(r.get("pdno")).zfill(6)] = {
                "name": str(r.get("prdt_name", "")), "qty": q, "sellable": int(_num(r.get("ord_psbl_qty"))),
                "avg": _num(r.get("pchs_avg_pric")), "price": _num(r.get("prpr")),
                "value": _num(r.get("evlu_amt")), "pl": _num(r.get("evlu_pfls_amt"))}
        o2 = (j.get("output2") or [{}])
        o2 = o2[0] if isinstance(o2, list) else o2
        return {"holdings": hold, "cash": _num(o2.get("dnca_tot_amt")),
                "cash_d2": _num(o2.get("prvs_rcdl_excc_amt")), "total": _num(o2.get("tot_evlu_amt"))}

    def buying_power(self, code: str) -> float:
        """미수 없이 살 수 있는 금액 (시장가 기준)."""
        j = self._call("GET", "/uapi/domestic-stock/v1/trading/inquire-psbl-order", TR["psbl"][self.env], {
            **self._acct(), "PDNO": code, "ORD_UNPR": "", "ORD_DVSN": "01",
            "CMA_EVLU_AMT_ICLD_YN": "N", "OVRS_ICLD_YN": "N"})
        o = j.get("output") or {}
        return _num(o.get("nrcvb_buy_amt") or o.get("ord_psbl_cash"))

    def price(self, code: str) -> float:
        j = self._call("GET", "/uapi/domestic-stock/v1/quotations/inquire-price", TR["price"][self.env],
                       {"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": code})
        return _num((j.get("output") or {}).get("stck_prpr"))

    def today_orders(self) -> list[dict]:
        """당일 주문. [{no, code, name, side(buy/sell), qty, filled, remain, avg, cancelled}]"""
        d = datetime.now(KST).strftime("%Y%m%d")
        j = self._call("GET", "/uapi/domestic-stock/v1/trading/inquire-daily-ccld", TR["ccld"][self.env], {
            **self._acct(), "INQR_STRT_DT": d, "INQR_END_DT": d, "SLL_BUY_DVSN_CD": "00", "PDNO": "",
            "CCLD_DVSN": "00", "INQR_DVSN": "00", "INQR_DVSN_3": "00", "ORD_GNO_BRNO": "", "ODNO": "",
            "INQR_DVSN_1": "", "CTX_AREA_FK100": "", "CTX_AREA_NK100": ""})
        out = []
        for r in j.get("output1") or []:
            out.append({"no": str(r.get("odno", "")), "code": str(r.get("pdno", "")).zfill(6),
                        "name": str(r.get("prdt_name", "")),
                        "side": "sell" if str(r.get("sll_buy_dvsn_cd")) == "01" else "buy",
                        "qty": int(_num(r.get("ord_qty"))), "filled": int(_num(r.get("tot_ccld_qty"))),
                        "remain": int(_num(r.get("rmn_qty"))), "avg": _num(r.get("avg_prvs")),
                        "cancelled": str(r.get("cncl_yn", "")).upper() == "Y"})
        return out

    # ── 주문 ────────────────────────────────────────────────────────────
    def order(self, side: str, code: str, qty: int, price: float | None = None) -> dict:
        """현금 주문. price=None이면 시장가. 실전은 KIS_LIVE_ORDERS=Y 일 때만 나간다.
        반환 {"no": 주문번호, "time": 주문시각}"""
        if side not in ("buy", "sell"):
            raise KisError("side는 buy 또는 sell")
        code = str(code).zfill(6)
        qty = int(qty)
        if qty <= 0 or not code.isdigit() or len(code) != 6:
            raise KisError("주문 수량·종목코드가 올바르지 않습니다")
        if self.env == "real" and not live_orders_enabled():
            raise KisError("실전 주문이 잠겨 있습니다 (관제 화면에서 잠금 해제 필요)")
        j = self._call("POST", "/uapi/domestic-stock/v1/trading/order-cash", TR[side][self.env], {
            **self._acct(), "PDNO": code, "ORD_DVSN": "01" if price is None else "00",
            "ORD_QTY": str(qty), "ORD_UNPR": "0" if price is None else str(int(price)),
            "EXCG_ID_DVSN_CD": "KRX", "SLL_TYPE": "01" if side == "sell" else "", "CNDT_PRIC": ""})
        o = j.get("output") or {}
        return {"no": str(o.get("ODNO") or o.get("odno") or ""), "time": str(o.get("ORD_TMD") or "")}
