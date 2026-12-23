"""GPU 지원 사업 공고 감시: config.yaml 의 사이트에서 검색어에 맞는 새 공고를 찾아 메일로 보낸다.

python gpuwatch.py            # 수집 → 새 공고 있으면 메일 → state/seen.json 갱신
python gpuwatch.py --dry-run  # 메일·상태 갱신 없이 결과만 출력
"""
from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from urllib.parse import urljoin

import certifi
import requests
import yaml
from bs4 import BeautifulSoup

import mailer

ROOT = Path(__file__).parent
STATE = ROOT / "state" / "seen.json"
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) gpu-watch"}  # UA 없으면 막는 사이트가 있다(aiinfrahub)


def env_sub(v):
    """설정 값 안의 ${NAME} 을 환경변수로 바꾼다."""
    if isinstance(v, str):
        return re.sub(r"\$\{(\w+)\}", lambda m: os.environ.get(m.group(1), ""), v)
    if isinstance(v, dict):
        return {k: env_sub(x) for k, x in v.items()}
    return v


def matcher(keywords: list[str]):
    """제목 → 맞은 검색어 목록. 일반 단어는 띄어쓰기·대소문자 무시, re: 는 정규식."""
    rules = []
    for k in keywords:
        if k.startswith("re:"):
            rx = re.compile(k[3:], re.I)
            label = re.sub(r"\(\?<?[=!][^)]*\)", "", k[3:]).upper()  # 메일엔 (?<!..) 빼고 "GPU" 로
            rules.append((label, lambda t, rx=rx: bool(rx.search(t))))
        else:
            n = re.sub(r"\s+", "", k).lower()
            rules.append((k, lambda t, n=n: n in re.sub(r"\s+", "", t).lower()))
    return lambda title: [k for k, f in rules if f(title)]


def ca_bundle(extra: str) -> str:
    """시스템 CA + 사이트가 빠뜨린 중간 인증서를 합친 임시 파일."""
    f = tempfile.NamedTemporaryFile("w", suffix=".pem", delete=False)
    f.write(Path(certifi.where()).read_text() + "\n" + (ROOT / extra).read_text())
    f.close()
    return f.name


def fetch(src: dict) -> list[dict]:
    """사이트 하나 → [{title, link}]"""
    verify = ca_bundle(src["ca_extra"]) if src.get("ca_extra") else True
    params = env_sub(src.get("params") or {})
    if src.get("method") == "POST":
        r = requests.post(src["url"], data=params, headers=UA, timeout=40, verify=verify)
    else:
        r = requests.get(src["url"], params=params, headers=UA, timeout=40, verify=verify)
    r.raise_for_status()
    if src["kind"] == "json":
        return parse_json(r.json(), src)
    r.encoding = r.apparent_encoding if not r.encoding or r.encoding.lower() == "iso-8859-1" else r.encoding
    return parse_html(r.text, src)


def parse_json(data: dict, src: dict) -> list[dict]:
    rows = data.get(src["list_key"])
    if rows is None:
        raise ValueError(f"응답에 {src['list_key']} 없음: {str(data)[:200]}")
    out = []
    for e in rows:
        link = e.get(src["link_key"], "") if src.get("link_key") else src["link"].format(**e)
        out.append({"title": clean(e[src["title_key"]]), "link": link})
    return out


def parse_html(text: str, src: dict) -> list[dict]:
    soup = BeautifulSoup(text, "html.parser")
    out = []
    for it in soup.select(src["item"]):
        t = it.select_one(src["title"]) if src.get("title") else it
        title = clean(t.get_text(" ") if t else "")
        if not title:
            continue
        if src.get("link"):
            m = re.search(src["id_re"], str(it)) if src.get("id_re") else None
            link = src["link"].format(id=m.group(1) if m else "")
        else:
            link = urljoin(src["url"], it.get("href", ""))
        out.append({"title": title, "link": link})
    return out


def clean(s: str) -> str:
    s = re.sub(r"<[^>]+>", " ", html.unescape(s or ""))
    s = s.replace("새로운게시글", "")  # K-Startup 제목 뒤 new 표시
    return re.sub(r"\s+", " ", s).strip()


def run(cfg: dict, seen: dict) -> tuple[list[dict], list[str], dict, list[tuple[str, int]]]:
    """→ (새로 맞은 공고, 실패한 사이트 메시지, 갱신된 seen, 확인한 사이트별 공고 수)"""
    match = matcher(cfg["keywords"])
    new, errors, checked, seen = [], [], [], {k: list(v) for k, v in seen.items()}
    for src in cfg["sources"]:
        name = src["name"]
        try:
            items = fetch(src)
            if not items:  # 0건 = 사이트 구조가 바뀐 것. 조용히 넘기면 공고를 놓친다
                raise ValueError("공고 0건 (게시판 구조 변경 의심)")
        except Exception as e:  # 한 사이트가 죽어도 나머지는 계속
            errors.append(f"{name}: {type(e).__name__}: {str(e)[:200]}")
            continue
        old = set(seen.get(name, []))
        for it in items:
            kws = match(it["title"])
            if kws and it["title"] not in old:
                new.append({**it, "source": name, "keywords": kws})
                old.add(it["title"])
        seen[name] = sorted(old)
        checked.append((name, len(items)))
        print(f"[{name}] {len(items)}건 확인", file=sys.stderr)
    return new, errors, seen, checked


def render(new: list[dict], errors: list[str], checked: list[tuple[str, int]]) -> tuple[str, str]:
    """→ (text, html) 메일 본문"""
    txt, h = [], []
    if new:
        txt.append(f"새 GPU 지원 공고 {len(new)}건")
        h.append(f"<h3>새 GPU 지원 공고 {len(new)}건</h3><ul>")
        for n in new:
            txt.append(f"- [{n['source']}] {n['title']}\n  {n['link']}")
            h.append(f'<li>[{html.escape(n["source"])}] <a href="{html.escape(n["link"])}">{html.escape(n["title"])}</a>'
                     f' <small>({html.escape(", ".join(n["keywords"]))})</small></li>')
        h.append("</ul>")
    if errors:
        txt.append("\n확인 실패한 사이트 (이 사이트의 공고는 놓쳤을 수 있음)")
        h.append("<h4>확인 실패한 사이트 (이 사이트의 공고는 놓쳤을 수 있음)</h4><ul>")
        for e in errors:
            txt.append(f"- {e}")
            h.append(f"<li>{html.escape(e)}</li>")
        h.append("</ul>")
    txt.append(f"\n확인한 사이트 {len(checked)}곳 (게시판 최근 공고 수)")
    h.append(f"<h4>확인한 사이트 {len(checked)}곳 <small>(게시판 최근 공고 수)</small></h4><ul>")
    for name, n in checked:
        txt.append(f"- {name}: {n}건")
        h.append(f"<li>{html.escape(name)}: {n}건</li>")
    h.append("</ul>")
    return "\n".join(txt), "\n".join(h)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="메일·상태 갱신 없이 출력만")
    ap.add_argument("--config", default=str(ROOT / "config.yaml"))
    a = ap.parse_args()

    cfg = yaml.safe_load(Path(a.config).read_text())
    seen = json.loads(STATE.read_text()) if STATE.exists() else {}
    new, errors, seen, checked = run(cfg, seen)
    text, body = render(new, errors, checked)
    print(text if new or errors else "새 공고 없음, 실패 없음\n" + text)
    if a.dry_run:
        return 0
    if new or errors:
        m = cfg["mail"]
        subj = f"{m.get('subject_prefix', '[gpu-watch]')} 새 공고 {len(new)}건" + (f", 확인 실패 {len(errors)}곳" if errors else "")
        mailer.send(subj, body, text, mailer.settings(m))
    STATE.parent.mkdir(exist_ok=True)
    STATE.write_text(json.dumps(seen, ensure_ascii=False, indent=1) + "\n")  # 메일 성공 뒤에만 저장 → 실패 시 다음 번에 다시 보냄
    return 0


if __name__ == "__main__":
    sys.exit(main())
