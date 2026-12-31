# gpu-watch

> **재개 메모** (2026-12-31)
> - 지금: 11곳 감시, PC cron 매일 09:00 자동 실행 중 (12-24~12-31 매일 성공, 커밋 "daily: 날짜"). 안내 글은 메일 맨 아래 "참고"로
> - 다음: 할 일 없음 (돌아가는지만 가끔 logs/daily.log 확인). 기업마당 인증키 받으면 config 주석 풀기
> - 막힘: 없음

## 이어서 하기 (인수인계, 2026-12-31)
1. 한 일: GPU 지원 공고 11곳 감시 → 매일 메일 (진행 중·예정 / 종료 표, NEW 강조, 진행 중 공고는 첨부 공고문에서 접수·사용 기간·GPU·중복 지원 추출, 안내 글은 맨 아래 참고)
2. 파일: 코드 `~/git/gpu-watch` = GitHub WoojuLee24/gpu-watch (공개, main). 상태 `state/seen.json`·`state/matched.json`, 메일 사본 `docs/report.html`, 로그 `logs/daily.log`(git 제외)
3. 도는 것: 상주 프로세스 없음. crontab `0 9 * * * run_daily.sh` → 실행·메일·state 커밋·push. GitHub Actions 는 수동 실행만 (AICA 가 해외 IP 403)
4. 비밀: Gmail 앱 비밀번호는 `.env`(git 제외, 600)와 GitHub secret `SMTP_PASS` 에만 있음. 여기 적지 않음
5. 다음·승인 대기: 없음. 선택 과제 = 기업마당 인증키(부산·울산 지역 사업만 추가됨), KAIT 상세 페이지는 못 읽음(목록 링크만)
6. 확인 명령: `tail -30 ~/git/gpu-watch/logs/daily.log` / 수동 실행 `~/git/gpu-watch/run_daily.sh` / 테스트 `cd ~/git/gpu-watch && .venv/bin/python -m pytest -q tests`

GPU 지원 사업 공고를 매일 09:00(KST) 확인해서, 새 공고가 있으면 메일로 보낸다.
연구실 PC 의 cron 으로 돈다 (`run_daily.sh`, 매일 09:00). Claude 는 꺼져 있어도 되고 PC 만 켜져 있으면 된다.
GitHub Actions 는 AICA 가 해외 IP 를 막아서(403) 수동 실행만 남겼다.

## 감시 사이트 (`config.yaml` 의 `sources`)

| 기관 | 게시판 |
|---|---|
| 국가 AI컴퓨팅자원 지원포털 (NIPA·KAIT) | 사업 공고 (API) |
| 기업마당 | 지원사업 공고 (공식 API, 인증키 필요) |
| 정보통신산업진흥원(NIPA) | 사업공고 |
| KISTI 국가슈퍼컴퓨팅센터 | 공지 |
| 인공지능산업융합사업단(AICA) | 사업공고, 공지사항 |
| 국가과학기술연구회(NST) | 사업공고, 공지사항 |
| 한국정보통신진흥협회(KAIT) | 알림마당 |
| 과학기술정보통신부 | 사업공고 |
| 범부처 R&D 통합시스템(IRIS) | 사업공고 (API) |
| K-Startup | 모집중 공고 |

- 검색어: `GPU`, `NPU`, `HPC`, `컴퓨팅 자원`, `AI컴퓨팅`, `고성능 컴퓨팅`, `슈퍼컴`, `AI 데이터센터` (제목 기준, 띄어쓰기 무시)
- 메일은 매일 보낸다 (`mail.send_when_no_news`). 모집 단어(모집·공고·공모·신청) 없이 안내·결과·설명회 등만 있는 글은 맨 아래 "참고: 안내 글" 로. 본문은 conf-watch 형식 표: 진행 중·예정 / 종료(최근 20), 새 공고는 NEW 표시와 노란 줄. 공고 0건도 실패로 본다 (게시판 구조가 바뀐 것).
- 진행 중·예정 공고는 상세 페이지와 첨부 공고문(pdf·hwp·hwpx)을 받아 (진행 중인 동안 매일 다시 읽음, 정정 공고 대응) 접수 기간 · 사용 기간 · GPU 종류·규모 · 중복 지원 줄을 원문 그대로 뽑아 메일에 넣는다. pdf 는 pdftotext(poppler-utils) 필요.
- aiinfrahub.kr 은 중간 인증서를 안 보내서 `certs/globalsign-alphassl-2025.pem` 을 함께 쓴다 (2029-06 만료).

## 설정

저장소 폴더의 `.env` (git 에 안 올림, 권한 600) 에 넣는다. Actions 수동 실행용으로 GitHub Secrets 에도 같은 이름으로 등록.

| 이름 | 값 |
|---|---|
| `SMTP_PASS` | Gmail 앱 비밀번호 16자리 (conf-watch 와 같은 것) |
| `BIZINFO_KEY` | 기업마당 → 정책정보 개방(https://www.bizinfo.go.kr/apiList.do) → API 신청으로 받은 인증키 |

## 로컬 실행

```bash
pip install -r requirements.txt
python -m pytest -q tests
python gpuwatch.py --dry-run     # 메일·상태 갱신 없이 docs/report.html 만 만든다
SMTP_PASS=... BIZINFO_KEY=... python gpuwatch.py
```
