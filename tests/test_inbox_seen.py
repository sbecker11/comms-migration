"""The inbox pass skips messages it already classified under the current rules."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from classifier import inbox_seen_state
from classifier import run as run_mod
from classifier.actions import ActionOutcome
from classifier.gmail_client import RawMessage
from classifier.rules_engine import RulesEngine


def _raw(mid: str) -> RawMessage:
    return RawMessage(
        id=mid,
        thread_id="t-" + mid,
        from_address="someone@example.com",
        to_address="me@example.com",
        cc_address="",
        subject="Hello",
        date_sent="2026-12-24T16:00:00Z",
        date_received="2026-12-24T16:00:00Z",
        snippet="hi",
        body_plain="body text",
        body_html="",
        label_ids=["INBOX"],
    )


def _setup(monkeypatch, ids, *, rule_match=True):
    """Fake Gmail and rules; returns (engine, list of fetched message ids)."""
    engine = RulesEngine()
    match = SimpleNamespace(category="news", confidence=0.95, default_action="label") if rule_match else None
    monkeypatch.setattr(engine, "classify", lambda *a, **k: match)
    monkeypatch.setattr(engine, "all_rule_hits", lambda *a, **k: [])
    fetched: list[str] = []

    def fetch(_service, message_id):
        fetched.append(message_id)
        return _raw(message_id)

    monkeypatch.setattr(run_mod.gmail_client, "list_message_ids", lambda *a, **k: list(ids))
    monkeypatch.setattr(run_mod.gmail_client, "fetch_message", fetch)
    monkeypatch.setattr(
        run_mod,
        "execute_action",
        lambda *a, **k: ActionOutcome(
            message_id=k["message_id"], category=k["category"], label="Category/x", archived=False, dry_run=k["dry_run"]
        ),
    )
    return engine, fetched


def _run(engine, tmp_path: Path, **kwargs):
    options = dict(
        account="recruiting_funnel",
        dry_run=False,
        use_llm_fallback=False,
        rules_engine=engine,
        service=SimpleNamespace(),
        record_rule_telemetry=False,
        inbox_seen_path=tmp_path / "seen.json",
    )
    options.update(kwargs)
    return run_mod.classify_and_act(**options)


def test_second_run_fetches_only_new_mail(monkeypatch, tmp_path):
    engine, fetched = _setup(monkeypatch, ["m1", "m2"])
    first = _run(engine, tmp_path)
    assert fetched == ["m1", "m2"] and first.skipped_already_classified == 0

    engine, fetched = _setup(monkeypatch, ["m3", "m1", "m2"])
    second = _run(engine, tmp_path)
    assert fetched == ["m3"]
    assert second.skipped_already_classified == 2
    assert second.total_messages == 3 and second.by_category == {"news": 1}


def test_a_rules_change_classifies_everything_again(monkeypatch, tmp_path):
    engine, fetched = _setup(monkeypatch, ["m1"])
    _run(engine, tmp_path)
    monkeypatch.setattr(inbox_seen_state, "rules_fingerprint", lambda paths=None: "rules-edited")
    engine, fetched = _setup(monkeypatch, ["m1"])
    _run(engine, tmp_path)
    assert fetched == ["m1"]
    assert json.loads((tmp_path / "seen.json").read_text())["rules_fingerprint"] == "rules-edited"


def test_reclassify_ignores_the_record_and_leaves_it_alone(monkeypatch, tmp_path):
    engine, fetched = _setup(monkeypatch, ["m1"])
    _run(engine, tmp_path)
    before = (tmp_path / "seen.json").read_text()
    engine, fetched = _setup(monkeypatch, ["m1"])
    summary = _run(engine, tmp_path, skip_seen=False)
    assert fetched == ["m1"] and summary.skipped_already_classified == 0
    assert (tmp_path / "seen.json").read_text() == before


def test_a_dry_run_neither_skips_nor_records(monkeypatch, tmp_path):
    engine, fetched = _setup(monkeypatch, ["m1"])
    _run(engine, tmp_path, dry_run=True)
    assert fetched == ["m1"] and not (tmp_path / "seen.json").exists()


def test_an_unresolved_message_is_seen_again_next_run(monkeypatch, tmp_path):
    # No rule matched and the LLM is off: a later run with the LLM must still get it.
    engine, fetched = _setup(monkeypatch, ["m1"], rule_match=False)
    summary = _run(engine, tmp_path)
    assert summary.by_source == {"fallback": 1}
    engine, fetched = _setup(monkeypatch, ["m1"], rule_match=False)
    _run(engine, tmp_path)
    assert fetched == ["m1"]


def test_a_run_cut_short_by_quota_keeps_what_it_finished(monkeypatch, tmp_path):
    engine, fetched = _setup(monkeypatch, ["m1", "m2"])

    def fetch(_service, message_id):
        if message_id == "m2":
            raise RuntimeError("rateLimitExceeded: quota exceeded")
        return _raw(message_id)

    monkeypatch.setattr(run_mod.gmail_client, "fetch_message", fetch)
    summary = _run(engine, tmp_path)
    assert summary.deferred_for_quota == 1
    assert inbox_seen_state.load_seen(
        "recruiting_funnel", inbox_seen_state.rules_fingerprint(), path=tmp_path / "seen.json"
    ) == ["m1"]


def test_fingerprint_follows_file_contents(tmp_path):
    rules = tmp_path / "rules.yaml"
    rules.write_text("a: 1\n")
    missing = tmp_path / "absent.yaml"
    first = inbox_seen_state.rules_fingerprint((rules, missing))
    assert first == inbox_seen_state.rules_fingerprint((rules, missing))
    rules.write_text("a: 2\n")
    assert first != inbox_seen_state.rules_fingerprint((rules, missing))


def test_load_seen_tolerates_missing_and_damaged_files(tmp_path):
    path = tmp_path / "seen.json"
    assert inbox_seen_state.load_seen("acct", "fp", path=path) == []
    path.write_text("{not json")
    assert inbox_seen_state.load_seen("acct", "fp", path=path) == []
    path.write_text(json.dumps(["m1"]))
    assert inbox_seen_state.load_seen("acct", "fp", path=path) == []
    path.write_text(json.dumps({"rules_fingerprint": "fp", "ids": "m1"}))
    assert inbox_seen_state.load_seen("acct", "fp", path=path) == []


def test_save_seen_keeps_the_newest_entries(tmp_path, monkeypatch):
    monkeypatch.setattr(inbox_seen_state, "MAX_ENTRIES", 2)
    path = tmp_path / "state" / "seen.json"
    inbox_seen_state.save_seen("acct", "fp", ["m1", "m2", "m3"], path=path)
    assert inbox_seen_state.load_seen("acct", "fp", path=path) == ["m2", "m3"]
    assert inbox_seen_state.state_path("acct").name == ".inbox_seen.acct.json"
