#!/bin/bash
# cron 에서 매일 실행: 수집·메일 → 상태 커밋·push. 비밀번호는 .env (git 에 안 올림)
cd "$(dirname "$0")" || exit 1
set -a; . ./.env; set +a
.venv/bin/python gpuwatch.py || exit 1
git add state docs && { git diff --cached --quiet || git commit -qm "daily: $(date +%F)"; } && git push -q
