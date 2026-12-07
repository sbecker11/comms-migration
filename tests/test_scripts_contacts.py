"""The contacts command-line scripts, run through main() with made-up files.

Each test passes explicit paths under tmp_path, so the real
contacts/Contacts.yaml and rules/senders.yaml are never read or written.
macOS Contacts is never queried: the extraction functions are replaced.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
import yaml

from contacts import profile_text, store
from scripts import (
    default_contacts_personal,
    export_senders_cli,
    init_contacts,
    sync_mac_profile_notes,
)


def run(module, monkeypatch, *args) -> int:
    monkeypatch.setattr(sys, "argv", [f"{module.__name__}.py", *map(str, args)])
    return module.main()


def write_contacts(path: Path, contacts: list[dict], groups: list[str] | None = None) -> None:
    data = store.empty_document()
    data["contacts"] = contacts
    if groups:
        data["meta"]["groups"] = groups
    store.save(data, path)


def extracted(*contacts: dict) -> dict:
    return {
        "meta": {"version": 1, "updated_at": "", "groups": list(store.STANDARD_GROUPS)},
        "contacts": list(contacts),
    }


# --- init_contacts ------------------------------------------------------------


def test_init_contacts_writes_what_macos_returned(tmp_path: Path, monkeypatch, capsys):
    output = tmp_path / "Contacts.yaml"
    monkeypatch.setattr(
        init_contacts,
        "extract_all_contacts",
        lambda progress=True: extracted({"id": "a", "first_name": "Avery"}, {"id": "b", "first_name": "Blake"}),
    )

    assert run(init_contacts, monkeypatch, "-o", output) == 0

    assert [c["id"] for c in store.load(output)["contacts"]] == ["a", "b"]
    assert capsys.readouterr().out == f"Wrote 2 contacts to {output}\n"


def test_init_contacts_refuses_to_overwrite_without_a_flag(tmp_path: Path, monkeypatch, capsys):
    output = tmp_path / "Contacts.yaml"
    write_contacts(output, [{"id": "keep", "first_name": "Casey"}])
    before = output.read_text(encoding="utf-8")
    monkeypatch.setattr(init_contacts, "extract_all_contacts", lambda progress=True: pytest.fail("must not extract"))

    assert run(init_contacts, monkeypatch, "-o", output) == 1

    assert output.read_text(encoding="utf-8") == before
    assert "already exists. Use --force to overwrite or --merge to update." in capsys.readouterr().err


def test_init_contacts_force_replaces_the_file(tmp_path: Path, monkeypatch):
    output = tmp_path / "Contacts.yaml"
    write_contacts(output, [{"id": "old", "groups": ["Professional"]}])
    monkeypatch.setattr(init_contacts, "extract_all_contacts", lambda progress=True: extracted({"id": "new"}))

    assert run(init_contacts, monkeypatch, "-o", output, "--force") == 0

    assert [c["id"] for c in store.load(output)["contacts"]] == ["new"]


def test_init_contacts_merge_keeps_edited_groups_and_custom_group_names(tmp_path: Path, monkeypatch):
    output = tmp_path / "Contacts.yaml"
    write_contacts(
        output,
        [
            {"id": "a", "groups": ["Professional"]},
            {"id": "b", "groups": []},
            {"id": "gone", "groups": ["Personal"]},
        ],
        groups=[*store.STANDARD_GROUPS, "Book Club"],
    )
    monkeypatch.setattr(
        init_contacts,
        "extract_all_contacts",
        lambda progress=True: extracted(
            {"id": "a", "groups": ["Friends"]},
            {"id": "b", "groups": ["Friends"]},
            {"id": "c", "groups": []},
        ),
    )

    assert run(init_contacts, monkeypatch, "-o", output, "--merge") == 0

    merged = store.load(output)
    groups = {c["id"]: c["groups"] for c in merged["contacts"]}
    # "a" was edited here, so its groups win; "b" had none, so macOS's are used;
    # "gone" is no longer in macOS Contacts and is dropped.
    assert groups == {"a": ["Professional"], "b": ["Friends"], "c": []}
    assert merged["meta"]["groups"] == [*store.STANDARD_GROUPS, "Book Club"]


def test_init_contacts_merge_with_no_existing_file_just_writes(tmp_path: Path, monkeypatch):
    output = tmp_path / "Contacts.yaml"
    monkeypatch.setattr(init_contacts, "extract_all_contacts", lambda progress=True: extracted({"id": "a"}))

    assert run(init_contacts, monkeypatch, "-o", output, "--merge") == 0
    assert [c["id"] for c in store.load(output)["contacts"]] == ["a"]


# --- default_contacts_personal --------------------------------------------------


def test_default_contacts_personal_assigns_unassigned_contacts(tmp_path: Path, monkeypatch, capsys):
    path = tmp_path / "Contacts.yaml"
    write_contacts(
        path,
        [
            {"id": "a", "groups": []},
            {"id": "b", "groups": ["Professional"]},
            {"id": "c", "groups": ["Is Deleted"]},
        ],
    )

    assert run(default_contacts_personal, monkeypatch, "-i", path) == 0

    groups = {c["id"]: c["groups"] for c in store.load(path)["contacts"]}
    assert groups == {"a": ["Personal"], "b": ["Professional"], "c": ["Is Deleted"]}
    assert capsys.readouterr().out == "Assigned Personal to 1 contact(s).\n"


def test_default_contacts_personal_can_include_deleted(tmp_path: Path, monkeypatch, capsys):
    path = tmp_path / "Contacts.yaml"
    write_contacts(path, [{"id": "a", "groups": []}, {"id": "c", "groups": ["Is Deleted"]}])

    assert run(default_contacts_personal, monkeypatch, "--input", path, "--include-deleted") == 0
    assert capsys.readouterr().out == "Assigned Personal to 2 contact(s).\n"
    # The deleted contact gains Personal and stays deleted.
    groups = {c["id"]: c["groups"] for c in store.load(path)["contacts"]}
    assert groups == {"a": ["Personal"], "c": ["Personal", "Is Deleted"]}


def test_default_contacts_personal_missing_file(tmp_path: Path, monkeypatch, capsys):
    missing = tmp_path / "missing.yaml"

    assert run(default_contacts_personal, monkeypatch, "-i", missing) == 1

    assert capsys.readouterr().err == f"File not found: {missing}\n"
    assert not missing.exists()


# --- export_senders_cli ---------------------------------------------------------


def _contacts_for_export(path: Path) -> None:
    write_contacts(
        path,
        [
            {
                "id": "a",
                "first_name": "Avery",
                "last_name": "Quill",
                "emails": [{"label": "Work", "value": "avery@acme-widgets.test"}],
                "phones": [{"label": "Mobile", "value": "(555) 010-0101"}],
                "groups": ["Professional"],
            },
            {
                "id": "b",
                "first_name": "Blake",
                "last_name": "Rowan",
                "emails": [{"label": "Home", "value": "made-up-fixture-address@gmail.com"}],
                "groups": ["Personal"],
            },
        ],
    )


def test_export_senders_cli_writes_the_file_and_prints_a_summary(tmp_path: Path, monkeypatch, capsys):
    contacts_path = tmp_path / "Contacts.yaml"
    output = tmp_path / "senders.yaml"
    _contacts_for_export(contacts_path)
    output.write_text("overrides:\n  - email: keep@example.test\n", encoding="utf-8")

    assert run(export_senders_cli, monkeypatch, "-i", contacts_path, "-o", output) == 0

    written = yaml.safe_load(output.read_text(encoding="utf-8"))
    assert written["professional"]["emails"] == ["avery@acme-widgets.test"]
    assert written["personal"]["emails"] == ["made-up-fixture-address@gmail.com"]
    assert written["overrides"] == [{"email": "keep@example.test"}]
    out = capsys.readouterr().out.splitlines()
    assert out[0] == f"Wrote {output}"
    assert out[1] == (
        "  2 contact rows → 1 pro / 1 personal emails, 1 pro / 0 personal phones, 2 pro / 0 personal domains"
    )


def test_export_senders_cli_can_drop_existing_overrides(tmp_path: Path, monkeypatch):
    contacts_path = tmp_path / "Contacts.yaml"
    output = tmp_path / "senders.yaml"
    _contacts_for_export(contacts_path)
    output.write_text("overrides:\n  - email: drop@example.test\n", encoding="utf-8")

    assert run(export_senders_cli, monkeypatch, "-i", contacts_path, "-o", output, "--no-preserve-overrides") == 0
    assert yaml.safe_load(output.read_text(encoding="utf-8"))["overrides"] == []


def test_export_senders_cli_missing_contacts_file(tmp_path: Path, monkeypatch, capsys):
    missing = tmp_path / "missing.yaml"
    output = tmp_path / "senders.yaml"

    assert run(export_senders_cli, monkeypatch, "-i", missing, "-o", output) == 1

    assert capsys.readouterr().err == f"File not found: {missing}\n"
    assert not output.exists()


# --- sync_mac_profile_notes -----------------------------------------------------


def _fake_macos_profiles(monkeypatch, profiles: list[dict]) -> list[tuple[int, int]]:
    requested: list[tuple[int, int]] = []

    def fake_batch(offset, limit):
        requested.append((offset, limit))
        return profiles[offset : offset + limit]

    monkeypatch.setattr(profile_text, "fetch_contact_count", lambda: len(profiles))
    monkeypatch.setattr(profile_text, "fetch_profile_fields_batch", fake_batch)
    return requested


PROFILES = [
    {"id": "a", "note": "new note"},
    {"id": "b", "job_title": "Engineer"},
    {"id": "macos-only", "note": "not in the file"},
]


def _contacts_for_sync(path: Path) -> None:
    write_contacts(path, [{"id": "a", "notes": "old note"}, {"id": "b", "notes": "Job title: Engineer"}])


def test_sync_mac_profile_notes_updates_the_file(tmp_path: Path, monkeypatch, capsys):
    path = tmp_path / "Contacts.yaml"
    _contacts_for_sync(path)
    requested = _fake_macos_profiles(monkeypatch, PROFILES)

    assert run(sync_mac_profile_notes, monkeypatch, "-i", path, "--batch-size", 2) == 0

    assert requested == [(0, 2), (2, 2)]
    assert {c["id"]: c["notes"] for c in store.load(path)["contacts"]} == {
        "a": "new note",
        "b": "Job title: Engineer",
    }
    assert capsys.readouterr().out == "Updated 1 contact(s); 1 unchanged; 1 macOS-only (not in YAML).\n"


def test_sync_mac_profile_notes_dry_run_reports_without_writing(tmp_path: Path, monkeypatch, capsys):
    path = tmp_path / "Contacts.yaml"
    _contacts_for_sync(path)
    before = path.read_text(encoding="utf-8")
    requested = _fake_macos_profiles(monkeypatch, PROFILES)

    assert run(sync_mac_profile_notes, monkeypatch, "-i", path, "--dry-run") == 0

    assert requested == [(0, 75)]
    assert path.read_text(encoding="utf-8") == before
    assert capsys.readouterr().out == "Would update 1 contact(s); 1 unchanged; 1 macOS-only (not in YAML).\n"


def test_sync_mac_profile_notes_missing_file(tmp_path: Path, monkeypatch, capsys):
    missing = tmp_path / "missing.yaml"
    monkeypatch.setattr(profile_text, "fetch_contact_count", lambda: pytest.fail("must not query macOS"))

    assert run(sync_mac_profile_notes, monkeypatch, "-i", missing) == 1
    assert capsys.readouterr().err == f"File not found: {missing}\n"
