"""GPU 지원 사업 공고 감시: config.yaml 의 사이트에서 검색어에 맞는 공고를 모아, 새 공고가 있으면 메일로 보낸다.

python gpuwatch.py            # 수집 → 새 공고(또는 실패) 있으면 메일 → state/ 갱신
python gpuwatch.py --dry-run  # 메일·상태 갱신 없이 docs/report.html 만 만든다
"""
from __future__ import annotations

import argparse
import datetime as dt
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
SEEN = ROOT / "state" / "seen.json"         # 사이트별로 이미 본 공고 제목 (NEW 판별)
CATALOG = ROOT / "state" / "matched.json"   # 검색어에 맞은 공고 전체 (기간·상태 표)
REPORT = ROOT / "docs" / "report.html"
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) gpu-watch"}  # UA 없으면 막는 사이트가 있다(aiinfrahub)
KST = dt.timezone(dt.timedelta(hours=9))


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


# ---------------------------------------------------------------- 날짜
_Y = r"(20\d\d|'\d\d)\s*[.\-/년]\s*"
_MD = r"(\d{1,2})\s*[.\-/월]\s*(\d{1,2})"
RANGE = re.compile(rf"{_Y}{_MD}[^~\n]{{0,25}}?~\s*(?:{_Y})?{_MD}")
END_ONLY = re.compile(rf"마감일자\s*{_Y}{_MD}")
DAY = re.compile(r"(20\d\d)[.\-](\d\d)[.\-](\d\d)")


def _iso(y, m, d) -> str | None:
    y = int(y.lstrip("'")) + (2000 if len(y.lstrip("'")) == 2 else 0)
    try:
        return dt.date(y, int(m), int(d)).isoformat()
    except ValueError:
        return None


def find_period(text: str) -> tuple[str | None, str | None]:
    """'접수기간 2026. 3. 16.(월) 10:00 ~ 3. 30.' → (시작, 마감). 접수/신청/모집 기간 근처를 먼저 본다."""
    text = re.sub("[∼～〜]", "~", text)  # 사이트마다 물결표가 다르다
    m = re.search(r"(접수|신청|모집|공모)\s*기간", text)
    for chunk in ([text[m.start():m.start() + 120]] if m else []) + [text]:
        r = RANGE.search(chunk)
        if r:
            y1, m1, d1, y2, m2, d2 = r.groups()
            return _iso(y1, m1, d1), _iso(y2 or y1, m2, d2)
    e = END_ONLY.search(text)
    return (None, _iso(*e.groups())) if e else (None, None)


def to_day(v) -> str | None:
    """API 날짜 값(ISO 시각, 2026.12.18 등) → KST 날짜."""
    if not v:
        return None
    if "T" in str(v):
        return dt.datetime.fromisoformat(str(v).replace("Z", "+00:00")).astimezone(KST).date().isoformat()
    m = DAY.search(str(v))
    return _iso(*m.groups()) if m else None


# ---------------------------------------------------------------- 수집
def ca_bundle(extra: str) -> str:
    """시스템 CA + 사이트가 빠뜨린 중간 인증서를 합친 임시 파일."""
    f = tempfile.NamedTemporaryFile("w", suffix=".pem", delete=False)
    f.write(Path(certifi.where()).read_text() + "\n" + (ROOT / extra).read_text())
    f.close()
    return f.name


def get(url: str, src: dict, params=None, post=False) -> requests.Response:
    verify = ca_bundle(src["ca_extra"]) if src.get("ca_extra") else True
    if post:
        r = requests.post(url, data=params, headers=UA, timeout=40, verify=verify)
    else:
        r = requests.get(url, params=params, headers=UA, timeout=40, verify=verify)
    r.raise_for_status()
    if not r.encoding or r.encoding.lower() == "iso-8859-1":
        r.encoding = r.apparent_encoding
    return r


def fetch(src: dict) -> list[dict]:
    """사이트 하나 → [{title, link, start, end, posted, closed}]"""
    r = get(src["url"], src, env_sub(src.get("params") or {}), src.get("method") == "POST")
    return parse_json(r.json(), src) if src["kind"] == "json" else parse_html(r.text, src)


def parse_json(data: dict, src: dict) -> list[dict]:
    rows = data.get(src["list_key"])
    if rows is None:
        raise ValueError(f"응답에 {src['list_key']} 없음: {str(data)[:200]}")
    out = []
    for e in rows:
        link = e.get(src["link_key"], "") if src.get("link_key") else src["link"].format(**e)
        out.append({"title": clean(e[src["title_key"]]), "link": link,
                    "start": to_day(e.get(src.get("start_key", ""))), "end": to_day(e.get(src.get("end_key", ""))),
                    "posted": to_day(e.get(src.get("posted_key", ""))), "closed": False})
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
        row = clean((it.find_parent(["tr", "li"]) or it).get_text(" "))  # 같은 줄의 기간·게시일·상태
        start, end = find_period(row)
        days = [_iso(*d) for d in DAY.findall(row)]
        posted = next((d for d in days if d not in (start, end)), None)
        closed = bool(re.search(r"(?<!\S)(종료|마감|접수마감)(?!\S)", row.replace(title, "")))  # NST '종료' 칸
        out.append({"title": title, "link": link, "start": start, "end": end, "posted": posted, "closed": closed})
    return out


def clean(s: str) -> str:
    s = re.sub(r"<[^>]+>", " ", html.unescape(s or ""))
    s = s.replace("새로운게시글", "")  # K-Startup 제목 뒤 new 표시
    return re.sub(r"\s+", " ", s).strip()


def fill_period(item: dict, src: dict) -> None:
    """목록에 기간이 없으면 상세 페이지에서 한 번만 찾는다 (결과는 matched.json 에 남아 다시 안 연다)."""
    if item.get("end") or item.get("detail_checked") or item["link"] == src["url"]:
        return
    item["detail_checked"] = True
    try:
        text = clean(BeautifulSoup(get(item["link"], src).text, "html.parser").get_text(" "))
        item["start"], item["end"] = find_period(text)
    except Exception as e:  # 상세가 안 열려도 목록 정보로 표시
        print(f"  상세 실패 {item['link']}: {e}", file=sys.stderr)


# ---------------------------------------------------------------- 상태
def status(item: dict, today: dt.date) -> str:
    """진행 중 / 예정 / 종료 / 기간 미확인"""
    if item.get("end"):
        if dt.date.fromisoformat(item["end"]) < today:
            return "종료"
        if item.get("start") and dt.date.fromisoformat(item["start"]) > today:
            return "예정"
        return "진행 중"
    if item.get("closed") or re.search(r"접수\s*마감|마감\]|결과|종료", item["title"]):
        return "종료"
    if item.get("posted") and (today - dt.date.fromisoformat(item["posted"])).days > 90:
        return "종료"  # shortcut: 기간 모르는 공고는 게시 90일 지나면 끝난 것으로 본다
    return "기간 미확인"


def run(cfg: dict, seen: dict, catalog: dict) -> tuple[list[str], list[str], list[tuple[str, int]]]:
    """seen·catalog 를 갱신하고 → (새 공고 key, 실패 메시지, 사이트별 공고 수)"""
    match = matcher(cfg["keywords"])
    new, errors, checked = [], [], []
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
            if not kws:
                continue
            k = f"{name}|{it['title']}"
            prev = catalog.get(k, {})
            item = {**prev, **{k: v for k, v in it.items() if v or k not in prev}, "source": name, "keywords": kws}
            fill_period(item, src)
            catalog[k] = item
            if it["title"] not in old:
                new.append(k)
                old.add(it["title"])
        seen[name] = sorted(old)
        checked.append((name, len(items)))
        print(f"[{name}] {len(items)}건 확인", file=sys.stderr)
    return new, errors, checked


# ---------------------------------------------------------------- 보고서 (conf-watch report.py 형식)
CSS = """
body{font-family:-apple-system,Segoe UI,Roboto,'Noto Sans KR',sans-serif;color:#1f2328;max-width:820px;margin:0 auto;padding:12px;line-height:1.5}
h1{font-size:20px;margin:0 0 4px} h2{font-size:16px;margin:24px 0 8px;border-bottom:1px solid #d0d7de;padding-bottom:4px}
table{border-collapse:collapse;width:100%;font-size:13px} td,th{border-bottom:1px solid #eaeef2;padding:6px 4px;text-align:left;vertical-align:top}
th{background:#f6f8fa} .muted{color:#656d76;font-size:12px} .new{background:#fff8c5} .tag{display:inline-block;background:#ddf4ff;color:#0969da;border-radius:10px;padding:0 6px;margin:1px;font-size:11px}
a{color:#0969da} .newb{background:#cf222e;color:#fff;border-radius:4px;padding:0 4px;font-size:10px;font-weight:bold}
.st{border-radius:10px;padding:1px 7px;font-size:11px;white-space:nowrap} .st.on{background:#dafbe1;color:#1a7f37} .st.soon{background:#ddf4ff;color:#0969da} .st.unk{background:#eaeef2;color:#57606a} .st.off{background:#ffebe9;color:#cf222e}
td:first-child,th,.d{white-space:nowrap}
"""
STATUS_STYLE = {"진행 중": "on", "예정": "soon", "기간 미확인": "unk", "종료": "off"}


def key(it: dict) -> str:
    return f"{it['source']}|{it['title']}"


def esc(s) -> str:
    return html.escape(str(s or ""))


def table(items: list[dict], new: set[str], today: dt.date) -> str:
    rows = []
    for it in items:
        k, st = key(it), status(it, today)
        dd = (dt.date.fromisoformat(it["end"]) - today).days if it.get("end") else None
        dday = ("D-day" if dd == 0 else f"D-{dd}") if dd is not None and dd >= 0 else "–"
        badge = '<span class="newb">NEW</span> ' if k in new else ""
        tags = "".join(f'<span class="tag">{esc(x)}</span>' for x in it["keywords"])
        period = (f"{it.get('start') or '?'}<br>~ {it['end']}" if it.get("end") else '<span class="muted">공고문 확인</span>')
        rows.append(f'<tr class="{"new" if k in new else ""}"><td><b>{dday}</b></td><td>{esc(it["source"])}</td>'
                    f'<td>{badge}<a href="{esc(it["link"])}"><b>{esc(it["title"])}</b></a> {tags}</td>'
                    f'<td class="d">{period}</td><td class="muted d">{it.get("posted") or "–"}</td>'
                    f'<td><span class="st {STATUS_STYLE[st]}">{st}</span></td></tr>')
    return ("<table><tr><th>마감</th><th>기관</th><th>공고</th><th>접수 기간</th><th>게시일</th><th>상태</th></tr>"
            + "".join(rows) + "</table>")


def split(catalog: dict, today: dt.date, closed_max: int = 20) -> tuple[list[dict], list[dict]]:
    """→ (진행 중·예정·기간 미확인: 마감 임박순, 종료: 최근순 closed_max 건)"""
    items = list(catalog.values())
    live = [x for x in items if status(x, today) != "종료"]
    done = [x for x in items if status(x, today) == "종료"]
    live.sort(key=lambda x: (x.get("end") or "9999", x["title"]))
    done.sort(key=lambda x: x.get("end") or x.get("posted") or "", reverse=True)
    return live, done[:closed_max]


def build_html(now: dt.datetime, catalog: dict, new: set[str], errors: list[str], checked: list[tuple[str, int]]) -> str:
    today = now.astimezone(KST).date()
    live, done = split(catalog, today)
    p = [f"<h1>GPU 지원 사업 공고</h1>"
         f'<div class="muted">{now.astimezone(KST):%Y-%m-%d %H:%M} KST · 새 공고 {len(new)}건 · '
         f"진행 중·예정 {len(live)}건 · 확인한 사이트 {len(checked)}곳</div>"]
    p.append(f"<h2>🟢 진행 중·예정 ({len(live)})</h2>")
    p.append(table(live, new, today) if live else '<p class="muted">진행 중인 공고 없음</p>')
    p.append(f"<h2>⚪ 종료 (최근 {len(done)})</h2>")
    p.append(table(done, new, today) if done else '<p class="muted">없음</p>')
    p.append('<p class="muted">접수 기간은 목록·공고문에서 자동 추출한 값이라 틀릴 수 있음 — 신청 전 공고문 확인. '
             "기간을 못 찾은 공고는 '기간 미확인', 게시 90일이 지나면 종료로 봄.</p>")
    p.append("<h2>🔎 확인한 사이트</h2><p class=\"muted\">"
             + " · ".join(f"{esc(n)} {c}건" for n, c in checked) + "</p>")
    if errors:
        p.append('<p class="muted">⚠️ 확인 실패 (이 사이트 공고는 놓쳤을 수 있음)<br>' + "<br>".join(esc(e) for e in errors) + "</p>")
    return (f'<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>gpu-watch</title><style>{CSS}</style></head><body>{"".join(p)}</body></html>')


def build_text(now: dt.datetime, catalog: dict, new: set[str], errors: list[str], checked: list[tuple[str, int]]) -> str:
    today = now.astimezone(KST).date()
    live, done = split(catalog, today)
    line = lambda x: (f"- {'[NEW] ' if key(x) in new else ''}[{status(x, today)}] "
                      f"{x['title']} ({x['source']}, ~{x.get('end') or '?'})\n  {x['link']}")
    t = [f"새 공고 {len(new)}건", f"\n진행 중·예정 ({len(live)})"] + [line(x) for x in live]
    t += [f"\n종료 (최근 {len(done)})"] + [line(x) for x in done]
    t += [f"\n확인한 사이트 {len(checked)}곳: " + ", ".join(f"{n} {c}건" for n, c in checked)]
    t += ["\n확인 실패: " + "; ".join(errors)] if errors else []
    return "\n".join(t)


def load(p: Path) -> dict:
    return json.loads(p.read_text()) if p.exists() else {}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="메일·상태 갱신 없이 docs/report.html 만")
    ap.add_argument("--config", default=str(ROOT / "config.yaml"))
    a = ap.parse_args()

    cfg = yaml.safe_load(Path(a.config).read_text())
    seen, catalog = load(SEEN), load(CATALOG)
    new, errors, checked = run(cfg, seen, catalog)
    now = dt.datetime.now(KST)
    body = build_html(now, catalog, set(new), errors, checked)
    text = build_text(now, catalog, set(new), errors, checked)
    REPORT.parent.mkdir(exist_ok=True)
    REPORT.write_text(body)
    print(text)
    if a.dry_run:
        return 0
    if new or errors:
        m = cfg["mail"]
        subj = f"{m.get('subject_prefix', '[gpu-watch]')} 새 공고 {len(new)}건" + (f", 확인 실패 {len(errors)}곳" if errors else "")
        mailer.send(subj, body, text, mailer.settings(m))
    SEEN.parent.mkdir(exist_ok=True)  # 메일 성공 뒤에만 저장 → 실패 시 다음 번에 다시 보냄
    SEEN.write_text(json.dumps(seen, ensure_ascii=False, indent=1) + "\n")
    CATALOG.write_text(json.dumps(catalog, ensure_ascii=False, indent=1) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
