import pytest

from classifier import llm_verdict_cache


@pytest.fixture(autouse=True)
def _isolated_llm_verdicts(tmp_path, monkeypatch):
    monkeypatch.setattr(llm_verdict_cache, "STATE_DIR", tmp_path / "llm-verdicts")
    monkeypatch.setenv("LLM_CALL_LOG", str(tmp_path / "llm-calls.jsonl"))
    # Tests do not depend on the developer's .env or on the default provider.
    monkeypatch.setenv("RECRUITING_LLM_PROVIDER", "anthropic")
    monkeypatch.delenv("RECRUITING_LLM_DAILY_CALL_CAP", raising=False)
