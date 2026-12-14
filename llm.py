"""
LLM 읽기 계층 — 뉴스 제목 분류와 종목 간이 브리핑 (Gemini API, 무료 등급).

원칙
  - AI는 '읽기'만 한다. 점수 계산·가격 산출·매매 판단은 하지 않는다.
  - 숫자는 프로그램이 넘겨준 것만 인용하게 하고, 출력에 입력에 없는 숫자가 있으면 표시한다.
  - 외부로 나가는 것은 공개 정보(뉴스 제목, 공시된 재무 숫자)뿐이다.
    계좌명·보유 수량·손익·개인정보는 절대 프롬프트에 넣지 않는다.
  - 키가 없거나 호출이 실패하면 None을 돌려주고, 호출한 쪽은 기존 규칙 기반으로 동작한다.

설정 (secrets.toml 최상위 또는 환경변수)
  GEMINI_API_KEY        필수
  GEMINI_MODEL_FAST     뉴스 분류용 (기본 gemini-flash-lite-latest)
  GEMINI_MODEL_SMART    브리핑용     (기본 gemini-flash-latest)
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path

import requests

_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
_CACHE_FILE = Path(__file__).resolve().parent.parent / ".cache" / "llm_news.json"
_cache: dict | None = None
_fail_until = 0.0          # 연속 실패 시 잠시 호출 중단 (한도 초과 등)
last_error: str = ""


def _cred(name: str) -> str:
    from .notify import _cred as c
    try:
        return str(c(name) or "").strip()
    except Exception:
        return ""


def available() -> bool:
    return bool(_cred("GEMINI_API_KEY")) and time.time() >= _fail_until


def _model(kind: str) -> str:
    if kind == "smart":
        return _cred("GEMINI_MODEL_SMART") or "gemini-flash-latest"
    return _cred("GEMINI_MODEL_FAST") or "gemini-flash-lite-latest"


def _call(prompt: str, system: str, schema: dict, kind: str = "fast", timeout: int = 40):
    """JSON 응답을 파싱해 반환. 실패 시 None (예외를 던지지 않는다)."""
    global _fail_until, last_error
    key = _cred("GEMINI_API_KEY")
    if not key or time.time() < _fail_until:
        return None
    body = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0, "responseMimeType": "application/json",
                             "responseSchema": schema},
    }
    try:
        r = requests.post(_URL.format(model=_model(kind)), headers={"x-goog-api-key": key},
                          json=body, timeout=timeout)
        if r.status_code == 429:
            _fail_until = time.time() + 600       # 한도 초과 → 10분 쉬기
            last_error = "AI 사용 한도 초과 — 10분 뒤 다시 시도됩니다"
            return None
        if not r.ok:
            last_error = f"AI 호출 실패 (HTTP {r.status_code})"
            return None
        text = r.json()["candidates"][0]["content"]["parts"][0]["text"]
        last_error = ""
        return json.loads(text)
    except Exception as e:
        last_error = f"AI 호출 실패 ({type(e).__name__})"
        return None


# ── 뉴스 제목 감성 ───────────────────────────────────────────────────────

def _load_cache() -> dict:
    global _cache
    if _cache is None:
        try:
            _cache = json.loads(_CACHE_FILE.read_text(encoding="utf-8"))
        except Exception:
            _cache = {}
    return _cache


def _save_cache() -> None:
    try:
        c = _load_cache()
        if len(c) > 6000:                      # 오래된 것부터 정리
            for k in list(c)[: len(c) - 4000]:
                c.pop(k, None)
        _CACHE_FILE.parent.mkdir(exist_ok=True)
        _CACHE_FILE.write_text(json.dumps(c, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


_NEWS_SYS = (
    "너는 한국 주식 뉴스 제목을 '그 종목 주주' 입장에서 분류하는 애널리스트다. "
    "제목만 보고 판단하며, 모르는 내용을 지어내지 않는다. JSON만 출력한다."
)
_NEWS_SCHEMA = {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
    "i": {"type": "INTEGER"}, "s": {"type": "NUMBER"}, "why": {"type": "STRING"}},
    "required": ["i", "s", "why"]}}


def news_sentiment(stock_name: str, titles: list[str]) -> dict[int, tuple[float, str]] | None:
    """제목 목록 → {인덱스: (감성 −1~+1, 이유)}. 제목 단위 캐시로 재호출을 줄인다.
    AI를 쓸 수 없으면 None."""
    if not titles or not _cred("GEMINI_API_KEY"):
        return None
    cache = _load_cache()
    keys = [hashlib.md5(f"{stock_name}|{t}".encode("utf-8")).hexdigest() for t in titles]
    out: dict[int, tuple[float, str]] = {}
    todo: list[int] = []
    for i, k in enumerate(keys):
        if k in cache:
            out[i] = (float(cache[k][0]), str(cache[k][1]))
        else:
            todo.append(i)
    if todo:
        if not available():
            return out or None
        prompt = (
            f"종목: {stock_name}\n"
            "아래 각 뉴스·공시 제목이 이 종목 주가에 주는 영향을 평가하라.\n"
            "- s: −1.0(강한 악재) ~ +1.0(강한 호재). 이 종목과 무관하거나 단순 시황·인사·행사는 0.\n"
            "- 실적 쇼크·적자 전환·목표가 하향·유상증자·소송은 악재, 실적 서프라이즈·자사주 소각·수주·배당 확대는 호재.\n"
            "- 업종 특성을 고려하라 (예: 전력회사에게 요금 동결은 악재, 해운사에게 운임 하락은 악재).\n"
            "- 주가가 이미 움직였다는 사실 보도(급등/급락)는 ±0.3 이내로 약하게.\n"
            "- why: 판단 근거를 15자 이내로.\n"
            "입력과 같은 번호(i)로 모두 답하라.\n\n"
            + "\n".join(f"{n}. {titles[i]}" for n, i in enumerate(todo))
        )
        res = _call(prompt, _NEWS_SYS, _NEWS_SCHEMA, kind="fast", timeout=40)
        if isinstance(res, list):
            for row in res:
                try:
                    n = int(row["i"])
                    i = todo[n]
                    s = max(-1.0, min(1.0, float(row["s"])))
                    why = str(row.get("why", ""))[:30]
                except Exception:
                    continue
                out[i] = (round(s, 2), why)
                cache[keys[i]] = [round(s, 2), why]
            _save_cache()
    return out or None


# ── 종목 간이 브리핑 ─────────────────────────────────────────────────────

_BRIEF_SYS = (
    "너는 신중한 주식 애널리스트다. 주어진 자료만 근거로 쓴다. "
    "자료에 없는 사실·숫자·전망을 만들지 않는다. 자료에 없는 숫자는 쓰지 말고 말로 표현한다. "
    "매수·매도를 권하지 않는다. 한국어로, 쉬운 말로, 각 항목은 한 문장으로 쓴다. JSON만 출력한다."
)
_BRIEF_SCHEMA = {"type": "OBJECT", "properties": {
    "one_line": {"type": "STRING"},
    "bull": {"type": "ARRAY", "items": {"type": "STRING"}},
    "bear": {"type": "ARRAY", "items": {"type": "STRING"}},
    "events": {"type": "ARRAY", "items": {"type": "STRING"}},
    "unknowns": {"type": "ARRAY", "items": {"type": "STRING"}},
    "need_research": {"type": "BOOLEAN"},
    "research_reason": {"type": "STRING"},
}, "required": ["one_line", "bull", "bear", "events", "unknowns", "need_research", "research_reason"]}


def _nums(text: str) -> set[str]:
    """두 자리 이상 숫자 토큰 (쉼표·부호 제거)."""
    return {n.replace(",", "").lstrip("+-") for n in re.findall(r"[+-]?\d[\d,]*\.?\d*", text)
            if len(re.sub(r"\D", "", n)) >= 2}


def brief(name: str, code: str, facts: list[str], headlines: list[str]) -> dict | None:
    """종목 간이 브리핑.
    facts     : 프로그램이 계산·수집한 공개 사실 (점수, 재무, 분기 실적, 전망, 수급)
    headlines : 최근 뉴스·공시 제목
    반환 dict에 'unverified' (입력에 없던 숫자 목록) 추가."""
    if not available():
        return None
    src = "\n".join(facts) + "\n" + "\n".join(headlines)
    prompt = (
        f"종목: {name} ({code})\n\n[자료 1 — 시스템이 계산·수집한 사실]\n" + "\n".join(facts)
        + "\n\n[자료 2 — 최근 뉴스·공시 제목]\n" + "\n".join(f"- {h}" for h in headlines[:60])
        + "\n\n[작성]\n"
        "- one_line: 지금 이 종목의 상황을 한 문장으로.\n"
        "- bull: 자료에서 읽히는 강세 근거 최대 3개.\n"
        "- bear: 자료에서 읽히는 약세 근거 최대 3개. bull과 같은 무게로.\n"
        "- events: 제목들에서 반복되거나 중요한 사건 최대 4개 — '무슨 일이 있었는지'를 한 문장씩.\n"
        "- unknowns: 이 자료만으로는 알 수 없어 따로 확인해야 할 것 최대 3개 "
        "(예: 내년 이익 전망, 업황 사이클 위치, 하락 원인).\n"
        "- need_research: 강세·약세 근거가 팽팽하거나 핵심 정보가 비어 심층 리서치가 필요하면 true.\n"
        "- research_reason: 그 이유 한 문장.\n"
        "숫자는 자료 1·2에 있는 것만 그대로 인용하라."
    )
    res = _call(prompt, _BRIEF_SYS, _BRIEF_SCHEMA, kind="smart", timeout=120)
    if not isinstance(res, dict):
        return None
    out_text = json.dumps(res, ensure_ascii=False)
    res["unverified"] = sorted(_nums(out_text) - _nums(src) - _nums(f"{name} {code}"))[:8]
    res["model"] = _model("smart")
    return res


# ── 추천 포트폴리오 점검 ─────────────────────────────────────────────────
# 종목 선정·비중은 규칙이 한다. AI는 최종 후보의 뉴스·공시 제목을 읽고
#   (1) 치명 이슈가 있으면 '제외' 의견 + 근거 제목 인용  (2) 편입 사유·주의점 한 줄
# 만 낸다. 근거 제목이 실제 수집된 제목과 일치하지 않으면 제외 의견은 무효(주의로 강등).

_PF_CACHE_FILE = _CACHE_FILE.parent / "llm_portfolio.json"
_pf_cache: dict | None = None

_PF_SYS = (
    "너는 펀드의 리스크 점검 담당자다. 종목 선정은 이미 끝났고, 너는 뉴스·공시 제목을 읽어 "
    "치명적 문제가 있는 종목만 걸러낸다. 주어진 자료만 근거로 쓰고, 자료에 없는 사실·숫자를 만들지 않는다. "
    "확실하지 않으면 제외하지 않는다. 한국어로 쉽게 쓴다. JSON만 출력한다."
)
_PF_SCHEMA = {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
    "code": {"type": "STRING"},
    "verdict": {"type": "STRING", "enum": ["ok", "caution", "exclude"]},
    "risk": {"type": "STRING"},
    "evidence": {"type": "STRING"},
    "why": {"type": "STRING"},
    "watch": {"type": "STRING"},
}, "required": ["code", "verdict", "risk", "evidence", "why", "watch"]}}


def _pf_load() -> dict:
    global _pf_cache
    if _pf_cache is None:
        try:
            _pf_cache = json.loads(_PF_CACHE_FILE.read_text(encoding="utf-8"))
        except Exception:
            _pf_cache = {}
    return _pf_cache


def _pf_save() -> None:
    try:
        c = _pf_load()
        if len(c) > 1500:
            for k in list(c)[: len(c) - 1000]:
                c.pop(k, None)
        _PF_CACHE_FILE.parent.mkdir(exist_ok=True)
        _PF_CACHE_FILE.write_text(json.dumps(c, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def _norm_title(t: str) -> str:
    return re.sub(r"[\s\W_]+", "", str(t)).lower()


def _evidence_ok(evidence: str, headlines: list[str]) -> bool:
    """AI가 인용한 근거 제목이 실제 수집된 제목에 있는지 (공백·기호 무시, 부분 일치 허용)."""
    e = _norm_title(evidence)
    if len(e) < 6:
        return False
    return any(e in _norm_title(h) or (len(_norm_title(h)) >= 8 and _norm_title(h) in e)
               for h in headlines)


def portfolio_review(stocks: list[dict], day: str = "") -> dict[str, dict] | None:
    """추천 후보 점검.
    stocks: [{"code", "name", "facts": [str], "headlines": [str]}]
    반환  : {code: {"verdict": ok|caution|exclude, "risk", "evidence", "why", "watch"}}
            (당일·제목 묶음 단위 캐시 — 같은 날 다시 돌려도 결과가 같다). AI 불가 시 None."""
    if not stocks or not _cred("GEMINI_API_KEY"):
        return None
    cache = _pf_load()
    keys = {s["code"]: hashlib.md5(
        (f"{day}|{s['code']}|" + "|".join(s.get("headlines") or [])).encode("utf-8")).hexdigest()
        for s in stocks}
    out: dict[str, dict] = {}
    todo = []
    for s in stocks:
        hit = cache.get(keys[s["code"]])
        if isinstance(hit, dict):
            out[s["code"]] = hit
        else:
            todo.append(s)
    if todo:
        if not available():
            return out or None
        blocks = []
        for s in todo:
            hl = s.get("headlines") or []
            blocks.append(
                f"### {s['name']} (code: {s['code']})\n"
                + "\n".join(f"· {f}" for f in s.get("facts") or [])
                + "\n[최근 뉴스·공시 제목]\n"
                + ("\n".join(f"- {h}" for h in hl[:18]) if hl else "- (수집된 제목 없음)")
            )
        prompt = (
            "아래는 규칙 기반 랭킹으로 뽑힌 추천 포트폴리오 후보다. 종목마다 평가하라.\n\n"
            "[verdict 기준]\n"
            "- exclude: 제목에 다음과 같은 '확정된 치명 이슈'가 명시된 경우에만 — 횡령·배임, 분식회계, "
            "감사의견 거절·한정, 거래정지, 관리종목·상장폐지 사유, 대규모 유상증자·전환사채 발행, "
            "감자, 부도·회생절차, 대형 제재·소송 패소 확정, 주력 사업 중단.\n"
            "- caution: 실적 부진·목표가 하향·소송 제기·수급 악화·규제 우려 등 악재가 있으나 치명적이지 않은 경우.\n"
            "- ok: 특별한 악재가 보이지 않는 경우.\n"
            "주가 급락·차익실현·단순 우려·루머·다른 회사 이야기만으로는 exclude 하지 않는다. "
            "제목이 없으면 ok.\n\n"
            "[각 항목]\n"
            "- evidence: exclude·caution의 근거가 된 제목 하나를 위 목록에서 '글자 그대로' 복사. ok면 빈 문자열.\n"
            "- risk: 그 이슈가 무엇인지 한 문장. ok면 빈 문자열.\n"
            "- why: 이 종목이 지금 포트폴리오에 들어온 이유를 자료(순위·점수·제목)만으로 한 문장.\n"
            "- watch: 보유한다면 앞으로 지켜볼 것 한 문장.\n"
            "숫자는 자료에 있는 것만 그대로 쓰고, 없으면 말로 표현하라. 모든 종목에 대해 code를 그대로 넣어 답하라.\n\n"
            + "\n\n".join(blocks)
        )
        res = _call(prompt, _PF_SYS, _PF_SCHEMA, kind="smart", timeout=120)
        if isinstance(res, list):
            by_code = {s["code"]: s for s in todo}
            for row in res:
                try:
                    code = str(row["code"]).strip()
                    s = by_code[code]
                    v = str(row.get("verdict", "ok"))
                    if v not in ("ok", "caution", "exclude"):
                        v = "ok"
                    ev = str(row.get("evidence", "")).strip()
                    verified = _evidence_ok(ev, s.get("headlines") or [])
                    if v == "exclude" and not verified:
                        v = "caution"            # 근거 제목이 실제로 없으면 빼지 않는다
                    src = "\n".join((s.get("facts") or []) + (s.get("headlines") or []))
                    txt = " ".join(str(row.get(k, "")) for k in ("risk", "why", "watch"))
                    item = {
                        "verdict": v,
                        "risk": str(row.get("risk", ""))[:160],
                        "evidence": ev[:160] if verified else "",
                        "why": str(row.get("why", ""))[:160],
                        "watch": str(row.get("watch", ""))[:160],
                        "unverified": sorted(_nums(txt) - _nums(src)
                                             - _nums(f"{s['name']} {code}"))[:5],
                    }
                except Exception:
                    continue
                out[code] = item
                cache[keys[code]] = item
            _pf_save()
    return out or None


_PFSUM_SCHEMA = {"type": "OBJECT", "properties": {
    "summary": {"type": "STRING"},
    "common_risk": {"type": "STRING"},
}, "required": ["summary", "common_risk"]}


def portfolio_summary(lines: list[str], context: list[str], day: str = "") -> dict | None:
    """포트폴리오 총평. lines: 종목별 한 줄(이름·비중·점검 결과), context: 레짐 등 시스템 사실."""
    if not lines or not _cred("GEMINI_API_KEY"):
        return None
    cache = _pf_load()
    key = "sum|" + hashlib.md5((day + "|" + "|".join(lines + context)).encode("utf-8")).hexdigest()
    if isinstance(cache.get(key), dict):
        return cache[key]
    if not available():
        return None
    prompt = (
        "아래는 오늘 구성된 추천 포트폴리오다.\n\n[시스템 사실]\n" + "\n".join(f"· {c}" for c in context)
        + "\n\n[편입 종목]\n" + "\n".join(f"- {x}" for x in lines)
        + "\n\n[작성]\n"
        "- summary: 이 포트폴리오의 성격(어떤 업종·성향에 기울어 있는지)과 지금 시장 상황에서의 의미를 3문장 이내로.\n"
        "- common_risk: 여러 종목이 함께 흔들릴 수 있는 공통 위험 한 문장. 없으면 '뚜렷한 공통 위험 없음'.\n"
        "자료에 없는 숫자·전망은 쓰지 않는다. 매수·매도를 권하지 않는다."
    )
    res = _call(prompt, _PF_SYS, _PFSUM_SCHEMA, kind="fast", timeout=60)
    if not isinstance(res, dict):
        return None
    src = "\n".join(lines + context)
    out = {"summary": str(res.get("summary", ""))[:500],
           "common_risk": str(res.get("common_risk", ""))[:200]}
    out["unverified"] = sorted(_nums(out["summary"] + out["common_risk"]) - _nums(src))[:5]
    cache[key] = out
    _pf_save()
    return out
