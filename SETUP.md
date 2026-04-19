# GitHub Pages 배포 + 운영 가이드

GitHub을 처음 쓰는 사용자 기준. 터미널보다 GitHub Desktop(GUI)을 전제로 작성.

---

## 0. 전체 그림

공개 정적 웹사이트를 만드는 과정입니다.
(1) 코드 저장소를 GitHub에 만들기 → (2) 로컬 PC에서 그 저장소로 파일 업로드 → (3) GitHub Pages 기능 켜기 → (4) 모바일에서 URL 확인.

---

## 1. GitHub 계정 만들기 (3분)

1. https://github.com/signup 접속
2. 이메일, 비밀번호, 유저네임 입력. **유저네임은 URL의 일부가 됩니다** (예: `https://<유저네임>.github.io/...`). 짧게.
3. 이메일 인증
4. Free 플랜으로 충분. 결제 정보 입력 불필요.

---

## 2. Git + GitHub Desktop 설치 (5분)

1. https://desktop.github.com/ 에서 GitHub Desktop 다운로드 → 설치. Git도 자동 포함.
2. 앱 실행 → "Sign in to GitHub.com" 클릭 → 브라우저 로그인 → "Authorize GitHub Desktop" 승인.
3. Name/Email 확인 후 진행.

---

## 3. GitHub에서 빈 레포 만들기 (2분)

1. https://github.com/new
2. Repository name: `timing-dashboard`
3. **Public** 선택
4. "Add a README file", ".gitignore", "license" **전부 체크 해제** (빈 레포로 시작)
5. Create repository

---

## 4. 로컬 v2 폴더를 레포에 연결 + 첫 업로드 (5분)

GitHub Desktop에서:

1. File → **Add local repository**
2. Local path: `C:\...\투자\timing-dashboard-v2`
3. "this directory does not appear to be a Git repository" 경고 → **"create a repository"** 링크
4. Create repository

그러면 Changes 탭에 추적될 파일 리스트가 뜹니다. **반드시 확인할 것**:

- `portfolio.json`(루트)이 리스트에 **없어야 함** ← `.gitignore`가 막는 게 정상
- `docs/`, `build.py`, `README.md`, `.github/` 만 있으면 OK

5. Summary: `initial v2 commit` → **Commit to main**
6. 상단 "Publish repository" 클릭
7. "Keep this code private" **체크 해제** → **Publish Repository**

브라우저에서 `https://github.com/<유저네임>/timing-dashboard` 접속해 파일들이 올라와 있는지 확인.

---

## 5. GitHub Pages 활성화 (2분)

1. 레포 → **Settings** 탭
2. 좌측 **Pages**
3. Source: **Deploy from a branch** / Branch: **main** / 폴더: **/docs**
4. **Save**
5. 1~3분 후 "Your site is live at `https://<유저네임>.github.io/timing-dashboard/`" 표시.

---

## 6. Actions 권한 설정 (자동 갱신용, 1분)

1. Settings → **Actions** → **General**
2. "Workflow permissions"에서 **Read and write permissions** 선택
3. **Save**

---

## 7. 모바일 확인

URL을 아이폰/안드로이드에서 열고 홈 화면 추가하면 앱처럼 사용 가능.

---

# 매일 운영 워크플로우

## A안: GitHub Actions 자동 (이상 시나리오)

- 평일 KST 16:30 자동 실행, 데이터 커밋 → Pages 자동 재배포
- 스크리너는 월/목에만
- 모니터링: `https://github.com/<유저네임>/timing-dashboard/actions` 에서 성공/실패 확인
- pykrx가 Azure IP에서 KRX 데이터 수집 가능한지는 미검증. 1~2주 관찰 필요.

## B안: 로컬 수동 (A안 실패 시)

PowerShell:
```powershell
cd C:\...\투자\timing-dashboard-v2
python build.py --fetch
```

GitHub Desktop:
1. Changes에 변경된 JSON 보임
2. Summary: `data refresh 2026-04-20`
3. **Commit to main** → **Push origin**

---

# 트러블슈팅

**레포에 portfolio.json이 실수로 올라갔다면**
- 즉시 레포를 private 전환 → `git rm --cached portfolio.json` → commit → push. 최악엔 레포 삭제 후 재생성.

**GitHub Pages URL이 404**
- Settings → Pages에서 "Your site is live at..." 확인. 5분 이상 404면 Branch/Folder 재확인.

**Actions 워크플로우가 계속 실패**
- Actions 탭 → 실패한 run → 로그. "Connection reset" / "HTTPError" 면 pykrx IP 차단. `refresh.yml` 비활성화 후 B안 전환.

**페이지가 옛날 데이터**
- 브라우저 캐시. 강제 새로고침.

---

# 보안 체크리스트 (첫 push 전)

1. `portfolio.json`이 `timing-dashboard-v2/` 폴더 안에 없는가? (상위 `투자/` 레벨에만 존재해야)
2. `docs/portfolio_public.json`에 `shares`, `eval`, `weight`, `cost` 단어 없음을 육안 검증
3. Changes 탭에 `.env`, 키 파일 등 낯선 파일 없음 확인
