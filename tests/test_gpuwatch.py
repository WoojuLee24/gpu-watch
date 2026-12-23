import datetime as dt

import gpuwatch as g


def test_matcher():
    m = g.matcher(["re:(?<![a-z])gpu(?![a-z])", "컴퓨팅자원", "슈퍼컴"])
    assert m("「첨단GPU활용 지원」 모집") == ["GPU"]
    assert m("2026년 GP USA 시카고 참가기업 모집") == []   # 띄어쓰기 무시해도 GPU 오탐 없음
    assert m("AI컴퓨팅 자원 사용자 모집") == ["컴퓨팅자원"]
    assert m("국가슈퍼컴퓨터 6호기") == ["슈퍼컴"]


def test_find_period():
    assert g.find_period("접수기간 : '26. 4. 1.(수) ~ '26. 11. 30.(월)") == ("2026-04-01", "2026-11-30")
    assert g.find_period("게시 2026-01-02 … 신청기간 : 2027-01-04 10:00 ~ 2027-01-18 16:00") == ("2027-01-04", "2027-01-18")
    assert g.find_period("2026. 3. 16.(월) ~ 3. 30.(월) 12:00") == ("2026-03-16", "2026-03-30")   # 마감 연도 생략
    assert g.find_period("접수기간 : 2026. 8. 19.(금) ∼ 2026. 11. 30.(월)") == ("2026-08-19", "2026-11-30")
    assert g.find_period("마감일자 2027-01-13") == (None, "2027-01-13")
    assert g.find_period("등록일 2026-12-11") == (None, None)


def test_status():
    today = dt.date(2026, 12, 23)
    s = lambda **kw: g.status({"title": "GPU 모집", **kw}, today)
    assert s(start="2026-12-01", end="2026-12-31") == "진행 중"
    assert s(start="2027-01-04", end="2027-01-18") == "예정"
    assert s(end="2026-12-22") == "종료"
    assert g.status({"title": "[접수마감] GPU 모집"}, today) == "종료"
    assert s(posted="2026-12-01") == "기간 미확인"
    assert s(posted="2026-01-01") == "종료"                 # 기간 모르고 90일 지남


def test_parse_html_row_dates():
    src = {"url": "https://x.kr/list", "item": "td.t a"}
    html = ('<table><tr><td class="t"><a href="/v/1">GPU 모집</a> 신청기간 : 2027-01-04 10:00 ~ 2027-01-18 16:00</td>'
            '<td>2026-12-17</td></tr></table>')
    [it] = g.parse_html(html, src)
    assert (it["link"], it["start"], it["end"], it["posted"]) == ("https://x.kr/v/1", "2027-01-04", "2027-01-18", "2026-12-17")


def test_parse_html_template_link():
    src = {"url": "https://x.kr/list", "item": "tr.gjsh", "title": "td.t", "id_re": r'data-key="(\d+)"',
           "link": "https://x.kr/view?k={id}"}
    html = '<table><tr class="gjsh" data-key="7"><td class="t"> 6호기 &#44277;&#44256; </td><td>2026-12-11</td></tr></table>'
    [it] = g.parse_html(html, src)
    assert (it["title"], it["link"], it["posted"]) == ("6호기 공고", "https://x.kr/view?k=7", "2026-12-11")


def test_run_new_catalog_errors_and_report(monkeypatch):
    pages = {"A": [{"title": "GPU 지원 공고", "link": "l1", "start": None, "end": "2099-01-01", "posted": None, "closed": False},
                   {"title": "채용 공고", "link": "l2", "start": None, "end": None, "posted": None, "closed": False}], "B": []}
    monkeypatch.setattr(g, "fetch", lambda s: pages[s["name"]])
    monkeypatch.setattr(g, "inspect", lambda item, src: None)
    cfg = {"keywords": ["re:(?<![a-z])gpu(?![a-z])"], "sources": [{"name": "A", "url": "u"}, {"name": "B", "url": "u"}]}
    seen, catalog = {}, {}
    new, errors, checked = g.run(cfg, seen, catalog)
    assert new == ["A|GPU 지원 공고"] and list(catalog) == new and checked == [("A", 2)]
    assert len(errors) == 1 and errors[0].startswith("B:")   # 0건은 실패로 알림
    out = g.build_html(dt.datetime(2026, 12, 23, tzinfo=g.KST), catalog, set(new), errors, checked)
    assert "진행 중·예정 (1)" in out and 'class="newb">NEW' in out and "확인 실패" in out
    assert g.run(cfg, seen, catalog)[0] == []                # 두 번째엔 NEW 아님


def test_extract_fields():
    text = """ㅇ (신청기간) ’26.11.13.(금) ~ ’26.12.4.(금) 14:00 / 3주간
o (지원기간 ’27. 1. ~ ’27. 12. ※ 구분별 상이
단일노드 H100*8 536TF 15건 내외 VM
ㅇ NIPA 고성능 컴퓨팅 지원 사업 등 정부 유사지원 사업에 중복 선정될
경우 지원 대상에서 제외될 수 있음"""
    info = g.extract(text)
    assert info["접수 기간"] == ["ㅇ (신청기간) ’26.11.13.(금) ~ ’26.12.4.(금) 14:00 / 3주간"]
    assert info["사용 기간"][0].startswith("o (지원기간 ’27. 1. ~ ’27. 12.")
    assert any("H100*8" in l for l in info["GPU 종류·규모"])
    assert info["중복 지원"] == ["ㅇ NIPA 고성능 컴퓨팅 지원 사업 등 정부 유사지원 사업에 중복 선정될 경우 지원 대상에서 제외될 수 있음"]
    assert g.find_period(text) == ("2026-11-13", "2026-12-04")


def test_attachments_href_and_onclick():
    page = ('<a href="/mod/down.php?f=1"> [공고문] 모집 공고문.pdf</a>'
            '<a href="javascript:void(0)" data-filename="공고문.hwp" onclick="D.fn.file.download(&#39;/api/attach/15?fileName=&#39; + x)">공고문.hwp</a>'
            '<a href="/x.zip">신청서.zip</a>')
    assert g.attachments(page, "https://s.kr/view") == [
        ("[공고문] 모집 공고문.pdf", "https://s.kr/mod/down.php?f=1", None),
        ("공고문.hwp", "https://s.kr/api/attach/15?fileName=%EA%B3%B5%EA%B3%A0%EB%AC%B8.hwp", None)]
    ksc = '<a href="#a" class="file-download" data-path="p/2026/" data-name="(붙임1) 공고.pdf" data-tname="U1.pdf">(붙임1) 공고</a>'
    fp = {"url": "https://k.kr/file/download", "fields": {"path": "data-path", "name": "data-name", "tname": "data-tname"}}
    assert g.attachments(ksc, "https://k.kr/v", fp) == [
        ("(붙임1) 공고.pdf", "https://k.kr/file/download", {"path": "p/2026/", "name": "(붙임1) 공고.pdf", "tname": "U1.pdf"})]


def test_inspect_rereads_weekly(monkeypatch):
    calls = []
    monkeypatch.setattr(g, "get", lambda *a, **k: calls.append(a[0]) or (_ for _ in ()).throw(OSError("x")))
    today = dt.date.today()
    it = {"title": "t", "link": "https://s.kr/v", "inspected": today.isoformat()}
    g.inspect(it, {"url": "https://s.kr/list"})
    assert calls == []                                       # 오늘 읽었으면 건너뜀
    it["inspected"] = (today - dt.timedelta(days=g.REINSPECT_DAYS)).isoformat()
    g.inspect(it, {"url": "https://s.kr/list"})
    assert calls == ["https://s.kr/v"] and it["inspected"] == today.isoformat()   # 하루 지나면 다시 읽음


def test_notice_split():
    assert g.is_notice("[KAIT] 2026년 고성능컴퓨팅 지원사업 성과공유회 안내")
    assert g.is_notice("국가슈퍼컴퓨터 6호기 「한강(Hangang)」 정식 서비스 개시 안내")
    assert not g.is_notice("[안내] 2026년 GPU 활용 지원 사업 사용자 모집 공고")    # 모집 단어 있으면 공고
    assert not g.is_notice("「첨단 GPU 활용 지원 사업」베타서비스 참여자 모집")
    today = dt.date(2026, 12, 23)
    cat = {"a": {"title": "GPU 모집 공고", "source": "s", "end": "2027-01-01"},
           "b": {"title": "GPU 성과공유회 안내", "source": "s", "posted": "2026-12-14"}}
    live, notices, done = g.split(cat, today)
    assert [x["title"] for x in live] == ["GPU 모집 공고"] and [x["title"] for x in notices] == ["GPU 성과공유회 안내"]
