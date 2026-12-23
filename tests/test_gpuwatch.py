import gpuwatch as g


def test_matcher():
    m = g.matcher(["re:(?<![a-z])gpu(?![a-z])", "컴퓨팅자원", "슈퍼컴"])
    assert m("「첨단GPU활용 지원」 모집") == ["GPU"]
    assert m("2026년 GP USA 시카고 참가기업 모집") == []   # 띄어쓰기 무시해도 GPU 오탐 없음
    assert m("AI컴퓨팅 자원 사용자 모집") == ["컴퓨팅자원"]
    assert m("국가슈퍼컴퓨터 6호기") == ["슈퍼컴"]


def test_parse_html_template_link():
    src = {"url": "https://x.kr/list", "item": "tr.gjsh", "title": "td.t", "id_re": r'data-key="(\d+)"',
           "link": "https://x.kr/view?k={id}"}
    html = '<table><tr class="gjsh" data-key="7"><td class="t"> 6호기 &#44277;&#44256; </td></tr></table>'
    assert g.parse_html(html, src) == [{"title": "6호기 공고", "link": "https://x.kr/view?k=7"}]


def test_run_new_seen_and_errors(monkeypatch):
    pages = {"A": [{"title": "GPU 지원 공고", "link": "l1"}, {"title": "채용 공고", "link": "l2"}], "B": []}
    monkeypatch.setattr(g, "fetch", lambda s: pages[s["name"]])
    cfg = {"keywords": ["re:(?<![a-z])gpu(?![a-z])"], "sources": [{"name": "A"}, {"name": "B"}]}
    new, errors, seen, checked = g.run(cfg, {})
    assert checked == [("A", 2)]
    assert [n["title"] for n in new] == ["GPU 지원 공고"]
    assert len(errors) == 1 and errors[0].startswith("B:")   # 0건은 실패로 알림
    new2, *_ = g.run(cfg, seen)
    txt, _ = g.render(new, errors, checked)
    assert "확인한 사이트 1곳" in txt and "- A: 2건" in txt
    assert new2 == []                                         # 두 번째엔 안 보냄
