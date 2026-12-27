import httpx2

from app.config import Settings


def test_a_key_pasted_with_a_line_break_still_works(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", " sk-example\n")
    assert Settings(_env_file=None).openai_api_key == "sk-example"


def test_browsers_check_for_new_page_files(base_url):
    """A returning visitor got the new page with an old style sheet, so the dark mode button did nothing."""
    for path in ("/", "/static/style.css", "/static/app.js"):
        reply = httpx2.get(base_url + path)
        assert reply.headers["cache-control"] == "no-cache"
        assert path == "/" or httpx2.get(base_url + path, headers={"If-None-Match": reply.headers["etag"]}).status_code == 304
