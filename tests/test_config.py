from app.config import Settings


def test_a_key_pasted_with_a_line_break_still_works(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", " sk-example\n")
    assert Settings(_env_file=None).openai_api_key == "sk-example"
