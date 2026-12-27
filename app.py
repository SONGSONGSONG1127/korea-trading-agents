# -*- coding: utf-8 -*-
"""
한국 주식 멀티 에이전트 분석 (TradingAgents 스타일) v4
- 🔍 종목 분석: 종목코드 입력 → 4-에이전트 파이프라인 상세 분석
- 🏆 오늘의 후보 종목: 전 시장 2단계 스크리닝 → 합산 점수 랭킹 → 클릭 시 상세로 이동

실행:  streamlit run app.py
"""
import re

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from plotly.subplots import make_subplots

from agents import (backdata_agent, backtest, broker_sync, chart_tutor, community, decision_log, discount_agent,
                    etf_alloc,
                    fund_agent,
                    fundamental_agent, live_fund, market_brief, news_agent, portfolio_agent,
                    recommend_agent, regime, risk_flags, scoring, screener, stock_search, strategy_agent,
                    technical_agent, track_record, us_data, us_fundamental, us_screener)

st.set_page_config(
    page_title="K-TradingAgents | 한국 주식 멀티 에이전트 분석",
    page_icon="📈",
    layout="wide",
    initial_sidebar_state="expanded",
)

st.markdown(
    """
    <style>
    .agent-card {
        border: 1px solid rgba(128,128,128,0.25);
        border-radius: 12px;
        padding: 1rem 1.2rem;
        margin-bottom: 0.8rem;
        background: rgba(128,128,128,0.05);
    }
    .agent-title { font-weight: 700; font-size: 1.05rem; margin-bottom: 0.4rem; }
    .opinion-buy  { color: #d32f2f; font-weight: 800; font-size: 1.6rem; }
    .opinion-hold { color: #f9a825; font-weight: 800; font-size: 1.6rem; }
    .opinion-sell { color: #1565c0; font-weight: 800; font-size: 1.6rem; }
    .rank-row { border-bottom: 1px solid rgba(128,128,128,0.15); padding: 0.35rem 0; }
    .fund-row { display: flex; gap: 1rem; flex-wrap: wrap; font-size: 0.9rem; }
    .fund-chip {
        background: rgba(128,128,128,0.1);
        border-radius: 8px;
        padding: 0.2rem 0.6rem;
    }
    .disclaimer {
        font-size: 0.8rem; color: gray;
        border-top: 1px solid rgba(128,128,128,0.3);
        padding-top: 0.6rem; margin-top: 1.2rem;
    }
    </style>
    """,
    unsafe_allow_html=True,
)

UP_COLOR = "#d32f2f"
DOWN_COLOR = "#1565c0"

# ── 접속 코드 게이트 (secrets에 APP_PASSCODE 있을 때만 활성) ─────────────
_APP_PASS = ""
try:
    _APP_PASS = str(st.secrets.get("APP_PASSCODE", ""))
except Exception:
    pass
if _APP_PASS:
    if not st.session_state.get("authed"):
        st.title("🔒 TradingAgents")
        _pw = st.text_input("접속 코드", type="password", key="gate_pw")
        if _pw:
            if _pw == _APP_PASS:
                st.session_state["authed"] = True
                st.rerun()
            else:
                st.error("접속 코드가 올바르지 않습니다.")
        st.stop()

MODE_DETAIL    = "🔍 종목 분석"
MODE_SCREEN    = "🏆 오늘의 후보 종목"
MODE_PORTFOLIO = "💼 포트폴리오"
MODE_BACKDATA  = "📅 백데이터 검증"
MODE_FUND      = "🏦 펀드 시뮬레이션"
MODE_DISCOUNT  = "💎 할인찬스"
MODE_GURU      = "🎩 귀재의 추천"
MODE_TRACK     = "📜 트랙레코드"
MODE_REAL      = "🏢 실전투자"

ss = st.session_state


@st.cache_resource
def _global_store() -> dict:
    """앱 프로세스 수준의 결과 보관소.

    브라우저 뒤로가기·새로고침으로 Streamlit 세션이 끊겨도, 앱 프로세스가 살아 있는 동안
    마지막 스크리닝/시뮬레이션 결과를 여기서 복원한다. (앱 재시작 시엔 초기화)
    """
    return {}


_PERSIST_KEYS = ("results", "screener", "bd_result", "fund_result", "dc_result",
                 "last_analyzed", "us_screener", "market", "us_results", "us_last",
                 "guru_picks")

ss.setdefault("results", {})
ss.setdefault("last_analyzed", None)
ss.setdefault("screener", None)
ss.setdefault("bt_open", None)      # 현재 열린 백테스트 종목코드
ss.setdefault("bt_cache", {})       # {code: run_multiperiod_for_code 결과}
ss.setdefault("pf_quick_add", None) # 포트폴리오 빠른 추가 대상 코드
ss.setdefault("bd_result", None)    # 백데이터 검증 결과 캐시
ss.setdefault("fund_result", None)  # 펀드 시뮬레이션 결과 캐시
ss.setdefault("fund_logs", None)    # 펀드 로그 조회 캐시
ss.setdefault("dc_result", None)    # 할인찬스 결과 캐시
ss.setdefault("us_screener", None)  # 미국 스크리너 결과 캐시
ss.setdefault("guru_picks", {})     # 귀재 추천 캐시 {market: 결과}
ss.setdefault("us_results", {})     # 미국 종목분석 캐시 {ticker: {...}}
ss.setdefault("us_last", None)      # 마지막 분석 티커
ss.setdefault("market", "KR")       # "KR" | "US"
if "code_input" not in ss:
    ss.code_input = "005930"
if "mode" not in ss:
    ss.mode = MODE_DETAIL

# ── 세션 복원/보관: 재접속해도 마지막 결과 유지 ─────────────────────────
_store = _global_store()
for _k in _PERSIST_KEYS:
    if not ss.get(_k) and _store.get(_k):
        ss[_k] = _store[_k]          # 새 세션 → 이전 결과 복원
for _k in _PERSIST_KEYS:
    if ss.get(_k):
        _store[_k] = ss[_k]          # 현재 결과를 보관소에 동기화
_store["results"] = ss.results       # dict는 참조 공유 → 이후 분석 결과 자동 반영
_store["us_results"] = ss.us_results


def goto_detail(code: str) -> None:
    if ss.get("mode") != MODE_DETAIL:
        ss["nav_from"] = ss.get("mode")   # 돌아가기용: 출발한 모드 기억
    ss["_nav_jump"] = True
    ss["mode"] = MODE_DETAIL
    ss["code_input"] = code
    ss["pending"] = code
    ss["kr_candidates"] = None


def nav_go_back() -> None:
    """점프해 온 모드로 복귀."""
    target = ss.pop("nav_from", None)
    if target:
        ss["_nav_jump"] = True
        ss["mode"] = target


def goto_us_detail(ticker: str) -> None:
    if ss.get("mode") != MODE_DETAIL:
        ss["nav_from"] = ss.get("mode")
    ss["_nav_jump"] = True
    ss["mode"] = MODE_DETAIL
    ss["us_code_input"] = ticker
    ss["us_pending"] = ticker
    ss["us_candidates"] = None


def _set_market(m: str) -> None:
    ss["market"] = m


# ── 사이드바 ────────────────────────────────────────────────────────────
with st.sidebar:
    _mk1, _mk2 = st.columns(2)
    _mk1.button("🇰🇷 K-Trading", use_container_width=True,
                type="primary" if ss.market == "KR" else "secondary",
                on_click=_set_market, args=("KR",))
    _mk2.button("🇺🇸 USA-Trading", use_container_width=True,
                type="primary" if ss.market == "US" else "secondary",
                on_click=_set_market, args=("US",))
    if ss.market == "KR":
        st.title("📈 K-TradingAgents")
        st.caption("멀티 에이전트 한국 주식 분석 v4")
    else:
        st.title("🇺🇸 USA-TradingAgents")
        st.caption("멀티 에이전트 미국 주식 분석 (S&P500) v1")

    mode = st.radio("모드", [MODE_DETAIL, MODE_SCREEN, MODE_PORTFOLIO, MODE_REAL, MODE_BACKDATA,
                            MODE_FUND, MODE_DISCOUNT, MODE_GURU, MODE_TRACK], key="mode")
    st.caption("💡 투자금만 넣으면 종목·수량 자동 구성 → 💼 포트폴리오 → ✨ 추천 만들기")
    # 수동 모드 전환 시 '돌아가기' 목적지 무효화 (버튼 점프 직후 rerun은 예외)
    if ss.pop("_nav_jump", False):
        pass
    elif mode != ss.get("_last_mode") and ss.get("nav_from"):
        ss["nav_from"] = None
    ss["_last_mode"] = mode
    st.divider()

    if mode == MODE_DETAIL:
        scan_btn = False
        if ss.market == "US":
            run_btn = False
            us_code_in = st.text_input("티커 / 종목명", key="us_code_input",
                                       placeholder="예: AAPL 또는 팔란티어",
                                       help="티커(AAPL) 또는 한글·영문 이름(팔란티어, 엔비디아)으로 검색.")
            us_run_btn = st.button("🚀 분석 실행", type="primary", use_container_width=True)
            st.markdown(
                "**자주 찾는 종목**\n\n"
                "- Apple `AAPL`\n"
                "- NVIDIA `NVDA`\n"
                "- Microsoft `MSFT`\n"
                "- Tesla `TSLA`\n"
                "- Alphabet `GOOGL`"
            )
        else:
            code_in = st.text_input("종목코드 / 종목명", key="code_input",
                                    help="코드(005930) 또는 이름(삼성전자)으로 검색. "
                                         "부분 입력(삼성전)도 가능 — 후보 목록에서 선택.")
            run_btn = st.button("🚀 에이전트 분석 실행", type="primary", use_container_width=True)
            st.markdown(
                "**자주 찾는 종목**\n\n"
                "- 삼성전자 `005930`\n"
                "- SK하이닉스 `000660`\n"
                "- 현대차 `005380`\n"
                "- NAVER `035420`\n"
                "- 카카오 `035720`"
            )
    elif mode == MODE_SCREEN:
        run_btn = False
        if ss.market == "US":
            scan_btn = False
            us_liq = st.slider("거래대금($) 상위 필터 수", 50, 500, 200, 10, key="us_liq")
            us_top = st.slider("기술점수 상위 표시 수", 10, 50, 20, 5, key="us_top")
            us_scan_btn = st.button("📡 S&P500 스캔", type="primary", use_container_width=True)
            st.caption("S&P500 전 종목을 일괄 다운로드(yfinance) 후 기술점수 랭킹. 스크래핑 없음, 약 30~60초.")
        else:
            n_liq = st.slider("1단계: 거래대금 상위 종목 수", 50, 300, 200, 10,
                              help="네이버 시총 상위 목록에서 거래대금 순으로 자르는 1차 유동성 필터")
            n_full = st.slider("2단계: 풀 분석 종목 수", 3, 30, 10,
                               help="1단계 기술 점수 상위 종목만 뉴스+펀더멘탈 포함 풀 분석")
            scan_btn = st.button("📡 오늘의 후보 스캔", type="primary", use_container_width=True)
            st.caption(
                "1단계는 종목당 요청 1번(차트 API)이라 가볍고, "
                "뉴스·펀더멘탈 크롤링이 필요한 풀 분석은 상위 종목에만 실행됩니다. LLM 토큰은 쓰지 않습니다."
            )
    elif mode == MODE_PORTFOLIO:
        scan_btn = False
        run_btn   = False
        st.caption("Google Sheets에 저장된 매수 포지션을 관리합니다.")
        st.caption("손절선 = 매수가 − 1.5×ATR  |  목표가 = 매수가 + 2.0×ATR")
    elif mode == MODE_GURU:
        scan_btn = False
        run_btn  = False
        st.caption(
            "6인 투자 대가의 철학을 **스크리닝 조건식**으로 옮겨, 거래대금 상위 유니버스에서 "
            "각자 스타일의 종목을 3개씩 뽑습니다. 조건은 카드에 전부 공개됩니다."
        )
        guru_btn = st.button("🎩 귀재 스캔 실행", type="primary", use_container_width=True)
        st.caption("약 1~2분 (국장은 버핏 가치 필터용 재무 조회 포함)")
    elif mode == MODE_BACKDATA:
        from datetime import date, timedelta
        scan_btn = False
        run_btn  = False
        st.markdown("**과거 날짜 설정**")
        bd_date = st.date_input(
            "시뮬레이션 날짜",
            value=date.today() - timedelta(days=365),
            min_value=date.today() - timedelta(days=950),
            max_value=date.today() - timedelta(days=10),
            key="bd_date",
            help="이 날짜 기준으로 스크리너를 돌렸다면 어떤 종목이 나왔을지 시뮬레이션합니다. "
                 "1년 수익률을 보려면 최소 1년 이전 날짜를 선택하세요.",
        )
        bd_universe = st.slider("탐색 종목 수 (거래대금 상위)", 30, 500, 150, 10,
                                key="bd_universe",
                                help="코스피+코스닥 거래대금 상위 N종목 탐색. 클수록 정확하지만 느림.")
        bd_top = st.slider("최종 상위 종목 수", 5, 30, 10, 1,
                           key="bd_top",
                           help="기술점수 상위 K종목의 이후 수익률을 표시")
        bd_dart = st.checkbox(
            "펀더멘탈 포함 (DART)",
            value=False,
            key="bd_dart",
            help=f"상위 종목에 DART 사업보고서 기반 F-Score·ROE·부채비율 추가. "
                 f"종목당 API 호출이 추가되어 느려집니다.",
        )
        bd_btn = st.button("📅 백데이터 시뮬레이션 실행", type="primary", use_container_width=True)
        st.caption(
            "1년 수익률은 최소 1년 이전 날짜 선택 시 표시됩니다. "
            "⚠️ 생존 편향: 현재 상장 종목 기준."
        )
    elif mode == MODE_FUND:
        from datetime import date, timedelta
        scan_btn = False
        run_btn  = False
        st.markdown("**펀드 설정**")
        _period_opts = {
            "3주": 21, "1달": 30, "2달": 61, "3달": 91, "6달": 182,
            "9달": 274, "1년": 365, "1.5년": 548, "2년": 700,
        }
        fd_period = st.select_slider(
            "운용 기간 (설정일 → 오늘)",
            options=list(_period_opts), value="1년", key="fd_period",
            help="이 기간만큼 과거에 펀드를 설정했다면 오늘까지 어떻게 운용됐을지 시뮬레이션합니다. "
                 "3주~1달 단기 검증은 리밸런싱 주기를 1주로 두세요.",
        )
        fd_start = date.today() - timedelta(days=_period_opts[fd_period])

        fd_custom = st.text_input(
            "특정 설정일 직접 입력 (선택)", value="", key="fd_custom",
            placeholder="예: 2026-02-25",
            help="YYYY-MM-DD 형식. 입력하면 위 기간 선택보다 우선합니다.",
        )
        if fd_custom.strip():
            _lo = date.today() - timedelta(days=700)
            _hi = date.today() - timedelta(days=15)
            try:
                _d = pd.to_datetime(fd_custom.strip()).date()
                if _lo <= _d <= _hi:
                    fd_start = _d
                else:
                    st.warning(f"설정일은 {_lo} ~ {_hi} 범위여야 합니다. 기간 선택값을 사용합니다.")
            except (ValueError, TypeError):
                st.warning("날짜 형식이 올바르지 않습니다 (예: 2026-02-25). 기간 선택값을 사용합니다.")
        st.caption(f"📅 설정일: **{fd_start}** → 오늘")
        fd_universe = st.slider("탐색 종목 수 (거래대금 상위)", 50, 300, 100, 10, key="fd_universe",
                                help="리밸런싱 시점마다 그 시점의 20일 평균 거래대금 상위 N종목을 "
                                     "다시 탐색해 유니버스를 재구성합니다.")
        fd_top = st.slider("편입 종목 수", 3, 20, 10, 1, key="fd_top",
                           help="진단 결과 5종목 집중은 개별 종목 노이즈가 커서 10~20종목 분산이 더 안정적입니다.")
        fd_rebal = st.selectbox("리밸런싱 주기", list(fund_agent.REBALANCE_OPTIONS), index=2, key="fd_rebal",
                                help="보유 종목은 점수 랭크가 편입수×3 밖으로 밀릴 때만 교체(버퍼 규칙)되어 "
                                     "회전율과 거래비용을 억제합니다.")
        fd_weight = st.selectbox(
            "비중 방식", list(fund_agent.WEIGHT_LABELS.values()), index=3, key="fd_weight",
            help="균등: 1/N (DeMiguel 2009) · 역변동성: 리스크 패리티 · 점수비례: 공격형 · "
                 "리스크균등(1% 룰): 손절 시 종목당 손실 = 자본의 1%가 되게 사이징, 잔여는 현금 (트레이더 표준) · "
                 "확신도: 점수÷변동성 (퀀트 정보비율 가중, 상한 20%)",
        )
        fd_voltgt = st.checkbox(
            "변동성 타겟팅 (연 15%)", value=False, key="fd_voltgt",
            help="Moreira & Muir (2017): KOSPI 20일 변동성이 목표를 넘으면 주식 비중을 줄이고 현금 보유. 하락장 방어용.",
        )
        fd_stop = st.checkbox(
            "손절 서킷브레이커 (−2.5×ATR)", value=False, key="fd_stop",
            help="리밸런싱일 사이에도 매일 점검해, 종목이 편입가 − 2.5×ATR을 하회하면 즉시 현금화. "
                 "추세 하락장 방어용이지만 V자 반등 장세에선 휩쏘 비용이 발생할 수 있습니다 (Kaminski & Lo 2014).",
        )
        fd_btn = st.button("🏦 펀드 시뮬레이션 실행", type="primary", use_container_width=True)
        st.caption(
            "거래비용 편도 0.3% 반영 (수수료+세금+슬리피지) · 기준가 1,000원 시작 · "
            "⚠️ 생존 편향: 현재 상장 종목 기준."
        )
    elif mode == MODE_DISCOUNT:
        scan_btn = False
        run_btn  = False
        st.markdown("**할인 탐색 설정**")
        dc_per_max = st.slider("1차 저PER 컷 (배)", 8, 25, 15, 1, key="dc_per_max",
                               help="시총 상위 목록의 PER이 이 값 이하(흑자)인 종목만 정밀 분석 후보로.")
        dc_scan = st.slider("정밀 분석 종목 수", 20, 60, 40, 5, key="dc_scan",
                            help="후보 중 PER 낮은 순으로 이 수만큼 재무·차트 정밀 분석. 종목당 요청 ~4번이라 느립니다.")
        dc_top = st.slider("최종 표시 수", 10, 30, 20, 5, key="dc_top")
        dc_btn = st.button("💎 할인찬스 탐색", type="primary", use_container_width=True)
        st.caption(
            "저PER × 재무건전성(F-Score) × 안전마진(52주 할인+바닥 안정화) 조합. "
            "근거: Piotroski(2000), Fama-French(1992). 소요 1~2분."
        )
    elif mode == MODE_REAL:
        scan_btn = False
        run_btn  = False
        st.caption("실제 계좌 운용 — 설계·판단·집행·감시를 한 곳에서. 모의 계좌와는 별개입니다.")
    else:  # MODE_TRACK
        scan_btn = False
        run_btn  = False
        st.caption(
            "매일 아침 브리핑이 자동 기록한 top5 종목들이 이후 실제로 어떻게 갔는지 채점합니다. "
            "표본이 쌓일수록 '이 스크리너를 믿을 근거'가 데이터로 완성됩니다."
        )
        tr_btn = st.button("📜 성과 채점 실행", type="primary", use_container_width=True)


# ── 파이프라인 실행 ─────────────────────────────────────────────────────
def analyze(code: str):
    with st.status("에이전트 파이프라인 실행 중...", expanded=True) as status:
        st.write("🗞️ **Agent 1** — 네이버 증권 뉴스/공시 수집 중...")
        news = news_agent.run(code)
        st.write(f"→ {news.stock_name}({news.code}) 기사/공시 {news.raw_count}건 → {len(news.items)}개 사건")

        st.write("📊 **Agent 2** — 시세 수집, 4축(추세/모멘텀/거래량/위치) 분석 중...")
        tech = technical_agent.run(code)
        st.write("→ " + (tech.error or tech.summary))

        st.write("📋 **Agent 3** — 재무제표·펀더멘탈 분석 중...")
        try:
            fund = fundamental_agent.run(code, stock_name=news.stock_name)
            st.write("→ " + (fund.error or fund.summary))
        except Exception as e:
            fund = None
            st.write(f"→ 펀더멘탈 수집 실패 (기술 점수만 사용): {e}")

        st.write("🧠 **Agent 4** — 종합 판단 및 매매 가격 산출 중...")
        strat = strategy_agent.run(news, tech, fund)

        st.write("💬 커뮤니티 관심 지표 수집 중... (참고용)")
        try:
            comm = community.get(code)
        except Exception:
            comm = None
        status.update(label="분석 완료 ✅", state="complete", expanded=False)
    return news, tech, fund, strat, comm


# ── 상세 분석 렌더링 ────────────────────────────────────────────────────
def score_color(score: int) -> str:
    if score >= 75:
        return UP_COLOR
    if score >= 60:
        return "#ef6c00"
    if score >= 40:
        return "#f9a825"
    if score >= 25:
        return "gray"
    return DOWN_COLOR


@st.cache_data(ttl=60, show_spinner=False)
def _fund_configs() -> list[dict]:
    """_펀드설정 시트 (1분 캐시 — 화면을 다시 그릴 때마다 시트를 읽지 않도록)."""
    return live_fund.load_configs()


@st.cache_data(ttl=120, show_spinner=False)
def _decisions(account: str) -> list[dict]:
    return decision_log.load(account)


def render_regime_banner(market: str) -> None:
    """시장 레짐 배너 (B2) — 하루 1회 계산 후 세션 캐시."""
    ss.setdefault("regime_cache", {})
    r = ss.regime_cache.get(market)
    _today = str(pd.Timestamp.now().date())
    if not r or r.get("asof") != _today:
        try:
            r = regime.analyze(market)
            ss.regime_cache[market] = r
        except Exception:
            return
    _ic = {"순풍": "🟢", "중립": "🟡", "역풍": "🔴"}.get(r["trend"], "⚪")
    st.info(f"{_ic} **시장 레짐** — {regime.summary_line(r)}\n\n🧭 {r['advice']}")


def render_market_brief(market: str) -> None:
    """메인 시황 카드 — 지수 등락 + 주요뉴스 헤드라인 + 이슈 키워드 (30분 캐시)."""
    ss.setdefault("mkt_brief", {})
    _now = pd.Timestamp.now()
    cached = ss.mkt_brief.get(market)
    if cached and (_now - cached[0]).total_seconds() < 1800:
        b = cached[1]
    else:
        try:
            b = market_brief.build(market, n_news=6)
            ss.mkt_brief[market] = (_now, b)
        except Exception:
            return
    if not b["indices"] and not b["articles"]:
        return
    _worst = min((i["chg_pct"] for i in b["indices"]), default=0.0)
    with st.expander(f"📰 오늘의 시황 — {b['asof']} 기준", expanded=_worst <= -1.0):
        if b["indices"]:
            cols = st.columns(max(len(b["indices"]), 2))
            for c, i in zip(cols, b["indices"]):
                c.metric(i["name"], f"{i['close']:,.2f}", f"{i['chg_pct']:+.2f}%")
        if b["keywords"]:
            st.markdown("🏷️ **이슈 키워드**: " + " · ".join(f"`{k}`" for k in b["keywords"]))
        if b["articles"]:
            st.caption(f"💬 {b['articles'][0]['lead'][:200]}")
            for a in b["articles"][:5]:
                _meta = " · ".join(x for x in (a["press"], a["time"]) if x)
                st.markdown(f"- [{a['title']}]({a['url']}) <span style='color:gray; font-size:0.8rem'>{_meta}</span>",
                            unsafe_allow_html=True)


def render_fortune() -> None:
    """🔮 오늘의 운세 카드 (SAJU_* secrets 설정 시에만, 하루 단위 캐시)."""
    _today = str(pd.Timestamp.now().date())
    cached = ss.get("fortune_cache")
    if cached and cached[0] == _today:
        f = cached[1]
    else:
        try:
            from agents import fortune
            f = fortune.today()
            ss.fortune_cache = (_today, f)
        except Exception:
            return
    if not f:
        return
    with st.expander(f"🔮 오늘의 운세 — {f['name']}님 · {f['date']}"):
        fc1, fc2, fc3 = st.columns(3)
        fc1.metric("총운", f"{f['total']}점")
        fc2.metric("재물운", f"{f['wealth']}점")
        fc3.metric("투자운", f"{f['invest']}점")
        st.markdown(f"**{f['relation_title']}**")
        st.markdown(f"{f['summary']}")
        st.info(f"💰 {f['invest_advice']}")
        if f["bonus_txt"]:
            st.markdown(f"✨ {f['bonus_txt']}")
        st.caption(
            f"🍀 {f['lucky']}  \n"
            f"내 사주: {f['saju']} ({f['zodiac']} · {f['me']}) · 오늘은 {f['today_ganji']} · "
            f"만세력 기반 오행 상생상극 — 재미로 보세요 😄"
        )


def render_share(key: str, title: str, caption: str,
                 sections: list, fig, meta: dict | None = None) -> None:
    """공유 블록 — 텔레그램 전송(차트 사진+PDF) / PDF 다운로드."""
    with st.expander("📤 공유 — 텔레그램 전송 · PDF 저장"):
        st.caption("텔레그램으로 받은 메시지·PDF를 전달(Forward)하면 그대로 공유됩니다.")

        def _make(need_pdf: bool):
            from agents import report
            png = report.fig_png(fig)
            _sub = f"{pd.Timestamp.now().strftime('%Y-%m-%d %H:%M')} 기준 · TradingAgents 멀티 에이전트 자동 분석"
            pdf = report.build_pdf(title, _sub, sections, png,
                                   meta=meta) if need_pdf else None
            return png, pdf

        c1, c2 = st.columns(2)
        if c1.button("📨 텔레그램으로 보내기", key=f"sh_tg_{key}", use_container_width=True):
            with st.spinner("차트 렌더링·전송 중... (10~20초)"):
                try:
                    from agents import report
                    png, pdf = _make(need_pdf=True)
                    ok_p, ok_d = report.send_report(caption, png, pdf, f"{title}.pdf")
                    if ok_p or ok_d:
                        st.success(f"✅ 전송 완료 (차트 {'○' if ok_p else '×'} · PDF {'○' if ok_d else '×'})")
                    else:
                        st.error("전송 실패 — 텔레그램 토큰/챗ID 설정을 확인해 주세요.")
                except Exception as e:
                    st.error(f"전송 실패: {e}")
        if c2.button("📄 PDF 만들기", key=f"sh_mk_{key}", use_container_width=True):
            with st.spinner("PDF 생성 중..."):
                try:
                    _, pdf = _make(need_pdf=True)
                    ss[f"sh_pdf_{key}"] = pdf
                except Exception as e:
                    st.error(f"PDF 생성 실패: {e}")
        if ss.get(f"sh_pdf_{key}"):
            st.download_button("⬇️ PDF 다운로드", data=ss[f"sh_pdf_{key}"],
                               file_name=f"{title}.pdf", mime="application/pdf",
                               key=f"sh_dl_{key}", use_container_width=True)


def render_chart_tutor(df_enriched, unit: str = "원") -> None:
    """차트 아래에 붙는 해석 + 공부 콘텐츠 (국장·미장 공통)."""
    try:
        items = chart_tutor.interpret(df_enriched, unit=unit)
    except Exception:
        return
    with st.expander("🧭 지금 차트 읽기 — 해석과 공부 포인트", expanded=True):
        for it in items:
            st.markdown(f"**{it['title']}** · {it['state']}")
            st.markdown(it["read"])
            st.caption(f"💡 {it['tip']}")
    with st.expander("📚 차트 공부방 — 지표 기초부터 함정까지"):
        for _t, _body in chart_tutor.LESSONS:
            st.markdown(f"**{_t}**")
            st.caption(_body)


def _fund_grade_color(grade: str) -> str:
    return {
        "매우 우량": UP_COLOR,
        "우량": "#ef6c00",
        "보통": "#f9a825",
        "취약": "gray",
        "위험": DOWN_COLOR,
        "미확인": "gray",
    }.get(grade, "gray")


def render_fundamental(fund) -> None:
    """펀더멘탈 섹션 렌더링."""
    if fund is None or fund.error:
        msg = fund.error if fund else "펀더멘탈 데이터 없음"
        st.warning(f"📋 펀더멘탈 데이터를 가져오지 못했습니다: {msg}")
        return

    color = _fund_grade_color(fund.fund_grade)
    dart_badge = " 🔗 DART" if getattr(fund, "dart_available", False) else ""

    # 데이터 품질 레이블
    dq_map = {
        "완전(DART)": "✅ 완전 (DART 재무제표)",
        "완전":        "✅ 완전",
        "부분":        "⚠️ 부분",
        "기본":        "⚠️ 기본 지표만",
    }
    dq_label = dq_map.get(getattr(fund, "data_quality", ""), "")

    # 점수 카드
    st.markdown(
        f'<div class="agent-card">'
        f'<div class="agent-title">📋 펀더멘탈 분석 (밸류 · 품질 · 성장){dart_badge}</div>'
        f'<div style="font-size:2rem; font-weight:800; color:{color}; line-height:1.1;">'
        f'{fund.fund_score}<span style="font-size:1rem; color:gray;"> / 100 · {fund.fund_grade}</span></div>'
        f'<div style="font-size:0.85rem; margin-top:0.3rem;">'
        f'밸류에이션 <b>{fund.valuation_score}</b>/50 &nbsp;·&nbsp; '
        f'품질(ROE·F-Score) <b>{fund.quality_score}</b>/30 &nbsp;·&nbsp; '
        f'성장·수익 <b>{fund.income_score}</b>/20</div>'
        f'<div style="font-size:0.8rem; margin-top:0.3rem; color:gray;">데이터 {dq_label}</div>'
        f'</div>',
        unsafe_allow_html=True,
    )

    # ── 이익 방향·전망 (분기 추세 + 컨센서스 + 배당 추세) ────────────────
    _ol = getattr(fund, "outlook", None)
    if _ol:
        from agents import outlook as _outlook
        _adj = getattr(fund, "direction_adj", 0) + getattr(fund, "holder_adj", 0)
        _dang = [f for f in _ol.get("flags", []) if f[0] == "danger"]
        _warn = [f for f in _ol.get("flags", []) if f[0] == "warn"]
        _good = [f for f in _ol.get("flags", []) if f[0] == "good"]
        if _dang:
            st.error("🚨 **이익이 꺾이는 중** — " + " · ".join(f"**{t}**: {d}" for _, t, d in _dang))
        if _warn:
            st.warning("⚠️ " + " · ".join(f"**{t}**: {d}" for _, t, d in _warn))
        if _good:
            st.success("✅ " + " · ".join(f"**{t}**: {d}" for _, t, d in _good))
        _bits = [f"이익 방향 **{fund.direction_adj:+d}점**", f"배당 추세 **+{fund.holder_adj}점**",
                 f"가감 전 {fund.base_score}점 → 최종 {fund.fund_score}점"]
        if getattr(fund, "trap", False):
            _bits.append("착시 종목은 55점 상한")
        _raw = _ol.get("raw") or {}
        if _raw.get("target") and _ol.get("upside") is not None:
            _bits.append(f"증권사 평균 목표가 {_raw['target']:,.0f}원 ({_ol['upside']:+.0%})")
        st.caption(" · ".join(_bits))
        _qr = _outlook.quarter_rows(_ol)
        if _qr:
            with st.expander("📊 분기 실적 추이와 다음 분기 전망 (네이버 금융 · 컨센서스)",
                             expanded=bool(_dang)):
                st.dataframe(pd.DataFrame(_qr), hide_index=True, use_container_width=True)
                for _n in _ol.get("notes", []):
                    st.caption("· " + _n)
                st.caption("전망은 증권사 추정 평균이며 올해·다음 분기까지만 제공됩니다. "
                           "내년 전망은 포함되지 않으므로 사이클 정점 여부는 심층리서치로 확인하세요.")

    # 주요 지표 칩
    chips = []
    if fund.per is not None:
        per_color = UP_COLOR if fund.per < 12 else (DOWN_COLOR if fund.per > 25 else "#f9a825")
        rel = ""
        if fund.sector_per and fund.sector_per > 0:
            disc = (fund.sector_per - fund.per) / fund.sector_per * 100
            rel = f" (업종 {fund.sector_per:.1f}배 대비 {disc:+.0f}%)"
        chips.append(f'<span class="fund-chip">PER <b style="color:{per_color}">{fund.per:.1f}배</b>{rel}</span>')
    if fund.pbr is not None:
        pbr_color = UP_COLOR if fund.pbr < 1.0 else (DOWN_COLOR if fund.pbr > 3.0 else "#f9a825")
        chips.append(f'<span class="fund-chip">PBR <b style="color:{pbr_color}">{fund.pbr:.2f}배</b></span>')
    if fund.pbr and fund.pbr > 0 and fund.roe and fund.roe > 0:
        # 고든 성장모형: 적정 PBR = ROE / 요구수익률(8%)
        _fair = fund.roe / 8.0
        _disc = (_fair - fund.pbr) / _fair * 100
        fp_color = UP_COLOR if _disc >= 20 else (DOWN_COLOR if _disc <= -20 else "#f9a825")
        chips.append(f'<span class="fund-chip">적정PBR({_fair:.1f}) 대비 '
                     f'<b style="color:{fp_color}">{_disc:+.0f}%</b></span>')
    if fund.roe is not None:
        roe_color = UP_COLOR if fund.roe >= 15 else (DOWN_COLOR if fund.roe < 5 else "#f9a825")
        chips.append(f'<span class="fund-chip">ROE <b style="color:{roe_color}">{fund.roe:.1f}%</b></span>')
    if getattr(fund, "roa", None) is not None:
        roa_color = UP_COLOR if fund.roa >= 5 else (DOWN_COLOR if fund.roa < 0 else "#f9a825")
        chips.append(f'<span class="fund-chip">ROA <b style="color:{roa_color}">{fund.roa:.1f}%</b></span>')
    if getattr(fund, "debt_ratio", None) is not None:
        dr_color = DOWN_COLOR if fund.debt_ratio > 200 else ("#f9a825" if fund.debt_ratio > 100 else UP_COLOR)
        chips.append(f'<span class="fund-chip">부채비율 <b style="color:{dr_color}">{fund.debt_ratio:.0f}%</b></span>')
    if getattr(fund, "op_margin", None) is not None:
        om_color = UP_COLOR if fund.op_margin >= 15 else ("#f9a825" if fund.op_margin >= 5 else DOWN_COLOR)
        chips.append(f'<span class="fund-chip">영업이익률 <b style="color:{om_color}">{fund.op_margin:.1f}%</b></span>')
    if getattr(fund, "revenue_growth", None) is not None:
        rg_color = UP_COLOR if fund.revenue_growth >= 10 else (DOWN_COLOR if fund.revenue_growth < 0 else "#f9a825")
        chips.append(f'<span class="fund-chip">매출성장 <b style="color:{rg_color}">{fund.revenue_growth:+.1f}%</b></span>')
    if getattr(fund, "op_profit_growth", None) is not None:
        og_color = UP_COLOR if fund.op_profit_growth >= 15 else (DOWN_COLOR if fund.op_profit_growth < 0 else "#f9a825")
        chips.append(f'<span class="fund-chip">영업이익성장 <b style="color:{og_color}">{fund.op_profit_growth:+.1f}%</b></span>')
    if fund.div_yield is not None:
        dy_color = UP_COLOR if fund.div_yield >= 3 else ("gray" if fund.div_yield >= 1 else DOWN_COLOR)
        chips.append(f'<span class="fund-chip">배당 <b style="color:{dy_color}">{fund.div_yield:.2f}%</b></span>')

    if chips:
        st.markdown(f'<div class="fund-row">{"".join(chips)}</div>', unsafe_allow_html=True)
        st.markdown("")

    # ── 재무 자연어 해석 (규칙 기반) ──────────────────────────────────────
    _nar = fundamental_agent.narrative(fund)
    if _nar:
        st.info(f"🧾 **재무 해석** — {_nar}")

    # Piotroski F-Score (DART 있을 때)
    f_score = getattr(fund, "f_score", None)
    if f_score is not None:
        f_color = UP_COLOR if f_score >= 7 else (DOWN_COLOR if f_score <= 2 else "#f9a825")
        f_details = getattr(fund, "f_details", [])
        with st.expander(
            f"🏅 Piotroski F-Score: **{f_score}/9** — "
            + ("우량" if f_score >= 7 else ("위험" if f_score <= 2 else "보통"))
        ):
            st.caption(
                "Piotroski (2000, JAR): 수익성(4) + 재무건전성(3) + 운영효율(2) "
                "총 9개 이진 지표. 8~9점=우량, 6~7=양호, 4~5=보통, ≤3=주의."
            )
            for d in f_details:
                st.markdown(d)

    # ROE 분기 추이
    if fund.roe_quarters:
        with st.expander(f"📈 ROE 분기 추이 ({len(fund.roe_quarters)}분기, 최신→과거)"):
            roe_df = pd.DataFrame(
                [{"분기": f"Q-{i}" if i > 0 else "최근", "ROE(%)": v}
                 for i, v in enumerate(fund.roe_quarters)]
            )
            st.dataframe(roe_df, hide_index=True, use_container_width=True)


# ── 경고 표시 (보여 주기만 함: 점수·순위·매수·매도·주문에 쓰지 않음) ──────────
def _risk_md(text: str) -> str:
    """물결표(~) 두 개 사이가 취소선으로 바뀌지 않게 한다."""
    return text.replace("~", "\\~")


def render_risk_box(code: str) -> None:
    """종목 하나의 경고 전체 문구"""
    data = risk_flags.load()
    v = risk_flags.view(code, data)
    if v["level"] in ("strong", "surge"):
        st.warning(_risk_md(v["text"]), icon="⚠️")
        st.caption(risk_flags.footer(data))
    else:
        st.caption(_risk_md(f"{v['text']} {risk_flags.footer(data)}"))


def risk_chip(code: str, data: dict) -> str:
    """목록의 종목명 옆에 붙이는 짧은 표시(HTML)"""
    v = risk_flags.view(code, data)
    if v["level"] in ("strong", "surge"):
        return (" <span style='background:rgba(249,168,37,0.25); border-radius:6px; padding:0 0.35rem; "
                f"font-size:0.75rem; white-space:nowrap;'>⚠️ {v['label']}</span>")
    return f" <span style='color:gray; font-size:0.75rem;'>{v['label']}</span>" if v["label"] else ""


def render_risk_notes(items: list[tuple[str, str]], data: dict) -> None:
    """목록 화면 아래의 경고 설명. items = [(종목코드, 종목명), ...]"""
    for line in risk_flags.notes(items, data):
        st.caption(_risk_md(line))


def render_analysis(news, tech, fund, strat, comm=None):
    st.subheader(f"{news.stock_name} ({news.code})")

    df = tech.df
    prev_close = float(df["close"].iloc[-2]) if len(df) >= 2 else tech.price
    change = tech.price - prev_close
    change_pct = change / prev_close * 100 if prev_close else 0

    c1, c2, c3, c4, c5, c6 = st.columns(6)
    c1.metric("현재가", f"{tech.price:,.0f}원", f"{change:+,.0f}원 ({change_pct:+.2f}%)")
    c2.metric("RSI (14)", f"{tech.rsi:.1f}")
    c3.metric("ATR", f"{tech.atr:,.0f}원", f"{tech.atr_pct:.1%} 진폭", delta_color="off")
    c4.metric("기술 점수", f"{strat.score100}점", strat.grade, delta_color="off")
    c5.metric("펀더멘탈", f"{strat.fund_score}점", strat.fund_grade, delta_color="off")
    c6.metric("합산 점수", f"{strat.combined_score}점",
              help="기술 60% + 펀더멘탈 40% 합산 — 매수 임계 55점(기본)", delta_color="off")

    badges = []
    if tech.regime:
        icon = {"순풍": "🟢", "역풍": "🔴", "중립": "⚪"}[tech.regime]
        badges.append(f"{icon} 시장 레짐: **{tech.regime}** ({tech.regime_evidence})")
    for f in tech.flags:
        badges.append(f"🏳️ {f}")
    if news.veto:
        badges.append("🚫 강한 악재 공시 — 매수 의견 베토 발동")
    if fund is not None and getattr(fund, "trap", False):
        badges.append("🚨 과거 실적 착시 — 이익 급감 중 (PER·ROE를 액면 그대로 믿지 마세요)")
    _gap = strat.score100 - strat.fund_score
    if abs(_gap) >= 35:
        badges.append(
            "↔️ 단기·장기 신호 엇갈림 — "
            + ("주가 흐름(단기)은 강한데 재무(장기)는 약함: 모멘텀이 꺾이면 받쳐줄 근거가 적음"
               if _gap > 0 else
               "재무(장기)는 양호한데 주가 흐름(단기)이 약함: 하락 원인을 먼저 확인")
            + f" (기술 {strat.score100} vs 펀더멘탈 {strat.fund_score})")
    if badges:
        st.markdown(" · ".join(badges))
    render_risk_box(news.code)

    st.markdown("### 🧠 Agent 4 — 최종 전략")
    left, right = st.columns([1, 2])
    with left:
        sub = f'<div style="color:gray; font-size:0.85rem;">{strat.reason_code}</div>' if strat.reason_code else ""
        color = score_color(strat.combined_score)
        st.markdown(
            f'<div class="agent-card"><div class="agent-title">합산 투자 매력 점수</div>'
            f'<div style="font-size:2.6rem; font-weight:800; color:{color}; line-height:1.1;">'
            f'{strat.combined_score}<span style="font-size:1.1rem; color:gray;"> / 100</span></div>'
            f'<div style="font-size:0.9rem; margin-top:0.2rem;">'
            f'기술 <b>{strat.score100}</b> · 펀더멘탈 <b>{strat.fund_score}</b></div>'
            f'<div style="margin-top:0.3rem;">참고 의견: <b style="color:{color}">{strat.opinion}</b></div>{sub}'
            f'<div style="margin-top:0.3rem; font-size:0.85rem;">{strat.confidence}</div></div>',
            unsafe_allow_html=True,
        )

        m = scoring.meta()
        band = strat.band or {}
        st.markdown(
            f'<div class="agent-card" style="font-size:0.85rem;">'
            f'<div class="agent-title" style="font-size:0.95rem;">📖 점수 산출 정보</div>'
            f'<div>① 기술 원점수 <b>{strat.total_score:+.2f}</b> = 4축(추세 35/모멘텀 25/거래량 25/위치 15%) '
            f'가중 합 × 합의 배수 {tech.confluence_mult:.2f}</div>'
            f'<div>② 기술 <b>{strat.score100}점</b> = 과거 {m["n_samples"]:,} 종목-일 분포 상위 {100 - strat.score100}%</div>'
            f'<div>③ 펀더멘탈 <b>{strat.fund_score}점</b> = Piotroski F-스코어(0–9) + 밸류에이션(Graham/Fama-French) + 성장성</div>'
            f'<div>④ 합산 <b>{strat.combined_score}점</b> = 기술 60% + 펀더멘탈 40% — 매수 임계 55점</div>'
            f'<div style="margin-top:0.3rem;">이 점수 구간({band.get("lo", "?")}~{band.get("hi", "?")}점)의 과거 {m["horizon"]}일 후: '
            f'승률 <b>{band.get("win", 0):.0%}</b>, 평균 <b>{band.get("avg", 0):+.1%}</b> '
            f'(기준선 {m["baseline_win"]:.0%}/{m["baseline_avg"]:+.1%})</div>'
            f'<div style="color:gray;">뉴스·커뮤니티는 점수 미반영(참고용). 과거 통계는 성과를 보장하지 않습니다.</div>'
            f'</div>',
            unsafe_allow_html=True,
        )
        b1, b2 = st.columns(2)
        b1.metric("매수 희망가", f"{strat.buy_price:,.0f}원")
        b2.metric("손절가", f"{strat.stop_loss:,.0f}원",
                  f"{(strat.stop_loss / strat.buy_price - 1) * 100:.1f}%")
        b3, b4 = st.columns(2)
        b3.metric("1차 목표", f"{strat.target_price:,.0f}원",
                  f"{(strat.target_price / strat.buy_price - 1) * 100:+.1f}%")
        b4.metric("2차 목표", f"{strat.target2_price:,.0f}원",
                  f"{(strat.target2_price / strat.buy_price - 1) * 100:+.1f}%")
        st.caption(f"진입 근거: {strat.entry_basis}")
        st.caption(f"손절 근거: {strat.stop_basis}")

        st.markdown("**판단 기여도 (기술 4축)**")
        contrib_df = pd.DataFrame(
            [{"요인": k, "기여도(%)": v} for k, v in
             sorted(strat.contrib_pct.items(), key=lambda x: -x[1])]
        )
        st.dataframe(
            contrib_df, hide_index=True, use_container_width=True,
            column_config={"기여도(%)": st.column_config.ProgressColumn(
                "기여도(%)", min_value=0, max_value=100, format="%d%%")},
        )

    with right:
        order = ["결론", "주도 근거", "상충 신호", "무효화 조건", "뉴스 인용"]
        icons = {"결론": "⚖️", "주도 근거": "📌", "상충 신호": "⚡",
                 "무효화 조건": "🛑", "뉴스 인용": "🗞️"}
        body = ""
        for key in order:
            text = strat.sections.get(key, "")
            body += f'<div class="agent-title" style="margin-top:0.6rem;">{icons[key]} {key}</div>'
            body += "".join(f"<div>{line}</div>" for line in text.split("\n\n"))
        body = body.replace("**", "")
        st.markdown(f'<div class="agent-card">{body}</div>', unsafe_allow_html=True)
        st.success(strat.summary)

    # ── 펀더멘탈 섹션 ──────────────────────────────────────────────────
    st.markdown("### 📋 Agent 3 — 펀더멘탈 / 재무제표 분석")
    render_fundamental(fund)

    # ── 기술적 분석 차트 ───────────────────────────────────────────────
    st.markdown("### 📊 Agent 2 — 기술적 분석 (4축 Signal)")

    plot_df = df.tail(90)
    fig = make_subplots(
        rows=3, cols=1, shared_xaxes=True,
        row_heights=[0.6, 0.2, 0.2], vertical_spacing=0.03,
        subplot_titles=("일봉 / 이동평균선 / 볼린저밴드", "거래량", "RSI (14)"),
    )
    fig.add_trace(
        go.Scatter(x=plot_df["date"], y=plot_df["bb_upper"], name="BB 상단",
                   line=dict(width=0.8, color="rgba(128,128,128,0.5)"), mode="lines",
                   showlegend=False),
        row=1, col=1,
    )
    fig.add_trace(
        go.Scatter(x=plot_df["date"], y=plot_df["bb_lower"], name="볼린저밴드",
                   line=dict(width=0.8, color="rgba(128,128,128,0.5)"), mode="lines",
                   fill="tonexty", fillcolor="rgba(128,128,128,0.08)"),
        row=1, col=1,
    )
    fig.add_trace(
        go.Candlestick(
            x=plot_df["date"], open=plot_df["open"], high=plot_df["high"],
            low=plot_df["low"], close=plot_df["close"], name="일봉",
            increasing_line_color=UP_COLOR, decreasing_line_color=DOWN_COLOR,
            increasing_fillcolor=UP_COLOR, decreasing_fillcolor=DOWN_COLOR,
        ),
        row=1, col=1,
    )
    for col_name, label, color in [
        ("ma5", "MA5", "#7b1fa2"),
        ("ma20", "MA20", "#ef6c00"),
        ("ma60", "MA60", "#2e7d32"),
    ]:
        fig.add_trace(
            go.Scatter(x=plot_df["date"], y=plot_df[col_name], name=label,
                       line=dict(width=1.5, color=color), mode="lines"),
            row=1, col=1,
        )
    for price_lv, label, color, dash in [
        (strat.buy_price, "매수 희망가", "#f9a825", "dash"),
        (strat.stop_loss, "손절가", DOWN_COLOR, "dot"),
        (strat.target_price, "1차 목표", UP_COLOR, "dot"),
    ]:
        fig.add_hline(
            y=price_lv, line_dash=dash, line_color=color, line_width=1.2,
            annotation_text=f"{label} {price_lv:,.0f}", annotation_font_color=color,
            row=1, col=1,
        )
    vol_colors = [UP_COLOR if c >= o else DOWN_COLOR
                  for o, c in zip(plot_df["open"], plot_df["close"])]
    fig.add_trace(
        go.Bar(x=plot_df["date"], y=plot_df["volume"], name="거래량",
               marker_color=vol_colors, opacity=0.6),
        row=2, col=1,
    )
    fig.add_trace(
        go.Scatter(x=plot_df["date"], y=plot_df["vol_ma20"], name="거래량 MA20",
                   line=dict(width=1.2, color="#5e35b1"), mode="lines"),
        row=2, col=1,
    )
    fig.add_trace(
        go.Scatter(x=plot_df["date"], y=plot_df["rsi"], name="RSI",
                   line=dict(width=1.5, color="#5e35b1"), mode="lines"),
        row=3, col=1,
    )
    fig.add_hline(y=70, line_dash="dot", line_color=UP_COLOR, line_width=1, row=3, col=1)
    fig.add_hline(y=30, line_dash="dot", line_color=DOWN_COLOR, line_width=1, row=3, col=1)
    fig.update_layout(
        height=760, xaxis_rangeslider_visible=False,
        legend=dict(orientation="h", yanchor="bottom", y=1.02),
        margin=dict(t=60, b=20, l=10, r=10),
        hovermode="x unified",
    )
    fig.update_yaxes(gridcolor="rgba(128,128,128,0.15)")
    fig.update_xaxes(gridcolor="rgba(128,128,128,0.1)")
    st.plotly_chart(fig, use_container_width=True)

    render_chart_tutor(df, unit="원")

    sc1, sc2 = st.columns([1, 2])
    with sc1:
        st.markdown("**카테고리 점수** (합의 배수 ×{:.2f})".format(tech.confluence_mult))
        cat_df = pd.DataFrame(
            [{"카테고리": k, "가중치": technical_agent.CATEGORY_WEIGHTS[k], "점수": v}
             for k, v in tech.cat_scores.items()]
        )
        st.dataframe(cat_df, hide_index=True, use_container_width=True,
                     column_config={"점수": st.column_config.NumberColumn(format="%+.2f")})
    with sc2:
        st.markdown("**개별 신호와 증거**")
        sig_df = pd.DataFrame(
            [{"카테고리": s.category, "신호": s.name, "점수": s.score, "증거": s.evidence}
             for s in tech.signals]
        )
        st.dataframe(sig_df, hide_index=True, use_container_width=True,
                     column_config={"점수": st.column_config.NumberColumn(format="%+.2f")})

    if tech.backtest and tech.backtest.get("n_signals"):
        bt = tech.backtest
        with st.expander(f"🧪 간이 백테스트 — 최근 {bt['n_days']}거래일, 근사 점수 ≥ {bt['threshold']} 신호 {bt['n_signals']}건"):
            m1, m2, m3 = st.columns(3)
            m1.metric(f"{bt['horizon']}일 후 승률", f"{bt['win_rate']:.0%}")
            m2.metric("신호 평균 수익률", f"{bt['avg_return']:+.1%}")
            m3.metric("전체 구간 평균(기준선)", f"{bt['base_avg_return']:+.1%}")

    # ── 뉴스 섹션 ──────────────────────────────────────────────────────
    st.markdown("### 🗞️ Agent 1 — 뉴스 / 공시 (참고용)")
    st.caption("뉴스 감성은 점수에 반영되지 않습니다. 단, 유상증자·거래정지 등 강한 악재 공시(≤ -0.7)는 매수 의견을 베토합니다.")
    if news.error:
        st.warning(news.error)
    else:
        st.info(news.summary)
        for ev in news.events:
            fn = st.error if ev.sentiment <= -0.6 else st.warning if ev.sentiment < 0 else st.success
            fn(f"**[{ev.kind}] {ev.title}** ({ev.date}) — 점수 {ev.sentiment:+.1f}"
               + (f" · {ev.matched}" if ev.matched else ""))

        def emoji(s: float) -> str:
            if s >= 0.5:
                return "🔴🔴 강한 긍정"
            if s >= 0.2:
                return "🔴 긍정"
            if s <= -0.5:
                return "🔵🔵 강한 부정"
            if s <= -0.2:
                return "🔵 부정"
            return "⚪ 중립"

        table = pd.DataFrame(
            [{
                "구분": it.kind,
                "감성": emoji(it.sentiment),
                "점수": it.sentiment,
                "제목": it.title + (f" (유사 {it.dup_count}건)" if it.dup_count > 1 else ""),
                "근거 키워드": it.matched,
                "출처": it.source,
                "날짜": it.date,
                "링크": it.url,
            } for it in news.items]
        )
        st.dataframe(
            table, use_container_width=True, hide_index=True,
            column_config={
                "링크": st.column_config.LinkColumn("링크", display_text="열기"),
                "점수": st.column_config.NumberColumn(format="%+.1f"),
            },
        )

    st.markdown("### 💬 커뮤니티 관심 (참고)")
    if comm is not None:
        st.info("🔥 " + comm.note if (comm.search_rank or comm.board_ratio is None) else comm.note)
        st.caption(
            "네이버 금융 검색상위 30 + 종목토론실 게시글 활성도입니다. 관심 급증은 상승 재료일 수도, "
            "급락 후 반응일 수도 있어 방향성이 없으므로 점수에는 반영하지 않습니다."
        )
    else:
        st.caption("커뮤니티 데이터를 가져오지 못했습니다.")

    # ── 💬 투자 귀재들의 한줄평 + 🔎 심층리서치 프롬프트 ────────────────
    _krg = ss.get("regime_cache", {}).get("KR") or {}
    _gctx = {"mode": "scout", "code": news.code, "name": news.stock_name, "market": "KR",
             "price": tech.price, "combined": strat.combined_score,
             "score100": strat.score100, "fund_score": strat.fund_score,
             "score": strat.score100 - 50,   # 0~100 → 대략 -50~+50 스케일
             "fund_grade": getattr(fund, "fund_grade", None) if fund else None,
             "per": getattr(fund, "per", None) if fund else None,
             "sector_per": getattr(fund, "sector_per", None) if fund else None,
             "pbr": getattr(fund, "pbr", None) if fund else None,
             "roe": getattr(fund, "roe", None) if fund else None,
             "regime_trend": _krg.get("trend"), "regime_vol": _krg.get("vol_label"),
             "news_summary": news.summary, "veto": news.veto,
             "events": [f"{it.date} [{it.kind}] {it.title} (감성 {it.sentiment:+.1f})"
                        for it in (getattr(news, "events", None) or [])[:8]]}
    if fund is not None and getattr(fund, "outlook", None):
        from agents import outlook as _outlook
        try:
            _gctx["outlook_lines"] = _outlook.prompt_lines(_outlook.add_flow(fund.outlook))
        except Exception:
            pass
    # ── 🤖 AI 간이 브리핑 (Gemini — 읽기 전용, 숫자는 시스템 자료만 인용) ──
    from agents import llm as _llm
    if _llm._cred("GEMINI_API_KEY"):
        ss.setdefault("ai_brief", {})
        _bk = f"{news.code}|{pd.Timestamp.now().date()}"
        # 접이식(expander)은 버튼 재실행 후 접힌 채 남아 결과가 안 보여서 상자로 표시
        with st.container(border=True):
            st.markdown("#### 🤖 AI 브리핑")
            st.caption("AI는 이 화면의 자료(점수·재무·분기 실적·전망·수급·뉴스 제목)만 읽고 정리합니다. "
                       "웹 검색은 하지 않으며, 계좌·보유 정보는 보내지 않습니다. 생성에 30초~1분 걸려요.")
            if st.button("🤖 AI 브리핑 생성", key=f"ai_brief_btn_{news.code}"):
                _facts = [f"현재가 {tech.price:,.0f}원, 기술 점수 {strat.score100}/100, "
                          f"펀더멘탈 {strat.fund_score}/100, 합산 {strat.combined_score}/100",
                          f"시장 레짐: {_krg.get('trend', '?')}, 변동성 {_krg.get('vol_label', '?')}"]
                if fund is not None and not fund.error:
                    _facts.append(fund.summary)
                _facts += _gctx.get("outlook_lines") or []
                with st.spinner("AI가 자료를 읽는 중..."):
                    _br = _llm.brief(news.stock_name, news.code, _facts,
                                     [f"{it.date} [{it.kind}] {it.title}" for it in news.items[:60]])
                if _br:
                    ss.ai_brief[_bk] = _br
                else:
                    st.warning(_llm.last_error or "AI 응답을 받지 못했습니다. 잠시 후 다시 시도해 주세요.")
            _br = ss.ai_brief.get(_bk)
            if _br:
                st.markdown(f"**{_br.get('one_line', '')}**")
                ab1, ab2 = st.columns(2)
                with ab1:
                    st.markdown("**📈 강세 근거**")
                    for x in _br.get("bull", [])[:3]:
                        st.markdown(f"- {x}")
                with ab2:
                    st.markdown("**📉 약세 근거**")
                    for x in _br.get("bear", [])[:3]:
                        st.markdown(f"- {x}")
                if _br.get("events"):
                    st.markdown("**🗞️ 최근 무슨 일이 있었나**")
                    for x in _br["events"][:4]:
                        st.markdown(f"- {x}")
                if _br.get("unknowns"):
                    st.markdown("**❓ 이 자료만으로는 알 수 없는 것**")
                    for x in _br["unknowns"][:3]:
                        st.markdown(f"- {x}")
                if _br.get("need_research"):
                    st.info(f"🔎 **심층리서치 권장** — {_br.get('research_reason', '')} "
                            "(아래 프롬프트를 복사해 Claude/Gemini 딥리서치에 붙여넣으세요)")
                else:
                    st.caption(f"심층리서치 필요성 낮음 — {_br.get('research_reason', '')}")
                if _br.get("unverified"):
                    st.warning("⚠️ AI가 자료에 없는 숫자를 썼을 수 있습니다: "
                               + ", ".join(_br["unverified"]) + " — 이 숫자는 믿지 말고 확인하세요.")
                st.caption(f"모델 {_br.get('model', '')} · AI 요약은 틀릴 수 있으며 투자 권유가 아닙니다.")

    from agents import gurus as _gu
    with st.expander("💬 투자 귀재들의 한줄평 — 6가지 관점으로 다시 보기"):
        _gcs = _gu.comments(_gctx)
        st.markdown(f"**{_gu.tally(_gcs)}** · 👍 긍정 / ⏸ 중립 / 👎 부정")
        gc1, gc2 = st.columns(2)
        for i, g in enumerate(_gcs):
            with (gc1 if i % 2 == 0 else gc2):
                st.markdown(
                    f"{g['emoji']} **{g['stance']}** · {g['icon']} {g['guru']} "
                    f"<span style='color:gray; font-size:0.8rem'>({g['style']})</span>",
                    unsafe_allow_html=True)
                st.caption(f"“{g['line']}”")
        st.caption(_gu.DISCLAIMER)
    with st.expander("🔎 심층리서치 프롬프트 — 복사해서 Claude/ChatGPT 딥리서치에 붙여넣기"):
        st.caption("오늘 분석 데이터가 자동으로 채워져 있어요. 코드 블록 오른쪽 위 복사 버튼을 누르세요. "
                   "딥리서치 결과는 우리 시스템 점수와 교차검증하는 용도로 쓰면 좋습니다.")
        st.code(_gu.research_prompt(_gctx), language="text")

    # ── 📤 공유 (텔레그램 · PDF) ───────────────────────────────────────
    _cap = (f"📑 {news.stock_name}({news.code}) 분석 — {pd.Timestamp.now().date()}\n"
            f"현재가 {tech.price:,.0f}원 ({change_pct:+.2f}%) · 합산 {strat.combined_score}점 — {strat.opinion}\n"
            f"매수 {strat.buy_price:,.0f} / 손절 {strat.stop_loss:,.0f} / "
            f"목표 {strat.target_price:,.0f}~{strat.target2_price:,.0f}\n"
            f"기술 {strat.score100} · 펀더멘탈 {strat.fund_score} · ⚠️ 투자 권유가 아닙니다")
    _opc = score_color(strat.combined_score)
    _chgc = UP_COLOR if change_pct >= 0 else DOWN_COLOR
    _meta = {
        "metrics": [
            ("현재가", f"{tech.price:,.0f}원", f"{change_pct:+.2f}%", _chgc),
            ("합산 점수", f"{strat.combined_score} / 100", "기술60·펀더40", _opc),
            ("기술 점수", f"{strat.score100}점", strat.grade, None),
            ("펀더멘탈", f"{strat.fund_score}점", strat.fund_grade, None),
            ("RSI (14)", f"{tech.rsi:.1f}", None, None),
            ("ATR", f"{tech.atr:,.0f}원", f"{tech.atr_pct:.1%} 진폭", None),
        ],
        "opinion": (strat.opinion, _opc),
        "prices": [
            ("매수 희망가", f"{strat.buy_price:,.0f}원", None, "#f9a825"),
            ("손절가", f"{strat.stop_loss:,.0f}원",
             f"{(strat.stop_loss / strat.buy_price - 1) * 100:.1f}%", DOWN_COLOR),
            ("1차 목표", f"{strat.target_price:,.0f}원",
             f"{(strat.target_price / strat.buy_price - 1) * 100:+.1f}%", UP_COLOR),
            ("2차 목표", f"{strat.target2_price:,.0f}원",
             f"{(strat.target2_price / strat.buy_price - 1) * 100:+.1f}%", UP_COLOR),
        ],
    }
    if fund is not None and not fund.error:
        _chips = []
        if fund.per is not None:
            _pc = UP_COLOR if fund.per < 12 else (DOWN_COLOR if fund.per > 25 else "#f9a825")
            _chips.append((f"PER {fund.per:.1f}배"
                           + (f" (업종 {fund.sector_per:.1f}배)" if fund.sector_per else ""), _pc))
        if fund.pbr is not None:
            _pc = UP_COLOR if fund.pbr < 1.0 else (DOWN_COLOR if fund.pbr > 3.0 else "#f9a825")
            _chips.append((f"PBR {fund.pbr:.2f}배", _pc))
        if fund.roe is not None:
            _pc = UP_COLOR if fund.roe >= 15 else (DOWN_COLOR if fund.roe < 5 else "#f9a825")
            _chips.append((f"ROE {fund.roe:.1f}%", _pc))
        _chips.append((f"펀더멘탈 {fund.fund_score}/100 · {fund.fund_grade}", None))
        _meta["chips"] = _chips
    _secs = [
        ("매매 근거", [f"진입: {strat.entry_basis}", f"손절: {strat.stop_basis}"]),
        ("최종 전략", [
            f"[{k}] {strat.sections.get(k, '').replace(chr(10) * 2, ' / ')}"
            for k in ("결론", "주도 근거", "상충 신호", "무효화 조건") if strat.sections.get(k)
        ]),
    ]
    if fund is not None and not fund.error and getattr(fund, "summary", ""):
        _secs.append(("펀더멘탈 해석", [str(fund.summary)]))
    if news.summary:
        _secs.append(("뉴스 요약", [news.summary]))
    render_share(f"kr_{news.code}", f"{news.stock_name}({news.code}) 분석", _cap, _secs, fig,
                 meta=_meta)


def render_disclaimer():
    st.markdown(
        '<div class="disclaimer">⚠️ 본 프로그램은 교육·연구 목적의 규칙 기반 분석 도구이며, '
        "제시된 가격과 의견은 투자 권유가 아닙니다. 점수 가중치·임계값은 검증되지 않은 설정값이며 "
        "백테스트 통계는 근사치입니다. 투자의 최종 판단과 책임은 투자자 본인에게 있습니다. "
        "데이터 출처: 네이버 증권 (지연/오류 가능)</div>",
        unsafe_allow_html=True,
    )


# ── USA 마켓 디스패치 ───────────────────────────────────────────────────
if ss.market == "US" and mode in (MODE_BACKDATA, MODE_DISCOUNT):
    st.title(f"🇺🇸 {mode}")
    st.info(
        "이 모드의 미국 버전은 준비 중입니다. "
        "현재 USA-Trading은 **🔍 종목 분석 · 🏆 오늘의 후보 종목 · 💼 포트폴리오 · 🏦 펀드 시뮬레이션**을 지원합니다. "
        "국장 기능은 왼쪽 상단 🇰🇷 K-Trading에서 그대로 사용할 수 있어요."
    )

elif ss.market == "US" and mode == MODE_DETAIL:
    if ss.get("nav_from"):
        st.button(f"← {ss['nav_from']} 결과로 돌아가기", on_click=nav_go_back)
    st.title("🇺🇸 미국 종목 분석")
    st.caption("차트 · 기술 지표 · 멀티기간 백테스트 · 기업 정보 (뉴스·펀더멘탈 점수는 v2)")
    render_market_brief("US")
    render_fortune()

    _target = None
    _p = ss.pop("us_pending", None)
    if _p:
        _target = _p
    elif us_run_btn and us_code_in.strip():
        _q = us_code_in.strip()
        if re.fullmatch(r"[A-Za-z.\-]{1,6}", _q):
            _target = _q
            ss.us_candidates = None
        else:
            # 한글·긴 이름 → 검색으로 티커 변환
            _cands = stock_search.search(_q, market="US")
            if len(_cands) == 1:
                _target = _cands[0]["code"]
                ss.us_candidates = None
            elif _cands:
                ss.us_candidates = {"query": _q, "items": _cands}
            else:
                st.warning(f"'{_q}' 검색 결과가 없습니다. 티커 또는 이름을 확인해 주세요.")
                ss.us_candidates = None

    _uc = ss.get("us_candidates")
    if _uc and not _target:
        st.markdown(f"**'{_uc['query']}' 검색 결과** — 분석할 종목을 선택하세요:")
        for c in _uc["items"]:
            st.button(f"🔍 {c['name']}  ·  {c['code']}  ·  {c['exchange']}",
                      key=f"uss_{c['code']}", on_click=goto_us_detail, args=(c["code"],))

    if _target:
        _tk = _target.strip().upper()
        if _tk not in ss.us_results or us_run_btn:
            with st.spinner(f"{_tk} 데이터 수신·분석 중... (차트·재무·기술신호)"):
                try:
                    _df = us_data.fetch_daily_prices(_tk, days=900)
                    _info = us_data.ticker_info(_tk)
                    _fund = us_fundamental.run(_tk)
                    _wiki = us_data.wiki_summary_kr(_info["name"])
                    _regime = us_data.market_regime()
                    _tech = technical_agent.run(_tk, df=_df.copy(), regime=_regime, unit="달러")
                    _enr = technical_agent.enrich(_df.copy())
                    _sc = backtest.score_series(_enr)
                    _last = _enr.iloc[-1]
                    _tech.df = None  # 세션 캐시 경량화 (df는 별도 저장)
                    ss.us_results[_tk] = {
                        "df":      _enr.tail(400).reset_index(drop=True),  # 지표 포함 (차트용)
                        "info":    _info,
                        "fund":    _fund,
                        "wiki":    _wiki,
                        "tech":    _tech,
                        "regime":  _regime,
                        "score":   float(_sc.iloc[-1]) if not pd.isna(_sc.iloc[-1]) else 0.0,
                        "periods": backtest.run_multiperiod(_enr),
                        "ind": {
                            "rsi":      float(_last["rsi"]),
                            "ma20_gap": float(_last["close"] / _last["ma20"] - 1),
                            "ma60_gap": float(_last["close"] / _last["ma60"] - 1) if pd.notna(_last["ma60"]) else None,
                            "macd_hist": float(_last["macd_hist"]),
                            "pct_b":    float(_last["pct_b"]),
                            "rvol":     float(_last["rvol"]),
                            "atr_pct":  float(_last["atr"] / _last["close"]),
                        },
                        "n_days":  len(_df),
                        "run_date": str(pd.Timestamp.now().date()),
                    }
                    ss.us_last = _tk
                except Exception as e:
                    st.error(f"{_tk} 분석 실패: {e}")
        else:
            ss.us_last = _tk

    _tk = ss.get("us_last")
    if _tk and _tk in ss.us_results:
        r = ss.us_results[_tk]
        info, ind, df_us = r["info"], r["ind"], r["df"]
        _sec = us_data.sector_kr(info["sector"]) if info["sector"] else "—"
        st.subheader(f"{info['name']} ({_tk})")
        st.caption(f"{_sec} · {info['industry'] or '—'} · {r['run_date']} 기준 · {r['n_days']}거래일 데이터")

        _close = float(df_us["close"].iloc[-1])
        _prev = float(df_us["close"].iloc[-2]) if len(df_us) >= 2 else _close
        _chg = (_close / _prev - 1) * 100
        c1, c2, c3, c4, c5, c6 = st.columns(6)
        c1.metric("현재가", f"${_close:,.2f}", f"{_chg:+.2f}%")
        c2.metric("기술점수", f"{r['score'] * 100:+.0f}")
        c3.metric("시총", f"${info['market_cap'] / 1e9:,.0f}B" if info["market_cap"] else "—")
        c4.metric("PER", f"{info['per']:.1f}" if info["per"] else "—")
        if info["hi52"] and info["lo52"] and info["hi52"] > info["lo52"]:
            _pos = (_close - info["lo52"]) / (info["hi52"] - info["lo52"])
            c5.metric("52주 위치", f"{_pos:.0%}")
        else:
            c5.metric("52주 위치", "—")
        c6.metric("배당", f"{info['div_yield']:.2f}%" if info["div_yield"] else "—")

        # ── 어떤 기업인가 (한글 요약 카드) ────────────────────────────
        if r.get("wiki"):
            st.markdown(
                f'<div class="agent-card"><div class="agent-title">🏢 어떤 기업?</div>'
                f'{r["wiki"]}</div>', unsafe_allow_html=True,
            )

        # ── 펀더멘탈 (미장식: 섹터 상대 · FCF · 주주환원) ─────────────
        _f = r.get("fund")
        if _f:
            st.markdown("### 📋 펀더멘탈 (섹터 상대 · 현금흐름 · 주주환원)")
            _gcolor = UP_COLOR if _f["score"] >= 60 else ("#f9a825" if _f["score"] >= 45 else DOWN_COLOR)
            st.markdown(
                f'<div class="agent-card">'
                f'<div class="agent-title">📋 미장식 펀더멘탈 점수</div>'
                f'<div style="font-size:1.7rem; font-weight:800; color:{_gcolor};">'
                f'{_f["score"]}<span style="font-size:1rem; color:gray;"> / 100 · {_f["grade"]}</span></div>'
                f'<div style="font-size:0.85rem; color:gray; margin-top:0.2rem;">'
                f'밸류에이션 <b>{_f["val_score"]}</b>/35 &nbsp;·&nbsp; '
                f'품질 <b>{_f["qual_score"]}</b>/35 &nbsp;·&nbsp; '
                f'성장·주주환원 <b>{_f["growth_score"]}</b>/30</div>'
                f'</div>', unsafe_allow_html=True,
            )
            _chips = []
            if _f["fwd_pe"]:
                if _f["pe_ratio"]:
                    _rel = (1 - _f["pe_ratio"]) * 100
                    _pc = UP_COLOR if _rel >= 10 else (DOWN_COLOR if _rel <= -10 else "#f9a825")
                    _chips.append(f'<span class="fund-chip">fwd PER <b style="color:{_pc}">{_f["fwd_pe"]:.1f}배</b> (섹터 {_f["sector_pe"]:.0f}배 대비 {_rel:+.0f}%)</span>')
                else:
                    _chips.append(f'<span class="fund-chip">fwd PER <b>{_f["fwd_pe"]:.1f}배</b></span>')
            if _f["ev_ebitda"]:
                _c = UP_COLOR if _f["ev_ebitda"] < 11 else (DOWN_COLOR if _f["ev_ebitda"] > 18 else "#f9a825")
                _chips.append(f'<span class="fund-chip">EV/EBITDA <b style="color:{_c}">{_f["ev_ebitda"]:.1f}</b></span>')
            if _f["fcf_yield"] is not None:
                _c = UP_COLOR if _f["fcf_yield"] >= 4 else (DOWN_COLOR if _f["fcf_yield"] < 1.5 else "#f9a825")
                _chips.append(f'<span class="fund-chip">FCF수익률 <b style="color:{_c}">{_f["fcf_yield"]:.1f}%</b></span>')
            if _f["peg"]:
                _c = UP_COLOR if _f["peg"] < 1.5 else (DOWN_COLOR if _f["peg"] > 2.5 else "#f9a825")
                _chips.append(f'<span class="fund-chip">PEG <b style="color:{_c}">{_f["peg"]:.2f}</b></span>')
            if _f["roe"] is not None:
                _c = UP_COLOR if _f["roe"] >= 15 else (DOWN_COLOR if _f["roe"] < 5 else "#f9a825")
                _chips.append(f'<span class="fund-chip">ROE <b style="color:{_c}">{_f["roe"]:.0f}%</b></span>')
            if _f["gross_m"] is not None:
                _c = UP_COLOR if _f["gross_m"] >= 50 else ("#f9a825" if _f["gross_m"] >= 30 else DOWN_COLOR)
                _chips.append(f'<span class="fund-chip">매출총이익률 <b style="color:{_c}">{_f["gross_m"]:.0f}%</b></span>')
            if _f["op_m"] is not None:
                _c = UP_COLOR if _f["op_m"] >= 20 else ("#f9a825" if _f["op_m"] >= 10 else DOWN_COLOR)
                _chips.append(f'<span class="fund-chip">영업마진 <b style="color:{_c}">{_f["op_m"]:.0f}%</b></span>')
            if _f["de"] is not None:
                _c = DOWN_COLOR if _f["de"] > 200 else ("#f9a825" if _f["de"] > 100 else UP_COLOR)
                _chips.append(f'<span class="fund-chip">D/E <b style="color:{_c}">{_f["de"]:.0f}%</b></span>')
            if _f["rev_g"] is not None:
                _c = UP_COLOR if _f["rev_g"] >= 8 else (DOWN_COLOR if _f["rev_g"] < 0 else "#f9a825")
                _chips.append(f'<span class="fund-chip">매출성장 <b style="color:{_c}">{_f["rev_g"]:+.0f}%</b></span>')
            if _f["sh_yield"] is not None:
                _c = UP_COLOR if _f["sh_yield"] >= 3 else ("#f9a825" if _f["sh_yield"] >= 1.5 else "gray")
                _chips.append(f'<span class="fund-chip">주주환원 <b style="color:{_c}">{_f["sh_yield"]:.1f}%</b></span>')
            if _chips:
                st.markdown(f'<div class="fund-row">{"".join(_chips)}</div>', unsafe_allow_html=True)
                st.markdown("")
            if _f["narrative"]:
                st.info(f"🧾 **재무 해석** — {_f['narrative']}")

        # ── 기술적 분석 (K와 동일한 3단 차트 + 4축 신호) ──────────────
        st.markdown("### 📊 기술적 분석 (4축 Signal)")
        _rg = r.get("regime")
        if _rg:
            st.caption(f"시장 레짐: **{_rg[0]}** — {_rg[1]}")

        plot_us = df_us.tail(90)
        fig_us = make_subplots(
            rows=3, cols=1, shared_xaxes=True,
            row_heights=[0.6, 0.2, 0.2], vertical_spacing=0.03,
            subplot_titles=("일봉 / 이동평균선 / 볼린저밴드", "거래량", "RSI (14)"),
        )
        fig_us.add_trace(
            go.Scatter(x=plot_us["date"], y=plot_us["bb_upper"], name="BB 상단",
                       line=dict(width=0.8, color="rgba(128,128,128,0.5)"), mode="lines",
                       showlegend=False), row=1, col=1)
        fig_us.add_trace(
            go.Scatter(x=plot_us["date"], y=plot_us["bb_lower"], name="볼린저밴드",
                       line=dict(width=0.8, color="rgba(128,128,128,0.5)"), mode="lines",
                       fill="tonexty", fillcolor="rgba(128,128,128,0.08)"), row=1, col=1)
        fig_us.add_trace(
            go.Candlestick(
                x=plot_us["date"], open=plot_us["open"], high=plot_us["high"],
                low=plot_us["low"], close=plot_us["close"], name="일봉",
                increasing_line_color=UP_COLOR, decreasing_line_color=DOWN_COLOR,
                increasing_fillcolor=UP_COLOR, decreasing_fillcolor=DOWN_COLOR,
            ), row=1, col=1)
        for _cn, _lb, _cl in [("ma5", "MA5", "#7b1fa2"), ("ma20", "MA20", "#ef6c00"), ("ma60", "MA60", "#2e7d32")]:
            fig_us.add_trace(
                go.Scatter(x=plot_us["date"], y=plot_us[_cn], name=_lb,
                           line=dict(width=1.5, color=_cl), mode="lines"), row=1, col=1)
        _vc = [UP_COLOR if c >= o else DOWN_COLOR for o, c in zip(plot_us["open"], plot_us["close"])]
        fig_us.add_trace(
            go.Bar(x=plot_us["date"], y=plot_us["volume"], name="거래량",
                   marker_color=_vc, opacity=0.6), row=2, col=1)
        fig_us.add_trace(
            go.Scatter(x=plot_us["date"], y=plot_us["vol_ma20"], name="거래량 MA20",
                       line=dict(width=1.2, color="#5e35b1"), mode="lines"), row=2, col=1)
        fig_us.add_trace(
            go.Scatter(x=plot_us["date"], y=plot_us["rsi"], name="RSI",
                       line=dict(width=1.5, color="#5e35b1"), mode="lines"), row=3, col=1)
        fig_us.add_hline(y=70, line_dash="dot", line_color=UP_COLOR, line_width=1, row=3, col=1)
        fig_us.add_hline(y=30, line_dash="dot", line_color=DOWN_COLOR, line_width=1, row=3, col=1)
        fig_us.update_layout(
            height=760, xaxis_rangeslider_visible=False,
            legend=dict(orientation="h", yanchor="bottom", y=1.02),
            margin=dict(t=60, b=20, l=10, r=10),
            hovermode="x unified",
        )
        fig_us.update_yaxes(gridcolor="rgba(128,128,128,0.15)")
        fig_us.update_xaxes(gridcolor="rgba(128,128,128,0.1)")
        st.plotly_chart(fig_us, use_container_width=True)

        render_chart_tutor(df_us, unit="달러")

        _tr = r.get("tech")
        if _tr and not getattr(_tr, "error", None):
            usc1, usc2 = st.columns([1, 2])
            with usc1:
                st.markdown("**카테고리 점수** (합의 배수 ×{:.2f})".format(_tr.confluence_mult))
                us_cat_df = pd.DataFrame(
                    [{"카테고리": k, "가중치": technical_agent.CATEGORY_WEIGHTS[k], "점수": v}
                     for k, v in _tr.cat_scores.items()]
                )
                st.dataframe(us_cat_df, hide_index=True, use_container_width=True,
                             column_config={"점수": st.column_config.NumberColumn(format="%+.2f")})
            with usc2:
                st.markdown("**개별 신호와 증거**")
                us_sig_df = pd.DataFrame(
                    [{"카테고리": s.category, "신호": s.name, "점수": s.score, "증거": s.evidence}
                     for s in _tr.signals]
                )
                st.dataframe(us_sig_df, hide_index=True, use_container_width=True,
                             column_config={"점수": st.column_config.NumberColumn(format="%+.2f")})
            for _fl in getattr(_tr, "flags", []):
                st.warning(_fl)

        # ── 멀티기간 백테스트 ─────────────────────────────────────────
        st.markdown("### 🧪 멀티기간 백테스트 (기술점수 ≥ 0.30 신호)")
        us_bt = []
        for p in r["periods"]:
            if "note" in p:
                us_bt.append({"기간": p["label"], "신호수": p["n_signals"], "승률": "—",
                              "평균수익률": "—", "초과수익": "—", "샤프": "—"})
            else:
                us_bt.append({
                    "기간": p["label"], "신호수": p["n_signals"],
                    "승률": f"{p['win_rate']:.0%}",
                    "평균수익률": f"{p['avg_return']:+.1%}",
                    "초과수익": f"{p['excess']:+.1%}" if p.get("excess") is not None else "—",
                    "샤프": f"{p['sharpe']:.2f}" if p.get("sharpe") is not None else "—",
                })
        st.dataframe(pd.DataFrame(us_bt), hide_index=True, use_container_width=True)

        if info["summary"]:
            with st.expander("🏢 사업 요약 (영문)"):
                st.write(info["summary"])

        # ── 💬 투자 귀재들의 한줄평 + 🔎 심층리서치 프롬프트 ──────────
        _usg = ss.get("regime_cache", {}).get("US") or {}
        _ugctx = {"mode": "scout", "code": _tk, "name": info["name"], "market": "US",
                  "price": _close, "score": r["score"] * 100,
                  "fund_grade": _f["grade"] if _f else None,
                  "per": _f.get("fwd_pe") if _f else info.get("per"),
                  "roe": _f.get("roe") if _f else None,
                  "regime_trend": _usg.get("trend"), "regime_vol": _usg.get("vol_label")}
        from agents import gurus as _gu
        with st.expander("💬 투자 귀재들의 한줄평 — 6가지 관점으로 다시 보기"):
            _ugcs = _gu.comments(_ugctx)
            st.markdown(f"**{_gu.tally(_ugcs)}** · 👍 긍정 / ⏸ 중립 / 👎 부정")
            ugc1, ugc2 = st.columns(2)
            for i, g in enumerate(_ugcs):
                with (ugc1 if i % 2 == 0 else ugc2):
                    st.markdown(
                        f"{g['emoji']} **{g['stance']}** · {g['icon']} {g['guru']} "
                        f"<span style='color:gray; font-size:0.8rem'>({g['style']})</span>",
                        unsafe_allow_html=True)
                    st.caption(f"“{g['line']}”")
            st.caption(_gu.DISCLAIMER)
        with st.expander("🔎 심층리서치 프롬프트 — 복사해서 Claude/ChatGPT 딥리서치에 붙여넣기"):
            st.caption("오늘 분석 데이터가 자동으로 채워져 있어요. 코드 블록 오른쪽 위 복사 버튼을 누르세요.")
            st.code(_gu.research_prompt(_ugctx), language="text")

        # ── 📤 공유 (텔레그램 · PDF) ──────────────────────────────────
        _ucap = (f"📑 {info['name']}({_tk}) 분석 — {r['run_date']}\n"
                 f"현재가 ${_close:,.2f} ({_chg:+.2f}%) · 기술점수 {r['score'] * 100:+.0f}\n"
                 + (f"펀더멘탈 {_f['score']}/100 ({_f['grade']})\n" if _f else "")
                 + "⚠️ 투자 권유가 아닙니다")
        _uchgc = UP_COLOR if _chg >= 0 else DOWN_COLOR
        _usc = r["score"] * 100
        _uscc = UP_COLOR if _usc >= 30 else ("#f9a825" if _usc >= 0 else DOWN_COLOR)
        _um = [("현재가", f"${_close:,.2f}", f"{_chg:+.2f}%", _uchgc),
               ("기술점수", f"{_usc:+.0f}", None, _uscc)]
        if info["market_cap"]:
            _um.append(("시총", f"${info['market_cap'] / 1e9:,.0f}B", None, None))
        if info["per"]:
            _um.append(("PER", f"{info['per']:.1f}", None, None))
        if info["hi52"] and info["lo52"] and info["hi52"] > info["lo52"]:
            _um.append(("52주 위치", f"{(_close - info['lo52']) / (info['hi52'] - info['lo52']):.0%}",
                        None, None))
        if info["div_yield"]:
            _um.append(("배당", f"{info['div_yield']:.2f}%", None, None))
        _umeta = {"metrics": _um[:6]}
        if _f:
            _ugc = UP_COLOR if _f["score"] >= 60 else ("#f9a825" if _f["score"] >= 45 else DOWN_COLOR)
            _umeta["opinion"] = (f"펀더멘탈 {_f['score']}/100 · {_f['grade']}", _ugc)
            _uchips = []
            if _f.get("fwd_pe"):
                _uchips.append((f"fwd PER {_f['fwd_pe']:.1f}배", None))
            if _f.get("ev_ebitda"):
                _uchips.append((f"EV/EBITDA {_f['ev_ebitda']:.1f}", None))
            if _f.get("fcf_yield") is not None:
                _uchips.append((f"FCF수익률 {_f['fcf_yield']:.1f}%", None))
            if _f.get("roe") is not None:
                _uchips.append((f"ROE {_f['roe']:.0f}%", None))
            if _f.get("rev_g") is not None:
                _uchips.append((f"매출성장 {_f['rev_g']:+.0f}%", None))
            if _f.get("sh_yield") is not None:
                _uchips.append((f"주주환원 {_f['sh_yield']:.1f}%", None))
            if _uchips:
                _umeta["chips"] = _uchips
        _usecs = [("기업 개요", [f"{_sec} · {info['industry'] or '—'}"])]
        if r.get("wiki"):
            _usecs[0][1].append(re.sub(r"<[^>]+>", "", str(r["wiki"])))
        if _f and _f.get("narrative"):
            _usecs.append(("펀더멘탈 해석", [str(_f["narrative"])]))
        render_share(f"us_{_tk}", f"{info['name']}({_tk}) 분석", _ucap, _usecs, fig_us,
                     meta=_umeta)
    else:
        st.info("왼쪽 사이드바에 티커를 입력하고 **분석 실행**을 누르거나, 스크리너에서 → 버튼으로 이동하세요.")

elif ss.market == "US" and mode == MODE_SCREEN:
    st.title("🏆 오늘의 후보 종목 — S&P500")
    st.caption(
        "S&P500 전 종목을 yfinance로 일괄 수신 → 거래대금($) 상위 필터 → 기술점수(MA·RSI·MACD·볼린저·거래량) 랭킹. "
        "점수 엔진은 K-Trading과 동일합니다."
    )
    render_regime_banner("US")

    if us_scan_btn:
        ss.us_screener = None
        with st.status("🇺🇸 S&P500 스캔 중...", expanded=True) as status:
            bar = st.progress(0.0, text="구성종목 목록 로드 중...")
            try:
                result = us_screener.run(
                    liquidity_top=int(us_liq), n_top=int(us_top),
                    progress=lambda i, t, name: bar.progress(i / t, text=f"다운로드 {i}/{t} — {name}"),
                )
                ss.us_screener = result
                _global_store()["us_screener"] = result
                status.update(
                    label=f"✅ 완료 — {result['n_data']}종목 수신, 거래대금 상위 {result['n_liq']}종목 채점",
                    state="complete", expanded=False,
                )
            except Exception as e:
                st.error(f"스캔 오류: {e}")
                ss.us_screener = None

    usr = ss.us_screener
    if usr:
        st.markdown(
            f"**{usr['run_date']} 기준** · S&P500 {usr['n_universe']}종목 중 "
            f"{usr['n_data']}종목 수신 → 거래대금 상위 {usr['n_liq']}종목 → 기술점수 상위 {len(usr['rows'])}종목"
        )
        _w = [0.5, 0.9, 2.2, 1.1, 0.9, 1.0, 1.1, 0.5]
        _h = st.columns(_w)
        for _c, _t in zip(_h, ["순위", "티커", "종목", "섹터", "점수", "종가", "거래대금", "분석"]):
            _c.markdown(f"**{_t}**")
        for i, r in enumerate(usr["rows"], 1):
            _c = st.columns(_w)
            _c[0].write(i)
            _c[1].write(f"`{r['code']}`")
            _c[2].write(r["name"])
            _c[3].write(us_data.sector_kr(r["sector"]))
            _c[4].write(f"{r['score']:+.2f}")
            _c[5].write(f"${r['close']:,.2f}")
            _c[6].write(f"${r['value'] / 1e9:,.1f}B")
            _c[7].button("→", key=f"us_go_{r['code']}", on_click=goto_us_detail, args=(r["code"],))

        for r in usr["rows"]:
            with st.expander(f"📊 {r['code']} {r['name']} — 멀티기간 백테스트 ({r['n_days']}거래일)"):
                bt_rows = []
                for p in r["periods"]:
                    if "note" in p:
                        bt_rows.append({"기간": p["label"], "신호수": p["n_signals"],
                                        "승률": "—", "평균수익률": "—", "초과수익": "—", "샤프": "—"})
                    else:
                        bt_rows.append({
                            "기간": p["label"], "신호수": p["n_signals"],
                            "승률": f"{p['win_rate']:.0%}",
                            "평균수익률": f"{p['avg_return']:+.1%}",
                            "초과수익": f"{p['excess']:+.1%}" if p.get("excess") is not None else "—",
                            "샤프": f"{p['sharpe']:.2f}" if p.get("sharpe") is not None else "—",
                        })
                st.dataframe(pd.DataFrame(bt_rows), hide_index=True, use_container_width=True)
        st.caption("백테스트: 기술점수 ≥ 0.30 신호의 보유기간별 성과 (같은 종목 과거 데이터 기준, 참고용)")
    else:
        st.info("왼쪽 사이드바에서 **S&P500 스캔** 버튼을 눌러주세요.")

# ── 모드: 귀재의 추천 (K·USA 공통) ──────────────────────────────────────
elif mode == MODE_GURU:
    st.title("🎩 귀재의 추천")
    st.caption(
        "각 투자 대가의 **공개된 철학을 스크리닝 조건식으로 옮긴** 규칙 기반 발굴입니다 — "
        "실제 인물의 추천·자문이 아니며, 어떤 조건으로 뽑았는지 카드마다 공개합니다. "
        f"유니버스: {'거래대금 상위 국장 종목' if ss.market == 'KR' else 'S&P500'} (추천 포트폴리오와 동일 데이터)"
    )
    render_regime_banner(ss.market)

    if guru_btn:
        from agents import guru_picks
        with st.status("🎩 귀재 스캔 중... (1~2분)", expanded=True) as _gs:
            _gbar = st.progress(0.0)
            try:
                _gres = guru_picks.run(
                    ss.market,
                    progress=lambda i, t, n: _gbar.progress(min(i / t, 1.0), text=f"{i}/{t} — {n}"),
                )
                ss.guru_picks[ss.market] = _gres
                _gs.update(label="✅ 스캔 완료", state="complete", expanded=False)
            except Exception as e:
                st.error(f"스캔 실패: {e}")

    _gp = ss.guru_picks.get(ss.market)
    if _gp:
        st.markdown(f"**{_gp['run_date']} 기준** · 유니버스 {_gp['n_universe']}종목 스캔")
        _risk = risk_flags.load() if ss.market == "KR" else None    # 경고 표시는 국장 종목만
        _gcol1, _gcol2 = st.columns(2)
        for _gi, _gd in enumerate(_gp["gurus"]):
            with (_gcol1 if _gi % 2 == 0 else _gcol2):
                with st.container(border=True):
                    st.markdown(f"### {_gd['icon']} {_gd['guru']} <span style='color:gray; font-size:0.85rem'>({_gd['style']})</span>",
                                unsafe_allow_html=True)
                    st.caption(f"“{_gd['one']}”")
                    if _gd["picks"]:
                        for _pk in _gd["picks"]:
                            _pc1, _pc2 = st.columns([1, 5])
                            if ss.market == "US":
                                _pc1.button("🔍", key=f"gp_{_gd['guru']}_{_pk['code']}",
                                            on_click=goto_us_detail, args=(_pk["code"],))
                            else:
                                _pc1.button("🔍", key=f"gp_{_gd['guru']}_{_pk['code']}",
                                            on_click=goto_detail, args=(_pk["code"],))
                            _pc2.markdown(f"**{_pk['name']}** `{_pk['code']}`"
                                          f"{risk_chip(_pk['code'], _risk) if _risk else ''}  \n"
                                          f"<span style='color:gray; font-size:0.82rem'>{_pk['why']}</span>",
                                          unsafe_allow_html=True)
                    else:
                        st.caption("오늘은 이 조건을 만족하는 종목이 없습니다 — 억지로 뽑지 않습니다.")
                    st.caption(f"📐 선정 조건: {_gd['rule']}")
        if _risk:
            render_risk_notes([(_pk["code"], _pk["name"]) for _gd in _gp["gurus"] for _pk in _gd["picks"]], _risk)
        st.caption(
            "⚠️ 재미와 관점 환기용 규칙 기반 스크리닝입니다. 🔍를 눌러 종목분석으로 검증한 뒤 판단하세요. "
            "투자 권유가 아니며 최종 판단과 책임은 본인에게 있습니다."
        )
    else:
        st.info("왼쪽 사이드바에서 **🎩 귀재 스캔 실행**을 눌러주세요. 6인의 스타일별 종목이 각 3개씩 나옵니다.")

# ── 모드: 종목 분석 ─────────────────────────────────────────────────────
elif mode == MODE_DETAIL:
    if ss.get("nav_from"):
        st.button(f"← {ss['nav_from']} 결과로 돌아가기", on_click=nav_go_back)
    st.title("한국 주식 멀티 에이전트 분석")
    st.caption("Agent 1 (뉴스/공시) → Agent 2 (기술 4축) → Agent 3 (펀더멘탈) → Agent 4 (전략 종합)")
    render_market_brief("KR")
    render_fortune()

    target, force = None, False
    if run_btn:
        _q = code_in.strip()
        if re.fullmatch(r"\d{4,6}", _q):
            target, force = _q, True
            ss.kr_candidates = None
        else:
            # 이름 검색 → 단일이면 바로 분석, 복수면 후보 선택
            _cands = stock_search.search(_q, market="KR")
            if len(_cands) == 1:
                target, force = _cands[0]["code"], True
                ss.kr_candidates = None
            elif _cands:
                ss.kr_candidates = {"query": _q, "items": _cands}
            else:
                st.warning(f"'{_q}' 검색 결과가 없습니다. 이름 또는 6자리 코드를 확인해 주세요.")
                ss.kr_candidates = None
    pending = ss.pop("pending", None)
    if pending:
        target, force = pending, False

    _kc = ss.get("kr_candidates")
    if _kc and not target:
        st.markdown(f"**'{_kc['query']}' 검색 결과** — 분석할 종목을 선택하세요:")
        for c in _kc["items"]:
            st.button(f"🔍 {c['name']}  ·  {c['code']}  ·  {c['exchange']}",
                      key=f"krs_{c['code']}", on_click=goto_detail, args=(c["code"],))

    if target:
        code6 = re.sub(r"\D", "", target).zfill(6)
        if force or code6 not in ss.results:
            ss.results[code6] = analyze(code6)
        ss.last_analyzed = code6

    if ss.last_analyzed and ss.last_analyzed in ss.results:
        cached = ss.results[ss.last_analyzed]
        # cached = (news, tech, fund, strat, comm) — v4 튜플
        if len(cached) == 5:
            news, tech, fund, strat, comm = cached
        else:
            # 구버전 캐시 (news, tech, strat, comm) 호환
            news, tech, strat = cached[:3]
            fund = None
            comm = cached[3] if len(cached) > 3 else None
        if strat.error:
            st.error(strat.error)
        else:
            render_analysis(news, tech, fund, strat, comm)
    else:
        st.info("왼쪽 사이드바에서 종목코드를 입력하고 **에이전트 분석 실행** 버튼을 눌러주세요.")

# ── 모드: 오늘의 후보 종목 ──────────────────────────────────────────────
elif mode == MODE_SCREEN:
    st.title("🏆 오늘의 후보 종목")
    st.caption("1단계: 거래대금 상위 종목 근사 기술 점수 → 2단계: 상위 종목 뉴스+펀더멘탈 풀 분석 → 합산 점수 랭킹")
    render_regime_banner("KR")

    if scan_btn:
        with st.status("전 시장 스캔 중...", expanded=True) as status:
            bar1 = st.progress(0.0, text="1단계 준비 중...")
            cands = screener.stage1(
                n_liq,
                progress=lambda i, t, l: bar1.progress(i / t, text=f"1단계 기술 필터 {i}/{t} — {l}"),
            )
            st.write(f"→ 1단계 완료: {len(cands)}종목 점수 계산, 상위 {n_full}종목 풀 분석 진행")
            bar2 = st.progress(0.0, text="2단계 준비 중...")
            final = screener.stage2(
                cands, n_full,
                progress=lambda i, t, l: bar2.progress(i / t, text=f"2단계 풀 분석 {i}/{t} — {l}"),
            )
            status.update(label=f"스캔 완료 ✅ — 후보 {len(final)}종목", state="complete", expanded=False)
        try:
            top_search = community.top_searched()
        except Exception:
            top_search = []
        ss.screener = {"final": final, "params": (n_liq, n_full), "top_search": top_search}
        _global_store()["screener"] = ss.screener
        for c in final:
            ss.results[c.code] = (c.news, c.tech, c.fund, c.strat, c.comm)

    sc = ss.screener
    if not sc:
        st.info("왼쪽 사이드바에서 **오늘의 후보 스캔** 버튼을 눌러주세요. "
                "1단계는 종목당 요청 1번이라 1~2분 내에 끝납니다.")
    else:
        final = sc["final"]
        st.markdown(f"**풀 분석 {len(final)}종목 — 합산 점수 순** "
                    f"(1단계 {sc['params'][0]}종목 → 2단계 {sc['params'][1]}종목)")

        widths = [0.4, 1.8, 1.0, 0.9, 0.9, 1.1, 1.4, 1.3, 0.65, 0.65, 0.65]
        hdr = st.columns(widths)
        for col, label in zip(hdr, ["#", "종목", "현재가", "합산", "기술/펀더", "등급/의견",
                                     "커뮤니티", "매수가/손절", "상세", "📊", "💼"]):
            col.markdown(f"**{label}**")

        _risk = risk_flags.load()
        for i, c in enumerate(final, 1):
            s = c.strat
            color = score_color(s.combined_score)
            buzz = ""
            if c.comm is not None:
                parts = []
                if c.comm.search_rank:
                    parts.append(f"🔥{c.comm.search_rank}위")
                if c.comm.board_ratio is None and c.comm.board_today:
                    parts.append("토론급증")
                elif c.comm.board_ratio and c.comm.board_ratio >= 2:
                    parts.append(f"×{c.comm.board_ratio}")
                buzz = " · ".join(parts) or "-"
            cols = st.columns(widths)
            cols[0].markdown(f"<div class='rank-row'>{i}</div>", unsafe_allow_html=True)
            cols[1].markdown(f"<div class='rank-row'><b>{c.name}</b> <span style='color:gray; font-size:0.8rem'>{c.code}</span>"
                             f"{risk_chip(c.code, _risk)}</div>",
                             unsafe_allow_html=True)
            cols[2].markdown(f"<div class='rank-row'>{c.tech.price:,.0f}</div>", unsafe_allow_html=True)
            cols[3].markdown(
                f"<div class='rank-row' style='color:{color}; font-weight:800; font-size:1.05rem'>{s.combined_score}</div>",
                unsafe_allow_html=True,
            )
            cols[4].markdown(
                f"<div class='rank-row' style='font-size:0.82rem;'>{s.score100} / {s.fund_score}</div>",
                unsafe_allow_html=True,
            )
            cols[5].markdown(f"<div class='rank-row'>{s.grade} <span style='color:gray; font-size:0.82rem'>({s.opinion})</span></div>",
                             unsafe_allow_html=True)
            cols[6].markdown(f"<div class='rank-row' style='font-size:0.82rem'>{buzz}</div>", unsafe_allow_html=True)
            cols[7].markdown(f"<div class='rank-row' style='font-size:0.82rem'>{s.buy_price:,.0f} / {s.stop_loss:,.0f}</div>",
                             unsafe_allow_html=True)
            cols[8].button("→", key=f"detail_{c.code}", on_click=goto_detail, args=(c.code,))
            if cols[9].button("📊", key=f"bt_{c.code}", help="멀티기간 백테스트"):
                ss.bt_open = None if ss.bt_open == c.code else c.code
                ss.pf_quick_add = None
            if cols[10].button("💼", key=f"pf_{c.code}", help="포트폴리오에 추가"):
                ss.pf_quick_add = None if ss.pf_quick_add == c.code else c.code
                ss.bt_open = None

        st.caption("합산 점수 = 기술 60% + 펀더멘탈 40%. 📊 백테스트 · 💼 포트폴리오 추가")
        render_risk_notes([(c.code, c.name) for c in final], _risk)

        # ── 백테스트 패널 ────────────────────────────────────────────────
        if ss.bt_open:
            bt_code = ss.bt_open
            bt_name = next((c.name for c in final if c.code == bt_code), bt_code)
            bt_price = next((c.tech.price for c in final if c.code == bt_code), 0)
            st.divider()
            st.markdown(f"### 📊 백테스트 — {bt_name} ({bt_code})")
            st.caption("기술점수 ≥ 0.30 신호 발생일 종가 진입 → 각 기간 후 종가 청산 (무손절·무목표 순수 보유 시뮬레이션) | 데이터: 최근 2.5년치 일봉")

            if bt_code not in ss.bt_cache:
                with st.spinner(f"{bt_name} 2.5년 데이터 로드 & 시뮬레이션 중..."):
                    from agents import backtest as _bt
                    try:
                        ss.bt_cache[bt_code] = _bt.run_multiperiod_for_code(bt_code)
                    except Exception as e:
                        st.error(f"백테스트 오류: {e}")
                        ss.bt_cache[bt_code] = None

            bt_res = ss.bt_cache.get(bt_code)
            if bt_res:
                total_days = bt_res["total_days"]
                periods = bt_res["periods"]
                st.caption(f"사용 데이터: {total_days}거래일 | 신호 기준: 기술점수 ≥ {bt_res['threshold']}")

                # 통계 테이블
                rows = []
                for p in periods:
                    if "note" in p:
                        rows.append({"기간": p["label"], "신호수": p["n_signals"],
                                     "승률": "—", "평균수익률": "—", "초과수익": "—",
                                     "샤프": "—", "평균상승": "—", "평균하락": "—",
                                     "기대값": "—"})
                    else:
                        rows.append({
                            "기간": p["label"],
                            "신호수": p["n_signals"],
                            "승률": f"{p['win_rate']:.0%}",
                            "평균수익률": f"{p['avg_return']:+.1%}",
                            "초과수익": f"{p['excess']:+.1%}" if p.get("excess") is not None else "—",
                            "샤프": f"{p['sharpe']:.2f}" if p.get("sharpe") is not None else "—",
                            "평균상승": f"{p['avg_win']:+.1%}",
                            "평균하락": f"{p['avg_loss']:+.1%}",
                            "기대값": f"{p['expectancy']:+.1%}",
                        })
                st.dataframe(pd.DataFrame(rows), hide_index=True, use_container_width=True)

                # plotly 차트
                valid_p = [p for p in periods if "note" not in p]
                if valid_p:
                    labels      = [p["label"] for p in valid_p]
                    avg_rets    = [p["avg_return"] * 100 for p in valid_p]
                    benchmarks  = [p["benchmark"] * 100 if p.get("benchmark") is not None else 0 for p in valid_p]
                    bar_colors  = ["#d32f2f" if v >= 0 else "#1565c0" for v in avg_rets]
                    fig = go.Figure()
                    fig.add_bar(name="신호 평균수익률", x=labels, y=avg_rets,
                                marker_color=bar_colors, opacity=0.85)
                    fig.add_bar(name="무신호 벤치마크", x=labels, y=benchmarks,
                                marker_color="rgba(128,128,128,0.4)")
                    fig.add_hline(y=0, line_dash="dash", line_color="gray", line_width=1)
                    fig.update_layout(
                        barmode="group", height=300,
                        margin=dict(l=0, r=0, t=20, b=0),
                        yaxis_title="수익률 (%)",
                        legend=dict(orientation="h", y=1.1),
                        plot_bgcolor="rgba(0,0,0,0)", paper_bgcolor="rgba(0,0,0,0)",
                    )
                    fig.update_yaxes(ticksuffix="%", gridcolor="rgba(128,128,128,0.15)")
                    st.plotly_chart(fig, use_container_width=True)

                with st.expander("기간별 최대상승 / 최대하락 / 변동성"):
                    risk_rows = []
                    for p in periods:
                        if "note" not in p:
                            risk_rows.append({
                                "기간": p["label"],
                                "최대 상승": f"{p['max_gain']:+.1%}",
                                "최대 하락": f"{p['max_loss']:+.1%}",
                                "변동성(σ)": f"{p['std']:.1%}",
                            })
                    if risk_rows:
                        st.dataframe(pd.DataFrame(risk_rows), hide_index=True, use_container_width=True)

        # ── 포트폴리오 빠른 추가 패널 ────────────────────────────────────
        if ss.pf_quick_add:
            qa_code  = ss.pf_quick_add
            qa_name  = next((c.name for c in final if c.code == qa_code), qa_code)
            qa_price = next((c.tech.price for c in final if c.code == qa_code), 0)
            st.divider()
            st.markdown(f"### 💼 포트폴리오 추가 — {qa_name} ({qa_code})")
            try:
                pf_list = portfolio_agent.list_portfolios()
            except Exception:
                pf_list = [portfolio_agent.DEFAULT_PORTFOLIO]
            with st.form("quick_add_form", clear_on_submit=True):
                qa1, qa2, qa3, qa4 = st.columns([2, 1.5, 1, 1.5])
                sel_pf  = qa1.selectbox("계좌", pf_list, key="qa_portfolio")
                buy_px  = qa2.number_input("매수가 (원)", min_value=1,
                                           value=int(qa_price) if qa_price else 70000,
                                           step=100, key="qa_price")
                qty     = qa3.number_input("수량", min_value=1, value=10, step=1, key="qa_qty")
                buy_dt  = qa4.text_input("매수일", placeholder="2025-01-15", key="qa_date")
                if st.form_submit_button("✅ 추가", type="primary", use_container_width=True):
                    try:
                        portfolio_agent.add_position(
                            portfolio_agent.Position(
                                code=qa_code, name=qa_name,
                                buy_price=float(buy_px), quantity=int(qty),
                                buy_date=buy_dt,
                            ),
                            portfolio=sel_pf,
                        )
                        st.success(f"{qa_name}을(를) [{sel_pf}]에 추가했습니다.")
                        ss.pf_quick_add = None
                        st.rerun()
                    except Exception as e:
                        st.error(f"추가 실패: {e}")

        if sc.get("top_search"):
            with st.expander("🔥 네이버 검색상위 30 — 지금 커뮤니티가 보고 있는 종목 (참고)"):
                ts_df = pd.DataFrame(
                    [{"순위": t.rank, "종목명": t.name, "코드": t.code, "검색비율": t.ratio}
                     for t in sc["top_search"]]
                )
                st.dataframe(ts_df, hide_index=True, use_container_width=True)
                st.caption("검색 관심은 급등주와 급락주 모두에서 치솟습니다 — 방향이 아니라 '주목도'의 지표입니다.")

# ── 모드: 포트폴리오 관리 ───────────────────────────────────────────────
elif mode == MODE_PORTFOLIO:
    _SIG_COLOR = {
        "손절": "#d32f2f", "익절": "#1565c0",
        "익절 고려": "#f57c00", "보유": "#2e7d32",
        "오류": "gray", "확인중": "gray",
    }
    ss.setdefault("pf_selected", None)

    # ── 계좌 목록 로드 ──────────────────────────────────────────────────
    try:
        portfolios = portfolio_agent.list_portfolios()
    except Exception as e:
        st.error(f"Google Sheets 연결 오류: {e}")
        portfolios = []
        st.stop()

    # 선택된 계좌가 목록에 없으면 첫 번째로 초기화
    if ss.pf_selected not in portfolios:
        ss.pf_selected = portfolios[0] if portfolios else portfolio_agent.DEFAULT_PORTFOLIO

    # ── 계좌 선택 / 관리 바 ─────────────────────────────────────────────
    st.title("💼 내 포트폴리오")

    # ── 📦 ETF 배분 포트폴리오 (검증을 통과한 방식) ──────────────────────
    ss.setdefault("alloc", None)
    with st.expander("📦 ETF 배분 포트폴리오 만들기 — KODEX 200 + TIGER 미국S&P500 (검증 통과)",
                     expanded=ss.get("alloc") is None and ss.get("reco") is None):
        st.caption(
            "국내 지수 ETF와 미국 지수 ETF를 나눠 듭니다. 두 ETF 모두 주식처럼 증권 앱에서 종목코드로 사면 됩니다 "
            "(채권·금은 넣지 않았습니다 — 검증에서 수익을 높이지 못했습니다)."
        )
        st.markdown(
            "| 2007~2026 검증 (세후) | 연수익 | 최대 낙폭 | 6개월 손실 확률 |\n|---|---|---|---|\n"
            "| KODEX 200만 보유 | +9.3% | −53% | 39% |\n"
            "| **반반 보유** | **+10.8%** | **−40%** | **26%** |\n"
            "| 12개월 강한 쪽 | +12.2% | −51% | 29% |"
        )
        st.caption(
            "실제 ETF 가격·분배금, 매매 비용 0.1%, 세금 15.4%(분배금·해외지수 ETF 매매차익) 반영. "
            "2020-08 이전 미국 쪽은 SPY×환율 근사. '강한 쪽'은 기준 기간을 6개월로 바꾸면 +9.0%로 떨어지는 민감한 규칙입니다. "
            "과거 성과가 앞으로도 이어진다는 보장은 없고, 투자 권유가 아닙니다."
        )
        ac1, ac2 = st.columns([2, 1])
        alloc_rule = ac1.radio("방식", list(etf_alloc.RULES), key="alloc_rule",
                               format_func=lambda k: etf_alloc.RULES[k])
        _acap_txt = ac2.text_input("투자금 (원)", value="5,000,000", key="alloc_cap_txt")
        alloc_cap = float(re.sub(r"[^\d]", "", _acap_txt) or 0)
        ac2.caption(f"적용: **{alloc_cap:,.0f}원**" if alloc_cap > 0 else "⚠️ 금액을 입력하세요")
        if st.button("📦 배분 계산", type="primary", key="alloc_btn", disabled=alloc_cap <= 0):
            try:
                with st.spinner("ETF 시세 조회 중..."):
                    ss.alloc = etf_alloc.build(alloc_cap, alloc_rule)
            except Exception as e:
                st.error(f"계산 실패: {e}")
                ss.alloc = None
        _al = ss.get("alloc")
        if _al:
            st.dataframe(pd.DataFrame([{
                "ETF": f"{r['name']}({r['code']})",
                "12개월 수익률": f"{r['mom']:+.1%}",
                "비중": f"{r['weight']:.0%}",
                "현재가": f"{r['price']:,.0f}원",
                "수량": r["qty"],
                "금액": f"{r['amount']:,.0f}원",
            } for r in _al["rows"]]), hide_index=True, use_container_width=True)
            st.caption(f"{_al['price_date']} 종가 기준 · {etf_alloc.RULES[_al['rule']]} · "
                       f"투자 {_al['invested']:,.0f}원 + 현금 {_al['cash']:,.0f}원")
            if not any(r["qty"] > 0 for r in _al["rows"]):
                st.info("두 ETF 모두 12개월 수익률이 마이너스라 지금은 전액 현금입니다. 매달 첫 브리핑에서 다시 점검합니다.")
            av1, av2 = st.columns([2, 1.4])
            alloc_name = av1.text_input("계좌명", value=f"배분-{_al['run_date'][5:].replace('-', '')}",
                                        key="alloc_name")
            av2.markdown("<div style='height:1.7rem'></div>", unsafe_allow_html=True)
            if av2.button("📝 모의 계좌로 저장", type="primary", key="alloc_save"):
                _an = (alloc_name or "").strip()
                if not _an or _an.startswith("_"):
                    st.warning("계좌명을 입력해 주세요 ('_'로 시작할 수 없습니다).")
                elif _an in portfolios:
                    st.warning("같은 이름의 계좌가 이미 있습니다.")
                else:
                    try:
                        portfolio_agent.add_portfolio(_an)
                        for r in _al["rows"]:
                            if r["qty"] > 0:
                                portfolio_agent.add_position(
                                    portfolio_agent.Position(
                                        code=r["code"], name=r["name"],
                                        buy_price=round(r["price"] * (1 + etf_alloc.COST)),
                                        quantity=int(r["qty"]), buy_date=_al["run_date"], market="KR"),
                                    portfolio=_an)
                        live_fund.save_config(
                            account=_an, market="KR", n_stocks=len(etf_alloc.ASSETS), rebalance_days=0,
                            weighting=etf_alloc.PREFIX + _al["rule"], start_date=_al["run_date"],
                            capital=float(_al["capital"]), cash=float(_al["cash"]))
                        ss.pf_selected = _an
                        ss.pf_goto = _an
                        ss.alloc = None
                        _fund_configs.clear()
                        st.success(f"✅ '{_an}' 저장 — 비중 점검은 아침 브리핑이 자동으로 합니다.")
                        st.rerun()
                    except Exception as e:
                        st.error(f"저장 실패: {e}")

    # ── ✨ 추천 포트폴리오 생성기 (모의투자 시작점) ──────────────────────
    ss.setdefault("reco", None)
    _rmkt = ss.market
    _runit = "$" if _rmkt == "US" else "원"
    with st.expander(
        f"✨ 종목 추천 포트폴리오 만들기 (검증 미통과) — "
        f"({'🇺🇸 S&P500' if _rmkt == 'US' else '🇰🇷 국장'})",
        expanded=False,
    ):
        if _rmkt != "US":
            st.warning(
                "이 종목 추천 규칙은 장기 검증을 통과하지 못했습니다. 2008~2026년 재현 결과 연 −12% "
                "(같은 기간 코스피 +6%), 6개월 손실 확률 60%. 아래 도움말의 '1년 백테스트' 수치는 "
                "짧은 기간 결과라 믿기 어렵습니다. 연습·관찰용으로만 쓰세요.")
        st.caption(
            "멀티팩터 랭킹(IC 검증 통과 팩터만 편입) + 상관 분산으로 종목·비중·수량까지 계산합니다. "
            "모의투자 계좌로 저장하면 손절선·목표가·신호가 자동 추적되고, 같은 표로 실전 매수도 따라할 수 있어요."
        )
        render_regime_banner(_rmkt)
        rc1, rc2, rc3 = st.columns(3)
        reco_n = rc1.slider("종목 수", 5, 15, 10, key="reco_n")
        reco_w_label = rc2.selectbox("비중 방식", list(fund_agent.WEIGHT_LABELS.values()),
                                     index=3, key="reco_w",
                                     help="기본 추천: 리스크균등(1% 룰) — 1년 백테스트에서 수익·MDD·샤프 모두 1위. "
                                          "손절 시 종목당 손실이 자본의 1%로 통제되고, 잔여는 현금 보유.")
        _cap_default = "10,000" if _rmkt == "US" else "10,000,000"
        _cap_txt = rc3.text_input(f"투자금 ({_runit})", value=_cap_default,
                                  key=f"reco_cap_txt_{_rmkt}")
        reco_cap = float(re.sub(r"[^\d]", "", _cap_txt) or 0)
        rc3.caption(f"적용: **{reco_cap:,.0f}{_runit}**" if reco_cap > 0 else "⚠️ 금액을 입력하세요")
        rg1, rg2 = st.columns([2, 1])
        reco_regime = rg1.checkbox(
            "🌦️ 레짐 반영 — 시장이 불안할수록 주식 비중을 줄이고 현금 보유", value=True, key="reco_regime",
            help="주식 비중 = 15% ÷ 지수 20일 변동성 (최대 100%). 1년 백테스트에서 최대 낙폭 −55% → −23%, "
                 "샤프 0.66 → 0.79. 대가: 수익 약 −8%p (변동성 큰 상승장에서도 비중을 줄임).",
        )
        reco_floor = rg2.selectbox(
            "최소 주식 비중", [0.0, 0.25, 0.4, 0.6, 0.7, 0.75], index=0, key="reco_floor",
            format_func=lambda v: "하한 없음 (공식 그대로)" if v == 0 else f"{v:.0%}",
            disabled=not reco_regime,
            help="하한을 두면 반등을 덜 놓치지만 폭락 방어력은 약해집니다. 백테스트는 '하한 없음' 기준.",
        )
        from agents import llm as _rllm
        _has_ai = bool(_rllm._cred("GEMINI_API_KEY"))
        reco_news = st.checkbox(
            "📰 뉴스·공시 점검 — 치명 이슈 종목은 빼고 다음 순위로 채움"
            + (" (🤖 AI 사용)" if _has_ai else " (AI 키 없음 — 공시 규칙만)"),
            value=True, key="reco_news", disabled=_rmkt == "US",
            help="선정·비중은 규칙이 그대로 하고, 최종 후보의 최근 2주 뉴스·공시 제목만 읽습니다. "
                 "횡령·거래정지·대규모 증자 같은 확정된 치명 이슈만 제외하며(최대 종목 수의 1/3), "
                 "AI가 인용한 근거 제목이 실제 수집된 제목과 다르면 제외하지 않습니다. "
                 "가벼운 악재는 빼지 않고 ⚠️ 표시만 합니다. 생성 시간이 20~40초 늘어납니다. "
                 "미장은 뉴스 수집원이 없어 아직 지원하지 않습니다.",
        )
        if st.button("🔮 추천 포트폴리오 생성", type="primary", key="reco_btn",
                     disabled=reco_cap <= 0):
            with st.status("스크리너 실행 중... (30~60초)", expanded=True) as _rs:
                _rbar = st.progress(0.0)
                try:
                    ss.reco = recommend_agent.build(
                        market=_rmkt, n_stocks=int(reco_n),
                        weighting={v: k for k, v in fund_agent.WEIGHT_LABELS.items()}[reco_w_label],
                        capital=float(reco_cap),
                        regime_adjust=bool(reco_regime), floor=float(reco_floor),
                        news_check=bool(reco_news),
                        progress=lambda i, t, n: _rbar.progress(i / t, text=f"{i}/{t} — {n}"),
                    )
                    _rs.update(label="✅ 추천 생성 완료", state="complete", expanded=False)
                except Exception as e:
                    st.error(f"생성 실패: {e}")
                    ss.reco = None

        _reco = ss.get("reco")
        if _reco and _reco["market"] == _rmkt:
            _rfmt = (lambda v: f"${v:,.2f}") if _rmkt == "US" else (lambda v: f"{v:,.0f}원")
            _rai = _reco.get("ai") or {}
            _vicon = {"ok": "✅", "caution": "⚠️"}
            reco_tbl = [{
                "종목":   f"{r['name']}({r['code']})",
                "섹터":   us_data.sector_kr(r["sector"]) if r["sector"] else "—",
                "점수":   f"{r['score']:+.2f}",
                "비중":   f"{r['weight']:.0%}",
                "현재가": _rfmt(r["price"]),
                "수량":   r["qty"],
                "금액":   _rfmt(r["amount"]),
                **({"AI 점검": _vicon.get((r.get("ai") or {}).get("verdict"), "—")}
                   if _rai.get("used") else {}),
            } for r in _reco["rows"]]
            st.dataframe(pd.DataFrame(reco_tbl), hide_index=True, use_container_width=True)
            # ── 🤖 뉴스·공시 점검 결과 ──────────────────────────────────────
            _rex_list = _rai.get("excluded") or []
            if _rex_list:
                with st.expander(f"🚫 뉴스·공시 점검으로 제외된 종목 {len(_rex_list)}개 "
                                 "(순위는 높았지만 뺐어요)", expanded=True):
                    for _x in _rex_list:
                        st.markdown(
                            f"- **{_x['name']}**({_x['code']}) · {_x['by']} 판정 — {_x['reason']}"
                            + (f"  \n  근거 제목: “{_x['evidence']}”" if _x.get("evidence") else ""))
                    st.caption("제외가 과하다고 생각되면 '뉴스·공시 점검'을 끄고 다시 생성하세요.")
            if _rai.get("used"):
                _sum = _rai.get("summary") or {}
                with st.container(border=True):
                    st.markdown("#### 🤖 AI 점검")
                    if _sum.get("summary"):
                        st.markdown(_sum["summary"])
                        if _sum.get("common_risk"):
                            st.markdown(f"**공통 위험** — {_sum['common_risk']}")
                    _nwarn = sum(1 for r in _reco["rows"]
                                 if (r.get("ai") or {}).get("verdict") == "caution")
                    with st.expander(f"종목별 편입 사유·주의점 (⚠️ 주의 {_nwarn}개)",
                                     expanded=_nwarn > 0):
                        for r in _reco["rows"]:
                            _a = r.get("ai")
                            if not _a:
                                st.markdown(f"**{r['name']}** — 점검 결과 없음")
                                continue
                            st.markdown(
                                f"{_vicon.get(_a['verdict'], '—')} **{r['name']}** — {_a.get('why', '')}"
                                + (f"  \n  ⚠️ {_a['risk']}" if _a.get("risk") else "")
                                + (f" (근거: “{_a['evidence']}”)" if _a.get("evidence") else "")
                                + (f"  \n  👀 {_a['watch']}" if _a.get("watch") else "")
                                + (f"  \n  ❔ 자료에 없던 숫자: {', '.join(_a['unverified'])}"
                                   if _a.get("unverified") else ""))
                    st.caption("AI는 최근 2주 뉴스·공시 '제목'만 읽습니다. 웹 검색·본문 열람은 하지 않으며 "
                               "계좌·투자금 정보는 보내지 않습니다. 종목 선정·비중·수량은 규칙 계산 그대로입니다.")
            elif _rai.get("checked"):
                st.caption("📰 공시 규칙 점검만 적용됨"
                           + (f" — {_rai['error']}" if _rai.get("error") else " (AI 키 없음)"))
            _fw = _reco.get("factor_weights", {})
            _fic = _reco.get("factor_ics", {})
            _fnames = {"tech": "기술점수", "lowvol": "저변동성", "resmom": "잔차모멘텀"}
            _fw_txt = " · ".join(
                f"{_fnames[f]} {_fw.get(f, 0):.0%} (IC {_fic.get(f, 0):+.3f})"
                for f in ("tech", "lowvol", "resmom")
            )
            st.caption(
                f"{_reco['run_date']} 기준 · 투자 {_rfmt(_reco['invested'])} + 현금 {_rfmt(_reco['cash'])} · "
                f"{fund_agent.WEIGHT_LABELS.get(_reco['weighting'], _reco['weighting'])}"
            )
            _rvol = _reco.get("regime_vol")
            if _reco.get("regime_adjust") and _rvol:
                _rex = _reco.get("exposure", 1.0)
                st.info(
                    f"🌦️ **레짐 반영**: 지수 변동성 {_rvol:.0%} → 주식 **{_rex:.0%}** / 현금 {1 - _rex:.0%}"
                    + (" (변동성 낮음 — 축소 없음)" if _rex >= 0.999 else
                       " · 변동성이 내려가면 다음 추천·리밸런싱에서 주식 비중이 다시 늘어납니다.")
                )
            elif _rvol:
                st.caption(f"🌦️ 레짐 미반영 (현재 지수 변동성 {_rvol:.0%} — 반영 시 주식 "
                           f"{regime.exposure(_rvol):.0%})")
            _ts = _reco.get("trap_skipped") or []
            if _ts:
                with st.expander(f"🚨 이익 급감·적자 전환으로 제외된 종목 {len(_ts)}개 (순위는 높았지만 뺐어요)"):
                    for _t in _ts:
                        st.markdown(f"- **{_t['name']}**({_t['code']}) — {_t['reason']}")
                    st.caption("순위 팩터가 전부 주가 기반이라, 재무가 꺾이는 종목은 따로 걸러냅니다. "
                               "올해·다음 분기 전망까지만 반영되며 내년 전망은 포함되지 않습니다.")
            _is = _reco.get("industry_skipped") or []
            if _reco.get("industry_cap"):
                st.caption(
                    f"🏭 업종 한도: 같은 업종 최대 {_reco['industry_cap']}종목"
                    + (f" — 한도 초과로 제외: {', '.join(_is[:6])}" if _is else " — 초과 종목 없음")
                    + " (한 업종 급락이 계좌 전체로 번지는 것을 막습니다)")
            if _fw:
                _cs = _reco.get("corr_skipped") or []
                st.caption(
                    f"🧠 멀티팩터 랭킹 — 적용 가중치: {_fw_txt} · "
                    f"최근 1년 IC(예측력)가 양수인 팩터만 자동 편입, 유니버스 {_reco.get('n_ranked', '?')}종목 채점"
                    + (f" · 🔗 상관 분산: 동행 클러스터 초과로 {len(_cs)}종목 제외" if _cs else " · 🔗 상관 분산 적용")
                    + " · ⚠️ 투자 권유가 아닙니다."
                )
            reco_fund = st.checkbox(
                "🏦 펀드로 운용 (4주 주기 자동 리밸런싱)", value=False, key="reco_fund",
                help="매일 아침 브리핑이 주기 도래 시 멀티팩터 랭킹을 재실행해, 버퍼 규칙(보유 종목은 "
                     "랭크 3×N 밖으로 밀릴 때만 교체)으로 자동 편출입하고 매매이력에 기록·텔레그램 통보합니다. "
                     "펀드 시뮬레이션에서 검증된 규칙 그대로입니다.",
            )
            _rprefix = "펀드" if reco_fund else "모의"
            _rname_default = f"{_rprefix}-{'US' if _rmkt == 'US' else 'K'}-{_reco['run_date'][5:].replace('-', '')}"
            sv1, sv2 = st.columns([2, 1.4])
            reco_name = sv1.text_input("계좌명", value=_rname_default, key="reco_name")
            sv2.markdown("<div style='height:1.7rem'></div>", unsafe_allow_html=True)
            _save_label = "🏦 펀드 개시" if reco_fund else "📝 모의투자 계좌로 저장"
            if sv2.button(_save_label, type="primary", key="reco_save"):
                try:
                    portfolio_agent.add_portfolio(reco_name)
                    _n_saved = 0
                    for r in _reco["rows"]:
                        if r["qty"] > 0:
                            # 실전 재현성: 수수료+슬리피지 0.3% 가산한 체결가로 기록
                            _bp = r["price"] * 1.003
                            _bp = round(_bp, 2) if _reco["market"] == "US" else round(_bp)
                            portfolio_agent.add_position(
                                portfolio_agent.Position(
                                    code=r["code"], name=r["name"],
                                    buy_price=_bp, quantity=int(r["qty"]),
                                    buy_date=_reco["run_date"], market=_reco["market"],
                                ),
                                portfolio=reco_name,
                            )
                            _n_saved += 1
                    if reco_fund:
                        live_fund.save_config(
                            account=reco_name, market=_reco["market"],
                            n_stocks=len([r for r in _reco["rows"] if r["qty"] > 0]),
                            rebalance_days=20, weighting=_reco["weighting"],
                            start_date=_reco["run_date"],
                            capital=float(_reco["capital"]),
                            cash=float(_reco["cash"]),
                            regime=bool(_reco.get("regime_adjust")),
                            floor=float(_reco.get("regime_floor") or 0),
                        )
                    ss.pf_selected = reco_name
                    ss.pf_goto = reco_name
                    _fund_configs.clear()
                    _msg =(f"✅ 펀드 '{reco_name}' 개시 — {_n_saved}종목, 4주 주기 자동 리밸런싱이 "
                            f"아침 브리핑에서 관리됩니다." if reco_fund else
                            f"✅ '{reco_name}' 계좌에 {_n_saved}종목 저장 — "
                            f"종가 + 0.3%(수수료·슬리피지)가 매수가로 기록됐습니다.")
                    st.success(_msg)
                    st.rerun()
                except Exception as e:
                    st.error(f"저장 실패: {e}")
    # 계좌 추가·이름 변경·추천 저장 뒤에 그 계좌로 이동 — 선택 상자는 자체 상태(key)가
    # 우선이라, 상자를 그리기 전에 그 상태를 직접 맞춰야 한다 (안 하면 이전 계좌에 머문다).
    _goto = ss.pop("pf_goto", None)
    if _goto in portfolios:
        ss["pf_select_box"] = _goto
        ss.pf_selected = _goto
    elif ss.get("pf_select_box") not in portfolios:
        ss.pop("pf_select_box", None)
    bar_l, bar_m, bar_r = st.columns([3, 1.5, 1.5])
    with bar_l:
        selected_pf = st.selectbox(
            "계좌 선택", portfolios,
            index=portfolios.index(ss.pf_selected) if ss.pf_selected in portfolios else 0,
            key="pf_select_box",
            label_visibility="collapsed",
        )
        ss.pf_selected = selected_pf

    with bar_m:
        with st.popover("➕ 계좌 추가"):
            new_pf_name = st.text_input("새 계좌 이름", key="new_pf_name", placeholder="B계좌")
            if st.button("만들기", key="btn_add_pf"):
                n = ss.get("new_pf_name", "").strip()
                if n and n not in portfolios:
                    try:
                        portfolio_agent.add_portfolio(n)
                        ss.pf_selected = n
                        ss.pf_goto = n
                        st.rerun()
                    except Exception as e:
                        st.error(str(e))
                elif n in portfolios:
                    st.warning("같은 이름의 계좌가 이미 있습니다.")
                else:
                    st.warning("이름을 입력해주세요.")

    with bar_r:
        with st.popover("⚙️ 계좌 관리"):
            # 입력칸 key를 계좌별로 둔다 — 하나로 쓰면 다른 계좌를 골라도 처음 계좌 이름이 남는다
            rename_val = st.text_input("이름 변경", value=selected_pf,
                                       key=f"rename_pf_val_{selected_pf}")
            _auto = ("모의", "펀드")
            if selected_pf.startswith(_auto):
                st.caption("자동집행 여부는 아래 🤖 스위치로 정합니다 (이름과 무관). "
                           "이름은 꼭 여기서 바꾸세요 — 구글 시트에서 탭 이름을 직접 바꾸면 설정이 끊깁니다.")
            if st.button("이름 변경", key="btn_rename_pf"):
                new_n = (rename_val or "").strip()
                if not new_n or new_n == selected_pf:
                    st.warning("새 이름을 입력해 주세요.")
                elif new_n in portfolios:
                    st.warning("같은 이름의 계좌가 이미 있습니다.")
                elif new_n.startswith("_"):
                    st.warning("'_'로 시작하는 이름은 쓸 수 없습니다.")
                else:
                    try:
                        portfolio_agent.rename_portfolio(selected_pf, new_n)
                        _fund_configs.clear()
                        ss.pf_selected = new_n
                        ss.pf_goto = new_n
                        st.rerun()
                    except Exception as e:
                        st.error(f"이름 변경 실패: {e}")
            st.divider()
            st.caption(f"**{selected_pf}** 계좌를 삭제합니다.")
            if st.button("🗑️ 계좌 삭제", key="btn_del_pf", type="secondary"):
                try:
                    portfolio_agent.delete_portfolio(selected_pf)
                    _fund_configs.clear()
                    ss.pf_selected = None
                    st.rerun()
                except Exception as e:
                    st.error(str(e))

    st.caption(f"손절선 = 매수가 − 1.5×ATR  |  1차 목표 = 매수가 + 2.0×ATR  |  2차 목표 = 매수가 + 3.0×ATR")
    st.divider()

    # ── 🏦 펀드 기준가 (라이브 펀드 계좌만) ──────────────────────────────
    # 이름이 아니라 펀드설정 유무로 판단 (ETF 배분 계좌·'모의-' 펀드 계좌도 표시)
    try:
        _fcfg = next((c for c in _fund_configs()
                      if str(c.get("계좌")) == selected_pf), None)
    except Exception:
        _fcfg = None
    _is_alloc = bool(_fcfg) and etf_alloc.is_alloc(_fcfg)
    if _is_alloc:
        _arule = etf_alloc.rule_of(_fcfg)
        st.info(
            f"📦 **ETF 배분 계좌** — {etf_alloc.RULES[_arule]} · 다음 점검: "
            f"{etf_alloc.next_check(_arule, str(_fcfg.get('최종리밸일') or _fcfg.get('개시일') or ''))}  \n"
            "손절·익절 규칙은 적용하지 않습니다. 아래 표의 손절선·목표가·신호는 참고용이며 자동 집행되지 않습니다. "
            "분배금 입금은 모의 장부에 반영되지 않습니다.")
    # ── 🤖 자동집행 스위치 (계좌 이름과 무관) ─────────────────────────────
    _auto_now = live_fund.auto_on(_fcfg, selected_pf)
    with st.container(border=True):
        sw1, sw2 = st.columns([3, 1.2])
        if _fcfg:
            sw1.markdown(
                ("🟢 **자동집행 중** — 아침 브리핑이 " if _auto_now else "⏸️ **자동집행 정지** — ")
                + ("비중 점검" if _is_alloc else "손절·익절, 빈자리 대체 편입, 4주 리밸런싱")
                + ("을 이 장부에 반영하고 텔레그램으로 알립니다." if _auto_now
                   else "을 하지 않고 신호 알림만 보냅니다."))
            sw1.caption("모의 장부입니다 — 실제 주문은 나가지 않습니다. 실제 계좌 운용은 🏢 실전투자에서 따로 합니다.")
            if sw2.button("⏸️ 자동집행 정지" if _auto_now else "▶️ 자동집행 시작",
                          key=f"auto_sw_{selected_pf}", type="secondary" if _auto_now else "primary",
                          use_container_width=True):
                try:
                    live_fund.set_auto(selected_pf, not _auto_now)
                    decision_log.add(selected_pf, "설정", "자동집행", "정지" if _auto_now else "시작",
                                     "앱에서 사용자가 변경")
                    decision_log.flush()
                    _fund_configs.clear()
                    _decisions.clear()
                    st.rerun()
                except Exception as e:
                    st.error(f"설정 저장 실패: {e}")
        else:
            sw1.markdown(
                ("🟢 **자동 손절·익절만 동작** (이름이 모의/펀드로 시작) — " if _auto_now else "⚪ **자동 관리 미연결** — ")
                + "리밸런싱·대체 편입·기준가 기록을 쓰려면 자동 관리를 연결하세요.")
            with sw2.popover("🔗 자동 관리 연결", use_container_width=True):
                try:
                    _cpos = portfolio_agent.load_positions(selected_pf)
                except Exception:
                    _cpos = []
                _cmkt = "US" if any(p.market == "US" for p in _cpos) else "KR"
                _ccost = sum(p.buy_price * p.quantity for p in _cpos)
                st.caption(f"현재 보유 {len(_cpos)}종목 · 매수금액 {_ccost:,.0f}")
                _cn = st.number_input("목표 종목 수", 1, 30, max(1, len(_cpos)), key=f"conn_n_{selected_pf}")
                _ccash = st.number_input("현금 (주식 외 남은 돈)", min_value=0.0, value=0.0, step=10000.0,
                                         key=f"conn_cash_{selected_pf}")
                st.caption("리밸런싱 주기 20거래일 · 연결 직후에는 **정지 상태**로 시작합니다. "
                           "초기자본 = 매수금액 + 현금으로 기록됩니다.")
                if st.button("연결", key=f"conn_btn_{selected_pf}", type="primary", disabled=not _cpos):
                    try:
                        live_fund.save_config(
                            account=selected_pf, market=_cmkt, n_stocks=int(_cn), rebalance_days=20,
                            weighting="score", start_date=pd.Timestamp.now().strftime("%Y-%m-%d"),
                            capital=_ccost + float(_ccash), cash=float(_ccash), auto=False)
                        _fund_configs.clear()
                        st.rerun()
                    except Exception as e:
                        st.error(f"연결 실패: {e}")

    # ── 🧾 판단 기록 — 왜 이렇게 판단했나 ────────────────────────────────
    try:
        _dec = _decisions(selected_pf)
    except Exception:
        _dec = []
    with st.expander(f"🧾 판단 기록 — 왜 이렇게 판단했나 ({len(_dec)}건)", expanded=False):
        if _dec:
            st.dataframe(pd.DataFrame(_dec)[["날짜", "시각", "구분", "대상", "판단", "사유"]],
                         hide_index=True, use_container_width=True)
            st.caption("자동 프로그램이 내린 매도·매수·보류와 그 근거입니다. 아침 브리핑 때마다 쌓입니다.")
        else:
            st.caption("아직 기록이 없습니다. 다음 아침 브리핑부터 매도·매수·보류 판단과 사유가 여기에 쌓입니다.")

    if True:
        if _fcfg:
            with st.expander("🏦 기준가 — 일별 NAV 추이", expanded=True):
                def _fnum(v):
                    try:
                        return float(v or 0)
                    except (TypeError, ValueError):
                        return 0.0
                _navs = live_fund.load_nav(selected_pf)
                _fcap = _fnum(_fcfg.get("초기자본"))
                _fstart = str(_fcfg.get("개시일") or "")
                _fmkt = str(_fcfg.get("시장") or "KR")
                if _fstart:
                    _fdr = live_fund.days_running(_fstart)
                    _fhead = f"📅 **개시일 {_fstart}**" + (f" (운용 D+{_fdr}일)" if _fdr is not None else "")
                    _flast_rb = str(_fcfg.get("최종리밸일") or "")
                    if _flast_rb and _flast_rb != _fstart:
                        _fhead += f" · 최근 리밸런싱 {_flast_rb}"
                    if _navs and _fcap > 0:
                        _fret = _fnum(_navs[-1].get("NAV")) / _fcap - 1
                        _fbm = live_fund.benchmark_return(_fmkt, _fstart)
                        _fhead += f"  \n설정 후 수익률 **{_fret:+.2%}**"
                        if _fbm is not None:
                            _fhead += (f" · 같은 기간 {'S&P500' if _fmkt == 'US' else 'KOSPI'} {_fbm:+.1%}"
                                       f" → 초과 **{(_fret - _fbm) * 100:+.1f}%p**")
                    st.markdown(_fhead)
                _freg_on, _freg_floor = live_fund.regime_setting(_fcfg)
                _freg_new = _freg_on if _is_alloc else st.toggle(
                    "🌦️ 리밸런싱 때 레짐 반영 (변동성 높으면 신규 매수 축소)",
                    value=_freg_on, key=f"freg_{selected_pf}",
                    help="켜면 4주 리밸런싱 때 목표 주식 비중(15% ÷ 지수 변동성)을 넘는 신규 매수를 하지 않고 "
                         "현금으로 둡니다. 이미 보유한 종목을 강제로 줄이지는 않습니다.",
                )
                if _freg_new != _freg_on:
                    try:
                        live_fund.set_regime(selected_pf, _freg_new, _freg_floor)
                        _fund_configs.clear()
                        st.toast("레짐 반영 " + ("켜짐" if _freg_new else "꺼짐"))
                    except Exception as e:
                        st.error(f"설정 저장 실패: {e}")
                if _navs:
                    _last = _navs[-1]
                    _unit = _fnum(_last.get("기준가"))
                    n1, n2, n3, n4 = st.columns(4)
                    n1.metric("기준가", f"{_unit:,.1f}" if _unit else "—",
                              f"{(_unit / 1000 - 1) * 100:+.2f}%" if _unit else None,
                              delta_color="normal" if _unit >= 1000 else "inverse")
                    n2.metric("NAV", f"{_fnum(_last.get('NAV')):,.0f}")
                    n3.metric("주식 평가액", f"{_fnum(_last.get('평가액')):,.0f}")
                    n4.metric("현금", f"{_fnum(_last.get('현금')):,.0f}")
                    _ndf = pd.DataFrame(_navs)
                    _ndf["기준가"] = pd.to_numeric(_ndf["기준가"], errors="coerce")
                    _ndf = _ndf.dropna(subset=["기준가"])
                    if len(_ndf) >= 2:
                        st.line_chart(_ndf.set_index("날짜")["기준가"])
                    st.caption(
                        f"설정일 1,000 기준 · 초기자본 {_fcap:,.0f} · "
                        f"매일 아침 브리핑이 자동 기록 ({_last.get('날짜')} 기준 {len(_navs)}일)"
                    )
                else:
                    st.caption(
                        f"초기자본 {_fcap:,.0f} · 현금 {_fnum(_fcfg.get('현금')):,.0f} — "
                        "첫 기준가는 다음 아침 브리핑부터 기록됩니다."
                    )

    # ── 포지션 로드 ─────────────────────────────────────────────────────
    try:
        positions = portfolio_agent.load_positions(selected_pf)
    except Exception as e:
        st.error(f"포지션 로드 오류: {e}")
        positions = []

    # ── 포지션 추가 폼 ─────────────────────────────────────────────────
    with st.expander("➕ 포지션 추가", expanded=len(positions) == 0):
        with st.form("add_pos_form", clear_on_submit=True):
            fc1, fc2, fc3, fc4, fc5 = st.columns([1.2, 2, 1.5, 1.2, 1.5])
            fc1.text_input("종목코드/티커", placeholder="005930 또는 AAPL", key="pf_code")
            fc2.text_input("종목명", placeholder="삼성전자", key="pf_name")
            fc3.number_input("매수가", min_value=0.01, value=70000.0, step=100.0, key="pf_price")
            fc4.number_input("수량 (주)", min_value=1, value=10, step=1, key="pf_qty")
            fc5.text_input("매수일", placeholder="2025-01-15", key="pf_date")
            submitted = st.form_submit_button("추가", type="primary", use_container_width=True)
            if submitted:
                _raw = ss.get("pf_code", "").strip()
                if re.fullmatch(r"\d{4,6}", _raw):
                    _pcode, _pmkt = _raw.zfill(6), "KR"
                elif re.fullmatch(r"[A-Za-z.\-]{1,6}", _raw):
                    _pcode, _pmkt = _raw.upper(), "US"
                else:
                    _pcode = None
                if _pcode:
                    try:
                        portfolio_agent.add_position(
                            portfolio_agent.Position(
                                code=_pcode,
                                name=ss.get("pf_name", _pcode),
                                buy_price=float(ss.get("pf_price", 0)),
                                quantity=int(ss.get("pf_qty", 0)),
                                buy_date=ss.get("pf_date", ""),
                                market=_pmkt,
                            ),
                            portfolio=selected_pf,
                        )
                        st.success(f"✅ {ss.get('pf_name', _pcode)} 추가됐습니다.")
                        st.rerun()
                    except Exception as e:
                        st.error(f"추가 실패: {e}")
                else:
                    st.warning("국장은 6자리 코드(005930), 미장은 티커(AAPL)를 입력해주세요.")

    if not positions:
        st.info(f"**{selected_pf}**에 포지션이 없습니다. 위 폼에서 추가해주세요.")
    else:
        # ── 신호 계산 ──────────────────────────────────────────────────
        with st.spinner("시세·ATR·전략점수 계산 중..."):
            signals = portfolio_agent.calc_all_signals(positions)

        # 계좌 통화: 미장 포지션 포함 시 $ 표기
        _pf_us  = any(s.market == "US" for s in signals)
        _pfmt   = (lambda v: f"${v:,.2f}") if _pf_us else (lambda v: f"{v:,.0f}원")
        _pfmt_s = (lambda v: f"${v:+,.2f}") if _pf_us else (lambda v: f"{v:+,.0f}원")
        _pnum   = (lambda v: f"{v:,.2f}") if _pf_us else (lambda v: f"{v:,.0f}")

        # ── 요약 메트릭 ────────────────────────────────────────────────
        total_invest = sum(s.buy_price * s.quantity for s in signals)
        total_eval   = sum(s.eval_amount for s in signals)
        total_pl     = total_eval - total_invest
        total_pl_pct = total_pl / total_invest * 100 if total_invest else 0

        m1, m2, m3, m4 = st.columns(4)
        m1.metric("포지션 수", f"{len(signals)}개")
        m2.metric("총 매수금액", _pfmt(total_invest))
        m3.metric("총 평가금액", _pfmt(total_eval))
        _is_fund_acct = selected_pf.startswith(("펀드", "모의")) or bool(_fcfg)
        m4.metric("보유 종목 손익" if _is_fund_acct else "총 손익",
                  _pfmt_s(total_pl), f"{total_pl_pct:+.1f}%",
                  delta_color="normal" if total_pl >= 0 else "inverse")
        if _is_fund_acct:
            st.caption(
                "ℹ️ 위 손익은 **지금 들고 있는 종목만**의 평가손익입니다. 이미 손절·청산된 종목의 실현손익과 "
                "현금은 빠져 있어요. 계좌 전체 성과는 위 🏦 기준가(설정 후 수익률) 또는 아래 🧾 매매 이력을 보세요."
            )

        if _pf_us:
            _fx = us_data.usd_krw()
            _div_total = sum(s.dividends for s in signals)
            _fx_txt = (f"환율 {_fx:,.0f}원 기준 총평가 ≈ ₩{total_eval * _fx:,.0f}" if _fx else "환율 조회 실패")
            _dv_txt = f" · 보유기간 배당 수령 ${_div_total:,.2f}" if _div_total > 0 else ""
            st.caption(f"💱 {_fx_txt}{_dv_txt} (배당은 수익률에 미포함, 별도 표시)")

        st.divider()

        # ── 신호 테이블 ────────────────────────────────────────────────
        col_w = [1.2, 2.0, 1.3, 1.3, 1.3, 1.1, 1.1, 1.6, 1.2, 1.8]
        hdr = st.columns(col_w)
        for col, label in zip(hdr, ["코드", "종목명", "매수가", "현재가", "수익률",
                                     "손절선", "목표1", "목표2", "기술점수", "신호"]):
            col.markdown(f"**{label}**")

        for sig in signals:
            color    = _SIG_COLOR.get(sig.signal, "gray")
            rp_color = "#d32f2f" if sig.return_pct >= 0 else "#1565c0"
            sc_color = "#2e7d32" if sig.strategy_score >= 30 else ("#f57c00" if sig.strategy_score >= 0 else "#d32f2f")
            row = st.columns(col_w)
            row[0].markdown(f"`{sig.code}`")
            row[1].markdown(f"**{sig.name}**")
            row[2].markdown(_pnum(sig.buy_price))
            row[3].markdown(_pnum(sig.current_price) if sig.current_price else "—")
            row[4].markdown(
                f"<span style='color:{rp_color}; font-weight:700'>{sig.return_pct:+.1f}%</span>",
                unsafe_allow_html=True,
            )
            row[5].markdown(_pnum(sig.stop_loss) if sig.stop_loss else "—")
            row[6].markdown(_pnum(sig.target1) if sig.target1 else "—")
            row[7].markdown(_pnum(sig.target2) if sig.target2 else "—")
            row[8].markdown(
                f"<span style='color:{sc_color}; font-weight:700'>{sig.strategy_score:+d}</span>",
                unsafe_allow_html=True,
            )
            row[9].markdown(
                f"<span style='color:{color}; font-weight:800'>{sig.signal}</span>",
                unsafe_allow_html=True,
            )

        # ── 상세 설명 (expander) ────────────────────────────────────────
        st.divider()
        st.markdown("**신호 상세**")
        for sig in signals:
            color    = _SIG_COLOR.get(sig.signal, "gray")
            sc_color = "#2e7d32" if sig.strategy_score >= 30 else ("#f57c00" if sig.strategy_score >= 0 else "#d32f2f")
            with st.expander(f"{sig.signal} — {sig.name}({sig.code})"):
                if sig.error:
                    st.error(sig.error)
                else:
                    d1, d2, d3 = st.columns(3)
                    d1.metric("평가금액", _pfmt(sig.eval_amount))
                    d2.metric("손익", _pfmt_s(sig.profit_loss), f"{sig.return_pct:+.1f}%",
                              delta_color="normal" if sig.profit_loss >= 0 else "inverse")
                    d3.metric("ATR(14)", _pfmt(sig.atr))
                    st.markdown(
                        f"**신호 이유**: <span style='color:{color}'>{sig.signal_reason}</span>",
                        unsafe_allow_html=True,
                    )
                    # 기술점수 게이지 (-100~+100 → 0~100 표시)
                    gauge_val = (sig.strategy_score + 100) / 200
                    st.markdown(
                        f"<span style='color:{sc_color}'>기술점수 {sig.strategy_score:+d}</span>"
                        f" <span style='color:gray; font-size:0.85rem'>(-100=강한하락, 0=중립, +100=강한상승)</span>",
                        unsafe_allow_html=True,
                    )
                    st.progress(gauge_val)
                if st.button(f"🗑️ {sig.name} 삭제", key=f"del_{sig.code}"):
                    try:
                        portfolio_agent.remove_position(sig.code, portfolio=selected_pf)
                        st.success(f"✅ {sig.name} 삭제됨")
                        st.rerun()
                    except Exception as e:
                        st.error(f"삭제 실패: {e}")

        # ── 🆘 손절 도우미 (의사결정 보조 — 권유 아님) ──────────────────
        st.divider()
        _sos = [s for s in signals if not s.error and s.current_price and s.stop_loss]
        _n_break = sum(1 for s in _sos if s.current_price <= s.stop_loss)
        with st.expander(f"🆘 손절 도우미 — 지금 팔까? 들고 갈까?"
                         + (f" (🔴 {_n_break}종목)" if _n_break else ""),
                         expanded=_n_break > 0):
            render_regime_banner("US" if _pf_us else "KR")
            st.caption(
                "판단 기준은 '얼마 잃었나'가 아니라 **미리 정해둔 규칙선**(매수가−1.5×ATR)입니다. "
                "🔴 아래 / 🟢 위. 각 종목의 💬 버튼을 누르면 투자 귀재 6인의 관점을 들을 수 있어요."
            )
            _rgc = ss.get("regime_cache", {}).get("US" if _pf_us else "KR") or {}
            _easy = {
                "🔴": "규칙선 **아래**예요. 규칙대로면 정리 대상 — 전량이 부담되면 **절반만** 파는 것도 방법입니다.",
                "🟠": "규칙선 **바로 위**. 더 밀리면 🔴이 됩니다 — 오늘은 지켜보되 내일 아침 브리핑을 꼭 확인하세요.",
                "🟡": "규칙선 위지만 힘이 약합니다. 추가 매수는 보류가 무난해요.",
                "🟢": "규칙선 위 + 흐름 유지. 지금은 건드릴 이유가 없습니다.",
            }
            for s in _sos:
                _reb = max(0.0, (s.buy_price / s.current_price - 1) * 100)
                _acct = s.profit_loss / total_invest * 100 if total_invest else 0.0
                if s.current_price <= s.stop_loss:
                    _em = "🔴"
                elif s.current_price <= s.stop_loss * 1.05:
                    _em = "🟠"
                elif s.strategy_score <= -30 and s.return_pct < 0:
                    _em = "🟡"
                else:
                    _em = "🟢"
                cL, cR = st.columns([5, 1])
                _parts = [f"수익률 **{s.return_pct:+.1f}%**"]
                if _reb > 0:
                    _parts.append(f"본전까지 **+{_reb:.1f}%** 올라야")
                _parts.append(f"계좌 전체 영향 **{_acct:+.1f}%p**")
                cL.markdown(f"{_em} **{s.name}** — " + " · ".join(_parts))
                cL.caption(_easy[_em])
                with cR.popover("💬 귀재"):
                    from agents import gurus as _gu
                    _gctx = {"mode": "hold", "code": s.code, "name": s.name,
                             "ret_pct": s.return_pct,
                             "below_stop": s.current_price <= s.stop_loss,
                             "near_stop": s.current_price <= s.stop_loss * 1.05,
                             "rebound": _reb, "acct_pct": _acct,
                             "score": s.strategy_score,
                             "regime_trend": _rgc.get("trend"), "regime_vol": _rgc.get("vol_label")}
                    _gcs = _gu.comments(_gctx)
                    st.markdown(f"**{_gu.tally(_gcs)}**")
                    st.divider()
                    for g in _gcs:
                        st.markdown(
                            f"{g['emoji']} **{g['stance']}** · {g['icon']} {g['guru']} "
                            f"<span style='color:gray; font-size:0.8rem'>({g['style']})</span>",
                            unsafe_allow_html=True)
                        st.caption(f"“{g['line']}”")
                    st.caption(_gu.DISCLAIMER)
            st.caption(
                "📊 우리 백테스트 참고: 급락 후 V자 반등장에선 일괄 손절이 성과를 깎았고, 추세 하락장에선 손절이 "
                "큰 손실을 막았습니다. 즉 '지금이 어떤 장인지'(위 배너)가 절반입니다. "
                "⚠️ 정보 정리일 뿐 투자 권유가 아니며, 최종 판단과 책임은 본인에게 있습니다."
            )

    # ── 매매 이력 (모의계좌 자동 집행 기록) ─────────────────────────────
    with st.expander("🧾 매매 이력 — 자동 집행·청산 기록"):
        st.caption("모의계좌는 매일 아침 브리핑이 손절/익절 신호를 자동 집행하고 여기에 기록합니다. (실계좌는 알림만)")
        if st.button("이력 불러오기", key="pf_trades_btn"):
            try:
                ss.pf_trades = portfolio_agent.load_trades(selected_pf)
            except Exception as e:
                st.error(f"이력 로드 실패: {e}")
                ss.pf_trades = None
        _tr_rows = ss.get("pf_trades")
        if _tr_rows:
            st.dataframe(pd.DataFrame(_tr_rows).iloc[::-1], hide_index=True, use_container_width=True)
            _pl_sum = sum(float(r.get("손익") or 0) for r in _tr_rows)
            st.caption(f"청산 {len(_tr_rows)}건 · 실현 손익 합계 {_pl_sum:+,.0f}")
        elif _tr_rows is not None:
            st.caption(f"'{selected_pf}' 계좌의 매매 이력이 없습니다.")

# ── 모드: 백데이터 검증 ─────────────────────────────────────────────────
elif mode == MODE_BACKDATA:
    from datetime import date, timedelta
    st.title("📅 백데이터 검증")
    st.caption(
        "과거 특정 날짜에 이 시스템으로 스크리닝했을 때 나왔을 종목과, 그 이후 실제 수익률을 확인합니다. "
        "기술점수(MA·RSI·MACD·볼린저·거래량) 기준으로 탐색합니다."
    )

    if bd_btn:
        ss.bd_result = None   # 캐시 초기화 후 재실행
        with st.status(f"📅 {bd_date} 기준 백데이터 시뮬레이션...", expanded=True) as status:
            bar = st.progress(0.0, text="종목 스캔 준비 중...")
            try:
                result = backdata_agent.run(
                    target_date_str=str(bd_date),
                    n_universe=bd_universe,
                    n_top=bd_top,
                    include_dart=bd_dart,
                    progress=lambda i, t, name: bar.progress(
                        i / t, text=f"{i}/{t} — {name}"
                    ),
                )
                ss.bd_result = result
                _global_store()["bd_result"] = result
                status.update(
                    label=f"✅ 완료 — {result['n_scanned']}종목 스캔, 상위 {len(result['top'])}종목",
                    state="complete", expanded=False,
                )
            except Exception as e:
                st.error(f"시뮬레이션 오류: {e}")
                ss.bd_result = None

    res = ss.bd_result
    if res:
        st.markdown(
            f"**{res['target_date']} 기준** · "
            f"탐색 {res['n_scanned']}종목 중 기술점수 상위 {len(res['top'])}종목"
        )

        # ── 요약 통계 ──────────────────────────────────────────────────
        st.markdown("#### 기간별 요약 (상위 종목 단순 평균)")
        labels  = res["period_labels"]
        summary = res["summary"]
        bm      = res["benchmark"]

        sum_rows = []
        for label in labels:
            s = summary.get(label)
            sum_rows.append({
                "기간":          label,
                "신호 평균수익률": f"{s['avg']:+.1%}" if s else "N/A",
                "초과수익":       f"{s['excess']:+.1%}" if s and s.get("excess") is not None else "N/A",
                "샤프":          f"{s['sharpe']:.2f}" if s and s.get("sharpe") is not None else "N/A",
                "승률":          f"{s['win_rate']:.0%}" if s else "N/A",
                "최고":          f"{s['max']:+.1%}" if s else "N/A",
                "최저":          f"{s['min']:+.1%}" if s else "N/A",
                "표본 수":        s["n"] if s else 0,
            })
        st.dataframe(pd.DataFrame(sum_rows), hide_index=True, use_container_width=True)

        # ── plotly 막대 차트 ──────────────────────────────────────────
        valid_sum = [
            (l, summary[l]["avg"] * 100, (bm.get(l) or 0) * 100)
            for l in labels if l in summary
        ]
        if valid_sum:
            _l, _avgs, _bms = zip(*valid_sum)
            bar_colors = ["#2e7d32" if v >= 0 else "#d32f2f" for v in _avgs]
            fig_bd = go.Figure()
            fig_bd.add_bar(name=f"신호 상위{len(res['top'])}종목 평균", x=list(_l), y=list(_avgs),
                           marker_color=bar_colors, opacity=0.85)
            fig_bd.add_bar(name="전체 종목 평균(벤치마크)", x=list(_l), y=list(_bms),
                           marker_color="rgba(128,128,128,0.4)")
            fig_bd.add_hline(y=0, line_dash="dash", line_color="gray", line_width=1)
            fig_bd.update_layout(
                barmode="group", height=300,
                margin=dict(l=0, r=0, t=20, b=0),
                yaxis_title="수익률 (%)",
                legend=dict(orientation="h", y=1.12),
                plot_bgcolor="rgba(0,0,0,0)", paper_bgcolor="rgba(0,0,0,0)",
            )
            fig_bd.update_yaxes(ticksuffix="%", gridcolor="rgba(128,128,128,0.15)")
            st.plotly_chart(fig_bd, use_container_width=True)

        # ── 종목별 수익률 테이블 ──────────────────────────────────────
        st.markdown("#### 종목별 기간별 실제 수익률")
        top = res["top"]
        tbl_rows = []
        for c in top:
            row = {
                "종목":    f"{c['name']}({c['code']})",
                "당시 종가": f"{c['entry_price']:,.0f}원",
                "기술점수":  f"{c['score']:+.2f}",
            }
            for label in labels:
                v = c["returns"].get(label)
                row[label] = f"{v:+.1%}" if v is not None else "N/A"
            tbl_rows.append(row)
        st.dataframe(pd.DataFrame(tbl_rows), hide_index=True, use_container_width=True)

        # ── DART 펀더멘탈 (선택 시) ───────────────────────────────────
        if res.get("include_dart") and res.get("dart_year"):
            st.markdown(f"#### 펀더멘탈 ({res['dart_year']}년 사업보고서 기준)")
            dart_rows = []
            for c in top:
                d = c.get("dart")
                dart_rows.append({
                    "종목":     c["name"],
                    "F-Score":  f"{d['f_score']}/9" if d else "N/A",
                    "ROA":      f"{d['roa']:+.1f}%" if d and d.get("roa") is not None else "N/A",
                    "부채비율": f"{d['debt_ratio']:.0f}%" if d and d.get("debt_ratio") is not None else "N/A",
                    "영업이익률": f"{d['op_margin']:+.1f}%" if d and d.get("op_margin") is not None else "N/A",
                    "매출성장": f"{d['revenue_growth']:+.1f}%" if d and d.get("revenue_growth") is not None else "N/A",
                    "영업이익성장": f"{d['op_profit_growth']:+.1f}%" if d and d.get("op_profit_growth") is not None else "N/A",
                })
            st.dataframe(pd.DataFrame(dart_rows), hide_index=True, use_container_width=True)
            # F-Score 상세 expander
            for c in top:
                d = c.get("dart")
                if d and d.get("f_details"):
                    with st.expander(f"F-Score 상세 — {c['name']} ({d['f_score']}/9)"):
                        for line in d["f_details"]:
                            st.caption(line)

        # ── plotly 히트맵 ─────────────────────────────────────────────
        st.markdown("#### 수익률 히트맵")
        z_vals, y_names, text_vals = [], [], []
        for c in top:
            row_z, row_t = [], []
            for label in labels:
                v = c["returns"].get(label)
                row_z.append(v * 100 if v is not None else None)
                row_t.append(f"{v:+.1%}" if v is not None else "N/A")
            z_vals.append(row_z)
            text_vals.append(row_t)
            y_names.append(c["name"])

        fig_heat = go.Figure(go.Heatmap(
            z=z_vals, x=labels, y=y_names,
            text=text_vals, texttemplate="%{text}",
            colorscale=[
                [0.0, "#1565c0"], [0.45, "#bbdefb"],
                [0.5, "#f5f5f5"],
                [0.55, "#ffcdd2"], [1.0, "#d32f2f"],
            ],
            zmid=0,
            colorbar=dict(title="수익률(%)", ticksuffix="%"),
            hovertemplate="<b>%{y}</b><br>%{x}: %{text}<extra></extra>",
        ))
        fig_heat.update_layout(
            height=max(250, len(top) * 36 + 80),
            margin=dict(l=0, r=0, t=20, b=0),
            yaxis=dict(autorange="reversed"),
            plot_bgcolor="rgba(0,0,0,0)", paper_bgcolor="rgba(0,0,0,0)",
        )
        st.plotly_chart(fig_heat, use_container_width=True)
        st.caption(
            "히트맵: 빨강=수익, 파랑=손실, 흰색=보합 · "
            "N/A=아직 미도래 · ⚠️ 생존 편향(현재 상장 종목 기준)"
        )

    else:
        st.info("왼쪽 사이드바에서 날짜를 선택하고 **백데이터 시뮬레이션 실행** 버튼을 눌러주세요.")

elif mode == MODE_FUND:
    st.title("🏦 펀드 시뮬레이션")
    st.caption(
        "설정일부터 오늘까지, 리밸런싱 시점마다 스크리너를 새로 돌려(그 시점 거래대금 상위 유니버스 재구성 → "
        "기술점수 상위 편입) 운용했을 때의 펀드 성과입니다. 기준가 1,000원 시작, 거래비용 편도 0.3% 반영."
    )

    _weight_key = {v: k for k, v in fund_agent.WEIGHT_LABELS.items()}[fd_weight]
    _rebal_days = fund_agent.REBALANCE_OPTIONS[fd_rebal]

    if fd_btn:
        ss.fund_result = None
        with st.status(f"🏦 {fd_start} 설정 펀드 시뮬레이션...", expanded=True) as status:
            bar = st.progress(0.0, text="유니버스 데이터 로드 준비 중...")
            try:
                result = fund_agent.run(
                    start_date_str=str(fd_start),
                    n_universe=fd_universe,
                    n_top=fd_top,
                    rebalance_days=_rebal_days,
                    weighting=_weight_key,
                    vol_target=0.15 if fd_voltgt else None,
                    stop_atr=2.5 if fd_stop else None,
                    market=ss.market,
                    progress=lambda i, t, name: bar.progress(
                        i / t, text=f"데이터 로드 {i}/{t} — {name}"
                    ),
                )
                try:
                    fund_agent.save_log(result)
                    result["logged"] = True
                    ss.fund_logs = None   # 다음 조회 시 새로 로드
                except Exception:
                    result["logged"] = False
                ss.fund_result = result
                _global_store()["fund_result"] = result
                status.update(
                    label=f"✅ 완료 — {result['metrics']['n_days']}거래일 운용, "
                          f"리밸런싱 {result['metrics']['n_rebalances']}회",
                    state="complete", expanded=False,
                )
            except Exception as e:
                st.error(f"시뮬레이션 오류: {e}")
                ss.fund_result = None

    fres = ss.fund_result
    if fres:
        m = fres["metrics"]
        daily = fres["daily"]
        _p = fres["params"]
        _is_us = _p.get("market") == "US"
        _bm_name = "S&P500" if _is_us else "KOSPI"
        _pxfmt = (lambda v: f"${v:,.2f}") if _is_us else (lambda v: f"{v:,.0f}")

        # ── 성과 카드 ─────────────────────────────────────────────────
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("누적수익률", f"{m['cum_return']:+.1%}")
        c2.metric(f"{_bm_name} 대비 초과", f"{m['excess']:+.1%}" if m["excess"] is not None else "N/A")
        c3.metric("최대낙폭 (MDD)", f"{m['mdd']:.1%}")
        c4.metric("샤프", f"{m['sharpe']:.2f}" if m["sharpe"] is not None else "N/A")
        _cagr = f"연환산 {m['cagr']:+.1%}" if m["cagr"] is not None else ""
        st.caption(
            f"{fres['start_date']} ~ {fres['end_date']} · {m['n_days']}거래일 · "
            f"{_cagr} · 리밸런싱 {m['n_rebalances']}회 · 평균 회전율 {m['avg_turnover']:.0%}"
            + (f" · 손절 매도 누적 {m['stop_traded']:.0%}" if m.get("n_stops") else "")
            + f" · 후보 풀 {fres['n_scanned']}종목 (리밸런싱마다 유니버스 재탐색)"
        )
        st.caption(
            f"실행 조건: {'🇺🇸 S&P500' if _is_us else '🇰🇷 국장'} · "
            f"{_p['n_top']}종목 · {_p['rebalance_days']}거래일 주기 · "
            f"{fund_agent.WEIGHT_LABELS.get(_p['weighting'], _p['weighting'])} · "
            f"변동성타겟 {'ON' if _p.get('vol_target') else 'OFF'} · "
            f"손절 {'ON' if _p.get('stop_atr') else 'OFF'}"
        )
        if fres.get("logged") is True:
            st.caption("📝 이 실행 결과가 Google Sheets `_펀드시뮬로그` 탭에 저장되었습니다.")
        elif fres.get("logged") is False:
            st.caption("⚠️ 로그 저장 실패 — Google Sheets 연결(secrets)을 확인하세요.")

        # ── 기준가 차트 (vs KOSPI) ────────────────────────────────────
        dates = [d["date"] for d in daily]
        navs  = [d["nav"] * 1000 for d in daily]
        fig_f = go.Figure()
        fig_f.add_scatter(x=dates, y=navs, name="펀드 기준가", mode="lines",
                          line=dict(color="#d32f2f", width=2))
        kospi0 = next((d["kospi"] for d in daily if d["kospi"] is not None), None)
        if kospi0:
            fig_f.add_scatter(
                x=dates,
                y=[d["kospi"] / kospi0 * 1000 if d["kospi"] is not None else None for d in daily],
                name=f"{_bm_name} (1,000 환산)", mode="lines",
                line=dict(color="rgba(128,128,128,0.7)", width=1.5, dash="dot"),
            )
        fig_f.add_hline(y=1000, line_dash="dash", line_color="gray", line_width=1)
        fig_f.update_layout(
            height=340, margin=dict(l=0, r=0, t=20, b=0),
            yaxis_title="기준가 (원)",
            legend=dict(orientation="h", y=1.1),
            plot_bgcolor="rgba(0,0,0,0)", paper_bgcolor="rgba(0,0,0,0)",
        )
        fig_f.update_yaxes(gridcolor="rgba(128,128,128,0.15)")
        st.plotly_chart(fig_f, use_container_width=True)

        # ── 날짜별 운용 현황 ──────────────────────────────────────────
        st.markdown("#### 날짜별 운용 현황")
        sel_date = st.select_slider("조회 날짜", options=dates, value=dates[-1], key="fd_sel_date")
        sel_day = next(d for d in daily if d["date"] == sel_date)
        ev = None
        for r in fres["rebalances"]:
            if r["date"] <= sel_date:
                ev = r
            else:
                break

        st.markdown(
            f"**기준가 {sel_day['nav'] * 1000:,.0f}원** "
            f"({(sel_day['nav'] - 1) * 100:+.1f}%)"
            + (f" · 주식비중 {ev['equity_frac']:.0%}" if ev else "")
        )
        if ev:
            pos_px = fres["positions_daily"].get(sel_date, {})
            h_rows = []
            for h in ev["holdings"]:
                cur = pos_px.get(h["code"])
                h_rows.append({
                    "종목":       f"{h['name']}({h['code']})",
                    "비중(설정)": f"{h['weight']:.0%}",
                    "편입일":     ev["date"],
                    "편입가":     _pxfmt(h["price"]),
                    "조회일 종가": _pxfmt(cur) if cur else "—",
                    "수익률":     f"{(cur / h['price'] - 1):+.1%}" if cur else "—",
                    "편입시 점수": f"{h['score']:+.2f}",
                })
            st.dataframe(pd.DataFrame(h_rows), hide_index=True, use_container_width=True)
            if ev["date"] == sel_date and (ev["entries"] or ev["exits"]):
                _in  = ", ".join(ev["entries"]) or "없음"
                _out = ", ".join(ev["exits"]) or "없음"
                st.caption(f"🔄 이날 리밸런싱 — 편입: {_in} · 편출: {_out}")

        # ── 손절 발동 내역 ────────────────────────────────────────────
        if fres.get("stops"):
            with st.expander(f"⛔ 손절 발동 내역 ({len(fres['stops'])}회)"):
                stop_rows = [{
                    "날짜":   s["date"],
                    "종목":   f"{s['name']}({s['code']})",
                    "편입가": _pxfmt(s["entry"]),
                    "손절가": _pxfmt(s["exit"]),
                    "손실률": f"{s['loss_pct']:+.1%}",
                } for s in fres["stops"]]
                st.dataframe(pd.DataFrame(stop_rows), hide_index=True, use_container_width=True)

        # ── 리밸런싱 히스토리 ─────────────────────────────────────────
        with st.expander(f"리밸런싱 히스토리 ({m['n_rebalances']}회)"):
            r_rows = []
            for i, r in enumerate(fres["rebalances"]):
                r_rows.append({
                    "날짜":     r["date"],
                    "보유":     ", ".join(h["name"] for h in r["holdings"]),
                    "편입":     ", ".join(r["entries"]) if i > 0 else "(최초 설정)",
                    "편출":     ", ".join(r["exits"]) or "—",
                    "회전율":   f"{r['turnover']:.0%}",
                    "주식비중": f"{r['equity_frac']:.0%}",
                })
            st.dataframe(pd.DataFrame(r_rows), hide_index=True, use_container_width=True)

        st.caption(
            "⚠️ 생존 편향(현재 상장 종목 기준) · 리밸런싱은 기술점수만 사용 (뉴스·펀더멘탈은 과거 재현 불가) · "
            "종가 체결 가정, 거래비용 편도 0.3% 반영"
        )
    else:
        st.info("왼쪽 사이드바에서 설정일과 운용 방식을 선택하고 **펀드 시뮬레이션 실행** 버튼을 눌러주세요.")

    # ── 시뮬레이션 로그 조회 ──────────────────────────────────────────────
    with st.expander("📝 시뮬레이션 로그 (지난 실행 기록 비교)"):
        if st.button("로그 불러오기", key="fd_load_logs"):
            try:
                ss.fund_logs = fund_agent.load_logs()
            except Exception as e:
                ss.fund_logs = None
                st.error(f"로그 로드 실패: {e}")
        logs = ss.get("fund_logs")
        if logs:
            df_logs = pd.DataFrame(logs).iloc[::-1]  # 최신이 위로
            st.dataframe(df_logs, hide_index=True, use_container_width=True)
            st.caption(
                f"총 {len(logs)}건 · 매 실행마다 자동 저장 · "
                "같은 기간을 비중 방식/주기만 바꿔 여러 번 돌리면 이 표에서 바로 비교할 수 있습니다."
            )
        elif logs is not None:
            st.caption("저장된 로그가 없습니다. 시뮬레이션을 실행하면 자동으로 기록됩니다.")

elif mode == MODE_DISCOUNT:
    st.title("💎 할인찬스 파인더")
    st.caption(
        "가치 대비 싸게 거래되는 종목을 찾습니다 — 저PER·저PBR(고든모형 적정가 대비) 중 "
        "재무가 건강하고(F-Score) 하락이 멈춘 종목만. 근거: Piotroski(2000) 저평가×고품질 조합."
    )
    with st.expander("📖 할인점수는 뭘 참고해서 계산하나요?"):
        st.markdown(
            "**데이터 출처** — 네이버 시총 상위 목록(PER 1차 컷), 네이버 종목 페이지"
            "(PER·업종PER·PBR·배당·분기ROE), DART 전자공시 사업보고서(F-Score·부채비율·성장률), "
            "네이버 차트 API(52주 고점·기술점수). LLM 미사용, 전부 규칙 기반.\n\n"
            "**할인점수 100점의 구성**\n"
            "- **밸류에이션 50점**: PER 절대 수준 + 업종 PER 대비 할인율(Damodaran 2012) + "
            "PBR을 고든 성장모형 적정가(ROE÷요구수익률 8%)와 비교 — 'ROE가 높은 회사는 PBR이 "
            "높아도 싼 것'을 반영\n"
            "- **품질 30점**: ROE 수준·추이 + Piotroski F-Score(수익성 4·건전성 3·효율 2, 총 9개 "
            "이진 판정) — **가치함정 방지**: 싸면서 재무가 나빠지는 회사 제거 (Piotroski 2000)\n"
            "- **안전마진 20점**: 52주 고점 대비 할인폭(10) + 바닥 안정화(10: 기술점수·20일선) — "
            "**낙하는 칼 방지**: 아직 추락 중인 종목 제외\n\n"
            "**자동 제외**: 적자(PER≤0) · F-Score ≤3(재무 악화) · 기술점수 <−30(하락 지속). "
            "제외 내역과 사유는 결과 하단에 표시됩니다."
        )

    if dc_btn:
        ss.dc_result = None
        with st.status("💎 할인찬스 탐색 중...", expanded=True) as status:
            bar = st.progress(0.0, text="시총 상위 목록 수집 중...")
            try:
                result = discount_agent.run(
                    per_max=float(dc_per_max),
                    n_scan=int(dc_scan),
                    n_top=int(dc_top),
                    progress=lambda i, t, name: bar.progress(
                        i / t, text=f"정밀 분석 {i}/{t} — {name}"
                    ),
                )
                ss.dc_result = result
                _global_store()["dc_result"] = result
                status.update(
                    label=f"✅ 완료 — 저PER 후보 {result['n_cheap']}종목 중 "
                          f"{result['n_scanned']}종목 정밀 분석",
                    state="complete", expanded=False,
                )
            except Exception as e:
                st.error(f"탐색 오류: {e}")
                ss.dc_result = None

    dres = ss.dc_result
    if dres:
        st.markdown(
            f"**{dres['run_date']} 기준** · 풀 {dres['n_pool']}종목 → "
            f"PER ≤ {dres['per_max']:.0f} 흑자 {dres['n_cheap']}종목 → "
            f"정밀 분석 {dres['n_scanned']}종목 → 통과 {len(dres['rows'])}종목 "
            f"(제외 {len(dres['excluded'])}종목)"
        )

        if not dres["rows"]:
            st.warning("조건을 통과한 종목이 없습니다. 1차 PER 컷을 높여보세요.")
        else:
            tbl = []
            _risk = risk_flags.load()
            for r in dres["rows"]:
                per_txt = f"{r['per']:.1f}" if r["per"] else "—"
                if r["per"] and r["sector_per"]:
                    rel = (r["sector_per"] - r["per"]) / r["sector_per"] * 100
                    per_txt += f" ({rel:+.0f}%)"
                tbl.append({
                    "종목":      f"{r['name']}({r['code']})",
                    "경고":      "자료 없음" if "error" in _risk else risk_flags.view(r["code"], _risk)["label"],
                    "할인점수":   r["score"],
                    "밸류":      f"{r['val_score']}/50",
                    "품질":      f"{r['qual_score']}/30",
                    "안전마진":   f"{r['margin_score']}/20",
                    "PER(업종比)": per_txt,
                    "PBR":       f"{r['pbr']:.2f}" if r["pbr"] else "—",
                    "ROE":       f"{r['roe']:.1f}%" if r["roe"] else "—",
                    "배당":      f"{r['div_yield']:.1f}%" if r["div_yield"] else "—",
                    "52주고점比": f"{r['discount52']:+.0%}",
                    "F-Score":   f"{r['f_score']}/9" if r["f_score"] is not None else "—",
                    "이익 방향":  f"{r.get('direction', 0):+d}",
                    "실적 신호":  r.get("outlook_line", ""),
                })
            st.dataframe(pd.DataFrame(tbl), hide_index=True, use_container_width=True,
                         column_config={"경고": st.column_config.TextColumn(width="medium")})
            st.caption(
                "할인점수 = 밸류에이션(50) + 품질(30) + 안전마진(20) + 이익 방향(−20~+12) + 배당 추세(0~+5) · "
                "PER 옆 괄호 = 업종 대비 할인율 · F-Score — 는 DART 미확보 · "
                "이익 급감 종목과 같은 업종 4번째 이후 종목은 제외(아래 목록)"
            )
            render_risk_notes([(r["code"], r["name"]) for r in dres["rows"]], _risk)

            # ── 종목별 상세 ───────────────────────────────────────────
            for r in dres["rows"]:
                with st.expander(f"💎 {r['name']} — 할인점수 {r['score']} · {r['close']:,.0f}원"):
                    if "error" not in _risk:
                        render_risk_box(r["code"])
                    if r.get("narrative"):
                        st.info(f"🧾 {r['narrative']}")
                    st.write(r["summary"])
                    st.caption(f"안전마진: {r['margin_reason']} · 데이터: {r['data_quality']}")
                    if r["f_details"]:
                        for line in r["f_details"]:
                            st.caption(line)
                    st.button("🔍 종목 분석으로 이동", key=f"dc_go_{r['code']}",
                              on_click=goto_detail, args=(r["code"],))

        if dres["excluded"]:
            with st.expander(f"🚫 제외된 종목 ({len(dres['excluded'])}건) — 싸 보여도 거른 이유"):
                for e in dres["excluded"]:
                    st.caption(f"- **{e['name']}**({e['code']}): {e['reason']}")
    else:
        st.info("왼쪽 사이드바에서 조건을 정하고 **할인찬스 탐색** 버튼을 눌러주세요.")

elif mode == MODE_REAL:
    from agents import kis as kis_api, real_fund
    st.title("🏢 실전투자")
    st.caption("실제 증권 계좌를 독립적으로 운용합니다 — 설계 → 판단 → 집행 → 감시. "
               "모의 계좌(💼 포트폴리오)·아침 브리핑과는 별개이며, 기준은 항상 증권사의 실제 잔고입니다.")

    @st.cache_data(ttl=30, show_spinner=False)
    def _rf_cfg() -> dict:
        try:
            return {**real_fund.cfg(fresh=True), "live_sw": broker_sync.setting("실전주문").upper() == "Y", "err": ""}
        except Exception as e:
            return {"rule": "", "auto": False, "start": "", "start_nav": 0.0, "last": "", "halt": True,
                    "live_sw": False, "err": type(e).__name__}

    @st.cache_data(ttl=60, show_spinner=False)
    def _rf_logs() -> dict:
        out = {}
        for k, fn in (("orders", lambda: broker_sync.load_orders(real_fund.ACCOUNT, limit=100)),
                      ("decisions", lambda: decision_log.load(real_fund.ACCOUNT, limit=100)),
                      ("settings", lambda: [r for r in decision_log.load("전체", limit=30)]),
                      ("nav", real_fund.load_nav)):
            try:
                out[k] = fn()
            except Exception:
                out[k] = []
        return out

    def _rf_refresh(keep_snap: bool = False) -> None:
        _rf_cfg.clear(); _rf_logs.clear(); _decisions.clear()
        if not keep_snap:
            ss.pop("rf_judge", None)

    def _rf_set(label: str, action: str, fn) -> None:
        """스위치 변경 + 기록. 사용자가 버튼을 눌렀을 때만 호출된다."""
        try:
            fn()
            decision_log.add("전체", "설정", label, action, "실전투자 화면에서 사용자가 변경")
            decision_log.flush()
            _rf_refresh(); st.rerun()
        except Exception as e:
            st.error(f"변경 실패: {e}")

    _rc = _rf_cfg()
    _master = broker_sync.master_lock()
    _live = (_master == "Y") or (_master == "" and _rc["live_sw"])
    _has_key = kis_api.configured("real")
    if _rc["err"]:
        st.error(f"설정 시트를 읽지 못했습니다 ({_rc['err']}) — 안전을 위해 정지 상태로 취급합니다.")
    if not _has_key:
        st.warning("한국투자증권 실전 키가 없습니다 (secrets의 KIS_REAL_APP_KEY · KIS_REAL_APP_SECRET · KIS_REAL_ACCOUNT).")

    hb1, hb2 = st.columns([1, 3])
    if hb1.button("🔄 실제 잔고로 판단 새로고침", key="rf_refresh", disabled=not _has_key, use_container_width=True):
        with st.spinner("증권사 조회 중... (5~10초)"):
            ss["rf_judge"] = {**real_fund.judge(), "at": pd.Timestamp.now().strftime("%H:%M:%S")}
    _j = ss.get("rf_judge")
    hb2.caption(f"조회 시각 {_j['at']} — 조회만 하며 주문은 내지 않습니다." if _j
                else "버튼을 누르면 실제 잔고를 읽어 오늘의 판단을 계산합니다 (조회만, 주문 없음).")
    if _j and _j.get("error"):
        st.error(_j["error"])

    tb_now, tb_design, tb_judge, tb_exec, tb_watch = st.tabs(["📊 현황", "📐 설계", "🧠 판단", "📤 집행", "🛡️ 감시"])

    # ── 현황 ───────────────────────────────────────────────────────────
    with tb_now:
        _on_all = bool(_rc["rule"]) and _rc["auto"] and _live and not _rc["halt"]
        s1, s2, s3, s4 = st.columns(4)
        s1.metric("운용 규칙", {"half": "반반 보유", "mom12": "12개월 모멘텀"}.get(_rc["rule"], "미설정"))
        s2.metric("자동집행", "🟢 가동" if _rc["auto"] else "⏸️ 정지")
        s3.metric("실전 주문", "🔓 열림" if _live else "🔒 잠김")
        s4.metric("비상 정지", "🛑 켜짐" if _rc["halt"] else "꺼짐")
        if _on_all:
            st.success("자동 운용 중 — 평일 09:12에 판단하고, 주문이 필요한 날에만 주문합니다.")
        else:
            _need = [t for t, ok in (("📐 설계에서 운용 규칙 정하기", bool(_rc["rule"])),
                                     ("🛡️ 감시에서 자동집행 시작", _rc["auto"]),
                                     ("🛡️ 감시에서 실전 주문 잠금 해제", _live),
                                     ("🛡️ 감시에서 비상 정지 해제", not _rc["halt"])) if not ok]
            st.info("지금은 주문이 나가지 않습니다. 남은 일: " + " → ".join(_need))
        if _j and not _j.get("error"):
            n1, n2, n3 = st.columns(3)
            n1.metric("운용자산", f"{_j['base']:,.0f}",
                      f"{_j['base'] / _rc['start_nav'] - 1:+.2%} (개시 대비)" if _rc["start_nav"] else None)
            n2.metric("예수금 (D+2)", f"{_j['cash']:,.0f}")
            n3.metric("오늘의 판단", _j["trigger"] or "보유 유지")
            _held = [r for r in _j["rows"] if r["보유"]]
            if _held:
                st.dataframe(pd.DataFrame(_held)[["종목", "보유", "평균단가", "현재가", "평가액", "수익률%",
                                                  "현재 비중%", "목표 비중%"]],
                             hide_index=True, use_container_width=True)
            else:
                st.caption("보유 중인 운용 ETF가 없습니다.")
        _nav = _rf_logs()["nav"]
        if len(_nav) >= 2:
            _nd = pd.DataFrame(_nav)
            _nd["날짜"] = pd.to_datetime(_nd["날짜"])
            _b0 = _nd.iloc[0]
            _fig = go.Figure()
            _fig.add_scatter(x=_nd["날짜"], y=_nd["운용자산"] / _b0["운용자산"] * 100, name="실전투자")
            if _b0["KODEX200"]:
                _fig.add_scatter(x=_nd["날짜"], y=_nd["KODEX200"] / _b0["KODEX200"] * 100, name="KODEX 200",
                                 line=dict(dash="dot"))
            _fig.update_layout(height=280, margin=dict(l=10, r=10, t=10, b=10), yaxis_title="개시일 = 100")
            st.plotly_chart(_fig, use_container_width=True)
            st.caption("입금·출금이 있으면 그만큼 선이 어긋납니다 (입출금 보정은 하지 않습니다).")
        elif _rc["start"]:
            st.caption(f"개시일 {_rc['start']} · 기준가 기록이 이틀 이상 쌓이면 추이 그래프가 나옵니다.")

    # ── 설계 ───────────────────────────────────────────────────────────
    with tb_design:
        st.markdown("**운용 규칙** — 과거 검증(2007~2026, 실제 ETF 가격·분배금·비용·세금 반영)을 통과한 것만 고를 수 있습니다.")
        st.dataframe(pd.DataFrame([
            {"규칙": "반반 보유 (연 1회 비중 맞춤)", "연 수익률(세후)": "10.8%", "최대 낙폭": "-40%",
             "6개월 뒤 KOSPI보다 나았던 비율": "61%", "6개월 뒤 손실이던 비율": "26%",
             "조건을 바꿨을 때": "결과가 비슷하게 유지됨"},
            {"규칙": "12개월 강한 쪽 보유 (월 1회 점검)", "연 수익률(세후)": "12.2%", "최대 낙폭": "-51%",
             "6개월 뒤 KOSPI보다 나았던 비율": "53%", "6개월 뒤 손실이던 비율": "29%",
             "조건을 바꿨을 때": "기준 기간에 따라 9.0~14.5%로 흔들림"}]),
            hide_index=True, use_container_width=True)
        st.caption("과거 성과가 앞으로를 보장하지 않습니다. 두 규칙 모두 -40% 이상 떨어진 구간이 있었습니다. "
                   "종목 고르기 규칙 7가지는 검증을 통과하지 못해 목록에 없습니다.")
        _rules = list(etf_alloc.RULES)
        _pick = st.radio("운용 규칙", _rules, index=_rules.index(_rc["rule"]) if _rc["rule"] in _rules else 0,
                         format_func=lambda r: etf_alloc.RULES[r], key="rf_rule_pick", horizontal=True)
        if st.button("이 규칙으로 저장", key="rf_rule_save", disabled=_pick == _rc["rule"]):
            _rf_set("운용 규칙", etf_alloc.RULES[_pick], lambda: real_fund.set_rule(_pick))
        st.markdown(
            f"- **운용 금액**: 따로 정하지 않습니다. 매번 실제 계좌의 **예수금 + 운용 ETF 평가액** 전체를 기준으로 계산합니다.\n"
            f"- **운용 대상**: KODEX 200(069500), TIGER 미국S&P500(360750). 다른 보유 종목은 건드리지 않습니다.\n"
            f"- **주문이 나가는 날**: 최초 편입, 정기 점검일, 예수금이 운용자산의 {real_fund.CASH_TRIGGER:.0%}를 넘을 때(추가 입금·분배금).\n"
            f"- **남겨 두는 현금**: 약 {real_fund.BUFFER:.0%} (지정가 여유와 수수료 몫).\n"
            f"- **손절·익절**: 없습니다. 검증한 규칙에 없던 동작은 넣지 않았습니다.\n"
            f"- **개시일**: {_rc['start'] or '아직 시작 전'} · **마지막 점검**: {_rc['last'] or '—'} · "
            f"**다음 점검**: {real_fund.next_check(_rc['rule'], _rc['last']) if _rc['rule'] else '—'}")

    # ── 판단 ───────────────────────────────────────────────────────────
    with tb_judge:
        if not _j or _j.get("error"):
            st.caption("위의 '실제 잔고로 판단 새로고침'을 누르면 오늘의 판단이 나옵니다.")
        else:
            st.markdown(f"### {_j['trigger'] or '보유 유지'}")
            st.write(_j["why"] or "운용 규칙이 정해지지 않아 판단할 수 없습니다.")
            for _n in _j["notes"]:
                st.caption(f"ℹ️ {_n}")
            st.dataframe(pd.DataFrame(_j["rows"])[["종목", "현재가", "보유", "미체결", "현재 비중%", "목표 비중%",
                                                    "목표 수량", "주문"]],
                         hide_index=True, use_container_width=True)
            st.caption(f"운용자산 {_j['base']:,.0f} = 예수금 {_j['cash']:,.0f} + 운용 ETF 평가액. "
                       "주문 칸: +는 매수, −는 매도 수량 (0이면 오늘 주문 없음).")
        _dl = _rf_logs()["decisions"]
        st.markdown(f"**판단·집행 기록** ({len(_dl)}건)")
        if _dl:
            st.dataframe(pd.DataFrame(_dl).drop(columns=["계좌"], errors="ignore"), hide_index=True,
                         use_container_width=True)
        else:
            st.caption("아직 기록이 없습니다. 자동 실행이 돌면 매일 한 줄씩 쌓입니다.")

    # ── 집행 ───────────────────────────────────────────────────────────
    with tb_exec:
        if not _j or _j.get("error"):
            st.caption("위의 '실제 잔고로 판단 새로고침'을 누르면 주문 계획이 나옵니다.")
        else:
            if _j["orders"]:
                st.dataframe(pd.DataFrame([
                    {"구분": real_fund.SIDE[o["side"]], "종목": o["name"], "수량": o["qty"],
                     "기준가": round(o["ref"]), "주문가": o.get("limit", "시장가"), "금액(약)": round(o["amount"])}
                    for o in _j["orders"]]), hide_index=True, use_container_width=True)
                st.caption("매수는 현재가 +1.5% 지정가, 매도는 시장가입니다. 매수 수량은 주문가능금액에 맞춰 줄어들 수 있습니다.")
            else:
                st.success("오늘 낼 주문이 없습니다.")
            for _s in _j["skipped"]:
                st.warning(f"보류: {real_fund.SIDE[_s['side']]} {_s['name']} {_s['qty']}주 — {_s['why']}")
            if _j["blocked"]:
                st.info("주문 안 나감 — " + " · ".join(_j["blocked"]))
            elif _j["orders"]:
                _ok = st.checkbox("위 주문을 실제 계좌로 지금 내는 것을 확인했습니다", key="rf_ok")
                if st.button("📤 지금 주문 실행", type="primary", disabled=not _ok, key="rf_go"):
                    try:
                        with st.spinner("주문 중... (20초쯤 걸립니다)"):
                            _fresh = real_fund.judge()
                            _res = real_fund.execute(_fresh)
                            try:
                                real_fund.record_nav(_fresh)
                            except Exception:
                                pass
                            decision_log.flush()
                        ss["rf_last_result"] = "\n".join(_res) or "주문 없음 — " + (" · ".join(_fresh["blocked"]) or "계획이 바뀜")
                        _rf_refresh()
                    except Exception as e:
                        ss["rf_last_result"] = f"주문 실패: {e}"
            if ss.get("rf_last_result"):
                st.text(ss["rf_last_result"])
        _ol = _rf_logs()["orders"]
        st.markdown(f"**주문 기록** ({len(_ol)}건)")
        if _ol:
            st.dataframe(pd.DataFrame(_ol).drop(columns=["계좌", "환경"], errors="ignore"), hide_index=True,
                         use_container_width=True)
        else:
            st.caption("주문 기록이 없습니다.")

    # ── 감시 ───────────────────────────────────────────────────────────
    with tb_watch:
        w1, w2, w3 = st.columns(3)
        with w1.container(border=True):
            st.markdown("**▶️ 자동집행**")
            st.caption("켜면 평일 09:12 실행이 판단대로 주문합니다.")
            if st.button("⏸️ 정지" if _rc["auto"] else "▶️ 시작", key="rf_auto", use_container_width=True,
                         disabled=not _rc["rule"] and not _rc["auto"]):
                _rf_set("자동집행", "정지" if _rc["auto"] else "시작", lambda: real_fund.set_auto(not _rc["auto"]))
            if not _rc["rule"]:
                st.caption("먼저 📐 설계에서 규칙을 정하세요.")
        with w2.container(border=True):
            st.markdown("**🔐 실전 주문 잠금**")
            st.caption("잠겨 있으면 어떤 경로로도 주문이 나가지 않습니다.")
            if _master:
                st.caption(f"secrets의 KIS_LIVE_ORDERS = \"{_master}\" 로 고정돼 여기서 바꿀 수 없습니다.")
            elif _live:
                if st.button("🔒 지금 잠그기", key="rf_lock", type="primary", use_container_width=True):
                    _rf_set("실전 주문", "잠금", lambda: broker_sync.set_live(False))
            else:
                with st.popover("🔓 잠금 해제", use_container_width=True):
                    st.caption("해제하면 실제 계좌로 **실제 주문**이 나갈 수 있습니다.")
                    _word = _APP_PASS or "해제"
                    _typed = st.text_input("접속 코드를 다시 입력" if _APP_PASS else "'해제'라고 입력",
                                           type="password" if _APP_PASS else "default", key="rf_unlock_pw")
                    if st.button("실전 주문 잠금 해제", key="rf_unlock", disabled=_typed != _word):
                        _rf_set("실전 주문", "잠금 해제", lambda: broker_sync.set_live(True))
        with w3.container(border=True):
            st.markdown("**🛑 비상 정지**")
            st.caption("모든 주문을 즉시 막습니다. 텔레그램 `정지`와 같습니다.")
            if st.button("🟢 해제" if _rc["halt"] else "🛑 켜기", key="rf_halt", use_container_width=True,
                         type="secondary" if _rc["halt"] else "primary"):
                _rf_set("비상 정지", "해제" if _rc["halt"] else "켜짐", lambda: broker_sync.set_halt(not _rc["halt"]))
        _lim = (_j or {}).get("limits")
        st.markdown(
            "**주문 한도** — " + (f"1건 {_lim['order']:,.0f}원 · 하루 {_lim['daily']:,.0f}원 · 오늘 사용 {_lim['used']:,.0f}원"
                              if _lim else "1건 300만원 · 하루 1,000만원 (기본값)")
            + "  \n바꾸려면 secrets에 KIS_MAX_ORDER, KIS_MAX_DAILY 를 넣습니다.")
        st.markdown("**점검**")
        _warn = []
        if _j and not _j.get("error"):
            if _j["others"]:
                _warn.append("운용 대상이 아닌 보유 종목이 있습니다: " + ", ".join(_j["others"]) + " (건드리지 않음)")
            if any(r["미체결"] for r in _j["rows"]):
                _warn.append("미체결 주문이 남아 있습니다 — 수량 계산에서 이미 빼고 있습니다.")
            if _j["skipped"]:
                _warn.append("한도 때문에 보류된 주문이 있습니다.")
        _fails = [o for o in _rf_logs()["orders"][:10] if str(o.get("결과")) == "실패"]
        if _fails:
            _warn.append(f"최근 주문 중 실패 {len(_fails)}건 — 📤 집행의 주문 기록에서 메시지를 확인하세요.")
        _navs = _rf_logs()["nav"]
        if _rc["auto"] and _navs and (pd.Timestamp.now().normalize() - pd.Timestamp(str(_navs[-1]["날짜"]))).days > 4:
            _warn.append(f"자동 실행 기록이 {_navs[-1]['날짜']} 이후로 없습니다 — 예약 실행이 돌고 있는지 확인하세요.")
        for _w in _warn:
            st.warning(_w)
        if not _warn:
            st.caption("이상 징후가 없습니다." if _j else "잔고를 새로고침하면 점검 결과가 나옵니다.")
        st.markdown("**스위치 변경 이력**")
        _sl = _rf_logs()["settings"]
        if _sl:
            st.dataframe(pd.DataFrame(_sl).drop(columns=["계좌", "구분"], errors="ignore"), hide_index=True,
                         use_container_width=True)
        else:
            st.caption("변경 이력이 없습니다.")
        st.caption("텔레그램 리모컨: 봇에게 `상태` · `정지` · `잠금` 을 보내면 됩니다. 여는 쪽은 이 화면에서만 됩니다.")

elif mode == MODE_TRACK:
    _tmkt = ss.market
    st.title(f"📜 트랙레코드 — {'🇺🇸 S&P500' if _tmkt == 'US' else '🇰🇷 국장'}")
    st.caption(
        "매일 아침 7시 브리핑이 `_트랙레코드` 시트에 기록한 기술점수 top5의 실제 성과입니다. "
        "수익률 = 추천일 종가 → 현재가 · 초과수익 = 같은 기간 벤치마크 대비."
    )
    ss.setdefault("track_result", None)

    if tr_btn:
        with st.status("📜 트랙레코드 채점 중... (기록 종목 시세 조회)", expanded=True) as _ts:
            _tbar = st.progress(0.0, text="기록 로드 중...")
            try:
                ss.track_result = track_record.evaluate(
                    market=_tmkt,
                    progress=lambda i, t, n: _tbar.progress(i / t, text=f"{i}/{t} — {n}"),
                )
                ss.track_result["market"] = _tmkt
                _ts.update(label="✅ 채점 완료", state="complete", expanded=False)
            except Exception as e:
                st.error(f"채점 실패: {e}")
                ss.track_result = None

    _tres = ss.get("track_result")
    if _tres and _tres.get("market") == _tmkt:
        _tsum = _tres["summary"]
        if not _tsum:
            st.info(
                "아직 이 시장의 기록이 없습니다. 매일 아침 브리핑이 실행되면 자동으로 쌓입니다 "
                "(GitHub Actions → daily-alert)."
            )
        else:
            _tfmt = (lambda v: f"${v:,.2f}") if _tmkt == "US" else (lambda v: f"{v:,.0f}원")
            t1, t2, t3, t4 = st.columns(4)
            t1.metric("표본", f"{_tsum['n']}픽 · {_tsum['n_days']}일")
            t2.metric("평균 수익률", f"{_tsum['avg_ret']:+.1%}")
            t3.metric("승률", f"{_tsum['win_rate']:.0%}")
            t4.metric("벤치 대비 평균 초과",
                      f"{_tsum['avg_excess']:+.1%}" if _tsum["avg_excess"] is not None else "N/A",
                      f"초과 승률 {_tsum['excess_win']:.0%}" if _tsum["excess_win"] is not None else None,
                      delta_color="off")
            st.caption(
                "🎯 핵심 지표는 **벤치 대비 초과**입니다 — 이게 지속적으로 +면 스크리너에 엣지가 있다는 뜻, "
                "−면 지수를 사는 게 낫다는 뜻. 표본 30픽 미만에선 판단 보류."
            )

            _trows = [{
                "추천일":  x["date"],
                "순위":    x["rank"],
                "종목":    f"{x['name']}({x['code']})",
                "점수":    f"{x['score']:+.2f}",
                "추천가":  _tfmt(x["entry"]),
                "현재가":  _tfmt(x["current"]),
                "수익률":  f"{x['ret']:+.1%}",
                "벤치比":  f"{x['excess']:+.1%}" if x["excess"] is not None else "—",
                "경과일":  x["days"],
            } for x in _tres["rows"]]
            st.dataframe(pd.DataFrame(_trows), hide_index=True, use_container_width=True)
    else:
        st.info("왼쪽 사이드바에서 **성과 채점 실행**을 눌러주세요. (기록은 매일 아침 자동 축적)")

render_disclaimer()
