"""The scripts that act on a Gmail account, run through main() with a fake Gmail.

No test opens a Gmail connection: an autouse fixture makes the real
connection functions fail, and each test installs its own fake. Senders,
subjects and addresses are made up.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from classifier import gmail_client
from classifier.actions import ActionOutcome
from classifier.run import ClassifiedMessage, RunSummary
from scripts import (
    check_forwarding,
    detect_manual_recategorizations,
    recategorize_message,
    reset_categorization,
    run_classifier,
)

ACCOUNT = "recruiting_funnel"
PROFILE_EMAIL = "funnel@example.test"
REAL_GET_DIAGNOSTIC_SERVICE = check_forwarding.get_diagnostic_service


@pytest.fixture(autouse=True)
def no_real_gmail(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("a test tried to open a real Gmail connection")

    monkeypatch.setattr(gmail_client, "get_gmail_service", refuse)
    monkeypatch.setattr(check_forwarding, "get_diagnostic_service", refuse)


class _Call:
    def __init__(self, payload):
        self._payload = payload

    def execute(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


def raw_message(mid: str, sender: str, subject: str, *, body: str = "", snippet: str = "") -> gmail_client.RawMessage:
    return gmail_client.RawMessage(
        id=mid,
        thread_id=f"t-{mid}",
        from_address=sender,
        to_address="me@example.test",
        cc_address="",
        subject=subject,
        date_sent="2026-01-02T03:04:05Z",
        date_received="2026-01-02T03:04:06Z",
        snippet=snippet,
        body_plain=body,
        body_html="",
        label_ids=[],
    )


class FakeGmail:
    """Replaces the gmail_client functions the scripts call, and records writes."""

    def __init__(self, monkeypatch, *, labels=(), ids_by_label=None, ids_by_query=None, messages=(), label_ids=None):
        self.labels = [dict(label) for label in labels]
        self.ids_by_label = ids_by_label or {}
        self.ids_by_query = ids_by_query or {}
        self.messages = {m.id: m for m in messages}
        self.label_ids = label_ids or {}
        self.connections: list[dict] = []
        self.queries: list[dict] = []
        self.created_labels: list[str] = []
        self.modified: list[dict] = []
        for name in (
            "get_gmail_service",
            "list_category_labels",
            "list_message_ids_with_label",
            "list_message_ids",
            "fetch_message",
            "get_or_create_label",
            "batch_modify",
        ):
            monkeypatch.setattr(gmail_client, name, getattr(self, name))

    # -- gmail_client replacements --
    def get_gmail_service(self, account, *, credentials_path=None, token_path=None):
        self.connections.append({"account": account, "credentials_path": credentials_path, "token_path": token_path})
        return FakeService(self)

    def list_category_labels(self, service):
        return self.labels

    def list_message_ids_with_label(self, service, label_id):
        return list(self.ids_by_label.get(label_id, []))

    def list_message_ids(self, service, *, query=gmail_client.DEFAULT_QUERY, limit=None, newer_than_days=None):
        self.queries.append({"query": query, "limit": limit})
        return list(self.ids_by_query.get(query, []))

    def fetch_message(self, service, message_id):
        return self.messages[message_id]

    def get_or_create_label(self, service, label_name):
        for label in self.labels:
            if label["name"] == label_name:
                return label["id"]
        self.created_labels.append(label_name)
        return f"new-{label_name}"

    def batch_modify(self, service, message_ids, *, add_label_ids=None, remove_label_ids=None):
        self.modified.append({"ids": list(message_ids), "add": add_label_ids, "remove": remove_label_ids})


class FakeService:
    """What get_gmail_service returns: profile lookup and minimal message reads."""

    def __init__(self, gmail: FakeGmail):
        self._gmail = gmail

    def users(self):
        return self

    def messages(self):
        return self

    def getProfile(self, userId):  # noqa: N802 - Gmail API name
        return _Call({"emailAddress": PROFILE_EMAIL})

    def get(self, userId, id, format):  # noqa: A002 - Gmail API names
        assert format == "minimal"
        return _Call({"id": id, "labelIds": self._gmail.label_ids.get(id, [])})


# --- run_classifier -------------------------------------------------------------


def _full_summary() -> RunSummary:
    archived = ActionOutcome(message_id="m1", category="news", label="Category/news", archived=True, dry_run=False)
    kept = ActionOutcome(
        message_id="m2", category="recruiter_job", label="Category/recruiter_job", archived=False, dry_run=False
    )
    return RunSummary(
        account=ACCOUNT,
        total_messages=7,
        by_category={"social": 2, "news": 5},
        by_source={"rules": 6, "llm": 1},
        llm_calls=1,
        llm_cost_usd=0.0012,
        llm_cache_hits=2,
        messages=[
            ClassifiedMessage("m1", "digest@example.test", "Weekly digest", "news", "rules", 1.0, archived),
            ClassifiedMessage("m2", "recruiter@example.test", "A role for you", "recruiter_job", "rules", 1.0, kept),
            ClassifiedMessage("m3", "stranger@example.test", "Hello there", "social", "llm", 0.4, None),
        ],
        dead_rule_warnings=["rule 'Old campaign' matched NONE"],
        spam_scanned=4,
        rescued_from_spam=[
            ClassifiedMessage("s1", "second@example.test", "Another role", "recruiter_job", "llm", 0.9, None)
        ],
        deferred_for_quota=5,
        github_errors_stored=1,
    )


def test_report_for_an_empty_run_is_two_lines(capsys):
    run_classifier._print_report(RunSummary(account=ACCOUNT))
    assert capsys.readouterr().out == f"Account: {ACCOUNT}\nProcessed 0 message(s).\n"


def test_report_covers_every_section_of_a_busy_run(capsys):
    run_classifier._print_report(_full_summary())
    out = capsys.readouterr().out
    lines = out.splitlines()

    assert "Processed 7 message(s)." in lines
    assert "Deferred 5 message(s) after Gmail quota/transient error — next hour will retry." in lines
    # Categories are listed busiest first.
    start = lines.index("By category:")
    assert [line.split() for line in lines[start + 1 : start + 3]] == [["news", "5"], ["social", "2"]]
    assert "Resolved via: rules=6, llm=1" in lines
    assert "LLM fallback calls: 1  (est. cost: $0.0012)" in lines
    assert "LLM verdicts reused from cache: 2  (no API cost)" in lines
    assert any(line.startswith("GitHub errors stored: 1") for line in lines)

    kept = lines.index("Labeled but not archived: 1")
    assert "'A role for you'" in lines[kept + 1] and "<recruiter@example.test>" in lines[kept + 1]
    assert "Weekly digest" not in "\n".join(lines[kept:])

    low = lines.index("=== LOW CONFIDENCE — worth a manual glance (1) ===")
    assert lines[low + 1].startswith("  [0.40] social") and "'Hello there'" in lines[low + 1]

    assert any(line.startswith("Spam folder scanned: 4 message(s)") for line in lines)
    rescued = lines.index("=== RESCUED FROM SPAM (1) — worth a spot-check ===")
    assert "[llm  ] recruiter_job" in lines[rescued + 1] and "'Another role'" in lines[rescued + 1]

    assert lines[-2:] == ["=== POSSIBLY DEAD RULES (1) ===", "  - rule 'Old campaign' matched NONE"]


def test_report_says_when_the_spam_sweep_rescued_nothing(capsys):
    run_classifier._print_report(RunSummary(account=ACCOUNT, spam_scanned=3))
    out = capsys.readouterr().out
    assert "Spam folder scanned: 3 message(s)" in out
    assert "Nothing in spam confidently matched (rule or LLM) — left untouched." in out
    assert "RESCUED FROM SPAM" not in out


class _ClassifyRecorder:
    def __init__(self, summary: RunSummary | None = None):
        self.summary = summary
        self.kwargs: dict = {}

    def __call__(self, **kwargs):
        self.kwargs = kwargs
        return self.summary or RunSummary(account=kwargs["account"])


def test_run_classifier_defaults_apply_changes_with_the_llm_and_a_year_cutoff(monkeypatch, capsys):
    monkeypatch.delenv("COMMS_CLASSIFIER_RECRUITING_CREDENTIALS", raising=False)
    gmail = FakeGmail(monkeypatch)
    classify = _ClassifyRecorder()
    monkeypatch.setattr(run_classifier, "classify_and_act", classify)

    assert run_classifier.main(["--account", ACCOUNT]) == 0

    assert gmail.connections == [
        {
            "account": ACCOUNT,
            "credentials_path": gmail_client.default_credentials_path(ACCOUNT),
            "token_path": gmail_client.default_token_path(ACCOUNT),
        }
    ]
    kwargs = classify.kwargs
    assert isinstance(kwargs.pop("service"), FakeService)
    assert kwargs == {
        "account": ACCOUNT,
        "query": gmail_client.DEFAULT_QUERY,
        "newer_than_days": 365,
        "limit": None,
        "dry_run": False,
        "use_llm_fallback": True,
        "llm_model": run_classifier.DEFAULT_LLM_MODEL,
        "record_rule_telemetry": True,
        "include_spam": False,
        "spam_limit": None,
        "spam_min_confidence": 0.75,
        "spam_categories": None,
        "skip_seen": True,
    }
    captured = capsys.readouterr()
    assert captured.out.startswith(f"Account: {ACCOUNT}\n")
    assert "DRY RUN" not in captured.err


def test_run_classifier_passes_every_option_through(monkeypatch, tmp_path: Path, capsys):
    gmail = FakeGmail(monkeypatch)
    classify = _ClassifyRecorder()
    monkeypatch.setattr(run_classifier, "classify_and_act", classify)
    credentials, token = tmp_path / "credentials.json", tmp_path / "token.json"

    rc = run_classifier.main(
        [
            "--account", ACCOUNT, "--dry-run", "--limit", "5", "--query", "in:inbox is:unread",
            "--newer-than", "0", "--credentials", str(credentials), "--token", str(token),
            "--no-llm-fallback", "--llm-model", "made-up-model", "--include-spam", "--spam-limit", "7",
            "--spam-min-confidence", "0.9", "--spam-categories", "recruiter_job", "news",
            "--no-rule-telemetry",
        ]
    )  # fmt: skip

    assert rc == 0
    assert gmail.connections == [{"account": ACCOUNT, "credentials_path": credentials, "token_path": token}]
    kwargs = classify.kwargs
    assert kwargs["dry_run"] is True
    assert kwargs["limit"] == 5
    assert kwargs["query"] == "in:inbox is:unread"
    assert kwargs["newer_than_days"] == 0
    assert kwargs["use_llm_fallback"] is False
    assert kwargs["llm_model"] == "made-up-model"
    assert kwargs["record_rule_telemetry"] is False
    assert kwargs["include_spam"] is True
    assert kwargs["spam_limit"] == 7
    assert kwargs["spam_min_confidence"] == 0.9
    assert kwargs["spam_categories"] == {"recruiter_job", "news"}
    assert capsys.readouterr().err == "DRY RUN: no labels applied, nothing archived.\n"


def test_run_classifier_json_output(monkeypatch, capsys):
    FakeGmail(monkeypatch)
    monkeypatch.setattr(run_classifier, "classify_and_act", _ClassifyRecorder(_full_summary()))

    assert run_classifier.main(["--account", ACCOUNT, "--json"]) == 0

    payload = json.loads(capsys.readouterr().out)
    assert payload["account"] == ACCOUNT
    assert payload["total_messages"] == 7
    assert payload["by_category"] == {"social": 2, "news": 5}
    assert payload["by_source"] == {"rules": 6, "llm": 1}
    assert payload["llm_calls"] == 1 and payload["llm_cost_usd"] == 0.0012
    assert payload["dead_rule_warnings"] == ["rule 'Old campaign' matched NONE"]
    assert payload["spam_scanned"] == 4
    assert payload["rescued_from_spam"] == [
        {"message_id": "s1", "from": "second@example.test", "subject": "Another role", "category": "recruiter_job"}
    ]
    assert payload["messages"][0] == {
        "message_id": "m1",
        "from": "digest@example.test",
        "subject": "Weekly digest",
        "category": "news",
        "source": "rules",
        "confidence": 1.0,
        "label": "Category/news",
        "archived": True,
    }
    # A message with no action taken has no label or archive state.
    assert payload["messages"][2]["label"] is None and payload["messages"][2]["archived"] is None


def test_run_classifier_rejects_an_unknown_account_before_connecting(monkeypatch):
    gmail = FakeGmail(monkeypatch)
    with pytest.raises(SystemExit) as err:
        run_classifier.main(["--account", "no_such_account"])
    assert err.value.code == 2
    assert gmail.connections == []


# --- recategorize_message -------------------------------------------------------

CATEGORIES = {
    "news": {"default_action": "label_archive"},
    "medical": {"default_action": "flag"},
    "recruiter_job": {"default_action": "label_archive"},
}
CATEGORY_LABELS = [
    {"id": "L-news", "name": "Category/news"},
    {"id": "L-social", "name": "Category/social"},
    {"id": "L-medical", "name": "Category/medical"},
]


@pytest.fixture
def categories(monkeypatch):
    monkeypatch.setattr(recategorize_message, "_load_categories", lambda: CATEGORIES)


def test_load_categories_reads_the_categories_section(tmp_path: Path):
    path = tmp_path / "actions.yaml"
    path.write_text("categories:\n  news:\n    default_action: label_archive\n", encoding="utf-8")
    assert recategorize_message._load_categories(path) == {"news": {"default_action": "label_archive"}}

    path.write_text("", encoding="utf-8")
    assert recategorize_message._load_categories(path) == {}


def test_recategorize_rejects_an_unknown_category_before_connecting(monkeypatch, categories, capsys):
    gmail = FakeGmail(monkeypatch)

    rc = recategorize_message.main(["--account", ACCOUNT, "--message-id", "m1", "--to-category", "nonsense"])

    assert rc == 1
    out = capsys.readouterr().out
    assert "ERROR: 'nonsense' is not a category" in out
    assert "Known categories: medical, news, recruiter_job" in out
    assert gmail.connections == []


def test_recategorize_with_no_matching_messages_changes_nothing(monkeypatch, categories, capsys):
    gmail = FakeGmail(monkeypatch)

    rc = recategorize_message.main(["--account", ACCOUNT, "--query", "from:nobody@example.test", "--to-category", "news"])

    assert rc == 0
    assert gmail.queries == [{"query": "from:nobody@example.test", "limit": None}]
    assert gmail.modified == []
    out = capsys.readouterr().out.splitlines()
    assert out == [f"Account: {ACCOUNT} ({PROFILE_EMAIL})", "No matching messages — nothing to do."]


def test_recategorize_dry_run_lists_messages_and_changes_nothing(monkeypatch, categories, capsys):
    gmail = FakeGmail(
        monkeypatch,
        labels=CATEGORY_LABELS,
        ids_by_query={"subject:digest": ["m1", "m2"]},
        messages=[
            raw_message("m1", "digest@example.test", "Weekly digest"),
            raw_message("m2", "digest@example.test", "Monthly digest"),
        ],
    )

    rc = recategorize_message.main(
        ["--account", ACCOUNT, "--query", "subject:digest", "--to-category", "news", "--dry-run"]
    )

    assert rc == 0
    assert gmail.modified == [] and gmail.created_labels == []
    out = capsys.readouterr().out.splitlines()
    assert out[1] == "Would re-route 2 message(s) to Category/news (archive)."
    assert out[2] == "  [m1] from='digest@example.test' subject='Weekly digest'"
    assert out[3] == "  [m2] from='digest@example.test' subject='Monthly digest'"
    assert out[4] == "DRY RUN: no labels changed."


def test_recategorize_to_an_archiving_category_swaps_labels_and_archives(monkeypatch, categories, capsys):
    gmail = FakeGmail(
        monkeypatch,
        labels=CATEGORY_LABELS,
        ids_by_query={"subject:digest": ["m1", "m2"]},
        label_ids={"m1": ["INBOX", "L-social", "L-medical"], "m2": ["L-news"]},
    )

    rc = recategorize_message.main(["--account", ACCOUNT, "--query", "subject:digest", "--to-category", "news"])

    assert rc == 0
    assert gmail.modified == [
        # m1: both old category labels come off, the new one goes on, and it leaves the inbox.
        {"ids": ["m1"], "add": ["L-news"], "remove": ["L-social", "L-medical", "INBOX"]},
        # m2 already has the target label; it is kept, not removed.
        {"ids": ["m2"], "add": ["L-news"], "remove": ["INBOX"]},
    ]
    out = capsys.readouterr().out.splitlines()
    assert out[1] == "Re-routing 2 message(s) to Category/news (archive)."
    assert out[-1] == "Done: 2 message(s) re-routed to Category/news."


def test_recategorize_to_a_non_archiving_category_restores_the_inbox(monkeypatch, categories, capsys):
    gmail = FakeGmail(monkeypatch, labels=CATEGORY_LABELS, label_ids={"m9": ["L-news"]})

    rc = recategorize_message.main(["--account", ACCOUNT, "--message-id", "m9", "--to-category", "medical"])

    assert rc == 0
    assert gmail.queries == []  # a single id needs no search
    assert gmail.modified == [{"ids": ["m9"], "add": ["L-medical", "INBOX"], "remove": ["L-news"]}]
    assert "Re-routing 1 message(s) to Category/medical (keep/restore in inbox)." in capsys.readouterr().out


def test_recategorize_recruiter_mail_on_the_funnel_is_never_archived(monkeypatch, categories, capsys):
    gmail = FakeGmail(monkeypatch, labels=CATEGORY_LABELS, label_ids={"m9": []})

    rc = recategorize_message.main(["--account", ACCOUNT, "--message-id", "m9", "--to-category", "recruiter_job"])

    assert rc == 0
    # The label did not exist yet, so it is created; with nothing to remove, no removal list is sent.
    assert gmail.created_labels == ["Category/recruiter_job"]
    assert gmail.modified == [{"ids": ["m9"], "add": ["new-Category/recruiter_job", "INBOX"], "remove": None}]
    assert "(keep/restore in inbox)" in capsys.readouterr().out


# --- reset_categorization -------------------------------------------------------

RESET_LABELS = [
    {"id": "L-social", "name": "Category/social"},
    {"id": "L-news", "name": "Category/news"},
    {"id": "L-empty", "name": "Category/empty"},
]
RESET_IDS = {"L-news": ["m1", "m2"], "L-social": ["m3"], "L-empty": []}


def test_reset_with_no_category_labels_does_nothing(monkeypatch, capsys):
    gmail = FakeGmail(monkeypatch)

    assert reset_categorization.main(["--account", ACCOUNT]) == 0

    assert gmail.modified == []
    out = capsys.readouterr().out.splitlines()
    assert out == [f"Account: {ACCOUNT} ({PROFILE_EMAIL})", "No Category/* labels found — nothing to reset."]


def test_reset_dry_run_counts_per_label_and_changes_nothing(monkeypatch, capsys):
    gmail = FakeGmail(monkeypatch, labels=RESET_LABELS, ids_by_label=RESET_IDS)

    assert reset_categorization.main(["--account", ACCOUNT, "--dry-run"]) == 0

    assert gmail.modified == []
    out = capsys.readouterr().out.splitlines()
    # Labels are listed alphabetically.
    assert [line.split() for line in out[1:4]] == [
        ["Would", "remove", "Category/empty", "from", "0", "message(s)"],
        ["Would", "remove", "Category/news", "from", "2", "message(s)"],
        ["Would", "remove", "Category/social", "from", "1", "message(s)"],
    ]
    assert "Would touch 3 message(s) total across 3 label(s)." in out
    assert out[-1] == "DRY RUN: no labels removed, nothing restored to inbox."


def test_reset_removes_each_label_and_restores_the_inbox(monkeypatch, capsys):
    gmail = FakeGmail(monkeypatch, labels=RESET_LABELS, ids_by_label=RESET_IDS)

    assert reset_categorization.main(["--account", ACCOUNT]) == 0

    # The label with no messages is skipped.
    assert gmail.modified == [
        {"ids": ["m1", "m2"], "add": ["INBOX"], "remove": ["L-news"]},
        {"ids": ["m3"], "add": ["INBOX"], "remove": ["L-social"]},
    ]
    out = capsys.readouterr().out
    assert "Touched 3 message(s) total across 3 label(s)." in out
    assert out.endswith("Category/* labels removed and affected messages restored to inbox.\n")


def test_reset_refuses_a_large_reset_without_force(monkeypatch, capsys):
    gmail = FakeGmail(monkeypatch, labels=RESET_LABELS, ids_by_label=RESET_IDS)

    assert reset_categorization.main(["--account", ACCOUNT, "--max-messages", "2"]) == 1

    assert gmail.modified == []
    assert "ABORTED: this would touch 3 messages, over the safety limit of 2." in capsys.readouterr().out


def test_reset_at_exactly_the_limit_is_allowed(monkeypatch):
    gmail = FakeGmail(monkeypatch, labels=RESET_LABELS, ids_by_label=RESET_IDS)

    assert reset_categorization.main(["--account", ACCOUNT, "--max-messages", "3"]) == 0
    assert len(gmail.modified) == 2


def test_reset_force_bypasses_the_limit(monkeypatch):
    gmail = FakeGmail(monkeypatch, labels=RESET_LABELS, ids_by_label=RESET_IDS)

    assert reset_categorization.main(["--account", ACCOUNT, "--max-messages", "2", "--force"]) == 0
    assert [call["ids"] for call in gmail.modified] == [["m1", "m2"], ["m3"]]


# --- detect_manual_recategorizations ----------------------------------------------


class FakeEngine:
    def __init__(self, category_by_sender: dict[str, str]):
        self.category_by_sender = category_by_sender
        self.calls: list[dict] = []

    def classify(self, from_address, **kwargs):
        self.calls.append({"from_address": from_address, **kwargs})
        category = self.category_by_sender.get(from_address)
        return SimpleNamespace(category=category) if category else None


def _mismatch_gmail(monkeypatch) -> FakeGmail:
    return FakeGmail(
        monkeypatch,
        labels=[{"id": "L-news", "name": "Category/news"}, {"id": "L-social", "name": "Category/social"}],
        ids_by_query={
            'label:"Category/news" newer_than:14d': ["m1", "m2"],
            'label:"Category/social" newer_than:14d': ["m3"],
        },
        messages=[
            raw_message("m1", "digest@example.test", "Weekly digest", body="The full text"),
            raw_message("m2", "friend@example.test", "Lunch?", snippet="Only a snippet"),
            raw_message("m3", "stranger@example.test", "Hello there"),
        ],
    )


def test_find_mismatches_reports_labels_that_disagree_with_the_rules(monkeypatch, capsys):
    gmail = _mismatch_gmail(monkeypatch)
    engine = FakeEngine({"digest@example.test": "news", "friend@example.test": "social"})

    mismatches = detect_manual_recategorizations.find_mismatches(
        "service", engine, newer_than_days=14, limit_per_label=50
    )

    assert gmail.queries == [
        {"query": 'label:"Category/news" newer_than:14d', "limit": 50},
        {"query": 'label:"Category/social" newer_than:14d', "limit": 50},
    ]
    assert [(m.message_id, m.labeled_category, m.rule_category) for m in mismatches] == [
        ("m2", "news", "social"),
        ("m3", "social", None),  # the rules do not resolve this sender at all
    ]
    assert mismatches[0].from_address == "friend@example.test" and mismatches[0].subject == "Lunch?"
    # The rules see the body when there is one, otherwise the snippet.
    assert engine.calls[0]["body"] == "The full text"
    assert engine.calls[1]["body"] == "Only a snippet"
    assert engine.calls[0]["subject"] == "Weekly digest"
    assert engine.calls[0]["to_address"] == "me@example.test"
    assert capsys.readouterr().err.splitlines() == [
        "  Category/news: 2 message(s) to check...",
        "  Category/social: 1 message(s) to check...",
    ]


def test_find_mismatches_reports_progress_every_25_messages_and_can_be_quiet(monkeypatch, capsys):
    ids = [f"m{i}" for i in range(26)]
    FakeGmail(
        monkeypatch,
        labels=[{"id": "L-news", "name": "Category/news"}],
        ids_by_query={'label:"Category/news" newer_than:7d': ids},
        messages=[raw_message(mid, "digest@example.test", "Weekly digest") for mid in ids],
    )
    engine = FakeEngine({"digest@example.test": "news"})

    assert detect_manual_recategorizations.find_mismatches("service", engine) == []
    assert capsys.readouterr().err.splitlines() == ["  Category/news: 26 message(s) to check...", "    ...25/26"]

    assert detect_manual_recategorizations.find_mismatches("service", engine, verbose=False) == []
    assert capsys.readouterr().err == ""


def _mismatch(mid: str, labeled: str, rule: str | None) -> detect_manual_recategorizations.Mismatch:
    return detect_manual_recategorizations.Mismatch(
        message_id=mid,
        from_address=f"{mid}@example.test",
        subject=f"Subject {mid}",
        labeled_category=labeled,
        rule_category=rule,
    )


def test_mismatch_report_with_nothing_to_report(capsys):
    detect_manual_recategorizations._print_report([])
    assert capsys.readouterr().out.startswith("No mismatches found")


def test_mismatch_report_groups_by_pair_and_caps_detail_at_20(capsys):
    mismatches = [_mismatch(f"n{i}", "news", "social") for i in range(22)] + [_mismatch("s1", "social", None)]

    detect_manual_recategorizations._print_report(mismatches)

    out = capsys.readouterr().out.splitlines()
    assert out[0] == "23 mismatch(es) found, grouped by (labeled -> rules would say):"
    # The bigger group is listed first.
    assert out[2] == "  'news' <- currently rules would say 'social' (22 message(s))"
    assert out[3] == "  'social' <- currently rules would say None (1 message(s))"
    detail = out[out.index("Detail (up to 20 per group shown):") + 1 :]
    assert len([line for line in detail if line.startswith("  [news <- social]")]) == 20
    assert "  [social <- None] s1@example.test  |  Subject s1  (s1)" in detail


def test_detect_main_prints_a_report(monkeypatch, tmp_path: Path, capsys):
    gmail = _mismatch_gmail(monkeypatch)
    engine = FakeEngine({"digest@example.test": "news", "friend@example.test": "news"})
    monkeypatch.setattr(detect_manual_recategorizations, "RulesEngine", lambda: engine)
    credentials, token = tmp_path / "credentials.json", tmp_path / "token.json"

    rc = detect_manual_recategorizations.main(
        ["--account", ACCOUNT, "--newer-than", "14", "--credentials", str(credentials), "--token", str(token)]
    )

    assert rc == 0
    assert gmail.connections == [{"account": ACCOUNT, "credentials_path": credentials, "token_path": token}]
    assert gmail.queries[0]["limit"] == 300
    captured = capsys.readouterr()
    assert captured.out.startswith("1 mismatch(es) found")
    assert "[social <- None] stranger@example.test  |  Hello there  (m3)" in captured.out
    assert "Category/news: 2 message(s) to check..." in captured.err


def test_detect_main_json_output_is_quiet_and_machine_readable(monkeypatch, capsys):
    gmail = _mismatch_gmail(monkeypatch)
    monkeypatch.setattr(detect_manual_recategorizations, "RulesEngine", lambda: FakeEngine({}))

    rc = detect_manual_recategorizations.main(
        ["--account", ACCOUNT, "--newer-than", "14", "--limit-per-label", "5", "--json"]
    )

    assert rc == 0
    assert gmail.connections == [{"account": ACCOUNT, "credentials_path": None, "token_path": None}]
    assert gmail.queries[0]["limit"] == 5
    captured = capsys.readouterr()
    assert captured.err == ""
    payload = json.loads(captured.out)
    assert [row["message_id"] for row in payload] == ["m1", "m2", "m3"]
    assert payload[0] == {
        "message_id": "m1",
        "from_address": "digest@example.test",
        "subject": "Weekly digest",
        "labeled_category": "news",
        "rule_category": None,
    }


# --- check_forwarding -------------------------------------------------------------


class _Lister:
    def __init__(self, payload):
        self._payload = payload

    def list(self, userId):  # noqa: N803 - Gmail API name
        return _Call(self._payload)


class FakeSettingsService:
    def __init__(self, *, auto, addresses, filters):
        self._auto, self._addresses, self._filters = auto, addresses, filters

    def users(self):
        return self

    def settings(self):
        return self

    def getAutoForwarding(self, userId):  # noqa: N802,N803 - Gmail API names
        return _Call(self._auto)

    def forwardingAddresses(self):  # noqa: N802 - Gmail API name
        return _Lister(self._addresses)

    def filters(self):
        return _Lister(self._filters)


def _run_check_forwarding(monkeypatch, tmp_path: Path, service) -> list[tuple]:
    calls: list[tuple] = []

    def fake_get_service(account, credentials_path, token_path):
        calls.append((account, credentials_path, token_path))
        return service

    monkeypatch.delenv("COMMS_CLASSIFIER_RECRUITING_CREDENTIALS", raising=False)
    monkeypatch.setattr(check_forwarding, "CONFIG_ROOT", tmp_path / "config")
    monkeypatch.setattr(check_forwarding, "get_diagnostic_service", fake_get_service)
    monkeypatch.setattr(sys, "argv", ["check_forwarding.py", "--account", ACCOUNT])
    assert check_forwarding.main() == 0
    return calls


def test_check_forwarding_reports_active_forwarding(monkeypatch, tmp_path: Path, capsys):
    service = FakeSettingsService(
        auto={"enabled": True, "emailAddress": "hub@example.test", "disposition": "archive"},
        addresses={"forwardingAddresses": [{"forwardingEmail": "hub@example.test", "verificationStatus": "accepted"}]},
        filters={
            "filter": [
                {"criteria": {"from": "alerts@example.test"}, "action": {"forward": "hub@example.test"}},
                {"criteria": {"from": "other@example.test"}, "action": {"addLabelIds": ["L1"]}},
            ]
        },
    )

    calls = _run_check_forwarding(monkeypatch, tmp_path, service)

    # It uses its own token file, separate from the classifier's.
    assert calls == [
        (ACCOUNT, gmail_client.default_credentials_path(ACCOUNT), tmp_path / "config" / ACCOUNT / "diag_token.json")
    ]
    out = capsys.readouterr().out.splitlines()
    assert out[0] == (
        f"=== Forwarding/filter diagnostic for {gmail_client.ACCOUNTS[ACCOUNT]['email']} ({ACCOUNT}) ==="
    )
    assert "  enabled: True" in out
    assert "  forwardingEmail: hub@example.test" in out
    assert "  disposition: archive" in out
    assert "  hub@example.test  verificationStatus=accepted" in out
    assert "  criteria={'from': 'alerts@example.test'}  -> forward=hub@example.test" in out
    assert not any("other@example.test" in line for line in out)


def test_check_forwarding_reports_when_nothing_forwards(monkeypatch, tmp_path: Path, capsys):
    service = FakeSettingsService(
        auto={"enabled": False},
        addresses={},
        filters={"filter": [{"criteria": {"from": "other@example.test"}, "action": {"addLabelIds": ["L1"]}}]},
    )

    _run_check_forwarding(monkeypatch, tmp_path, service)

    out = capsys.readouterr().out.splitlines()
    assert "  enabled: False" in out
    assert not any(line.startswith("  forwardingEmail:") for line in out)
    assert "  (none)" in out
    assert "  (none of 1 filters forward mail)" in out


def test_check_forwarding_keeps_going_when_a_lookup_fails(monkeypatch, tmp_path: Path, capsys):
    service = FakeSettingsService(
        auto=RuntimeError("auto-forwarding lookup failed"),
        addresses=RuntimeError("addresses lookup failed"),
        filters=RuntimeError("filters lookup failed"),
    )

    _run_check_forwarding(monkeypatch, tmp_path, service)

    out = capsys.readouterr().out.splitlines()
    assert "  ERROR: auto-forwarding lookup failed" in out
    assert "  ERROR: addresses lookup failed" in out
    assert "  ERROR: filters lookup failed" in out
    assert "-- Filters with a forwarding action --" in out


class _FakeGoogle:
    """Stands in for the Google auth libraries get_diagnostic_service imports."""

    def __init__(self, monkeypatch, *, cached=None, fresh=None):
        self.flow_runs: list[tuple] = []
        self.built_with: list = []
        self.service = object()
        fresh = fresh or SimpleNamespace(valid=True, to_json=lambda: '{"token": "fresh"}')

        def from_client_secrets_file(path, scopes):
            def run_local_server(port=0):
                self.flow_runs.append((path, tuple(scopes)))
                return fresh

            return SimpleNamespace(run_local_server=run_local_server)

        def build(api, version, credentials=None, cache_discovery=None):
            self.built_with.append((api, version, credentials))
            return self.service

        modules = {
            "google.auth.transport.requests": SimpleNamespace(Request=object),
            "google.oauth2.credentials": SimpleNamespace(
                Credentials=SimpleNamespace(from_authorized_user_file=lambda path, scopes: cached)
            ),
            "google_auth_oauthlib.flow": SimpleNamespace(
                InstalledAppFlow=SimpleNamespace(from_client_secrets_file=from_client_secrets_file)
            ),
            "googleapiclient.discovery": SimpleNamespace(build=build),
        }
        for name, module in modules.items():
            monkeypatch.setitem(sys.modules, name, module)
        self.fresh = fresh


def test_diagnostic_service_reuses_a_valid_token(monkeypatch, tmp_path: Path):
    token = tmp_path / "diag_token.json"
    token.write_text('{"token": "cached"}', encoding="utf-8")
    cached = SimpleNamespace(valid=True)
    google = _FakeGoogle(monkeypatch, cached=cached)

    service = REAL_GET_DIAGNOSTIC_SERVICE(ACCOUNT, tmp_path / "credentials.json", token)

    assert service is google.service
    assert google.built_with == [("gmail", "v1", cached)]
    assert google.flow_runs == []
    assert token.read_text(encoding="utf-8") == '{"token": "cached"}'


def test_diagnostic_service_refreshes_an_expired_token_and_saves_it(monkeypatch, tmp_path: Path):
    token = tmp_path / "diag_token.json"
    token.write_text('{"token": "expired"}', encoding="utf-8")
    cached = SimpleNamespace(valid=False, expired=True, refresh_token="r", to_json=lambda: '{"token": "refreshed"}')

    def refresh(request):
        cached.valid = True

    cached.refresh = refresh
    google = _FakeGoogle(monkeypatch, cached=cached)

    REAL_GET_DIAGNOSTIC_SERVICE(ACCOUNT, tmp_path / "credentials.json", token)

    assert google.flow_runs == []
    assert google.built_with == [("gmail", "v1", cached)]
    assert token.read_text(encoding="utf-8") == '{"token": "refreshed"}'


def test_diagnostic_service_signs_in_again_when_refresh_fails(monkeypatch, tmp_path: Path):
    token = tmp_path / "diag_token.json"
    token.write_text('{"token": "expired"}', encoding="utf-8")
    cached = SimpleNamespace(valid=False, expired=True, refresh_token="r")

    def refresh(request):
        raise RuntimeError("token revoked")

    cached.refresh = refresh
    google = _FakeGoogle(monkeypatch, cached=cached)
    credentials = tmp_path / "credentials.json"

    REAL_GET_DIAGNOSTIC_SERVICE(ACCOUNT, credentials, token)

    assert google.flow_runs == [(str(credentials), check_forwarding.SETTINGS_SCOPES)]
    assert google.built_with == [("gmail", "v1", google.fresh)]
    assert token.read_text(encoding="utf-8") == '{"token": "fresh"}'


def test_diagnostic_service_first_sign_in_creates_the_token_folder(monkeypatch, tmp_path: Path):
    token = tmp_path / "config" / ACCOUNT / "diag_token.json"
    google = _FakeGoogle(monkeypatch)
    credentials = tmp_path / "credentials.json"

    service = REAL_GET_DIAGNOSTIC_SERVICE(ACCOUNT, credentials, token)

    assert service is google.service
    assert google.flow_runs == [(str(credentials), check_forwarding.SETTINGS_SCOPES)]
    assert token.read_text(encoding="utf-8") == '{"token": "fresh"}'
