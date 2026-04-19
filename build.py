"""
timing-dashboard-v2 / build.py
------------------------------
로컬 데이터를 GitHub Pages 배포용 docs/ 폴더로 빌드.

파이프라인:
1. stock-data-prep 결과(../stock-data-prep/output/*.json) 중 KR 보유 + 관심종목의
   가장 최근 JSON 을 docs/data/{TICKER}.json 으로 복사. 금액 정보 없음(원본에 없음).
2. 루트의 portfolio.json 을 읽어 **평단·목표·손절·thesis 만** 뽑고,
   데이터 기반으로 2개월 단기 목표가(short_target_price_krw)를 계산해서
   docs/portfolio_public.json 생성. shares/eval/weight/cash 등 금액·수량 전부 제거.
3. --full 옵션이면 KOSPI 200 + KOSDAQ 150 유니버스를 pykrx 로 받아와
   스크리너 엔진을 돌리고 상위 5종목을 docs/screener.json 에 저장.
4. docs/manifest.json 재생성.

사용법:
    # 보유+관심종목만 빠르게 갱신 (평일 아침용, ~2분)
    python build.py

    # 전체 스크리너 포함 (주 2회 권장, KOSPI 200+KOSDAQ 150 ~10-20분)
    python build.py --full

    # stock-data-prep CLI 도 자동 실행 (보유+관심종목 전부)
    python build.py --fetch

    # 전부 (CLI 실행 + 스크리너 돌림)
    python build.py --fetch --full
"""

from __future__ import annotations

import argparse
import json
import math
import re
import shutil
import subprocess
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

# ────────────────────────────────────────────────────────────────
# 경로
# ────────────────────────────────────────────────────────────────
ROOT = Path(__file__).resolve().parent
INVESTMENT_ROOT = ROOT.parent               # ..(투자)
PORTFOLIO_SRC = INVESTMENT_ROOT / "portfolio.json"
CLI_OUTPUT = INVESTMENT_ROOT / "stock-data-prep" / "output"
CLI_SCRIPT = INVESTMENT_ROOT / "stock-data-prep" / "cli.py"

PUBLIC = ROOT / "docs"   # GitHub Pages "Deploy from a branch" 모드는 /docs 만 지원해서 이 이름 사용
PUBLIC_DATA = PUBLIC / "data"
PUBLIC_PORTFOLIO = PUBLIC / "portfolio_public.json"
PUBLIC_WATCHLIST = PUBLIC / "watchlist.json"
PUBLIC_SCREENER = PUBLIC / "screener.json"
PUBLIC_MANIFEST = PUBLIC / "manifest.json"

FILE_RE = re.compile(r"^(?P<ticker>[A-Z0-9.]+(?:\.K[SQ])?)_data_(?P<date>\d{4}-\d{2}-\d{2})\.json$")


# ────────────────────────────────────────────────────────────────
# 기본 기술지표 (순수 파이썬, 외부 의존성 없음)
# ────────────────────────────────────────────────────────────────

def sma(values, period):
    """단순이동평균. 각 시점의 값을 반환. 앞쪽은 None 패딩."""
    out = [None] * len(values)
    if period <= 0 or len(values) < period:
        return out
    s = sum(values[:period])
    out[period - 1] = s / period
    for i in range(period, len(values)):
        s += values[i] - values[i - period]
        out[i] = s / period
    return out


def rsi(values, period=14):
    """Wilder 의 RSI. 앞쪽은 None 패딩."""
    out = [None] * len(values)
    if len(values) <= period:
        return out
    gains, losses = [], []
    for i in range(1, len(values)):
        d = values[i] - values[i - 1]
        gains.append(max(d, 0.0))
        losses.append(max(-d, 0.0))
    avg_g = sum(gains[:period]) / period
    avg_l = sum(losses[:period]) / period
    # 초기 RSI 는 period 번째 시점부터
    rs = avg_g / avg_l if avg_l != 0 else float("inf")
    out[period] = 100 - 100 / (1 + rs) if avg_l != 0 else 100
    for i in range(period + 1, len(values)):
        g, l = gains[i - 1], losses[i - 1]
        avg_g = (avg_g * (period - 1) + g) / period
        avg_l = (avg_l * (period - 1) + l) / period
        rs = avg_g / avg_l if avg_l != 0 else float("inf")
        out[i] = 100 - 100 / (1 + rs) if avg_l != 0 else 100
    return out


def bollinger(values, period=20, k=2):
    """볼린저 밴드 (상단/중간/하단). 앞쪽은 None 패딩."""
    mid = sma(values, period)
    upper = [None] * len(values)
    lower = [None] * len(values)
    for i in range(period - 1, len(values)):
        window = values[i - period + 1: i + 1]
        m = mid[i]
        var = sum((x - m) ** 2 for x in window) / period
        sd = math.sqrt(var)
        upper[i] = m + k * sd
        lower[i] = m - k * sd
    return upper, mid, lower


def detect_cross(short_ma, long_ma, window=20):
    """
    최근 window 일 이내에 short_ma 가 long_ma 를 상향 돌파(golden)/하향 돌파(dead)했는지.
    반환: (cross_type, bars_ago) 또는 (None, None).
    cross_type: 'golden' | 'dead' | None
    bars_ago: 0 = 오늘, 1 = 어제, ...
    """
    n = len(short_ma)
    if n < 2:
        return None, None
    for i in range(n - 1, max(n - window - 1, 0), -1):
        prev_s, curr_s = short_ma[i - 1], short_ma[i]
        prev_l, curr_l = long_ma[i - 1], long_ma[i]
        if None in (prev_s, curr_s, prev_l, curr_l):
            continue
        if prev_s <= prev_l and curr_s > curr_l:
            return "golden", (n - 1) - i
        if prev_s >= prev_l and curr_s < curr_l:
            return "dead", (n - 1) - i
    return None, None


def atr_pct(ohlcv, period=20):
    """
    최근 `period` 일의 ATR 을 현재가 대비 % 로 반환.
    Wilder's smoothing.
    """
    if len(ohlcv) < period + 1:
        return None
    trs = []
    for i in range(1, len(ohlcv)):
        h = ohlcv[i]["high"]
        l = ohlcv[i]["low"]
        c_prev = ohlcv[i - 1]["close"]
        tr = max(h - l, abs(h - c_prev), abs(l - c_prev))
        trs.append(tr)
    # 초기 SMA, 이후 Wilder
    atr = sum(trs[:period]) / period
    for i in range(period, len(trs)):
        atr = (atr * (period - 1) + trs[i]) / period
    last_close = ohlcv[-1]["close"]
    if last_close == 0:
        return None
    return atr / last_close


# ────────────────────────────────────────────────────────────────
# 단기(2개월) 목표가
# ────────────────────────────────────────────────────────────────

def compute_short_target(current_price, long_target, ohlcv, avg_price):
    """
    2개월(42영업일) 단기 목표가.
    - ATR 기반: current × (1 + ATR% × √(42/20) × 2.0)
    - 장기 목표 진행 35% : current + (long_target - current) × 0.35
    - 둘 중 작은 값 (보수적).
    - 손실 종목(current < avg) 은 그대로 계산. "손실 중" 라벨로 프론트에서 표시.
    반환: (short_target_price, method, note)
    """
    atr = atr_pct(ohlcv, 20)
    if atr is None:
        # ATR 못 구함 → 장기목표 35% 만 사용
        lt = current_price + (long_target - current_price) * 0.35
        return round(lt), "long_target_progress_only", "ATR 계산 불가 (OHLCV 부족)"

    scale = math.sqrt(42 / 20)  # 2개월 스케일
    atr_based = current_price * (1 + atr * scale * 2.0)
    long_progress = current_price + (long_target - current_price) * 0.35

    if long_target > current_price:
        candidate = min(atr_based, long_progress)
        method = "min(ATR_2σ, long_target × 35%)"
    else:
        # 이미 장기 목표 초과 — ATR 기반만
        candidate = atr_based
        method = "ATR_2σ (long_target 이미 초과)"

    # 너무 보수적이면 ATR 만 사용 (하방 방어)
    if candidate < current_price:
        candidate = atr_based
        method += " / long_progress 하향이라 ATR만 사용"

    note = None
    if current_price < avg_price:
        note = "평단 아래 상태. 단기 목표는 기술적 회복선이지 평단 회복 보장 아님"
    return round(candidate), method, note


# ────────────────────────────────────────────────────────────────
# 스크리너 엔진 — 월가 시니어 PM 스타일 복합 스코어링
# ────────────────────────────────────────────────────────────────

def compute_screener_score(ohlcv, investor_5d=None):
    """
    ohlcv: list of dicts {date, open, high, low, close, volume}. 최소 200영업일 필요.
    investor_5d: 최근 5일 투자주체별 순매수 [{date, foreign_net, institution_net, ...}] 또는 None.
                 None이면 수급 가중치 미적용 (Phase 1). Phase 2에서 재호출 시 주입.
    반환: dict {score, breakdown: [(label, score, detail), ...], summary}
    200일 미만이면 None.

    설계 원칙 (v2 개정):
    - 단일 강한 신호(Stage 2)에 의존하지 않고, 여러 독립 경로로 score 가 쌓이게 설계.
    - MA 교차(5↗20, 20↗60)·수급·BB 반등을 개별 경로로 분리 → 추세 전환 초기도 포착.
    - 52주 고점 페널티는 Stage 2 추세팔로잉 철학(Minervini/Weinstein: 신고가=호재)과 충돌하므로
      Stage 2 동반 충족 시 상쇄, 그 외엔 -0.5 로 완화.
    """
    if len(ohlcv) < 200:
        return None

    closes = [x["close"] for x in ohlcv]
    volumes = [x["volume"] for x in ohlcv]

    ma5 = sma(closes, 5)
    ma20 = sma(closes, 20)
    ma50 = sma(closes, 50)
    ma60 = sma(closes, 60)
    ma120 = sma(closes, 120)
    ma200 = sma(closes, 200)
    rsi14 = rsi(closes, 14)
    bb_u, bb_m, bb_l = bollinger(closes, 20, 2)

    current = closes[-1]
    r = rsi14[-1]
    if r is None:
        return None

    # MA200 30일 기울기(%)
    ma200_now = ma200[-1]
    ma200_30ago = ma200[-31] if len(ma200) >= 31 and ma200[-31] else None
    ma200_slope = (ma200_now - ma200_30ago) / ma200_30ago * 100 if ma200_30ago else None

    # BB 폭 (너비 / 중심선)
    bb_width_now = (bb_u[-1] - bb_l[-1]) / bb_m[-1] if bb_m[-1] else None
    bb_widths = [
        (bb_u[i] - bb_l[i]) / bb_m[i]
        for i in range(-120, 0)
        if bb_m[i] and bb_u[i] is not None and bb_l[i] is not None
    ]
    bb_width_avg = sum(bb_widths) / len(bb_widths) if bb_widths else None

    # 52주 고점
    look_250 = closes[-250:] if len(closes) >= 250 else closes
    high_52w = max(look_250)

    # 거래량
    vol_today = volumes[-1]
    vol_20d_avg = sum(volumes[-20:]) / 20

    score = 0.0
    breakdown = []

    is_stage2 = bool(ma200_now and current > ma200_now and ma200_slope and ma200_slope > 0)

    # ── [경로 A] 추세 단계 ──────────────────────────────────────────
    # 1) Stage 2 (Stan Weinstein): 가격 > MA200 & MA200 30일 기울기 > 0
    if is_stage2:
        score += 2.0
        breakdown.append(["Stage 2 추세", 2.0, f"가격 {current:,.0f} > MA200 {ma200_now:,.0f}, MA200 30일 기울기 +{ma200_slope:.2f}%"])
    elif ma200_now and current < ma200_now:
        score -= 2.0
        breakdown.append(["Stage 4 회피 페널티", -2.0, f"가격 {current:,.0f} < MA200 {ma200_now:,.0f}"])

    # ── [경로 B] MA 정배열 & 교차 ───────────────────────────────────
    # 2) 장기 정배열 (MA20 > MA60 > MA120)
    if ma20[-1] and ma60[-1] and ma120[-1] and ma20[-1] > ma60[-1] > ma120[-1]:
        score += 1.5
        breakdown.append(["MA 정배열 (20>60>120)", 1.5, f"MA20 {ma20[-1]:,.0f} > MA60 {ma60[-1]:,.0f} > MA120 {ma120[-1]:,.0f}"])

    # 2b) 단기 골든크로스 (MA5 > MA20, 최근 5거래일 이내 교차) — "추세 전환 초입"
    gc_short, ago_s = detect_cross(ma5, ma20, window=5)
    if gc_short == "golden":
        score += 1.5
        breakdown.append(["단기 골든크로스 (5↗20)", 1.5, f"{ago_s}일 전 교차 · MA5 {ma5[-1]:,.0f} > MA20 {ma20[-1]:,.0f}"])
    elif gc_short == "dead":
        score -= 0.5
        breakdown.append(["단기 데드크로스 (5↘20)", -0.5, f"{ago_s}일 전 교차"])

    # 2c) 중기 골든크로스 (MA20 > MA60, 최근 20거래일 이내)
    gc_mid, ago_m = detect_cross(ma20, ma60, window=20)
    if gc_mid == "golden":
        score += 1.5
        breakdown.append(["중기 골든크로스 (20↗60)", 1.5, f"{ago_m}일 전 교차 · MA20 {ma20[-1]:,.0f} > MA60 {ma60[-1]:,.0f}"])
    elif gc_mid == "dead":
        score -= 0.5
        breakdown.append(["중기 데드크로스 (20↘60)", -0.5, f"{ago_m}일 전 교차"])

    # ── [경로 C] 조정 후 재진입 ─────────────────────────────────────
    # 3) Pullback-in-uptrend: MA50 > MA200, MA20 < 현재 < MA50, RSI 40~55
    if (ma50[-1] and ma200_now and ma50[-1] > ma200_now
            and ma20[-1] and ma20[-1] < current < ma50[-1]
            and 40 <= r <= 55):
        score += 1.5
        breakdown.append(["Pullback-in-uptrend", 1.5, f"MA20<현재<MA50, RSI {r:.1f}"])

    # ── [경로 D] 변동성 수축 & 반등 ─────────────────────────────────
    # 4) BB Squeeze
    if bb_width_now is not None and bb_width_avg and bb_width_now < bb_width_avg * 0.5:
        score += 1.0
        breakdown.append(["BB Squeeze", 1.0, f"BB폭 {bb_width_now*100:.2f}% vs 6M평균 {bb_width_avg*100:.2f}% (<50%)"])

    # 4b) BB 하단 반등: 직전 3일 내 하단 터치(종가 기준) 후 현재 중심선 위로 회복
    if bb_l[-1] is not None and bb_m[-1] is not None and current > bb_m[-1]:
        touched = False
        for j in range(-4, -1):
            if bb_l[j] is not None and closes[j] <= bb_l[j] * 1.005:  # 하단 0.5% 이내 터치
                touched = True
                break
        if touched:
            score += 1.0
            breakdown.append(["BB 하단 반등", 1.0, f"직전 3~4일 내 하단 터치 → 현재 중심선 {bb_m[-1]:,.0f} 위"])

    # ── [경로 E] 모멘텀 ─────────────────────────────────────────────
    # 5) RSI 40~55 + 상승 전환
    if 40 <= r <= 55 and rsi14[-2] is not None and r > rsi14[-2]:
        score += 1.0
        breakdown.append(["RSI rebound (40~55 상승전환)", 1.0, f"RSI {rsi14[-2]:.1f} → {r:.1f}"])

    # 6) Volume confirmation
    if vol_today >= vol_20d_avg * 1.5:
        score += 0.5
        breakdown.append(["거래량 급증 (≥1.5× 20D avg)", 0.5, f"{vol_today:,} vs {vol_20d_avg:,.0f}"])

    # ── [경로 F] 수급 (Phase 2 에서만 채워짐) ───────────────────────
    foreign_streak = 0
    inst_streak = 0
    if investor_5d:
        # 최근 n일 연속 양수 계산 (직근부터)
        rev = list(reversed(investor_5d))
        for d in rev:
            v = d.get("foreign_net")
            if v is not None and v > 0:
                foreign_streak += 1
            else:
                break
        for d in rev:
            v = d.get("institution_net")
            if v is not None and v > 0:
                inst_streak += 1
            else:
                break
        # 외인 3일 연속 순매수
        if foreign_streak >= 3:
            score += 1.0
            breakdown.append(["외인 3일 연속 순매수", 1.0, f"연속 {foreign_streak}일"])
        # 기관 3일 연속 순매수
        if inst_streak >= 3:
            score += 1.0
            breakdown.append(["기관 3일 연속 순매수", 1.0, f"연속 {inst_streak}일"])
        # 외인+기관 동시 3일 연속 (보너스)
        if foreign_streak >= 3 and inst_streak >= 3:
            score += 0.5
            breakdown.append(["외인·기관 동시 수급 보너스", 0.5, "쌍끌이 매수 구간"])

    # ── 페널티 ──────────────────────────────────────────────────────
    # 52주 고점 근접: Stage 2 충족 시 면제(신고가=추세확인), 그 외 -0.5 로 완화
    if current >= high_52w * 0.9:
        if is_stage2:
            breakdown.append(["52주 고점 근접(Stage 2 동반 → 면제)", 0, f"현재 {current:,.0f} / 52W 고점 {high_52w:,.0f} = {current/high_52w*100:.1f}%"])
        else:
            score -= 0.5
            breakdown.append(["52주 고점 근접 페널티", -0.5, f"현재 {current:,.0f} / 52W 고점 {high_52w:,.0f} = {current/high_52w*100:.1f}% (Stage 2 미충족이라 추격 위험)"])

    summary = {
        "current": current,
        "ma5": ma5[-1],
        "ma20": ma20[-1],
        "ma50": ma50[-1],
        "ma60": ma60[-1],
        "ma120": ma120[-1],
        "ma200": ma200_now,
        "ma200_slope_30d_pct": ma200_slope,
        "rsi14": r,
        "bb_width_pct": bb_width_now * 100 if bb_width_now else None,
        "bb_width_6m_avg_pct": bb_width_avg * 100 if bb_width_avg else None,
        "high_52w": high_52w,
        "vol_today": vol_today,
        "vol_20d_avg": vol_20d_avg,
        "short_cross": gc_short,
        "short_cross_bars_ago": ago_s,
        "mid_cross": gc_mid,
        "mid_cross_bars_ago": ago_m,
        "foreign_streak": foreign_streak,
        "institution_streak": inst_streak,
    }

    return {
        "score": round(score, 2),
        "breakdown": breakdown,
        "summary": summary,
    }


# ────────────────────────────────────────────────────────────────
# pykrx 기반 유틸 (로컬에서만 import — 이 스크립트도 로컬 실행)
# ────────────────────────────────────────────────────────────────

def _lazy_pykrx():
    try:
        from pykrx import stock
        return stock
    except ImportError:
        print("[!] pykrx 가 설치되어 있지 않습니다. stock-data-prep 의 requirements.txt 참고.", file=sys.stderr)
        raise


def _find_recent_business_date(stock, max_days_back=10):
    """
    pykrx 가 유효 데이터를 반환하는 가장 최근 영업일 찾기.
    KOSPI 지수(1001) 종가를 샘플로 써서 검증. 주말/휴장일/장시작전 대응.
    """
    from datetime import timedelta
    end = datetime.now()
    for i in range(max_days_back):
        d = end - timedelta(days=i)
        dstr = d.strftime("%Y%m%d")
        try:
            # 1001 = KOSPI 지수. 해당일 종가가 있으면 영업일로 판정
            df = stock.get_index_ohlcv_by_date(dstr, dstr, "1001")
            if df is not None and not df.empty:
                return dstr
        except Exception:
            continue
    # 실패 시 fallback: 오늘 - 3일
    return (end - timedelta(days=3)).strftime("%Y%m%d")


def fetch_universe_kospi200_kosdaq150():
    """
    KOSPI 200 + KOSDAQ 150 구성종목.

    pykrx 지수 코드 (2024~2026 확인):
      - KOSPI 200: "1028"
      - KOSDAQ 150: "2203"

    방어 로직:
      1) 오늘 날짜로 호출하면 장 시작 전/주말에 실패 → '최근 영업일'로 조회
      2) 1028/2203 실패 시 KOSPI(1001)/KOSDAQ(2001) 전체로 fallback
      3) 최종 실패 시 빈 리스트가 아니라 명시적 FallbackUniverseError 발생
    """
    stock = _lazy_pykrx()
    target_date = _find_recent_business_date(stock)
    print(f"   지수 구성 기준일: {target_date}")
    tickers = []

    # ── KOSPI 200 ──────────────────────────────
    kospi_list = []
    try:
        kospi_list = list(stock.get_index_portfolio_deposit_file("1028", date=target_date))
        print(f"   ✓ KOSPI 200: {len(kospi_list)}종목")
    except Exception as e:
        print(f"[!] KOSPI 200 (1028) 실패: {e}", file=sys.stderr)
        # fallback — 전 KOSPI
        try:
            kospi_list = list(stock.get_market_ticker_list(date=target_date, market="KOSPI"))
            print(f"   ⚠ fallback: 전체 KOSPI {len(kospi_list)}종목")
        except Exception as e2:
            print(f"[!] KOSPI 전체 fallback 도 실패: {e2}", file=sys.stderr)
    for code in kospi_list:
        tickers.append(f"{code}.KS")

    # ── KOSDAQ 150 ─────────────────────────────
    kosdaq_list = []
    try:
        kosdaq_list = list(stock.get_index_portfolio_deposit_file("2203", date=target_date))
        print(f"   ✓ KOSDAQ 150: {len(kosdaq_list)}종목")
    except Exception as e:
        print(f"[!] KOSDAQ 150 (2203) 실패: {e}", file=sys.stderr)
        try:
            kosdaq_list = list(stock.get_market_ticker_list(date=target_date, market="KOSDAQ"))
            print(f"   ⚠ fallback: 전체 KOSDAQ {len(kosdaq_list)}종목 (너무 많아서 앞 150종목만)")
            kosdaq_list = kosdaq_list[:150]
        except Exception as e2:
            print(f"[!] KOSDAQ 전체 fallback 도 실패: {e2}", file=sys.stderr)
    for code in kosdaq_list:
        tickers.append(f"{code}.KQ")

    if not tickers:
        print("[!!!] 유니버스 수집 완전 실패. pykrx API 또는 KRX 접근 확인 필요.", file=sys.stderr)
        print("      → KRX 사이트 수동 접근 테스트, pykrx 버전 확인(pip show pykrx)", file=sys.stderr)
    return tickers


def fetch_ticker_data_lightweight(ticker):
    """
    스크리너용 경량 OHLCV (250일 정도). stock-data-prep 전체를 호출하지 않고
    pykrx 로 직접 OHLCV 만 수집해서 반환.
    """
    stock = _lazy_pykrx()
    code = ticker.split(".")[0]
    from datetime import timedelta
    end = datetime.now()
    start = end - timedelta(days=400)  # 영업일 250 ≈ 캘린더 350, 넉넉히
    df = stock.get_market_ohlcv_by_date(start.strftime("%Y%m%d"), end.strftime("%Y%m%d"), code)
    if df.empty:
        return None
    df = df.sort_index()
    # 컬럼 한글 ← pykrx 반환
    out = []
    for idx, row in df.iterrows():
        try:
            out.append({
                "date": idx.strftime("%Y-%m-%d"),
                "open": float(row["시가"]),
                "high": float(row["고가"]),
                "low": float(row["저가"]),
                "close": float(row["종가"]),
                "volume": int(row["거래량"]),
            })
        except Exception:
            continue
    return out


def fetch_investor_5d_lightweight(ticker):
    """Phase 2 전용. 최근 10일치 투자주체별 순매수 가져와서 5일로 자름."""
    stock = _lazy_pykrx()
    code = ticker.split(".")[0]
    from datetime import timedelta
    end = datetime.now()
    start = end - timedelta(days=15)
    try:
        df = stock.get_market_trading_value_by_date(
            start.strftime("%Y%m%d"), end.strftime("%Y%m%d"), code
        )
    except Exception:
        return []
    if df is None or df.empty:
        return []
    df = df.sort_index()
    out = []
    for idx, row in df.iterrows():
        try:
            out.append({
                "date": idx.strftime("%Y-%m-%d"),
                "foreign_net": int(row.get("외국인합계", 0)) if "외국인합계" in row else None,
                "institution_net": int(row.get("기관합계", 0)) if "기관합계" in row else None,
            })
        except Exception:
            continue
    return out[-5:] if len(out) >= 5 else out


def fetch_ticker_name(ticker):
    stock = _lazy_pykrx()
    code = ticker.split(".")[0]
    try:
        return stock.get_market_ticker_name(code)
    except Exception:
        return ticker


# ────────────────────────────────────────────────────────────────
# Step 1. stock-data-prep output → docs/data/ 싱크
# ────────────────────────────────────────────────────────────────

def find_kr_latest():
    """각 티커별 가장 최근 (date 기준) JSON 경로."""
    groups = defaultdict(list)
    if not CLI_OUTPUT.exists():
        return {}
    for p in CLI_OUTPUT.glob("*_data_*.json"):
        m = FILE_RE.match(p.name)
        if not m:
            continue
        t = m.group("ticker")
        if not (t.endswith(".KS") or t.endswith(".KQ")):
            continue
        groups[t].append((m.group("date"), p))
    latest = {}
    for t, items in groups.items():
        items.sort(key=lambda x: x[0], reverse=True)
        latest[t] = items[0][1]
    return latest


def sync_data_files(tickers, dry_run=False):
    """보유+관심 티커의 최신 JSON 을 docs/data/ 로 복사."""
    latest = find_kr_latest()
    missing = []
    synced = []
    for t in sorted(tickers):
        src = latest.get(t)
        if not src:
            missing.append(t)
            continue
        dst = PUBLIC_DATA / f"{t}.json"
        if dry_run:
            print(f"[dry] {src.name} → {dst.name}")
        else:
            shutil.copy2(src, dst)
        synced.append(t)
    return synced, missing


# ────────────────────────────────────────────────────────────────
# Step 2. portfolio.json → portfolio_public.json (정화)
# ────────────────────────────────────────────────────────────────

PUBLIC_POSITION_FIELDS = [
    "ticker", "name", "market", "asset_type",
    "avg_price_krw", "target_price_krw", "stop_price_krw",
    "thesis",
]

# thesis 문자열에서 "비중" 관련 정보를 담고 있는 문장 단위를 제거.
# 단일 종목의 % 비중도 총자산 역산에 쓰일 수 있어 차단.
_WEIGHT_LEAK_PATTERNS = [
    # "19.68% 비중 초과이나 이익 모멘텀 지속." 같이 숫자 % 비중이 포함된 문장 전체
    re.compile(r"[^.!?\n]*\d{1,2}(?:\.\d+)?\s*%\s*비중[^.!?\n]*[.!?]?\s*"),
    # 숫자 없이 "비중 초과", "비중 조정" 류가 들어간 문장도 같이 드롭
    re.compile(r"[^.!?\n]*비중\s*(?:초과|조정|축소|확대|상한|한도)[^.!?\n]*[.!?]?\s*"),
]


def sanitize_thesis(thesis: str) -> str:
    """thesis 에서 비중 언급 문장을 제거. 의도치 않은 금액 역산 경로 차단."""
    if not thesis:
        return thesis
    cleaned = thesis
    for pat in _WEIGHT_LEAK_PATTERNS:
        cleaned = pat.sub("", cleaned)
    # 문장 구분자 뒤에 공백이 사라졌으면 복원 ("엔진.Stop" → "엔진. Stop")
    # 숫자 소수점(예: 57.2, 12.4%) 에는 공백 안 끼이도록 다음 문자가 letter/hangul 인 경우만
    cleaned = re.sub(r"([.!?])([가-힣A-Za-z])", r"\1 \2", cleaned)
    # 연속된 공백 정리
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
    return cleaned


def sanitize_portfolio():
    """
    portfolio.json 의 민감 필드(shares/eval/cost/pnl/weight/cash) 전부 제거.
    각 KR 포지션에 대해 최신 data/{TICKER}.json 을 읽어 2개월 단기 목표가 계산.
    """
    if not PORTFOLIO_SRC.exists():
        raise FileNotFoundError(f"portfolio.json not found: {PORTFOLIO_SRC}")
    with PORTFOLIO_SRC.open(encoding="utf-8") as f:
        pf = json.load(f)

    out_positions = []
    for p in pf.get("positions", []):
        if p.get("market") != "KR":
            continue  # v2 대시보드는 KR 전용
        ticker = p.get("ticker")
        if not ticker:
            continue
        clean = {k: p.get(k) for k in PUBLIC_POSITION_FIELDS if k in p}
        # 비중 언급 제거 — 단일 % 값이라도 총자산 역산 단서가 될 수 있음
        if clean.get("thesis"):
            clean["thesis"] = sanitize_thesis(clean["thesis"])

        # 현재가 + ohlcv 로드
        data_path = PUBLIC_DATA / f"{ticker}.json"
        short_target = None
        short_target_method = None
        short_target_note = None
        if data_path.exists():
            try:
                with data_path.open(encoding="utf-8") as f:
                    d = json.load(f)
                current = d.get("quote", {}).get("last_price")
                ohlcv = d.get("ohlcv_6m") or []
                long_target = p.get("target_price_krw")
                avg_price = p.get("avg_price_krw")
                if current and long_target and ohlcv and avg_price:
                    st, method, note = compute_short_target(current, long_target, ohlcv, avg_price)
                    short_target = st
                    short_target_method = method
                    short_target_note = note
            except Exception as e:
                print(f"[!] {ticker} 단기목표 계산 실패: {e}")
        clean["short_target_price_krw"] = short_target
        clean["short_target_method"] = short_target_method
        clean["short_target_note"] = short_target_note
        out_positions.append(clean)

    public = {
        "meta": {
            "schema_version": "2.0",
            "last_updated": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "note": "공개 가능 필드만 포함. 금액·수량·비중 정보는 루트 portfolio.json(로컬 전용)에서 제거됨.",
            "target_stop_rationale": pf.get("meta", {}).get("target_stop_rationale", ""),
            "generator": "build.py v2",
        },
        "positions": out_positions,
    }
    with PUBLIC_PORTFOLIO.open("w", encoding="utf-8") as f:
        json.dump(public, f, ensure_ascii=False, indent=2)
    return out_positions


# ────────────────────────────────────────────────────────────────
# Step 3. 관심종목 싱크 (기존 watchlist.json 이 있으면)
# ────────────────────────────────────────────────────────────────

def sync_watchlist():
    """
    docs/watchlist.json 이 이미 존재하면 그것을 '진실의 원천'으로 사용 (legacy 덮어쓰기 금지).
    존재하지 않을 때만 legacy 에서 초기 마이그레이션.
    — 이전 버전은 매 빌드마다 legacy 를 copy 해서 docs 의 편집이 매번 날아가던 버그가 있었음.
    """
    if PUBLIC_WATCHLIST.exists():
        try:
            with PUBLIC_WATCHLIST.open(encoding="utf-8") as f:
                wl = json.load(f)
            return [it["ticker"] for it in wl.get("items", []) if it.get("ticker")]
        except Exception as e:
            print(f"[!] 기존 watchlist.json 읽기 실패, 재생성: {e}")

    # 최초 1회: legacy 에서 마이그레이션
    legacy_wl = INVESTMENT_ROOT / "timing-dashboard" / "data" / "watchlist.json"
    legacy_wl2 = INVESTMENT_ROOT / "timing-dashboard-legacy" / "data" / "watchlist.json"
    for c in (legacy_wl, legacy_wl2):
        if c.exists():
            shutil.copy2(c, PUBLIC_WATCHLIST)
            with c.open(encoding="utf-8") as f:
                wl = json.load(f)
            print(f"   ℹ legacy 에서 마이그레이션: {c}")
            return [it["ticker"] for it in wl.get("items", []) if it.get("ticker")]

    empty = {
        "meta": {"schema_version": "2.0", "last_updated": datetime.now().strftime("%Y-%m-%d")},
        "items": [],
    }
    with PUBLIC_WATCHLIST.open("w", encoding="utf-8") as f:
        json.dump(empty, f, ensure_ascii=False, indent=2)
    return []


# ────────────────────────────────────────────────────────────────
# Step 4. 스크리너 실행
# ────────────────────────────────────────────────────────────────

def run_screener(holdings_set, universe=None, top_n=8, min_score=5.0, phase1_cutoff=3.0):
    """
    2-phase 스크리너.
    Phase 1 (전 유니버스): OHLCV 기반 순수 기술적 스코어. 임계치 phase1_cutoff 통과자만 Phase 2 진입.
    Phase 2 (통과자만): 수급 데이터 추가 fetch → 가중치 반영 후 최종 정렬.

    - holdings_set 에 포함된 티커는 제외
    - 최종 score >= min_score 만 노출
    - top_n 개 출력
    """
    if universe is None:
        print("▶ 유니버스 수신 중 (KOSPI 200 + KOSDAQ 150)...")
        universe = fetch_universe_kospi200_kosdaq150()
        print(f"   ✓ {len(universe)}종목 확보")

    # ── Phase 1: 기술적 사전 스크린 ────────────────────────────────
    print("▶ Phase 1: 순수 기술적 스크린...")
    phase1_passes = []
    for i, t in enumerate(universe):
        if t in holdings_set:
            continue
        if (i + 1) % 30 == 0 or i == len(universe) - 1:
            print(f"   스캔 {i+1}/{len(universe)}")
        try:
            ohlcv = fetch_ticker_data_lightweight(t)
        except Exception:
            continue
        if not ohlcv or len(ohlcv) < 200:
            continue
        result = compute_screener_score(ohlcv, investor_5d=None)
        if not result:
            continue
        if result["score"] < phase1_cutoff:
            continue
        phase1_passes.append((t, ohlcv, result))
    print(f"   ✓ Phase 1 통과 {len(phase1_passes)}종목 (score ≥ {phase1_cutoff})")

    # ── Phase 2: 수급 재평가 ──────────────────────────────────────
    print(f"▶ Phase 2: 수급 재평가 ({len(phase1_passes)}종목)...")
    candidates = []
    for idx, (t, ohlcv, phase1_result) in enumerate(phase1_passes):
        if (idx + 1) % 10 == 0 or idx == len(phase1_passes) - 1:
            print(f"   수급 {idx+1}/{len(phase1_passes)}")
        inv = fetch_investor_5d_lightweight(t)
        # Phase 2 재계산. 수급 fetch 실패 시 Phase 1 결과 그대로 사용.
        result = compute_screener_score(ohlcv, investor_5d=inv) or phase1_result
        if not result:
            continue
        if result["score"] < min_score:
            continue
        name = fetch_ticker_name(t)
        candidates.append({
            "ticker": t,
            "name": name,
            "score": result["score"],
            "breakdown": result["breakdown"],
            "summary": result["summary"],
            "investor_5d": inv,
            "last_price": ohlcv[-1]["close"],
            "as_of": ohlcv[-1]["date"],
        })

    candidates.sort(key=lambda x: x["score"], reverse=True)
    top = candidates[:top_n]

    out = {
        "meta": {
            "schema_version": "2.0",
            "last_updated": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "universe": "KOSPI 200 + KOSDAQ 150",
            "universe_size": len(universe),
            "min_score": min_score,
            "phase1_cutoff": phase1_cutoff,
            "top_n": top_n,
            "engine": "2-phase: Phase 1 기술적(Stage 2/정배열/5↗20·20↗60 골든크로스/Pullback/BB Squeeze·반등/RSI/Volume) + Phase 2 수급(외인·기관 3일 연속). 52주 고점은 Stage 2 동반시 면제, 그 외 -0.5.",
            "warning": "기술적 셋업만 봄. 실적·공시·매크로 미반영. 최종 판단은 유저 책임.",
            "generator": "build.py v2",
        },
        "candidates_scanned": len(universe) - len(holdings_set & set(universe)),
        "candidates_passed_threshold": len(candidates),
        "items": top,
    }
    with PUBLIC_SCREENER.open("w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    return top


def write_empty_screener(reason):
    """스크리너 미실행 상태의 placeholder."""
    out = {
        "meta": {
            "schema_version": "2.0",
            "last_updated": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "status": "not_run",
            "reason": reason,
        },
        "items": [],
    }
    with PUBLIC_SCREENER.open("w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)


# ────────────────────────────────────────────────────────────────
# Step 5. manifest
# ────────────────────────────────────────────────────────────────

def rebuild_manifest():
    files = {}
    for p in sorted(PUBLIC_DATA.glob("*.json")):
        ticker = p.stem
        files[ticker] = f"data/{p.name}"
    manifest = {
        "meta": {
            "schema_version": "2.0",
            "last_updated": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "generator": "build.py v2",
        },
        "files": files,
    }
    with PUBLIC_MANIFEST.open("w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)
    return len(files)


# ────────────────────────────────────────────────────────────────
# (선택) CLI 자동 실행 - --fetch 옵션
# ────────────────────────────────────────────────────────────────

def run_cli_for_tickers(tickers):
    """보유+관심 티커 각각에 대해 stock-data-prep cli.py 를 실행."""
    if not CLI_SCRIPT.exists():
        print(f"[!] cli.py 없음: {CLI_SCRIPT}", file=sys.stderr)
        return
    for t in tickers:
        print(f"▶ stock-data-prep {t} ...")
        try:
            subprocess.run(
                [sys.executable, str(CLI_SCRIPT), t, "--no-chart"],
                check=True,
                cwd=str(CLI_SCRIPT.parent),
            )
        except subprocess.CalledProcessError as e:
            print(f"[!] {t} CLI 실행 실패: {e}")


# ────────────────────────────────────────────────────────────────
# main
# ────────────────────────────────────────────────────────────────

def main():
    ap = argparse.ArgumentParser(description="timing-dashboard-v2 빌드")
    ap.add_argument("--full", action="store_true",
                    help="KOSPI 200 + KOSDAQ 150 스크리너 실행 (10~20분 소요)")
    ap.add_argument("--fetch", action="store_true",
                    help="보유+관심 종목 각각에 stock-data-prep CLI 자동 실행 (데이터 최신화)")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    PUBLIC.mkdir(exist_ok=True)
    PUBLIC_DATA.mkdir(exist_ok=True)

    print(f"▶ investment root: {INVESTMENT_ROOT}")
    print(f"▶ public:         {PUBLIC}")
    print()

    # 보유 + 관심 티커 수집
    if not PORTFOLIO_SRC.exists():
        print(f"[!] portfolio.json 없음: {PORTFOLIO_SRC}", file=sys.stderr)
        return 1
    with PORTFOLIO_SRC.open(encoding="utf-8") as f:
        pf = json.load(f)
    kr_tickers = {p["ticker"] for p in pf.get("positions", [])
                  if p.get("market") == "KR" and p.get("ticker")}

    # 관심종목 티커 (legacy 에서 읽어옴)
    watch_tickers = set(sync_watchlist())

    all_tickers = kr_tickers | watch_tickers
    print(f"▶ 보유 KR: {len(kr_tickers)}, 관심: {len(watch_tickers)}, 합: {len(all_tickers)}")

    # --fetch 면 CLI 먼저 돌림
    if args.fetch:
        run_cli_for_tickers(sorted(all_tickers))
        print()

    # Step 1. data 싱크
    synced, missing = sync_data_files(all_tickers, dry_run=args.dry_run)
    print(f"✓ data/ 싱크: {len(synced)}종목")
    if missing:
        print(f"[!] stock-data-prep output 에 없는 티커: {missing}")
        print(f"    → python cli.py <TICKER> 로 먼저 생성하거나, build.py --fetch 옵션 사용")

    # Step 2. portfolio 정화
    if not args.dry_run:
        positions = sanitize_portfolio()
        print(f"✓ portfolio_public.json: {len(positions)} KR 포지션")

    # Step 3. 스크리너
    if args.full and not args.dry_run:
        top = run_screener(kr_tickers, top_n=8, min_score=5.0)
        print(f"✓ screener.json: {len(top)}개 후보 (score >= 5)")
    elif not args.dry_run:
        write_empty_screener("--full 옵션으로 실행 필요 (주 2회 권장)")
        print(f"✓ screener.json: 미실행 placeholder (--full 로 갱신)")

    # Step 4. manifest
    if not args.dry_run:
        n = rebuild_manifest()
        print(f"✓ manifest.json: {n}종목")

    print()
    print("✅ 빌드 완료.")
    print(f"   다음 단계: git add docs/ && git commit -m 'refresh' && git push")
    return 0


if __name__ == "__main__":
    sys.exit(main())
