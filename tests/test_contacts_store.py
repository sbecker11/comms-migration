"""contacts/store.py: reading, writing, grouping and de-duplicating contacts.

Every name, address and number here is made up. Files are written under
pytest's tmp_path, never to contacts/Contacts.yaml.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from contacts import store


def card(cid, first="", last="", org="", emails=(), phones=(), groups=(), notes=""):
    return {
        "id": cid,
        "first_name": first,
        "last_name": last,
        "organization": org,
        "emails": [{"label": "Work", "value": e} for e in emails],
        "phones": [{"label": "Mobile", "value": p} for p in phones],
        "groups": list(groups),
        "notes": notes,
    }


def ids(contacts):
    return [c["id"] for c in contacts]


# --- groups -----------------------------------------------------------------


def test_migrate_groups_renames_legacy_names_and_drops_repeats():
    assert store.migrate_groups(["Hub-Professional", "Professional", "is deleted", "Friends"]) == [
        "Professional",
        "Is Deleted",
        "Friends",
    ]
    assert store.migrate_groups(None) == []


def test_is_deleted_group_accepts_both_spellings():
    assert store.is_deleted_group(["Personal", "Is Deleted"])
    assert store.is_deleted_group(["is deleted"])
    assert not store.is_deleted_group(["Personal"])
    assert not store.is_deleted_group(None)


def test_hub_assignment_counts_legacy_hub_names():
    assert store.has_hub_assignment(["Hub-Personal"])
    assert store.has_hub_assignment(["Friends", "Professional"])
    assert not store.has_hub_assignment(["Friends"])
    assert not store.has_hub_assignment(None)


def test_ensure_hub_default_adds_personal_only_when_no_hub_is_set():
    assert store.ensure_hub_default(["Friends"]) == ["Friends", "Personal"]
    original = ["Professional"]
    result = store.ensure_hub_default(original)
    assert result == ["Professional"]
    assert result is not original


def test_default_unassigned_contacts_to_personal_skips_assigned_and_deleted():
    data = {
        "contacts": [
            card("a"),
            card("b", groups=["Professional"]),
            card("c", groups=["Is Deleted"]),
            card("d", groups=["Friends"]),
        ]
    }
    assert store.default_unassigned_contacts_to_personal(data) == 2
    by_id = {c["id"]: c["groups"] for c in data["contacts"]}
    assert by_id == {
        "a": ["Personal"],
        "b": ["Professional"],
        "c": ["Is Deleted"],
        "d": ["Friends", "Personal"],
    }


def test_default_unassigned_contacts_to_personal_can_include_deleted():
    data = {"contacts": [card("c", groups=["Is Deleted"])]}
    assert store.default_unassigned_contacts_to_personal(data, include_deleted=True) == 1
    assert "Personal" in data["contacts"][0]["groups"]


def test_default_unassigned_contacts_to_personal_leaves_deleted_contacts_deleted():
    data = {
        "contacts": [
            card("c", groups=["Is Deleted"]),
            card("d", groups=["Friends", "is deleted"]),
        ]
    }
    assert store.default_unassigned_contacts_to_personal(data, include_deleted=True) == 2
    by_id = {c["id"]: c["groups"] for c in data["contacts"]}
    assert by_id == {
        "c": ["Personal", "Is Deleted"],
        "d": ["Friends", "Personal", "Is Deleted"],
    }
    # Both now have a hub, so a second run changes nothing.
    assert store.default_unassigned_contacts_to_personal(data, include_deleted=True) == 0
    assert all(store.is_deleted_group(c["groups"]) for c in data["contacts"])


def test_update_standard_groups_replaces_hub_groups_and_keeps_other_groups():
    contact = card("a", groups=["Friends", "Hub-Professional", "Personal"])
    store.update_standard_groups(contact, ["Professional"])
    assert contact["groups"] == ["Friends", "Professional"]


# --- LinkedIn ---------------------------------------------------------------


@pytest.mark.parametrize(
    "value, expected",
    [
        ("", ""),
        ("   ", ""),
        ("https://linkedin.com/in/", ""),
        ("https://www.linkedin.com/in", ""),
        ("  https://linkedin.com/in/avery-quill/ ", "https://linkedin.com/in/avery-quill/"),
    ],
)
def test_normalize_linkedin_input_treats_the_bare_prefix_as_empty(value, expected):
    assert store.normalize_linkedin_input(value) == expected


def test_linkedin_display_value_shows_the_prefix_for_an_empty_field():
    assert store.linkedin_display_value("") == store.LINKEDIN_PREFIX
    assert store.linkedin_display_value("https://linkedin.com/in/avery-quill") == (
        "https://linkedin.com/in/avery-quill"
    )


def test_linkedin_from_urls_matches_by_address_or_label():
    assert store.linkedin_from_urls(
        [
            {"label": "Home", "value": "https://example.test"},
            {"label": "Profile", "value": "https://www.LinkedIn.com/in/avery-quill"},
        ]
    ) == "https://www.LinkedIn.com/in/avery-quill"
    assert store.linkedin_from_urls([{"label": "LinkedIn", "value": "https://lnkd.example/avery"}]) == (
        "https://lnkd.example/avery"
    )
    assert store.linkedin_from_urls([{"label": "Home", "value": "https://example.test"}]) == ""


def test_sync_linkedin_field_puts_the_field_first_in_urls_and_drops_the_old_link():
    contact = {
        "linkedin": "https://linkedin.com/in/avery-quill",
        "urls": [
            {"label": "Home", "value": "https://example.test"},
            {"label": "LinkedIn", "value": "https://www.linkedin.com/in/old-profile"},
        ],
    }
    store.sync_linkedin_field(contact)
    assert contact["urls"] == [
        {"label": "LinkedIn", "value": "https://linkedin.com/in/avery-quill"},
        {"label": "Home", "value": "https://example.test"},
    ]
    assert contact["linkedin"] == "https://linkedin.com/in/avery-quill"


def test_sync_linkedin_field_clearing_the_field_removes_the_link():
    contact = {
        "linkedin": "https://linkedin.com/in/",
        "urls": [{"label": "LinkedIn", "value": "https://www.linkedin.com/in/old-profile"}],
    }
    store.sync_linkedin_field(contact)
    assert contact["urls"] == []
    assert contact["linkedin"] == ""


def test_normalize_contact_fills_every_missing_field():
    contact = store.normalize_contact({"id": "a"})
    assert contact == {
        "id": "a",
        "first_name": "",
        "last_name": "",
        "organization": "",
        "emails": [],
        "phones": [],
        "urls": [],
        "groups": [],
        "notes": "",
        "linkedin": "",
    }


# --- file ---------------------------------------------------------------------


def test_load_missing_file_returns_an_empty_document(tmp_path: Path):
    data = store.load(tmp_path / "missing.yaml")
    assert data["contacts"] == []
    assert data["meta"]["groups"] == store.STANDARD_GROUPS
    assert data["meta"]["version"] == 1


def test_load_fills_missing_sections_and_migrates_legacy_groups(tmp_path: Path):
    path = tmp_path / "Contacts.yaml"
    path.write_text(
        yaml.safe_dump({"contacts": [{"id": "a", "groups": ["Hub-Professional", "Friends"]}, {"id": "b"}]}),
        encoding="utf-8",
    )
    data = store.load(path)
    assert data["meta"]["groups"] == store.STANDARD_GROUPS
    assert data["contacts"][0]["groups"] == ["Professional", "Friends"]
    assert data["contacts"][1]["groups"] == []


def test_load_keeps_custom_groups_and_appends_the_standard_ones(tmp_path: Path):
    path = tmp_path / "Contacts.yaml"
    path.write_text(yaml.safe_dump({"meta": {"groups": ["Friends", "Hub-Personal"]}}), encoding="utf-8")
    data = store.load(path)
    assert data["meta"]["groups"] == ["Friends", "Personal", "Professional", "Is Deleted"]
    assert data["contacts"] == []


def test_load_empty_file_is_an_empty_document(tmp_path: Path):
    path = tmp_path / "Contacts.yaml"
    path.write_text("", encoding="utf-8")
    data = store.load(path)
    assert data["contacts"] == []
    assert data["meta"]["groups"] == store.STANDARD_GROUPS


def test_save_round_trips_and_leaves_no_temporary_file(tmp_path: Path):
    path = tmp_path / "nested" / "Contacts.yaml"
    data = store.empty_document()
    data["meta"]["updated_at"] = "stale"
    data["contacts"].append(card("a", "Avery", "Quill", emails=["avery@example.test"]))

    store.save(data, path)

    loaded = store.load(path)
    assert loaded["contacts"] == data["contacts"]
    assert loaded["meta"]["updated_at"] != "stale"
    assert [p.name for p in path.parent.iterdir()] == ["Contacts.yaml"]


def test_failed_write_keeps_the_previous_file_and_removes_the_temporary_one(tmp_path: Path, monkeypatch):
    path = tmp_path / "Contacts.yaml"
    store.save(store.empty_document(), path)
    before = path.read_text(encoding="utf-8")

    def boom(*args, **kwargs):
        raise RuntimeError("disk full")

    monkeypatch.setattr(store.yaml, "safe_dump", boom)
    with pytest.raises(RuntimeError, match="disk full"):
        store.save(store.empty_document(), path)

    assert path.read_text(encoding="utf-8") == before
    assert [p.name for p in tmp_path.iterdir()] == ["Contacts.yaml"]


def test_update_store_loads_changes_and_writes_back(tmp_path: Path):
    path = tmp_path / "Contacts.yaml"
    store.save(store.empty_document(), path)

    store.update_store(lambda data: data["contacts"].append(card("a", "Avery", "Quill")), path)

    assert ids(store.load(path)["contacts"]) == ["a"]


def test_update_store_writes_nothing_when_the_change_fails(tmp_path: Path):
    path = tmp_path / "Contacts.yaml"
    store.save(store.empty_document(), path)
    before = path.read_text(encoding="utf-8")

    def mutate(data):
        data["contacts"].append(card("a"))
        raise LookupError("no such contact")

    with pytest.raises(LookupError):
        store.update_store(mutate, path)
    assert path.read_text(encoding="utf-8") == before

    # The lock was released: a later update still goes through.
    store.update_store(lambda data: data["contacts"].append(card("b")), path)
    assert ids(store.load(path)["contacts"]) == ["b"]


def test_find_contact_by_id():
    data = {"contacts": [card("a"), card("b")]}
    assert store.find_contact(data, "b") is data["contacts"][1]
    assert store.find_contact(data, "zzz") is None


# --- small field helpers ------------------------------------------------------


def test_primary_phone_is_the_first_phone_or_empty():
    assert store.primary_phone(card("a", phones=["555-0101", "555-0102"])) == "555-0101"
    assert store.primary_phone(card("a")) == ""
    assert store.primary_phone({"phones": [{"label": "Mobile"}]}) == ""


@pytest.mark.parametrize(
    "value, expected",
    [
        ("+1 (555) 010-0199", "5550100199"),
        ("(555) 010-0199", "5550100199"),
        ("555-0100", "5550100"),
        ("+44 20 7946 0958", "442079460958"),
        ("25550100199", "25550100199"),
        ("ext.", ""),
    ],
)
def test_normalize_phone_digits_drops_formatting_and_the_us_country_code(value, expected):
    assert store.normalize_phone_digits(value) == expected


def test_contact_email_set_lowercases_and_skips_blanks():
    contact = card("a", emails=[" Avery@Example.TEST ", "", "avery@example.test"])
    assert store.contact_email_set(contact) == {"avery@example.test"}


def test_contact_phone_set_compares_numbers_by_digits():
    contact = card("a", phones=["+1 (555) 010-0199", "555.010.0199", ""])
    assert store.contact_phone_set(contact) == {"5550100199"}


def test_is_org_only_contact_means_no_first_or_last_name():
    assert store.is_org_only_contact(card("a", org="Acme Widgets"))
    assert store.is_org_only_contact(card("a", first="  ", last=""))
    assert not store.is_org_only_contact(card("a", first="Avery"))
    assert not store.is_org_only_contact(card("a", last="Quill"))


@pytest.mark.parametrize(
    "a, b, expected",
    [
        ("", "acme", False),
        ("acme widgets", "acme widgets", True),
        ("acme widgets inc", "acme widgets inc.", True),
        ("acme widgets", "acme widgets incorporated", False),
        ("acme widgets", "apex gadgets", False),
    ],
)
def test_organizations_match_for_dedup(a, b, expected):
    assert store.organizations_match_for_dedup(a, b) is expected


def test_person_key_ignores_case_and_trailing_credentials():
    assert store.contact_person_key(card("a", "Avery", "Quill PhD")) == "avery|quill"
    assert store.contact_person_key(card("a", "Avery", "Quill M.D.")) == "avery|quill"
    assert store.contact_person_key(card("a", "Avery", "Quill Jr. Esq")) == "avery|quill"
    assert store.contact_person_key(card("a", "", "Quill")) == "|quill"
    assert store.contact_person_key(card("a", org="Acme Widgets")) == ""
    assert store.contact_name_key(card("a", "Avery", "Quill")) == "avery|quill"


def test_contacts_same_person_matches_nicknames_with_the_same_last_name():
    bob = card("a", "Bob", "Testerson")
    assert store.contacts_same_person(bob, card("b", "Robert", "Testerson Jr."))
    assert store.contacts_same_person(bob, card("b", "ROBERT", "testerson"))
    assert store.contacts_same_person(card("a", "Avery", "Quill"), card("b", "Avery", "Quill"))
    assert not store.contacts_same_person(bob, card("b", "Jim", "Testerson"))
    assert not store.contacts_same_person(bob, card("b", "Robert", "Otherson"))
    assert not store.contacts_same_person(card("a", "Avery", ""), card("b", "Avery", ""))
    assert not store.contacts_same_person(card("a", "", "Quill"), card("b", "", "Quill"))
    assert not store.contacts_same_person(bob, card("b", org="Acme Widgets"))


def test_contact_dedup_key():
    assert store.contact_dedup_key(card("a", "Avery", "Quill")) is None
    assert store.contact_dedup_key(card("a", org="Acme Widgets")) == "acme widgets|__org_only__"
    assert (
        store.contact_dedup_key(card("a", "Avery", "Quill", org="Acme Widgets", phones=["555-010-0200", "555-010-0199"]))
        == "acme widgets|5550100199|5550100200"
    )
    assert store.contact_dedup_key(card("a", "Avery", "Quill", org="Acme Widgets")) is None


# --- duplicates ---------------------------------------------------------------


def test_dedup_candidates_need_an_organization():
    data = {"contacts": [card("a", "Avery", "Quill")]}
    assert store.dedup_candidate_contacts(data, data["contacts"][0]) == []


def test_dedup_candidates_for_a_person_are_exact_organization_matches_only():
    avery = card("a", "Avery", "Quill", org="Acme Widgets Inc")
    data = {
        "contacts": [
            avery,
            card("b", "Blake", "Rowan", org="acme widgets inc"),
            card("c", org="Acme Widgets Inc."),
        ]
    }
    assert ids(store.dedup_candidate_contacts(data, avery)) == ["a", "b"]


def test_dedup_candidates_for_a_business_include_near_identical_business_names():
    business = card("a", org="Acme Widgets Inc")
    data = {
        "contacts": [
            business,
            card("b", org="Acme Widgets Inc."),
            card("c", "Casey", "Stone", org="Acme Widgets Inc."),
            card("d", org="Apex Gadgets"),
            card("e", "Devon", "Tran"),
        ]
    }
    assert ids(store.dedup_candidate_contacts(data, business)) == ["a", "b"]


def test_business_cards_with_the_same_name_are_duplicates_when_one_has_no_phone():
    with_phone = card("a", org="Acme Widgets", phones=["555-010-0101"])
    no_phone = card("b", org="Acme Widgets")
    data = {"contacts": [with_phone, no_phone, card("c", org="Apex Gadgets")]}
    assert ids(store.find_duplicate_contacts(data, with_phone)) == ["a", "b"]
    assert ids(store.find_duplicate_contacts(data, no_phone)) == ["a", "b"]


def test_business_cards_with_different_phones_stay_separate():
    first = card("a", org="Acme Widgets", phones=["555-010-0101"])
    second = card("b", org="Acme Widgets", phones=["555-010-0102"])
    data = {"contacts": [first, second]}
    assert ids(store.find_duplicate_contacts(data, first)) == ["a"]
    assert ids(store.find_duplicate_contacts(data, second)) == ["b"]


def test_business_card_does_not_absorb_a_person_at_the_same_organization():
    business = card("a", org="Acme Widgets")
    person = card("b", "Avery", "Quill", org="Acme Widgets")
    data = {"contacts": [business, person]}
    assert ids(store.find_duplicate_contacts(data, business)) == ["a"]


def test_same_person_is_a_duplicate_when_an_email_is_shared():
    bob = card("a", "Bob", "Testerson", emails=["bob@example.test"])
    robert = card("b", "Robert", "Testerson", emails=["BOB@example.test", "robert@other.test"])
    data = {"contacts": [bob, robert, card("c", "Blake", "Rowan", emails=["bob@example.test"])]}
    assert ids(store.find_duplicate_contacts(data, bob)) == ["a", "b"]


def test_same_person_is_a_duplicate_when_a_phone_is_shared():
    first = card("a", "Avery", "Quill", phones=["+1 (555) 010-0101"])
    second = card("b", "Avery", "Quill", phones=["555.010.0101"])
    data = {"contacts": [first, second]}
    assert ids(store.find_duplicate_contacts(data, second)) == ["a", "b"]


def test_same_name_with_unrelated_details_is_not_a_duplicate():
    first = card("a", "Avery", "Quill", emails=["avery@example.test"])
    second = card("b", "Avery", "Quill", emails=["someone-else@other.test"])
    data = {"contacts": [first, second]}
    assert ids(store.find_duplicate_contacts(data, first)) == ["a"]


def test_same_person_at_the_same_organization_absorbs_a_card_with_no_details():
    full = card("a", "Avery", "Quill", org="Acme Widgets", emails=["avery@example.test"])
    bare = card("b", "Avery", "Quill", org="Acme Widgets")
    data = {"contacts": [full, bare]}
    assert ids(store.find_duplicate_contacts(data, bare)) == ["a", "b"]


def test_two_bare_cards_with_the_same_name_are_duplicates():
    first = card("a", "Avery", "Quill")
    second = card("b", "Avery", "Quill")
    data = {"contacts": [first, second, card("c", "Avery", "Quill", emails=["avery@example.test"])]}
    assert ids(store.find_duplicate_contacts(data, first)) == ["a", "b"]


def test_people_sharing_an_organization_and_phone_are_grouped():
    avery = card("a", "Avery", "Quill", org="Acme Widgets", phones=["555-010-0101"])
    blake = card("b", "Blake", "Rowan", org="Acme Widgets", phones=["555-010-0101"])
    other = card("c", "Casey", "Stone", org="Acme Widgets", phones=["555-010-0999"])
    data = {"contacts": [avery, blake, other]}
    assert ids(store.find_duplicate_contacts(data, avery)) == ["a", "b"]


def test_duplicates_are_found_through_a_chain_of_links():
    # a–b share an email, b–c share a phone: all three are one person.
    a = card("a", "Avery", "Quill", emails=["avery@example.test"])
    b = card("b", "Avery", "Quill", emails=["avery@example.test"], phones=["555-010-0101"])
    c = card("c", "Avery", "Quill", phones=["555-010-0101"])
    data = {"contacts": [c, a, b]}
    assert ids(store.find_duplicate_contacts(data, a)) == ["a", "b", "c"]


def test_contact_with_no_name_or_organization_is_only_itself():
    lone = card("a", emails=["someone@example.test"])
    data = {"contacts": [lone, card("b", emails=["someone@example.test"])]}
    assert store.find_duplicate_contacts(data, lone) == [lone]


def test_contact_not_in_the_file_yet_is_only_itself():
    data = {"contacts": [card("a", "Avery", "Quill")]}
    unsaved = {"first_name": "Blake", "last_name": "Rowan"}
    assert store.find_duplicate_contacts(data, unsaved) == [unsaved]


def test_canonical_contact_is_the_lowest_id_that_is_not_deleted():
    deleted = card("a", "Avery", "Quill", groups=["Is Deleted"])
    active = card("b", "Avery", "Quill")
    later = card("c", "Avery", "Quill")
    assert store.pick_canonical_contact([later, deleted, active]) is active


def test_canonical_contact_prefers_a_card_with_a_phone():
    no_phone = card("a", "Avery", "Quill")
    with_phone = card("b", "Avery", "Quill", phones=["555-010-0101"])
    assert store.pick_canonical_contact([no_phone, with_phone]) is with_phone
    assert store.pick_canonical_contact([with_phone, no_phone]) is with_phone
    assert store.pick_canonical_contact([no_phone]) is no_phone


def test_canonical_contact_falls_back_to_deleted_cards_when_all_are_deleted():
    first = card("a", groups=["Is Deleted"])
    second = card("b", groups=["Is Deleted"])
    assert store.pick_canonical_contact([second, first]) is first


def test_list_row_groups_merges_standard_groups_across_duplicates():
    dups = [
        card("a", groups=["Professional", "Friends"]),
        card("b", groups=["Hub-Personal", "is deleted"]),
    ]
    assert set(store.list_row_groups(dups)) == {"Professional", "Personal", "Is Deleted"}


def test_list_row_groups_without_a_deleted_card_has_no_deleted_group():
    dups = [card("a", groups=["Professional"]), card("b", groups=["Friends"])]
    assert store.list_row_groups(dups) == ["Professional"]


def test_dedupe_for_list_collapses_duplicates_into_one_row():
    bob = card("a", "Bob", "Testerson", emails=["bob@example.test"], groups=["Professional"])
    robert = card("b", "Robert", "Testerson", emails=["bob@example.test"], groups=["Personal"])
    lone = card("c", emails=["someone@example.test"])
    business = card("d", org="Acme Widgets")

    rows = store.dedupe_contacts_for_list([bob, robert, lone, business])

    assert ids(rows) == ["c", "d", "a"]  # sorted by last name, first name, organization
    merged = rows[2]
    assert merged["_dup_count"] == 2
    assert merged["_dup_ids"] == ["a", "b"]
    assert set(merged["groups"]) == {"Professional", "Personal"}
    assert rows[0] is lone
    assert rows[1]["_dup_count"] == 1
    # The stored card is not changed by building the row.
    assert bob["groups"] == ["Professional"]
    assert "_dup_count" not in bob


def test_filter_contacts_hides_deleted_unless_asked():
    contacts = [
        card("a", "Avery", "Quill"),
        card("b", "Blake", "Rowan", groups=["Is Deleted"]),
    ]
    assert ids(store.filter_contacts(contacts)) == ["a"]
    assert ids(store.filter_contacts(contacts, include_deleted=True)) == ["a", "b"]


@pytest.mark.parametrize(
    "q, expected",
    [
        ("quill", ["a"]),
        ("ACME", ["b"]),
        ("blake@", ["b"]),
        ("0199", ["a"]),
        ("met at a conference", ["b"]),
        ("  ", ["a", "b"]),
        ("nobody", []),
    ],
)
def test_filter_contacts_searches_name_org_email_phone_and_notes(q, expected):
    contacts = [
        card("a", "Avery", "Quill", phones=["555-010-0199"]),
        card(
            "b",
            "Blake",
            "Rowan",
            org="Acme Widgets",
            emails=["blake@example.test"],
            notes="Met at a conference",
        ),
    ]
    assert ids(store.filter_contacts(contacts, q=q)) == expected


def test_filter_contacts_by_group_and_sorted_by_name():
    contacts = [
        card("a", "Blake", "Rowan", groups=["Professional"]),
        card("b", "Avery", "Quill", groups=["Professional"]),
        card("c", "Casey", "Stone", groups=["Personal"]),
    ]
    assert ids(store.filter_contacts(contacts, group="Professional")) == ["b", "a"]
    assert ids(store.filter_contacts(contacts)) == ["b", "a", "c"]


def test_filter_contacts_counts_duplicates_outside_the_filter():
    shown = card("a", "Bob", "Testerson", emails=["bob@example.test"], groups=["Professional"])
    hidden = card("b", "Robert", "Testerson", emails=["bob@example.test"], groups=["Personal"])
    rows = store.filter_contacts([shown, hidden], group="Professional")
    assert len(rows) == 1
    assert rows[0]["_dup_ids"] == ["a", "b"]
    assert rows[0]["groups"] == ["Professional"]


def test_marking_one_duplicate_deleted_marks_them_all_and_can_be_undone():
    bob = card("a", "Bob", "Testerson", emails=["bob@example.test"], groups=["Professional", "Friends"])
    robert = card("b", "Robert", "Testerson", emails=["bob@example.test"], groups=["Personal"])
    other = card("c", "Casey", "Stone", groups=["Personal"])
    data = {"contacts": [bob, robert, other]}

    store.sync_is_deleted_for_duplicates(data, bob, True)
    assert bob["groups"] == ["Friends", "Professional", "Is Deleted"]
    assert robert["groups"] == ["Personal", "Is Deleted"]
    assert other["groups"] == ["Personal"]

    store.sync_is_deleted_for_duplicates(data, robert, False)
    assert bob["groups"] == ["Friends", "Professional"]
    assert robert["groups"] == ["Personal"]


# --- list and form helpers ------------------------------------------------------


def test_paginate_clamps_page_and_page_size():
    items = list(range(250))
    assert store.paginate(items, 2, 10) == (list(range(10, 20)), 250)
    assert store.paginate(items, 0, 10) == (list(range(10)), 250)
    assert store.paginate(items, 1, 0) == ([0], 250)
    page, total = store.paginate(items, 1, 500)
    assert len(page) == 100 and total == 250
    assert store.paginate(items, 99, 10) == ([], 250)


def test_new_contact_record_is_blank_manual_and_unique():
    first = store.new_contact_record()
    second = store.new_contact_record()
    assert first["id"].endswith(":manual")
    assert first["id"] != second["id"]
    assert first["source"] == "manual"
    assert first["emails"] == [] and first["groups"] == []


def test_apply_contact_form_trims_fields_and_defaults_to_personal():
    contact = store.new_contact_record()
    contact["groups"] = ["Friends"]
    store.apply_contact_form(
        contact,
        first_name="  Avery ",
        last_name=" Quill ",
        organization=" Acme Widgets ",
        linkedin=" https://linkedin.com/in/avery-quill ",
        notes="  note  ",
        emails=[{"label": "Work", "value": "avery@example.test"}],
        phones=[{"label": "Mobile", "value": "555-010-0101"}],
        urls=[{"label": "Home", "value": "https://example.test"}],
        groups=[],
    )
    assert contact["first_name"] == "Avery"
    assert contact["last_name"] == "Quill"
    assert contact["organization"] == "Acme Widgets"
    assert contact["notes"] == "note"
    assert contact["emails"] == [{"label": "Work", "value": "avery@example.test"}]
    assert contact["phones"] == [{"label": "Mobile", "value": "555-010-0101"}]
    assert contact["groups"] == ["Friends", "Personal"]
    assert contact["linkedin"] == "https://linkedin.com/in/avery-quill"
    assert contact["urls"] == [
        {"label": "LinkedIn", "value": "https://linkedin.com/in/avery-quill"},
        {"label": "Home", "value": "https://example.test"},
    ]


def test_apply_contact_form_keeps_a_chosen_hub():
    contact = store.new_contact_record()
    store.apply_contact_form(
        contact,
        first_name="Avery",
        last_name="Quill",
        organization="",
        linkedin="https://linkedin.com/in/",
        notes="",
        emails=[],
        phones=[],
        urls=[],
        groups=["Professional", "Is Deleted"],
    )
    assert contact["groups"] == ["Professional", "Is Deleted"]
    assert contact["linkedin"] == ""
    assert contact["urls"] == []
