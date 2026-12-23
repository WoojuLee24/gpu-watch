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
_Y = r"(20\d\d|['’‘]\d\d)\s*[.\-/년]\s*"
_MD = r"(\d{1,2})\s*[.\-/월]\s*(\d{1,2})"
RANGE = re.compile(rf"{_Y}{_MD}[^~\n]{{0,25}}?~\s*(?:{_Y})?{_MD}")
END_ONLY = re.compile(rf"마감일자\s*{_Y}{_MD}")
DAY = re.compile(r"(20\d\d)[.\-](\d\d)[.\-](\d\d)")


def _iso(y, m, d) -> str | None:
    y = y.lstrip("'’‘")
    y = int(y) + (2000 if len(y) == 2 else 0)
    try:
        return dt.date(y, int(m), int(d)).isoformat()
    except ValueError:
        return None


def find_period(text: str) -> tuple[str | None, str | None]:
    """'접수기간 2026. 3. 16.(월) 10:00 ~ 3. 30.' → (시작, 마감). 접수/신청/모집 기간 근처를 먼저 본다."""
    text = re.sub("[∼～〜]", "~", text)  # 사이트마다 물결표가 다르다
    m = re.search(r"(접수|신청|모집|공모|공고)\s*기간", text)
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


def get(url: str, src: dict, params=None, post=False, referer: str | None = None) -> requests.Response:
    verify = ca_bundle(src["ca_extra"]) if src.get("ca_extra") else True
    headers = {**UA, "Referer": referer} if referer else UA  # KISTI 첨부는 Referer 없으면 막는다
    if post:
        r = requests.post(url, data=params, headers=headers, timeout=40, verify=verify)
    else:
        r = requests.get(url, params=params, headers=headers, timeout=40, verify=verify)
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
        out.append({"title": title, "link": link, "start": start, "end": end, "posted": posted, "closed": closed,
                    "id": m.group(1) if src.get("id_re") and m else None})
    return out


def clean(s: str) -> str:
    s = re.sub(r"<[^>]+>", " ", html.unescape(s or ""))
    s = s.replace("새로운게시글", "")  # K-Startup 제목 뒤 new 표시
    return re.sub(r"\s+", " ", s).strip()


# ---------------------------------------------------------------- 공고문 읽기 (진행 중·예정만)
REINSPECT_DAYS = 1  # 매일 메일을 보내므로 진행 중 공고는 매일 다시 읽는다
FILE_EXT = re.compile(r"\.(pdf|hwpx|hwp)\b", re.I)
GPU_MODEL = re.compile(r"(?<![A-Za-z])(G[BH][123]00|[HB][12]00|B300|A100|A6000|L40S?|RTX ?\w+|MI\d{3}X?|Gaudi ?\d?|RNGD|ATOM|NPU)(?![a-z])")
HEADING = re.compile(r"^\d+\.\s*\S.{0,25}$")  # "6. 공고기간 및 제출방법" 같은 소제목
BULLET = re.compile(r"^([ㅇo○●◦□■▪※\-\*·①-⑳]|\d+[.)]|[가-하][.)])\s*")  # 새 항목 시작
FIELDS = {  # 항목 → (찾는 줄, 빼는 줄)
    "접수 기간": (r"(접수|신청|모집|공모|공고)\s*(기간|마감|일정)", None),
    "사용 기간": (r"(사용|이용|지원|활용|베타|협약|서비스|제공|사업)\s*기간|최대\s*\d+\s*(개월|년)", r"(접수|신청|모집|공모|공고)\s*기간|유효기간"),
    "GPU 종류·규모": (GPU_MODEL.pattern + r"|지원\s*규모|\d+\s*(장|노드|서버)\s*(내외|이내|까지)|(최소|최대)\s*\d+\s*(장|노드|서버)|1\s*서버\s*=|구좌|노드\s*시간|노드당", None),
    "중복 지원": (r"중복", r"중복\s*가능\)|중복할인"),
}


def attachments(page: str, page_url: str, file_post: dict | None = None) -> list[tuple[str, str, dict | None]]:
    """상세 페이지 → [(파일 이름, 주소, POST 값)] 공고문(pdf·hwp·hwpx)만.
    주소는 href 또는 onclick 안의 경로. file_post 가 있으면 a 태그의 data-* 값을 POST 로 보낸다 (KISTI)."""
    out = []
    for a in BeautifulSoup(page, "html.parser").find_all("a"):
        name = clean(a.get("data-filename") or a.get("data-name") or a.get_text(" "))
        m = FILE_EXT.search(name)
        if not m:
            continue
        name = name[:m.end()]
        if file_post:
            data = {k: a.get(attr) for k, attr in file_post["fields"].items()}
            if all(data.values()):
                out.append((name, file_post["url"], data))
            continue
        href = a.get("href") or ""
        if not href or href.startswith(("javascript", "#")):
            p = re.search(r"'(/[^']+)'", html.unescape(a.get("onclick") or ""))
            if not p:
                continue
            href = p.group(1) + (requests.utils.quote(name) if p.group(1).endswith("=") else "")
        url = urljoin(page_url, href)
        if url not in [u for _, u, _ in out]:
            out.append((name, url, None))
    return out[:4]


def hwp_text(data: bytes) -> str:
    """HWP 5 본문 문단 글자 (BodyText/Section*, PARA_TEXT=67 레코드)."""
    import io, struct, zlib
    import olefile
    f = olefile.OleFileIO(io.BytesIO(data))
    compressed = f.openstream("FileHeader").read()[36] & 1
    out = []
    for e in sorted((e for e in f.listdir() if e[0] == "BodyText"), key=lambda e: int(e[1][7:])):
        b = f.openstream(e).read()
        b = zlib.decompress(b, -15) if compressed else b
        i = 0
        while i + 4 <= len(b):
            h = struct.unpack_from("<I", b, i)[0]
            tag, size, i = h & 0x3FF, h >> 20, i + 4
            if size == 0xFFF:
                size, i = struct.unpack_from("<I", b, i)[0], i + 4
            if tag == 67:
                out.append(re.sub(r"[\x00-\x1f]", "", b[i:i + size].decode("utf-16le", "ignore")))
            i += size
    return "\n".join(out)


def doc_text(data: bytes, name: str) -> str:
    ext = FILE_EXT.search(name).group(1).lower()
    if ext == "pdf":
        import subprocess  # poppler-utils 의 pdftotext
        return subprocess.run(["pdftotext", "-layout", "-", "-"], input=data, capture_output=True, timeout=60).stdout.decode("utf-8", "ignore")
    if ext == "hwpx":
        import io, zipfile
        z = zipfile.ZipFile(io.BytesIO(data))
        xml = "\n".join(z.read(n).decode("utf-8", "ignore") for n in sorted(z.namelist()) if re.match(r"Contents/section\d+\.xml", n))
        return re.sub(r"<[^>]+>", "", re.sub(r"</hp:p>", "\n", xml))
    return hwp_text(data)


def extract(text: str, title: str = "") -> dict[str, list[str]]:
    """공고문 글 → 항목별 해당 줄 (원문 그대로, 줄이 끊겼으면 다음 줄까지)."""
    lines = [re.sub(r"\s+", " ", l).strip() for l in re.sub("[∼～〜]", "~", text).splitlines()]
    lines = [l for l in lines if l and not (title and title[:15] in l)  # 페이지의 제목·목록 줄은 뺀다
             and not re.search(r"목록으로|이전글|다음글|^\[접수마감\]", l)]
    info = {}
    for field, (want, skip) in FIELDS.items():
        got = []
        for i, l in enumerate(lines):
            if (re.search(want, l) and not (skip and re.search(skip, l))
                    and not HEADING.match(l) and (field == "중복 지원" or re.search(r"\d", l))):  # 기간·GPU 는 숫자 있는 줄만
                nxt = lines[i + 1] if i + 1 < len(lines) else ""
                if nxt and len(l) < 120 and not re.search(r"[다음함\)\.]$", l) and not BULLET.match(nxt):  # 끊긴 문장만 잇는다
                    l += " " + nxt
                l = l[:160]
                if not any(l in g_ for g_ in got):  # 앞 줄에 이미 들어간 문장은 뺀다
                    got.append(l)
        got.sort(key=lambda l: not RANGE.search(l))  # 날짜 범위 있는 줄 먼저
        info[field] = got[:3]
    return info


def inspect(item: dict, src: dict) -> None:
    """상세 페이지 + 첨부 공고문을 읽어 item['info'], item['files'] 를 채우고, 기간을 모르면 채운다.
    진행 중인 동안 REINSPECT_DAYS 마다 다시 읽는다 (정정 공고 대응)."""
    last = item.get("inspected")
    if (last and (dt.date.today() - dt.date.fromisoformat(last)).days < REINSPECT_DAYS) or item["link"] == src["url"]:
        return
    item["inspected"] = dt.date.today().isoformat()
    texts, item["files"], item["docs_read"] = [], [], 0
    try:
        dp = src.get("detail_post")  # 상세가 POST 로만 열리는 사이트 (KISTI)
        page = (get(dp["url"], src, {k: v.format(id=item.get("id")) for k, v in dp["data"].items()}, post=True)
                if dp else get(item["link"], src)).text
        texts.append(BeautifulSoup(page, "html.parser").get_text("\n"))  # 줄 단위 유지 (extract 가 줄로 찾는다)
        item["docs_read"] += 1  # 상세 본문도 공고문으로 센다
        for name, url, data in attachments(page, item["link"], src.get("file_post")):
            item["files"].append([name, item["link"] if data else url])  # POST 파일은 메일엔 상세 페이지 링크
            try:
                r = get(url, src, data, post=bool(data), referer=dp["url"] if dp else item["link"])
                if r.content[:5] in (b"%PDF-",) or r.content[:2] == b"PK" or r.content[:4] == b"\xd0\xcf\x11\xe0":  # 파일 아닌 오류 페이지는 버림
                    texts.append(doc_text(r.content, name))
                    item["docs_read"] = item.get("docs_read", 0) + 1
            except Exception as e:  # 파일 하나 실패해도 나머지로
                print(f"  첨부 실패 {name}: {e}", file=sys.stderr)
    except Exception as e:
        print(f"  상세 실패 {item['link']}: {e}", file=sys.stderr)
    text = "\n".join(texts)
    item["info"] = extract(text, item["title"])
    item["models"] = list(dict.fromkeys(m.upper().replace(" ", "") for m in GPU_MODEL.findall(text)))  # 공고문 전체에서
    if not item.get("end") or item.get("end_from_doc"):  # 목록에 기간이 있으면 목록 값을 믿는다
        start, end = find_period(text)
        if end:
            item["start"], item["end"], item["end_from_doc"] = start, end, True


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
    today = dt.datetime.now(KST).date()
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
            if status(item, today) != "종료" and not is_notice(item["title"]):  # 안내 글은 공고문 안 읽음
                inspect(item, src)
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


def models(item: dict) -> str:
    """공고문 전체에 나온 가속기 기종 → 'B300, H100'"""
    return ", ".join(item.get("models") or [])


def details(items: list[dict], new: set[str]) -> str:
    """진행 중·예정 공고마다 접수·사용 기간, GPU, 중복 지원 (공고문 원문 발췌)."""
    out = []
    for it in items:
        info, files = it.get("info") or {}, it.get("files") or []
        badge = '<span class="newb">NEW</span> ' if key(it) in new else ""
        head = {"접수 기간": f"<b>{it.get('start') or '?'} ~ {it['end']}</b>" if it.get("end") else "",
                "GPU 종류·규모": f"<b>{esc(models(it))}</b>" if models(it) else ""}
        rows = "".join(
            f'<tr><th style="width:110px">{f}</th><td>{head.get(f, "")}'
            + ("<br>" if head.get(f) and info.get(f) else "")
            + ("<br>".join(f'<span class="muted">{esc(l)}</span>' for l in info.get(f, []))
               or ('' if head.get(f) else f'<span class="muted">{"공고문에 언급 없음" if it.get("docs_read") else "공고문을 못 읽음 — 첨부 확인"}</span>'))
            + "</td></tr>" for f in FIELDS)
        fl = " · ".join(f'<a href="{esc(u)}">{esc(n)}</a>' for n, u in files) or '<span class="muted">첨부 없음</span>'
        out.append(f'<h3 style="font-size:14px;margin:16px 0 4px">{badge}<a href="{esc(it["link"])}">{esc(it["title"])}</a>'
                   f' <span class="muted">{esc(it["source"])}</span></h3><table>{rows}'
                   f'<tr><th>첨부</th><td class="muted">{fl}</td></tr></table>')
    return "".join(out)


def is_notice(title: str) -> bool:
    """모집 공고가 아닌 안내 글 (행사·결과·서비스 개시 등)."""
    return not re.search(r"모집|공고|공모|신청", title) and bool(re.search(r"안내|결과|설명회|공유회|정비|개최|개시", title))


def split(catalog: dict, today: dt.date, closed_max: int = 20) -> tuple[list[dict], list[dict], list[dict]]:
    """→ (진행 중·예정 모집 공고: 마감 임박순, 아직 안 끝난 안내 글, 종료: 최근순 closed_max 건)"""
    items = list(catalog.values())
    open_ = [x for x in items if status(x, today) != "종료"]
    live = sorted((x for x in open_ if not is_notice(x["title"])), key=lambda x: (x.get("end") or "9999", x["title"]))
    notices = [x for x in open_ if is_notice(x["title"])]
    done = sorted((x for x in items if status(x, today) == "종료"), key=lambda x: x.get("end") or x.get("posted") or "", reverse=True)
    return live, notices, done[:closed_max]


def build_html(now: dt.datetime, catalog: dict, new: set[str], errors: list[str], checked: list[tuple[str, int]]) -> str:
    today = now.astimezone(KST).date()
    live, notices, done = split(catalog, today)
    p = [f"<h1>GPU 지원 사업 공고</h1>"
         f'<div class="muted">{now.astimezone(KST):%Y-%m-%d %H:%M} KST · 새 공고 {len(new)}건 · '
         f"진행 중·예정 {len(live)}건 · 확인한 사이트 {len(checked)}곳</div>"]
    p.append(f"<h2>🟢 진행 중·예정 ({len(live)})</h2>")
    p.append(table(live, new, today) if live else '<p class="muted">진행 중인 공고 없음</p>')
    if live:
        p.append("<h2>📋 진행 중·예정 공고 내용</h2>"
                 '<p class="muted">상세 페이지와 첨부 공고문(pdf·hwp·hwpx)에서 해당 줄을 그대로 옮김. 굵은 글씨는 자동 정리 값.</p>')
        p.append(details(live, new))
    p.append(f"<h2>⚪ 종료 (최근 {len(done)})</h2>")
    p.append(table(done, new, today) if done else '<p class="muted">없음</p>')
    if notices:
        p.append(f"<h2>📎 참고: 안내 글 ({len(notices)})</h2><ul>" + "".join(
            f'<li>{"<span class=newb>NEW</span> " if key(x) in new else ""}<a href="{esc(x["link"])}">{esc(x["title"])}</a>'
            f' <span class="muted">{esc(x["source"])} · {x.get("posted") or ""}</span></li>' for x in notices) + "</ul>")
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
    live, notices, done = split(catalog, today)
    line = lambda x: (f"- {'[NEW] ' if key(x) in new else ''}[{status(x, today)}] "
                      f"{x['title']} ({x['source']}, ~{x.get('end') or '?'})\n  {x['link']}")
    t = [f"새 공고 {len(new)}건", f"\n진행 중·예정 ({len(live)})"] + [line(x) for x in live]
    for x in live:
        t.append(f"\n■ {x['title']}")
        for f in FIELDS:
            t += [f"  [{f}] {l}" for l in (x.get("info") or {}).get(f, [])] or [f"  [{f}] " + ("공고문에 언급 없음" if x.get("docs_read") else "공고문을 못 읽음 — 첨부 확인")]
    t += [f"\n종료 (최근 {len(done)})"] + [line(x) for x in done]
    t += ([f"\n참고: 안내 글 ({len(notices)})"] + [f"- {x['title']} ({x['source']})\n  {x['link']}" for x in notices]) if notices else []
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
    m = cfg["mail"]
    if new or errors or m.get("send_when_no_news"):
        subj = f"{m.get('subject_prefix', '[gpu-watch]')} 새 공고 {len(new)}건" + (f", 확인 실패 {len(errors)}곳" if errors else "")
        mailer.send(subj, body, text, mailer.settings(m))
    SEEN.parent.mkdir(exist_ok=True)  # 메일 성공 뒤에만 저장 → 실패 시 다음 번에 다시 보냄
    SEEN.write_text(json.dumps(seen, ensure_ascii=False, indent=1) + "\n")
    CATALOG.write_text(json.dumps(catalog, ensure_ascii=False, indent=1) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
