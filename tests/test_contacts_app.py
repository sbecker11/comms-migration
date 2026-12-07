"""contacts_app/main.py: the contacts editor, driven through FastAPI's test client.

The app reads and writes a made-up Contacts.yaml under pytest's tmp_path.
`load` and `update_store` bind the real path as a default argument, so the
fixture replaces the two names the app imported rather than a path constant.
"""

from __future__ import annotations

import html
import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from contacts import store
from contacts_app import main


def card(cid, first="", last="", org="", emails=(), phones=(), groups=(), urls=()):
    return {
        "id": cid,
        "first_name": first,
        "last_name": last,
        "organization": org,
        "emails": [{"label": "Work", "value": e} for e in emails],
        "phones": [{"label": "Mobile", "value": p} for p in phones],
        "urls": list(urls),
        "groups": list(groups),
        "notes": "",
    }


SEED = [
    card("a1:ABPerson", "Avery", "Quill", org="Acme Widgets", emails=["avery@example.test"],
         phones=["555-010-0101"], groups=["Professional"]),
    card("b2:ABPerson", "Blake", "Rowan", emails=["blake@example.test"], groups=["Personal"]),
    card("c3:ABPerson", "Casey", "Stone", groups=["Personal", "Is Deleted"]),
]


@pytest.fixture
def contacts_path(tmp_path: Path, monkeypatch) -> Path:
    path = tmp_path / "Contacts.yaml"
    data = store.empty_document()
    data["contacts"] = [dict(c) for c in SEED]
    store.save(data, path)
    monkeypatch.setattr(main, "load", lambda: store.load(path))
    monkeypatch.setattr(main, "update_store", lambda mutator: store.update_store(mutator, path))
    return path


@pytest.fixture
def client(contacts_path: Path) -> TestClient:
    return TestClient(main.app, follow_redirects=False)


def saved(path: Path) -> dict[str, dict]:
    return {c["id"]: c for c in store.load(path)["contacts"]}


def replace_contacts(path: Path, contacts: list[dict]) -> None:
    data = store.empty_document()
    data["contacts"] = contacts
    store.save(data, path)


def back_link(page: str) -> tuple[dict[str, list[str]], str]:
    """The detail page's "Back to list" link, as (query parameters, row anchor)."""
    href = re.search(r'class="detail-nav-link" href="([^"]*)"', page).group(1)
    parts = urlsplit(html.unescape(href))
    assert parts.path == "/"
    return parse_qs(parts.query), parts.fragment


# --- helpers ------------------------------------------------------------------


def test_display_name_falls_back_from_name_to_org_to_email_to_id():
    assert main._display_name(card("a", "Avery", "Quill", org="Acme Widgets")) == "Avery Quill"
    assert main._display_name(card("a", "", "Quill")) == "Quill"
    assert main._display_name(card("a", org="Acme Widgets", emails=["info@example.test"])) == "Acme Widgets"
    assert main._display_name(card("a", emails=["info@example.test"])) == "info@example.test"
    assert main._display_name({"id": "a", "emails": [{"label": "Work"}]}) == "a"
    assert main._display_name({"id": "a"}) == "a"
    assert main._display_name({}) == "Unknown"


def test_list_url_drops_empty_parameters():
    assert main._list_url() == "/"
    assert main._list_url(q="", group=None) == "/"
    assert main._list_url(q="acme widgets", page=2, group="") == "/?q=acme+widgets&page=2"


def test_list_return_url_points_back_at_the_contact_row():
    assert main._contact_dom_id("a1:ABPerson") == "contact-a1_ABPerson"
    assert main._list_return_url("", "") == "/"
    assert main._list_return_url("q=quill", "") == "/?q=quill"
    assert main._list_return_url("", "a1:ABPerson") == "/#contact-a1_ABPerson"
    assert main._list_return_url("q=quill&page=2", "a1:ABPerson") == "/?q=quill&page=2#contact-a1_ABPerson"


def test_parse_labeled_rows_trims_and_drops_fully_blank_rows():
    rows = main._parse_labeled_rows(
        ["Work ", "", " Home", "Extra"],
        [" avery@example.test ", "  ", "", "x@example.test"],
    )
    assert rows == [
        {"label": "Work", "value": "avery@example.test"},
        {"label": "Home", "value": ""},
        {"label": "Extra", "value": "x@example.test"},
    ]
    # A label with no matching value column is ignored, not an error.
    assert main._parse_labeled_rows(["Work", "Home"], ["a@example.test"]) == [
        {"label": "Work", "value": "a@example.test"}
    ]


# --- list ---------------------------------------------------------------------


def test_list_shows_active_contacts_and_hides_deleted(client: TestClient):
    response = client.get("/")
    assert response.status_code == 200
    page = response.text
    assert "2 contacts ·" in page
    assert ">Avery Quill</a>" in page
    assert ">Blake Rowan</a>" in page
    assert "Casey Stone" not in page
    assert 'id="contact-a1_ABPerson"' in page
    assert "avery@example.test" in page and "555-010-0101" in page
    assert "Page 1 of 1" in page


def test_list_can_include_deleted_contacts(client: TestClient):
    page = client.get("/", params={"include_deleted": "true"}).text
    assert "3 contacts ·" in page
    assert "Casey Stone" in page
    assert "row-deleted" in page


def test_list_search_and_group_filter(client: TestClient):
    page = client.get("/", params={"q": "acme"}).text
    assert "1 contact ·" in page
    assert "Avery Quill" in page and "Blake Rowan" not in page

    page = client.get("/", params={"group": "Personal"}).text
    assert "Blake Rowan" in page and "Avery Quill" not in page
    assert '<option value="Personal" selected>' in page


def test_list_with_no_match_says_so(client: TestClient):
    page = client.get("/", params={"q": "nobody-by-this-name"}).text
    assert "0 contacts ·" in page
    assert "No contacts match your filters." in page
    assert "<table" not in page


def test_list_pages_through_contacts(client: TestClient, contacts_path: Path):
    replace_contacts(
        contacts_path,
        [card(f"p{i:02d}", "Person", f"Number{i:02d}", emails=[f"p{i:02d}@example.test"]) for i in range(30)],
    )

    first = client.get("/", params={"per_page": 25}).text
    assert "30 contacts ·" in first
    assert "Page 1 of 2" in first
    assert "Person Number24" in first and "Person Number25" not in first
    assert "Next →" in first and "← Prev" not in first
    assert 'href="/?per_page=25&amp;page=2"' in first

    second = client.get("/", params={"per_page": 25, "page": 2}).text
    assert "Page 2 of 2" in second
    assert "Person Number25" in second and "Person Number24" not in second
    assert "← Prev" in second and "Next →" not in second


def test_list_rejects_an_out_of_range_page_size(client: TestClient):
    assert client.get("/", params={"per_page": 500}).status_code == 422
    assert client.get("/", params={"page": 0}).status_code == 422


def test_list_marks_a_row_that_stands_for_duplicate_cards(client: TestClient, contacts_path: Path):
    replace_contacts(
        contacts_path,
        [
            card("a", "Bob", "Testerson", emails=["bob@example.test"]),
            card("b", "Robert", "Testerson", emails=["bob@example.test"]),
        ],
    )
    page = client.get("/").text
    assert "1 contact ·" in page
    assert "2 macOS cards" in page


# --- detail -------------------------------------------------------------------


def test_new_contact_form_is_blank_and_posts_to_new(client: TestClient):
    response = client.get("/contacts/new")
    assert response.status_code == 200
    page = response.text
    assert "<h1>New Contact</h1>" in page
    assert 'action="/contacts/new"' in page
    assert f'name="linkedin" value="{store.LINKEDIN_PREFIX}"' in page
    assert 'href="/"' in page
    assert "data-autosave" not in page


def test_contact_detail_shows_the_contact(client: TestClient):
    response = client.get("/contacts/a1:ABPerson")
    assert response.status_code == 200
    page = response.text
    assert "<h1>Avery Quill</h1>" in page
    assert 'action="/contacts/a1:ABPerson"' in page
    assert 'name="first_name" value="Avery"' in page
    assert 'name="email_value" value="avery@example.test"' in page
    assert 'data-contact-dom-id="contact-a1_ABPerson"' in page
    # The way back lands on this contact's row, with no search carried along.
    query, anchor = back_link(page)
    assert anchor == "contact-a1_ABPerson"
    assert not {"q", "group", "include_deleted"} & set(query)
    assert "matches" not in page


def test_contact_detail_keeps_the_list_filters_for_the_way_back(client: TestClient):
    page = client.get(
        "/contacts/a1:ABPerson",
        params={"q": "quill", "page": 2, "per_page": 25, "include_deleted": "true"},
    ).text
    query, anchor = back_link(page)
    assert anchor == "contact-a1_ABPerson"
    assert query["q"] == ["quill"]
    assert query["page"] == ["2"]
    assert query["include_deleted"] == ["true"]
    # The same filters ride along in the form, so saving returns to them too.
    hidden = re.search(r'name="return_query" value="([^"]*)"', page).group(1)
    assert parse_qs(html.unescape(hidden)) == query


def test_contact_detail_drops_the_default_page_and_page_size_from_the_way_back(client: TestClient):
    # Not given at all, and given as the defaults: neither is carried.
    for params in ({}, {"page": 1, "per_page": 25}):
        page = client.get("/contacts/a1:ABPerson", params=params).text
        query, anchor = back_link(page)
        assert query == {}
        assert anchor == "contact-a1_ABPerson"
        assert 'name="return_query" value=""' in page

    # One default beside one real choice: only the real choice is carried.
    query, _ = back_link(client.get("/contacts/a1:ABPerson", params={"page": 1, "per_page": 50}).text)
    assert query == {"per_page": ["50"]}
    query, _ = back_link(client.get("/contacts/a1:ABPerson", params={"page": 3, "per_page": 25}).text)
    assert query == {"page": ["3"]}


def test_contact_detail_keeps_values_that_only_look_like_another_default(client: TestClient):
    # Page 25 and a page size of 1 are real choices, and so is a search for "25".
    page = client.get(
        "/contacts/a1:ABPerson",
        params={"q": "25", "group": "1", "page": 25, "per_page": 1},
    ).text
    query, _ = back_link(page)
    assert query == {"q": ["25"], "group": ["1"], "page": ["25"], "per_page": ["1"]}

    query, _ = back_link(client.get("/contacts/a1:ABPerson", params={"q": "false"}).text)
    assert query == {"q": ["false"]}


def test_contact_detail_says_how_many_duplicate_cards_match(client: TestClient, contacts_path: Path):
    replace_contacts(
        contacts_path,
        [card("a", org="Acme Widgets", phones=["555-010-0101"]), card("b", org="Acme Widgets")],
    )
    page = client.get("/contacts/a").text
    assert "matches 2 cards" in page


def test_contact_detail_unknown_id_is_404(client: TestClient):
    response = client.get("/contacts/does-not-exist")
    assert response.status_code == 404
    assert response.json() == {"detail": "Contact not found"}


# --- create and save -----------------------------------------------------------


def test_create_contact_saves_it_and_redirects_to_its_page(client: TestClient, contacts_path: Path):
    response = client.post(
        "/contacts/new",
        data={
            "first_name": " Devon ",
            "last_name": "Tran",
            "organization": "Apex Gadgets",
            "linkedin": "https://linkedin.com/in/devon-tran",
            "notes": " Met at a conference ",
            "email_label": ["Work", ""],
            "email_value": ["devon@example.test", ""],
            "phone_label": ["Mobile"],
            "phone_value": ["555-010-0104"],
            "url_label": ["Home", "Other"],
            "url_value": ["https://example.test", "https://www.linkedin.com/in/duplicate"],
            "return_query": "q=tran",
        },
    )
    assert response.status_code == 303
    location = response.headers["location"]
    assert location.startswith("/contacts/") and location.endswith(":manual?q=tran")

    new_id = location[len("/contacts/") : -len("?q=tran")]
    contact = saved(contacts_path)[new_id]
    assert contact["first_name"] == "Devon"
    assert contact["organization"] == "Apex Gadgets"
    assert contact["notes"] == "Met at a conference"
    assert contact["emails"] == [{"label": "Work", "value": "devon@example.test"}]
    assert contact["phones"] == [{"label": "Mobile", "value": "555-010-0104"}]
    # No hub was ticked, so the contact defaults to Personal.
    assert contact["groups"] == ["Personal"]
    # The LinkedIn field is the one LinkedIn link; a second one typed as a website is dropped.
    assert contact["urls"] == [
        {"label": "LinkedIn", "value": "https://linkedin.com/in/devon-tran"},
        {"label": "Home", "value": "https://example.test"},
    ]
    assert len(saved(contacts_path)) == len(SEED) + 1


def test_create_contact_without_filters_redirects_to_the_plain_page(client: TestClient, contacts_path: Path):
    response = client.post("/contacts/new", data={"first_name": "Emery", "groups": ["Professional"]})
    assert response.status_code == 303
    location = response.headers["location"]
    assert "?" not in location
    contact = saved(contacts_path)[location[len("/contacts/") :]]
    assert contact["groups"] == ["Professional"]
    assert contact["linkedin"] == ""


def test_save_contact_updates_the_stored_card(client: TestClient, contacts_path: Path):
    response = client.post(
        "/contacts/b2:ABPerson",
        data={
            "first_name": "Blake",
            "last_name": "Rowan-Vale",
            "organization": "Apex Gadgets",
            "email_label": ["Home"],
            "email_value": ["blake@new.test"],
            "groups": ["Professional"],
            "return_query": "page=2",
        },
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/contacts/b2:ABPerson?page=2"

    contacts = saved(contacts_path)
    assert contacts["b2:ABPerson"]["last_name"] == "Rowan-Vale"
    assert contacts["b2:ABPerson"]["emails"] == [{"label": "Home", "value": "blake@new.test"}]
    assert contacts["b2:ABPerson"]["groups"] == ["Professional"]
    # Other cards are untouched.
    assert contacts["a1:ABPerson"]["last_name"] == "Quill"


def test_save_contact_answers_json_for_autosave(client: TestClient, contacts_path: Path):
    response = client.post(
        "/contacts/a1:ABPerson",
        data={"first_name": "Avery", "last_name": "Quill", "notes": "autosaved"},
        headers={"accept": "application/json"},
    )
    assert response.status_code == 200
    assert response.json() == {"ok": True, "id": "a1:ABPerson"}
    assert saved(contacts_path)["a1:ABPerson"]["notes"] == "autosaved"


def test_save_contact_unknown_id_is_404_and_writes_nothing(client: TestClient, contacts_path: Path):
    before = contacts_path.read_text(encoding="utf-8")
    response = client.post("/contacts/does-not-exist", data={"first_name": "Nobody"})
    assert response.status_code == 404
    assert contacts_path.read_text(encoding="utf-8") == before


# --- groups from the list ---------------------------------------------------------


def test_save_groups_from_the_list_redirects_back_to_it(client: TestClient, contacts_path: Path):
    response = client.post(
        "/contacts/b2:ABPerson/groups",
        data={"groups": ["Professional"], "return_query": "q=rowan"},
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/?q=rowan"
    assert saved(contacts_path)["b2:ABPerson"]["groups"] == ["Professional"]

    response = client.post("/contacts/b2:ABPerson/groups", data={"groups": ["Personal"]})
    assert response.headers["location"] == "/"
    assert saved(contacts_path)["b2:ABPerson"]["groups"] == ["Personal"]


def test_deleting_from_the_list_marks_every_duplicate_card(client: TestClient, contacts_path: Path):
    replace_contacts(
        contacts_path,
        [
            card("a", "Bob", "Testerson", emails=["bob@example.test"], groups=["Professional"]),
            card("b", "Robert", "Testerson", emails=["bob@example.test"], groups=["Personal"]),
            card("c", "Casey", "Stone", groups=["Personal"]),
        ],
    )
    response = client.post(
        "/contacts/a/groups",
        data={"groups": ["Professional", "Is Deleted"]},
        headers={"accept": "application/json"},
    )
    assert response.status_code == 200
    assert response.json() == {"ok": True}

    contacts = saved(contacts_path)
    assert contacts["a"]["groups"] == ["Professional", "Is Deleted"]
    assert contacts["b"]["groups"] == ["Personal", "Is Deleted"]
    assert contacts["c"]["groups"] == ["Personal"]

    # Unticking it restores them all.
    client.post("/contacts/b/groups", data={"groups": ["Personal"]})
    contacts = saved(contacts_path)
    assert contacts["a"]["groups"] == ["Professional"]
    assert contacts["b"]["groups"] == ["Personal"]


def test_save_groups_unknown_id_is_404(client: TestClient, contacts_path: Path):
    before = contacts_path.read_text(encoding="utf-8")
    response = client.post("/contacts/does-not-exist/groups", data={"groups": ["Personal"]})
    assert response.status_code == 404
    assert contacts_path.read_text(encoding="utf-8") == before


def test_static_files_are_served(client: TestClient):
    response = client.get("/static/style.css")
    assert response.status_code == 200
    assert "text/css" in response.headers["content-type"]
