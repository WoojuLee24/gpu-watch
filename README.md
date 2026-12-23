# gpu-watch

> **재개 메모** (2026-12-23)
> - 지금: 10개 기관 12개 게시판 감시 스크립트 완성, 기업마당 빼고 11곳 수집 확인, 테스트 4개 통과
> - 다음: (저장소 올림 github.com/WoojuLee24/gpu-watch, 비공개) Secrets(SMTP_PASS, BIZINFO_KEY) 등록 → Actions 수동 실행으로 해외 서버 접속 확인
> - 막힘: 기업마당 인증키 신청 (사용자)

GPU 지원 사업 공고를 매일 09:00(KST) 확인해서, 새 공고가 있으면 메일로 보낸다.
GitHub Actions 에서 돌아서 PC·Claude 가 꺼져 있어도 된다.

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
- 메일은 새 공고가 있거나, 확인 실패한 사이트가 있을 때만 보낸다. 공고 0건도 실패로 본다 (게시판 구조가 바뀐 것).
- aiinfrahub.kr 은 중간 인증서를 안 보내서 `certs/globalsign-alphassl-2025.pem` 을 함께 쓴다 (2029-06 만료).

## 설정

GitHub → Settings → Secrets and variables → Actions 에 두 개 등록.

| 이름 | 값 |
|---|---|
| `SMTP_PASS` | Gmail 앱 비밀번호 16자리 (conf-watch 와 같은 것) |
| `BIZINFO_KEY` | 기업마당 → 정책정보 개방(https://www.bizinfo.go.kr/apiList.do) → API 신청으로 받은 인증키 |

## 로컬 실행

```bash
pip install -r requirements.txt
pytest -q tests
python gpuwatch.py --dry-run     # 메일·상태 갱신 없이 결과만 출력
SMTP_PASS=... BIZINFO_KEY=... python gpuwatch.py
```
