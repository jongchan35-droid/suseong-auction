# 대구 수성구 아파트 경매 주간 보고서 배포 가이드

본 문서는 대법원 법원경매정보 Playwright 자동 크롤링, GitHub Actions 주간 자동 실행, GitHub Pages 대시보드 배포, 텔레그램 알림 설정 및 로컬 테스트 방법을 정리합니다.

---

## 1. GitHub Repository Secrets 설정

GitHub 저장소의 **Settings → Secrets and variables → Actions → New repository secret**에서 아래 4개 키를 등록하세요.

| Secret 이름 | 설명 | 비고 |
| --- | --- | --- |
| `MOLIT_API_KEY` | 국토교통부 아파트 매매 실거래가 상세 자료 API 키 | 공공데이터포털 **Decoding 키** 권장 (이중 인코딩 방지 내장) |
| `TELEGRAM_BOT_TOKEN` | 텔레그램 봇 토큰 | `@BotFather`에서 `/newbot`으로 발급 |
| `TELEGRAM_CHAT_ID` | 알림을 수신할 텔레그램 채팅 ID | 개인 채팅 ID 또는 채널/그룹 ID (`getUpdates` API 등으로 확인) |
| `DASHBOARD_URL` | 배포된 GitHub Pages 대시보드 URL | 예: `https://<username>.github.io/<repo-name>/` |

> **보안 주의**: `.env` 파일은 `.gitignore`에 등록되어 있으므로 절대 Git 저장소에 커밋하지 마세요.

---

## 2. GitHub Pages 배포 설정

1. GitHub 저장소의 **Settings → Pages**로 이동합니다.
2. **Build and deployment** 항목에서 아래와 같이 설정합니다.
   - **Source**: `Deploy from a branch`
   - **Branch**: `main`
   - **Folder**: `/docs`
3. **Save**를 클릭하면 `docs/index.html`이 루트 페이지로 배포됩니다.
4. `src/main.py` 실행 시 `docs/data/weekly_report.json`이 자동 갱신되며, GitHub Actions가 변경사항을 커밋·푸시하면 GitHub Pages 대시보드에 자동 반영됩니다.
5. 배포 완료 후 생성된 URL(`https://<username>.github.io/<repo-name>/`)을 위 1절의 `DASHBOARD_URL` Secret에 등록합니다.

---

## 3. GitHub Actions 스케줄 및 Playwright 환경

워크플로우 파일: `.github/workflows/weekly_auction_report.yml`

- **자동 실행 스케줄**: 매주 월요일 오전 9시 (KST) = `cron: '0 0 * * 1'` (UTC 기준)
- **Playwright 실행 단계 포함**:
  - `pip install -r requirements.txt` 후 `playwright install chromium` 및 `playwright install-deps chromium` 자동 설치
  - 기본 실행 모드는 `crawl`이며, 크롤링 실패 시 `logs/crawl_error.png`·`logs/crawl_error.html`을 Actions Artifact로 자동 업로드
- **수동 테스트 실행 및 장애 폴백**:
  1. GitHub 저장소 **Actions** 탭 → **Weekly Suseong Auction Report** → **Run workflow**
  2. 실시간 크롤링 테스트: `source = crawl`, `no_notify = true`(선택)
  3. 대법원 사이트 장애 시 수동 CSV 폴백: `source = csv`, `csv_path = data/input/latest_auction.csv`
- **권한**: `permissions: contents: write`로 `docs/data/weekly_report.json`, `data/input/`, `data/cache/` 변경사항을 자동 커밋·푸시합니다.

---

## 4. 로컬 실행 및 테스트 명령어

프로젝트 루트(`~/agent-work/suseong-auction`)에서 가상환경을 사용해 실행합니다.

### 4.1 최초 환경 설치 (Playwright Chromium 포함)
```bash
.venv/bin/pip install -r requirements.txt
.venv/bin/playwright install chromium
```

### 4.2 파이프라인 실행 (크롤링 / CSV 폴백 / 디버깅)
```bash
# 1) 대법원 법원경매정보 실시간 크롤링 + 전체 파이프라인 (알림 생략)
.venv/bin/python src/main.py --source crawl --no-notify

# 2) 로컬 디버깅 (브라우저 창 표시: headless=False)
.venv/bin/python src/main.py --source crawl --headed --no-notify

# 3) 크롤링 장애 시 수동 CSV 폴백 실행
.venv/bin/python src/main.py --source csv --csv-path data/input/latest_auction.csv --no-notify

# 4) 오프라인 실거래 캐시 전용 테스트
.venv/bin/python src/main.py --source csv --csv-path data/input/latest_auction.csv --offline --no-notify
```

### 4.3 텔레그램 단건 테스트
```bash
# 1) 실제 발송 없이 메시지 포맷만 미리보기 (dry-run)
.venv/bin/python src/notifier.py --report data/weekly_report.json --dry-run

# 2) .env에 TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, DASHBOARD_URL 설정 후 실제 단건 발송
.venv/bin/python src/notifier.py --report data/weekly_report.json
```

### 4.4 로컬 대시보드 미리보기 및 단위 테스트
```bash
# 정적 HTTP 서버 실행 후 브라우저에서 http://127.0.0.1:8765/docs/index.html 접속
python3 -m http.server 8765 --bind 127.0.0.1

# pytest 전체 단위 테스트 실행
.venv/bin/pytest -v
```
