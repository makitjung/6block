# 고결감 탭 숨김 시험: 기본은 메뉴에서 빠지고, 설정을 켜면 다시 보이며, /reflect 주소는 늘 열린다
def test_고결감_탭은_기본으로_숨고_주소로는_열린다(client):
    html = client.get("/week").text
    assert 'href="/reflect"' not in html
    r = client.get("/reflect")
    assert r.status_code == 200 and 'href="/reflect"' in r.text   # 직접 들어가면 지금 화면 표시는 남긴다


def test_설정을_켜면_고결감_탭이_다시_보인다(client):
    client.post("/settings/save", data={"show_reflect_tab": "1"})
    assert client.get("/week").text.count('href="/reflect"') == 2   # 위 메뉴 + 폰 더보기
