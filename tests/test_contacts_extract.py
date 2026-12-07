"""contacts/extract.py and contacts/profile_text.py: reading macOS Contacts.

osascript is never run: subprocess.run (or the helper built on it) is
replaced with a fake that returns made-up JSON.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from contacts import extract, profile_text, store


class FakeOsascript:
    """Stands in for subprocess.run; replies in order and records each script."""

    def __init__(self, *replies, returncode=0, stderr=""):
        self.replies = list(replies)
        self.returncode = returncode
        self.stderr = stderr
        self.calls: list[dict] = []

    def __call__(self, argv, **kwargs):
        self.calls.append({"argv": argv, **kwargs})
        stdout = self.replies.pop(0) if self.replies else ""
        return SimpleNamespace(returncode=self.returncode, stdout=stdout, stderr=self.stderr)


def person(cid, urls=()):
    return {
        "id": cid,
        "first_name": "Avery",
        "last_name": "Quill",
        "organization": "",
        "emails": [],
        "phones": [],
        "urls": list(urls),
        "linkedin": "",
        "groups": [],
        "notes": "",
        "source": "macos_contacts",
    }


# --- extract ----------------------------------------------------------------


def test_run_jxa_sends_the_script_to_osascript_and_trims_output(monkeypatch):
    fake = FakeOsascript("  42\n")
    monkeypatch.setattr(extract.subprocess, "run", fake)

    assert extract._run_jxa("the script") == "42"
    assert fake.calls[0]["argv"] == ["osascript", "-l", "JavaScript"]
    assert fake.calls[0]["input"] == "the script"


def test_run_jxa_failure_explains_the_contacts_permission(monkeypatch):
    monkeypatch.setattr(extract.subprocess, "run", FakeOsascript(returncode=1, stderr="  not authorized \n"))

    with pytest.raises(RuntimeError) as err:
        extract._run_jxa("the script")
    message = str(err.value)
    assert "Contacts extraction failed" in message
    assert "Privacy" in message
    assert message.endswith("not authorized")


def test_fetch_group_names_adds_the_standard_groups_once(monkeypatch):
    monkeypatch.setattr(extract.subprocess, "run", FakeOsascript(json.dumps(["Friends", "Personal"])))
    assert extract.fetch_group_names() == ["Friends", "Personal", "Professional", "Is Deleted"]


def test_fetch_group_names_with_no_output_is_just_the_standard_groups(monkeypatch):
    monkeypatch.setattr(extract.subprocess, "run", FakeOsascript(""))
    assert extract.fetch_group_names() == store.STANDARD_GROUPS


def test_fetch_contact_count(monkeypatch):
    monkeypatch.setattr(extract.subprocess, "run", FakeOsascript("137\n"))
    assert extract.fetch_contact_count() == 137


def test_fetch_contacts_batch_asks_for_the_slice_and_fills_linkedin(monkeypatch):
    linked = person("a", urls=[{"label": "LinkedIn", "value": "https://linkedin.com/in/avery-quill"}])
    fake = FakeOsascript(json.dumps([linked, person("b")]))
    monkeypatch.setattr(extract.subprocess, "run", fake)

    contacts = extract.fetch_contacts_batch(150, 75)

    assert ".slice(150, 225)" in fake.calls[0]["input"]
    assert [c["linkedin"] for c in contacts] == ["https://linkedin.com/in/avery-quill", ""]


def test_fetch_contacts_batch_with_no_output_is_empty(monkeypatch):
    monkeypatch.setattr(extract.subprocess, "run", FakeOsascript(""))
    assert extract.fetch_contacts_batch(0, 75) == []


def test_extract_all_contacts_reads_in_batches_and_reports_progress(monkeypatch, capsys):
    monkeypatch.setattr(extract, "fetch_contact_count", lambda: 5)
    monkeypatch.setattr(extract, "fetch_group_names", lambda: ["Friends", *store.STANDARD_GROUPS])
    requested: list[tuple[int, int]] = []

    def fake_batch(offset, limit):
        requested.append((offset, limit))
        return [person(f"c{i}") for i in range(offset, min(offset + limit, 5))]

    monkeypatch.setattr(extract, "fetch_contacts_batch", fake_batch)

    data = extract.extract_all_contacts(batch_size=2)

    assert requested == [(0, 2), (2, 2), (4, 2)]
    assert [c["id"] for c in data["contacts"]] == ["c0", "c1", "c2", "c3", "c4"]
    assert data["meta"]["contact_count"] == 5
    assert data["meta"]["groups"] == ["Friends", *store.STANDARD_GROUPS]
    assert data["meta"]["source"] == "macos_contacts"
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.splitlines() == [
        "Extracting 5 contacts from macOS Contacts…",
        "  2/5",
        "  4/5",
        "  5/5",
    ]


def test_extract_all_contacts_can_run_silently_with_no_contacts(monkeypatch, capsys):
    monkeypatch.setattr(extract, "fetch_contact_count", lambda: 0)
    monkeypatch.setattr(extract, "fetch_group_names", lambda: list(store.STANDARD_GROUPS))
    monkeypatch.setattr(extract, "fetch_contacts_batch", lambda *a: pytest.fail("no batch expected"))

    data = extract.extract_all_contacts(progress=False)

    assert data["contacts"] == []
    assert data["meta"]["contact_count"] == 0
    assert capsys.readouterr().err == ""


# --- profile_text -------------------------------------------------------------


def test_fetch_profile_fields_batch_asks_for_the_slice(monkeypatch):
    scripts: list[str] = []

    def fake_jxa(script):
        scripts.append(script)
        return json.dumps([{"id": "a", "note": "hello"}])

    monkeypatch.setattr(profile_text, "_run_jxa", fake_jxa)

    assert profile_text.fetch_profile_fields_batch(75, 75) == [{"id": "a", "note": "hello"}]
    assert ".slice(75, 150)" in scripts[0]
    assert "mapProfileFields" in scripts[0]


def test_fetch_profile_fields_batch_with_no_output_is_empty(monkeypatch):
    monkeypatch.setattr(profile_text, "_run_jxa", lambda script: "")
    assert profile_text.fetch_profile_fields_batch(0, 75) == []


def test_build_profile_notes_puts_the_note_first_then_labeled_fields():
    notes = profile_text.build_profile_notes(
        {
            "note": "  Met at a conference.  ",
            "nickname": "Ave",
            "job_title": "Engineer",
            "department": "  ",
            "addresses": [{"label": "Work", "value": "1 Example Way"}, {"label": "Home", "value": " "}],
            "related": [{"label": "", "value": "Blake Rowan"}],
            "social_profiles": [{"label": "Social", "value": "example — avery"}],
            "instant_messages": None,
        }
    )
    assert notes == (
        "Met at a conference.\n\n"
        "Nickname: Ave\n"
        "Job title: Engineer\n"
        "Work: 1 Example Way\n"
        "Blake Rowan\n"
        "Social: example — avery"
    )


def test_build_profile_notes_with_only_a_note_or_nothing():
    assert profile_text.build_profile_notes({"note": "Just a note"}) == "Just a note"
    assert profile_text.build_profile_notes({"job_title": "Engineer"}) == "Job title: Engineer"
    assert profile_text.build_profile_notes({}) == ""


def _contacts_file(tmp_path: Path) -> Path:
    path = tmp_path / "Contacts.yaml"
    data = store.empty_document()
    data["contacts"] = [
        {"id": "a", "first_name": "Avery", "notes": "old note"},
        {"id": "b", "first_name": "Blake", "notes": "Job title: Engineer"},
        {"id": "c", "first_name": "Casey"},
    ]
    store.save(data, path)
    return path


def _fake_profiles(monkeypatch, profiles):
    monkeypatch.setattr(profile_text, "fetch_contact_count", lambda: len(profiles))
    requested: list[tuple[int, int]] = []

    def fake_batch(offset, limit):
        requested.append((offset, limit))
        return profiles[offset : offset + limit]

    monkeypatch.setattr(profile_text, "fetch_profile_fields_batch", fake_batch)
    return requested


PROFILES = [
    {"id": "a", "note": "new note"},
    {"id": "b", "job_title": "Engineer"},
    {"id": "not-in-yaml", "note": "someone else"},
]


def test_sync_profile_notes_updates_changed_notes_only(tmp_path: Path, monkeypatch, capsys):
    path = _contacts_file(tmp_path)
    requested = _fake_profiles(monkeypatch, PROFILES)

    stats = profile_text.sync_profile_notes_to_yaml(path, batch_size=2)

    assert stats == {"updated": 1, "unchanged": 1, "missing_in_yaml": 1, "macos_total": 3}
    assert requested == [(0, 2), (2, 2)]
    notes = {c["id"]: c.get("notes") for c in store.load(path)["contacts"]}
    assert notes == {"a": "new note", "b": "Job title: Engineer", "c": None}
    assert capsys.readouterr().err.splitlines() == [
        "Reading profile text for 3 macOS contacts…",
        "  2/3",
        "  3/3",
    ]


def test_sync_profile_notes_dry_run_counts_but_does_not_write(tmp_path: Path, monkeypatch, capsys):
    path = _contacts_file(tmp_path)
    before = path.read_text(encoding="utf-8")
    _fake_profiles(monkeypatch, PROFILES)

    stats = profile_text.sync_profile_notes_to_yaml(path, dry_run=True, progress=False)

    assert stats["updated"] == 1
    assert path.read_text(encoding="utf-8") == before
    assert capsys.readouterr().err == ""


def test_sync_profile_notes_with_nothing_to_change_leaves_the_file_alone(tmp_path: Path, monkeypatch):
    path = _contacts_file(tmp_path)
    before = path.read_text(encoding="utf-8")
    _fake_profiles(monkeypatch, [{"id": "b", "job_title": "Engineer"}])

    stats = profile_text.sync_profile_notes_to_yaml(path, progress=False)

    assert stats == {"updated": 0, "unchanged": 1, "missing_in_yaml": 0, "macos_total": 1}
    assert path.read_text(encoding="utf-8") == before
