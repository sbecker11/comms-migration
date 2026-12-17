from datetime import date
from types import SimpleNamespace

import pytest

from classifier import feedback_learner as fl
from classifier.rules_engine import RulesEngine

APPLE_NESTED = """Begin forwarded message:

From: Shawn Becker <scbboston@gmail.com>
Subject: Fwd: Final notice
Date: December 16, 2026 at 9:18:18 AM MST
To: shawnbecker.recruiting+political@gmail.com

Begin forwarded message:

From: Team Example <news@mail.example-pac.org>
Subject: FINAL NOTICE: chip in before midnight
Date: December 16, 2026 at 5:24:25 AM MST

Body text
"""

GMAIL_STYLE = """hi

---------- Forwarded message ---------
From: "Victory Fund" <info@victoryfund.co.uk>
Date: Tue, Dec 15, 2026
Subject: Match deadline tonight
To: <scbboston@gmail.com>
"""


def cfg(**overrides):
    base = {
        "hub_address": "hub@gmail.com",
        "tags": {"political": "political"},
        "min_domain_count": 1,
        "min_phrase_count": 2,
        "protected_categories": ["recruiter_job", "personal"],
        "freemail_domains": ["gmail.com"],
    }
    base.update(overrides)
    return base


class FakeEngine:
    def __init__(self, by_domain):
        self.by_domain = by_domain

    def classify(self, from_address, **_):
        cat = self.by_domain.get(fl.registrable_domain(from_address))
        return SimpleNamespace(category=cat) if cat else None


def item(addr, subject="s", mid="m1"):
    return fl.FeedbackItem(mid, "political", "political", addr, subject)


def test_parse_takes_innermost_forward():
    assert fl.parse_forwarded_original(APPLE_NESTED) == (
        "news@mail.example-pac.org",
        "FINAL NOTICE: chip in before midnight",
    )


def test_parse_gmail_style_forward():
    assert fl.parse_forwarded_original(GMAIL_STYLE) == ("info@victoryfund.co.uk", "Match deadline tonight")


def test_parse_without_forward_marker():
    assert fl.parse_forwarded_original("From: x@y.com\nSubject: hi") == ("", "")


@pytest.mark.parametrize(
    "addr,expected",
    [
        ("a@mail.example-pac.org", "example-pac.org"),
        ("a@info.victoryfund.co.uk", "victoryfund.co.uk"),
        ("a@winred.com", "winred.com"),
    ],
)
def test_registrable_domain(addr, expected):
    assert fl.registrable_domain(addr) == expected


def test_tag_query_uses_plus_address():
    assert fl.tag_query("hub@gmail.com", "political", 7) == 'deliveredto:"hub+political@gmail.com" newer_than:7d'


def test_statuses():
    engine = FakeEngine({"winred.com": "political", "recruitco.com": "recruiter_job"})
    items = [
        item("a@winred.com"),
        item("b@recruitco.com"),
        item("c@gmail.com"),
        item("d@newpac.org"),
        fl.FeedbackItem("m9", "political", "political", "", ""),
    ]
    p = fl.build_proposal(items, engine, cfg())
    status = {d.domain: d.status for d in p.domains}
    assert status == {
        "winred.com": "already_covered",
        "recruitco.com": "conflict",
        "gmail.com": "freemail",
        "newpac.org": "new",
    }
    assert p.new_domains("political") == ["newpac.org"]
    assert [u.message_id for u in p.unparsed] == ["m9"]


def test_below_threshold():
    p = fl.build_proposal([item("a@newpac.org")], FakeEngine({}), cfg(min_domain_count=2))
    assert p.domains[0].status == "below_threshold"


def test_phrases_need_min_count():
    items = [item("a@x.org", "Chip in before midnight"), item("b@y.org", "Please chip in before midnight")]
    p = fl.build_proposal(items, FakeEngine({}), cfg())
    phrases = dict(p.phrases["political"])
    assert phrases["chip in"] == 2
    assert "please chip" not in phrases


def test_apply_inserts_into_real_political_rule_and_engine_matches():
    from classifier.rules_engine import DEFAULT_RULES_PATH

    text = DEFAULT_RULES_PATH.read_text()
    assert RulesEngine().classify("news@mail.example-pac.org") is None or \
        RulesEngine().classify("news@mail.example-pac.org").category != "political"
    new_text = fl.apply_domain_rules(
        text, "political", ["example-pac.org"], source_tag="political", today=date(2026, 12, 16)
    )
    assert "# Learned 2026-12-16 from +political" in new_text
    assert new_text.count("\n") > text.count("\n")
    # Comments elsewhere survive untouched.
    assert text.splitlines()[0] in new_text


def test_apply_result_classifies(tmp_path):
    from classifier.rules_engine import DEFAULT_RULES_PATH

    new_text = fl.apply_domain_rules(
        DEFAULT_RULES_PATH.read_text(), "political", ["example-pac.org"], source_tag="political"
    )
    rules = tmp_path / "rules.yaml"
    rules.write_text(new_text)
    engine = RulesEngine(rules_path=rules)
    assert engine.classify("news@mail.example-pac.org").category == "political"
    assert engine.classify("news@notexample-pac.org") is None or \
        engine.classify("news@notexample-pac.org").category != "political"


def test_apply_unknown_category_raises():
    with pytest.raises(ValueError):
        fl.apply_domain_rules("rules: []\n", "nope", ["x.org"], source_tag="t", validate=False)


def test_real_config_loads():
    c = fl.load_config()
    assert c["tags"] == {"political": "political"}
    assert "recruiter_job" in c["protected_categories"]


def test_report_groups_by_status():
    engine = FakeEngine({"winred.com": "political", "recruitco.com": "recruiter_job"})
    items = [
        item("a@winred.com", "Chip in now", "m1"),
        item("b@recruitco.com", "Chip in now", "m2"),
        item("c@newpac.org", "x", "m3"),
        fl.FeedbackItem("m4", "political", "political", "", ""),
    ]
    report = fl.format_report(fl.build_proposal(items, engine, cfg()))
    assert report.index("NEW") < report.index("CONFLICT") < report.index("Already covered")
    assert "newpac.org x1 (rules today: unresolved)" in report
    assert '"chip in" x2' in report
    assert "No forwarded original found (1)" in report


def test_report_empty():
    assert fl.format_report(fl.Proposal([], {}, [])) == "No tagged feedback forwards found."


def test_apply_no_domains_is_noop():
    assert fl.apply_domain_rules("x", "political", [], source_tag="t") == "x"


def test_apply_skips_inactive_and_non_domain_rules():
    text = (
        "rules:\n"
        "  - description: off\n"
        "    active: false\n"
        "    combinator: any\n"
        "    expressions:\n"
        "      - field: from_url_pattern\n"
        "        comparator: matches\n"
        "        value: 'a'\n"
        "    action:\n"
        "      add_label: political\n"
        "  - description: subject only\n"
        "    active: true\n"
        "    combinator: any\n"
        "    expressions:\n"
        "      - field: subject\n"
        "        comparator: contains\n"
        "        value: 'vote'\n"
        "    action:\n"
        "      add_label: political\n"
    )
    with pytest.raises(ValueError):
        fl.apply_domain_rules(text, "political", ["x.org"], source_tag="t", validate=False)


def test_load_config_defaults(tmp_path):
    p = tmp_path / "c.yaml"
    p.write_text("hub_address: h@gmail.com\n")
    c = fl.load_config(p)
    assert c["tags"] == {} and c["min_domain_count"] == 1 and c["freemail_domains"] == []


def test_apply_skips_combinator_all_rules():
    text = (
        "rules:\n"
        "  - description: forward rule\n"
        "    active: true\n"
        "    combinator: all\n"
        "    expressions:\n"
        "      - field: from_url_pattern\n"
        "        comparator: matches\n"
        "        value: 'me'\n"
        "    action:\n"
        "      add_label: political\n"
    )
    with pytest.raises(ValueError):
        fl.apply_domain_rules(text, "political", ["x.org"], source_tag="t", validate=False)
