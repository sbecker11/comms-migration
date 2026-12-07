"""contacts/export_senders.py: building rules/senders.yaml from contacts.

Every name, address and number here is made up; output goes to tmp_path.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from contacts import export_senders as es
from contacts import store


def card(cid, first="", last="", org="", emails=(), phones=(), groups=()):
    return {
        "id": cid,
        "first_name": first,
        "last_name": last,
        "organization": org,
        "emails": [{"label": "Work", "value": e} for e in emails],
        "phones": [{"label": "Mobile", "value": p} for p in phones],
        "groups": list(groups),
    }


@pytest.mark.parametrize(
    "value, expected",
    [
        ("(555) 010-0199", "+15550100199"),
        ("+1 555 010 0199", "+15550100199"),
        ("1 (555) 010-0199", "+15550100199"),
        # Eleven digits that do not start with 1 are taken as they are.
        ("+61 491 570 006", "+61491570006"),
        ("+44 20 7946 0958", "+442079460958"),
        ("555-0100", None),
        ("", None),
    ],
)
def test_normalize_phone_e164(value, expected):
    assert es.normalize_phone_e164(value) == expected


@pytest.mark.parametrize(
    "value, expected",
    [
        (" Avery@Example.TEST ", "avery@example.test"),
        ("no-at-sign", None),
        ("@example.test", None),
        ("avery@", None),
        ("avery@localhost", None),
        ("", None),
    ],
)
def test_normalize_email(value, expected):
    assert es.normalize_email(value) == expected


def test_email_domain_needs_a_dotted_domain():
    assert es.email_domain("avery@Mail.Example.TEST") == "mail.example.test"
    assert es.email_domain("avery@localhost") is None


def test_hub_for_row_defaults_to_personal():
    assert es.hub_for_row({"groups": ["Hub-Professional"]}) == "professional"
    assert es.hub_for_row({"groups": ["Personal", "Professional"]}) == "professional"
    assert es.hub_for_row({"groups": ["Friends"]}) == "personal"
    assert es.hub_for_row({}) == "personal"


def _mixed_contacts() -> dict:
    return {
        "contacts": [
            card(
                "p1",
                "Avery",
                "Quill",
                emails=["Avery@Acme-Widgets.test"],
                phones=["(555) 010-0101"],
                groups=["Professional"],
            ),
            card(
                "p2",
                "Blake",
                "Rowan",
                emails=["made-up-fixture-address@gmail.com"],
                phones=["555-0102"],
                groups=["Personal"],
            ),
            card("p3", "Casey", "Stone", emails=["casey@shared-co.test"], groups=["Personal"]),
            card("p4", "Devon", "Tran", emails=["devon@shared-co.test"], groups=["Professional"]),
            card("p5", "Emery", "Vale", emails=["emery@deleted-co.test"], groups=["Professional", "Is Deleted"]),
            card("p6", "Finley", "Wren", emails=["not-an-email"], phones=["+44 20 7946 0958"]),
        ]
    }


def test_collect_sender_entries_splits_addresses_by_hub():
    hubs, summary = es.collect_sender_entries(_mixed_contacts())

    assert hubs["professional"]["emails"] == {"avery@acme-widgets.test", "devon@shared-co.test"}
    assert hubs["personal"]["emails"] == {"made-up-fixture-address@gmail.com", "casey@shared-co.test"}
    assert hubs["professional"]["phones"] == {"+15550100101"}
    # A seven-digit number is too short to route on; the UK number is kept.
    assert hubs["personal"]["phones"] == {"+442079460958"}
    assert summary == {
        "rows": 5,
        "professional_rows": 2,
        "personal_rows": 3,
        "professional_emails": 2,
        "personal_emails": 2,
        "professional_phones": 1,
        "personal_phones": 1,
        "professional_domains": 2,
        "personal_domains": 0,
    }


def test_domain_rules_skip_freemail_split_and_deleted_domains():
    hubs, _ = es.collect_sender_entries(_mixed_contacts())

    # One hub only -> domain rule. spexture.com is always professional.
    assert hubs["professional"]["domains"] == {"acme-widgets.test", "spexture.com"}
    # gmail.com is consumer mail; shared-co.test has people in both hubs;
    # deleted-co.test belongs only to a deleted contact.
    assert hubs["personal"]["domains"] == set()


def test_duplicate_cards_export_under_the_merged_rows_hub():
    data = {
        "contacts": [
            card("a", "Bob", "Testerson", emails=["bob@example.test"], groups=["Professional"]),
            card(
                "b",
                "Robert",
                "Testerson",
                emails=["bob@example.test", "robert@second.test"],
                phones=["555-010-0103"],
            ),
        ]
    }
    hubs, summary = es.collect_sender_entries(data)

    assert summary["rows"] == 1
    assert hubs["professional"]["emails"] == {"bob@example.test", "robert@second.test"}
    assert hubs["professional"]["phones"] == {"+15550100103"}
    assert hubs["personal"]["emails"] == set()


def test_deleted_duplicate_card_is_not_exported():
    data = {
        "contacts": [
            card("a", "Bob", "Testerson", emails=["bob@example.test"], groups=["Professional"]),
            card(
                "b",
                "Robert",
                "Testerson",
                emails=["bob@example.test", "old@retired.test"],
                groups=["Is Deleted"],
            ),
        ]
    }
    hubs, _ = es.collect_sender_entries(data)

    assert hubs["professional"]["emails"] == {"bob@example.test"}
    assert "retired.test" not in hubs["professional"]["domains"]


def test_build_senders_document_is_sorted_with_a_personal_default():
    doc = es.build_senders_document(_mixed_contacts())

    assert doc["professional"] == {
        "domains": ["acme-widgets.test", "spexture.com"],
        "emails": ["avery@acme-widgets.test", "devon@shared-co.test"],
        "phones": ["+15550100101"],
    }
    assert doc["personal"]["emails"] == ["casey@shared-co.test", "made-up-fixture-address@gmail.com"]
    assert doc["overrides"] == []
    assert doc["default"] == "personal"
    assert list(doc) == ["professional", "personal", "overrides", "default"]


def test_build_senders_document_carries_overrides():
    overrides = [{"email": "someone@example.test", "hub": "professional"}]
    assert es.build_senders_document({"contacts": []}, overrides=overrides)["overrides"] == overrides


@pytest.mark.parametrize(
    "text, expected",
    [
        (None, []),
        ("", []),
        ("default: personal\n", []),
        ("overrides: null\n", []),
        ("overrides:\n  hub: professional\n", []),
        ("overrides:\n  - email: someone@example.test\n", [{"email": "someone@example.test"}]),
    ],
)
def test_load_existing_overrides_only_accepts_a_list(tmp_path: Path, text, expected):
    path = tmp_path / "senders.yaml"
    if text is not None:
        path.write_text(text, encoding="utf-8")
    assert es._load_existing_overrides(path) == expected


def test_format_senders_yaml_has_a_summary_header_and_parses_back():
    data = _mixed_contacts()
    _, summary = es.collect_sender_entries(data)
    document = es.build_senders_document(data)

    text = es.format_senders_yaml(document, summary=summary)

    assert text.startswith("# Destination rule (Layer 2)")
    assert "# contacts: 5 rows (2 professional, 3 personal)\n" in text
    assert "# professional: 2 emails, 1 phones, 2 domains\n" in text
    assert "# personal: 2 emails, 1 phones, 0 domains\n" in text
    assert yaml.safe_load(text) == document


def test_export_senders_writes_the_file_and_keeps_existing_overrides(tmp_path: Path):
    contacts_path = tmp_path / "Contacts.yaml"
    data = store.empty_document()
    data["contacts"] = _mixed_contacts()["contacts"]
    store.save(data, contacts_path)
    output = tmp_path / "rules" / "senders.yaml"
    output.parent.mkdir()
    output.write_text("overrides:\n  - email: keep@example.test\n    hub: professional\n", encoding="utf-8")

    summary = es.export_senders(contacts_path, output)

    written = yaml.safe_load(output.read_text(encoding="utf-8"))
    assert summary["rows"] == 5
    assert written["professional"]["emails"] == ["avery@acme-widgets.test", "devon@shared-co.test"]
    assert written["overrides"] == [{"email": "keep@example.test", "hub": "professional"}]


def test_export_senders_can_replace_overrides_and_creates_the_folder(tmp_path: Path):
    contacts_path = tmp_path / "Contacts.yaml"
    store.save(store.empty_document(), contacts_path)
    output = tmp_path / "new-folder" / "senders.yaml"

    es.export_senders(contacts_path, output)
    assert yaml.safe_load(output.read_text(encoding="utf-8"))["overrides"] == []

    output.write_text("overrides:\n  - email: drop@example.test\n", encoding="utf-8")
    summary = es.export_senders(contacts_path, output, preserve_overrides=False)

    written = yaml.safe_load(output.read_text(encoding="utf-8"))
    assert written["overrides"] == []
    assert written["professional"]["domains"] == ["spexture.com"]
    assert summary["rows"] == 0
