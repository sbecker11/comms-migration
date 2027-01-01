"""The private blocklist (rules/blocked.yaml) wins over every other rule."""

from __future__ import annotations

from pathlib import Path

from classifier.rules_engine import REPO_ROOT, RulesEngine

EXAMPLE = REPO_ROOT / "rules" / "blocked.yaml.example"


def _engine(tmp_path: Path, blocked: Path | None) -> RulesEngine:
    return RulesEngine(senders_path=tmp_path / "none.yaml", blocked_path=blocked)


def test_blocked_linkedin_sender_beats_the_inmail_rules(tmp_path: Path):
    match = _engine(tmp_path, EXAMPLE).classify(
        "hit-reply@linkedin.com",
        subject="New job opportunity",
        body="InMail: You have a new message\n Example Person\n Reply",
    )
    assert match is not None
    assert match.category == "spam_unknown"
    assert match.matched_on == "blocked"
    assert match.default_action == "quarantine"


def test_other_linkedin_senders_are_not_blocked(tmp_path: Path):
    match = _engine(tmp_path, EXAMPLE).classify(
        "hit-reply@linkedin.com", subject="New job opportunity", body="InMail from Someone Else"
    )
    assert match is not None
    assert match.matched_on == "rules"
    assert match.category == "recruiter_job"


def test_blocked_email_address(tmp_path: Path):
    match = _engine(tmp_path, EXAMPLE).classify("Scammer@Example.com", subject="hello")
    assert match is not None and match.matched_on == "blocked"


def test_missing_or_disabled_blocklist_blocks_nothing(tmp_path: Path):
    for blocked in (tmp_path / "absent.yaml", None):
        match = _engine(tmp_path, blocked).classify(
            "hit-reply@linkedin.com", subject="New job opportunity", body="Example Person"
        )
        assert match is not None and match.matched_on == "rules"


def test_real_blocklist_is_gitignored():
    gitignore = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "rules/blocked.yaml" in gitignore
