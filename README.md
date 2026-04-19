# KR 타이밍 대시보드 v2

**출퇴근길 모바일에서도 볼 수 있는** 국내 주식 타이밍 체크 페이지.
GitHub Pages 로 정적 배포 → 어디서든 URL 하나로 접근.

## v1 과의 차이

| 항목 | v1 | v2 |
|---|---|---|
| 배포 | 로컬 `http.server`만 | GitHub Pages (어디서든 접근) |
| 금액 정보 | 평가금·수량·비중 노출 | **전부 제거** (공개 안전) |
| 단기 목표가 | 없음 | **2개월 단기 목표** (ATR + 장기 35% 중 보수치) |
| 신규 매수 스크리너 | 없음 | **KOSPI 200 + KOSDAQ 150** 기술적 스코어링 상위 8 (score ≥ 5) |
| 평단 대비 | 절대 금액 + 수익률 | **수익률만** (수량 무관) |
| 목표 진행률 | 없음 | **평단 → 장기목표 진행 %** + 프로그레스 바 |
| 수급 반전 시그널 | 없음 | **외국인·기관 매수↔매도 반전 배지** (동시 반전은 강조) |
| 수급 누적 흐름 | 없음 | **30일 외국인·기관·개인 누적 매매** Canvas 차트 |
| 공매도 잔고 추이 | 없음 | **비율·수량·5D 증감** + 30일 추이 차트 |
| 프로그램 매매 | — | UI 자리 준비 (pykrx 미지원, 데이터 채워지면 자동 활성) |

## 공개되는 정보 / 공개되지 않는 정보

**공개**: 티커, 종목명, 평단가, 장기/단기 목표가, 손절가, thesis, 공개 시장 데이터(OHLCV, RSI, 수급 등).

**비공개**: 주식 수량, 평가금액, 평단 비용 합계, 수익금액(원), 종목별 비중, 현금 잔고, 총자산.

루트 `portfolio.json`(로컬에만 존재)에서 `build.py`가 공개 필드만 추출해 `docs/portfolio_public.json`을 만듭니다. `.gitignore`가 `portfolio.json` 자체를 깃에 들어가지 못하게 막아서 실수로 금액이 노출되는 경로를 차단합니다.

## 폴더 구조

```
timing-dashboard-v2/
├── build.py                          # 빌드 스크립트 (정화 + 스크리너)
├── .gitignore                        # portfolio.json 차단
├── .github/workflows/refresh.yml     # GitHub Actions cron (실험)
├── docs/                           # ← 여기만 GitHub Pages 에 배포
│   ├── index.html
│   ├── portfolio_public.json
│   ├── watchlist.json
│   ├── screener.json
│   ├── manifest.json
│   └── data/{TICKER}.json
└── README.md
```

## 빠른 시작

### 1. 데이터 생성 (로컬, 매일 아침)

`stock-data-prep` CLI 가 먼저 돌아야 합니다. 보유+관심 종목 전체:

```powershell
cd ..\stock-data-prep
@("005930.KS","000660.KS","329180.KS","267260.KS","010120.KS","103590.KS","487240.KS","005380.KS","005490.KS","375500.KS","006360.KS","298380.KQ","035720.KS") | ForEach-Object { python cli.py $_ --no-chart }
```

혹은 `build.py --fetch` 로 한 번에:

```powershell
cd ..\timing-dashboard-v2
python build.py --fetch
```

### 2. 빌드

```powershell
python build.py                # 보유+관심만 (빠름, ~1분)
python build.py --full         # 스크리너까지 (10~20분, 주 2회 권장)
python build.py --fetch --full # 전체 (CLI 실행 + 스크리너)
```

이 단계가 끝나면 `docs/` 에 배포용 아티팩트가 쌓입니다.

### 3. GitHub Pages 배포 (초기 1회)

**GitHub 레포 설정:**

```powershell
cd timing-dashboard-v2
git init
git add -A
git commit -m "initial v2"
git remote add origin https://github.com/<본인>/timing-dashboard.git
git branch -M main
git push -u origin main
```

**GitHub 웹에서:**
1. Repo → Settings → Pages
2. Source: **Deploy from a branch**
3. Branch: **main**, Folder: **/docs**
4. Save → 1~2분 후 `https://<본인>.github.io/timing-dashboard/` 활성화

### 4. 매일 데이터 갱신

```powershell
cd timing-dashboard-v2
python build.py --fetch                    # 평일 아침 (보유만)
# 또는 주 2회
python build.py --fetch --full             # 월/목 (스크리너 포함)

git add docs/
git commit -m "data refresh $(Get-Date -Format yyyy-MM-dd)"
git push
```

Push 후 1~2분 이내 GitHub Pages 가 자동 재배포. 모바일에서 새로고침하면 최신.

## 시그널 룰셋 (v1 동일, 참고용)

### 기술적 (±7)
RSI(14) · BB(20,2σ) · MA20/MA60 배열 · 거래량 서지

### 수급 (±4) — KR 전용
외국인·기관 5일 누적 ± 3일 연속 매수/매도

### 포지션 상태 (±2) — 보유만
평단 대비 상태 · 목표가/손절가 터치

### 총점 → 라벨 (한글·KR 관행 색상)
| 총점 | 라벨 | 힌트 | 색상 |
|---|---|---|---|
| ≥ +6 | **강력매수** | 동반 강세 | 진한 빨강 |
| +3 ~ +5 | **매수** | 우호 셋업 | 빨강 |
| −2 ~ +2 | **관망** (default) | 중립 | 회색 |
| −5 ~ −3 | **축소** | 차익 검토 | 파랑 |
| ≤ −6 | **매도** | 리스크 경고 | 진한 파랑 |

- KR 증권 관행에 맞춰 **매수=빨강 / 매도=파랑** 컬러 체계. 해외 차트 관행과 반대이지만 국내 유저 직관과 일치.
- 카드 헤더에는 라벨 + 점수 + 짧은 힌트 3요소로 표시.
- 확장 시 `−6 ←→ +6` 범위 **게이지 바**로 점수 위치를 시각화하고, 라벨·포지션 상태에 따른 2~3줄 해석 텍스트를 노출.

## 단기(2개월) 목표가 로직

```
short_target = min(
    current × (1 + ATR_20d_pct × √(42/20) × 2.0),   # 변동성 기반
    current + (long_target − current) × 0.35        # 장기 목표의 35% 진행
)
```

2개월 = 42 영업일. ATR 기반은 "변동성 2σ 범위", 장기 35% 는 fundamentals 상한. 둘 중 작은 값으로 **어차피 안 되는 수치 안 찍기**.

**평단 아래 종목**: 로직 그대로. 단기 목표가 평단 아래로 찍혀도 "기술적 회복선"이지 "평단 회복 보장"은 아니라고 라벨링.

## 신규 매수 스크리너 (KOSPI 200 + KOSDAQ 150)

Stan Weinstein Stage Analysis + 월가 PM 스타일 기술적 셋업 복합 스코어링.

| 항목 | 가중치 |
|---|---|
| Stage 2 추세 (가격>MA200 & MA200 30일 기울기>0) | +2.0 |
| MA 정배열 (MA20>MA60>MA120) | +1.5 |
| Pullback-in-uptrend (MA20~MA50 조정 + RSI 40~55) | +1.5 |
| BB Squeeze (BB폭 < 6M 평균의 50%) | +1.0 |
| RSI 40~55 + 상승 전환 | +1.0 |
| 거래량 서지 (≥1.5× 20D 평균) | +0.5 |
| 페널티: 52주 고점 10% 내 | −1.5 |
| 페널티: 가격 < MA200 (Stage 4) | −2.0 |

보유 12종목은 제외, **score ≥ 5** 상위 8개 노출. 기준 미달이면 "조건 충족 종목 없음" — 억지로 사지 말라는 신호.

**임계치 조정 이력**: 초기값은 `score ≥ 6` 상위 5였으나, 2026-04 국내 지수 고점 부근에서 대부분 종목이 52주 고점 10% 이내(−1.5 페널티)에 걸려 결과가 자주 비었음. 관찰 후보를 늘려 "지금 시장에 실제로 Stage 2 초입인 종목이 있기나 한가"를 보는 용도로 조정.

**한계**: 기술적 셋업만 봄. 실적, 공시, 뉴스, 밸류에이션, 매크로 무시. 최종 판단은 유저 책임.

## 수급 반전 시그널 로직

카드 헤더 아래에 배지로 표시. 기준(simplystock은 미공개, 본 대시보드 자체 정의):

| 종류 | 조건 |
|---|---|
| 외국인 매수 반전 (bull) | 직전 5D 누적 순매도(<0) → 최근 5D 누적 순매수(>0) **AND** 최근 2일 연속 순매수 |
| 외국인 매도 반전 (bear) | 직전 5D 누적 순매수(>0) → 최근 5D 누적 순매도(<0) **AND** 최근 2일 연속 순매도 |
| 기관 반전 | 위와 동일 로직을 기관 순매수에 적용 |
| 동시 반전 (combined) | 외국인·기관이 같은 방향으로 동시에 반전 — 강한 수급 전환 신호 |
| 공매도 배지 | 잔고 수량 5D +20% 이상 bear / −15% 이하 bull |

반전 배지는 **시그널 총점(±6 등급) 과는 독립적으로** 표시된다. 즉 Hold 종목도 수급 반전 배지를 달 수 있다 — 엔진이 놓친 단기 방향 전환을 시각적으로 보완하는 장치.

## 프로그램 매매 (Feature D, 미구현)

pykrx 1.2.7 은 프로그램매매(차익·비차익) 전용 API를 제공하지 않는다. 대시보드의 `program-section` UI 자리는 준비되어 있고 `data.program_trading_30d` 필드가 채워지면 자동 활성화된다. 수집 파이프라인 대안:

1. **KRX Data Marketplace** 직접 파싱 — 2025-12-27 로그인 개편 이후 `stmdt0601/0602` 경로가 계정 필요. 로봇 접근 정책 모호.
2. **네이버 증권 프로그램매매 페이지** 스크래핑 — TOS 회색지대, 자동 재게시 위험.
3. **공공데이터포털 API** — 가입·키 발급 필요, 일일 한도.

현재는 **Feature A/B/C 만으로도 실제 수급 판단이 충분히 가능**하다는 판단하에 D는 별도 결정 사안으로 분리.

## 데이터 갱신 자동화 (실험)

`.github/workflows/refresh.yml` 에 매일 KST 16:30 cron job 이 있습니다. **pykrx 가 GitHub Actions runner(Azure IP)에서 돌아가는지는 확인되지 않았습니다.** 며칠 관찰 후:

- ✅ 매일 자동 커밋 들어옴 → 그대로 유지, PC 완전 독립
- ❌ workflow 실패 또는 pykrx 차단 → 비활성화 후 로컬 수동 갱신 or Windows 작업스케줄러

초기 1~2주는 모니터링 필요.

## 제한사항

1. **데이터 15~20분 지연** (pykrx = KRX 공개 페이지 비공식 파서)
2. **공매도 잔고 T+3 지연**
3. **기술지표는 후행** — RSI/MA 는 추세 꺾인 *후* 반응
4. **뉴스·이벤트 블라인드** — 실적/공시/매크로 미반영
5. **Regime 수동 선택** — 엔진이 판단하지 않고 유저가 매크로 국면을 앵커로 설정
6. **판단 보조 도구이지 자동매매 신호 아님**

## Stale 경고

`meta.last_updated` 기준:
- 24시간 경과: 노랑 배너
- 72시간 경과: 빨강 배너 (갱신 전엔 쓰지 말 것)
