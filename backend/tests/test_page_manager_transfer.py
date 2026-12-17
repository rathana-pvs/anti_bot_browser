"""Page export and import: one CSV, one row per Page and admin, read back without losing anything."""
import csv
import io
import json

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.modules.page_manager import library, transfer
from backend.modules.page_manager.router import router
from backend.tests.test_page_manager import env, config  # noqa: F401  (the shared fixture)

PAGE = "100090000000001"
OTHER = "100090000000002"
UID1, UID2, UID3 = "61500000000001", "61500000000002", "61500000000003"


def _client():
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


def _seed(env):
    library.create_page(PAGE, "Daily Breeze", category="News", tags=["news", "km"], notes="main page")
    library.add_admin(PAGE, UID1)
    library.import_admin(PAGE, UID2, first_seen=1760000000.0, removed_at=1761000000.0)  # an old, removed admin
    library.record_seen(PAGE, followers=9, seen_at="2026-12-01T00:00:00+00:00")
    library.record_seen(PAGE, followers=12, seen_at="2026-12-10T00:00:00+00:00")
    env["account"]("acct1", "Sok", UID1, page_id=PAGE, phone=True, proxy="px1")
    env["backups"][UID1] = {"count": 2, "latest": 1765000000.0, "sources": ["phone_manager"]}
    library.create_page(OTHER, "Other Page")


def _rows(text):
    return list(csv.DictReader(io.StringIO(text.lstrip("﻿"))))


def _export(tmp_path, **body):
    result = _client().post("/api/page-manager/pages/export", json={"folder": str(tmp_path), **body}).json()
    with open(result["path"], encoding="utf-8-sig") as handle:
        return result, handle.read()


def test_the_export_has_a_row_per_page_and_admin_with_uids_and_where_each_is(env, tmp_path):
    _seed(env)
    result, text = _export(tmp_path)
    assert result["pages"] == 2 and result["admins"] == 2
    rows = _rows(text)
    assert list(rows[0])[:3] == ["Page ID", "Page name", "Admin UID"]
    by_uid = {row["Admin UID"]: row for row in rows}
    # IDs are kept as text so a spreadsheet keeps every digit.
    assert set(by_uid) == {f'="{UID1}"', f'="{UID2}"', ""}
    row = by_uid[f'="{UID1}"']
    assert row["Page ID"] == f'="{PAGE}"' and row["Page name"] == "Daily Breeze"
    assert row["Account"] == "Sok" and row["Account ID"] == "acct1" and row["Account working Page"] == f'="{PAGE}"'
    assert "Pixel 7" in row["Device"] and row["Phone"] == "PHONE1" and row["Proxy"] == "1.2.3.4"
    assert row["Backups"] == "2" and row["Category"] == "News" and row["Tags"] == "news; km"
    assert by_uid[f'="{UID2}"']["Admin state"] == "removed"
    page_rows = [r for r in rows if r["Page ID"] == f'="{PAGE}"']
    assert sum(bool(r["Follower history"]) for r in page_rows) == 1
    assert by_uid[""]["Page name"] == "Other Page"  # a Page without admins still has its row


def test_only_the_chosen_pages_are_exported_and_nothing_is_overwritten(env, tmp_path):
    _seed(env)
    first, text = _export(tmp_path, page_ids=[OTHER])
    second, _ = _export(tmp_path, page_ids=[OTHER])
    assert first["path"] != second["path"] and first["pages"] == 1
    assert [row["Page name"] for row in _rows(text)] == ["Other Page"]
    assert _client().post("/api/page-manager/pages/export", json={"folder": "relative/dir"}).status_code == 400


def test_importing_an_export_into_an_empty_library_brings_everything_back(env, tmp_path):
    _seed(env)
    _, text = _export(tmp_path)
    for page_id in (PAGE, OTHER):
        library.delete_page(page_id)
    path = env["profiles"] / "acct1" / "config.json"
    cfg = json.loads(path.read_text())
    cfg["account"].pop("page_id")
    path.write_text(json.dumps(cfg))

    result = _client().post("/api/page-manager/pages/import", json={"csv": text}).json()
    assert result["created"] == 2 and result["skipped"] == []
    assert result["admins_added"] == 2 and result["followers_added"] == 2 and result["accounts_linked"] == 1
    page = library.get_page(PAGE)
    assert page["name"] == "Daily Breeze" and page["category"] == "News" and page["tags"] == ["news", "km"]
    assert page["notes"] == "main page" and page["followers"] == 12
    admins = {row["uid"]: row for row in next(p for p in library.pages() if p["page_id"] == PAGE)["admin_rows"]}
    assert admins[UID1]["removed_at"] is None and admins[UID2]["removed_at"] == 1761000000.0
    assert admins[UID2]["first_seen"] == 1760000000.0
    assert config(env, "acct1")["account"]["page_id"] == PAGE
    # The same file again changes nothing.
    assert transfer.import_csv(text)["unchanged"] == 2


def test_import_fills_but_never_removes_or_blanks(env, tmp_path):
    _seed(env)
    _, text = _export(tmp_path, page_ids=[PAGE])
    rows = _rows(text)
    for row in rows:
        row["Notes"], row["Category"] = "", "Media"
    rows = [rows[0] | {"Admin UID": UID3, "Account ID": "", "Account working Page": ""}]  # plain digits read too
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=transfer.CSV_COLUMNS)
    writer.writeheader()
    writer.writerows(rows)
    result = transfer.import_csv(out.getvalue())
    assert result["updated"] == 1 and result["admins_added"] == 1
    page = library.get_page(PAGE)
    assert page["notes"] == "main page" and page["category"] == "Media"
    admins = next(p for p in library.pages() if p["page_id"] == PAGE)["admin_rows"]
    assert {row["uid"] for row in admins} == {UID1, UID2, UID3}


def test_a_bad_page_is_skipped_with_its_line_and_a_wrong_file_refused(env):
    text = ("Page ID,Page name,Admin UID\n"
            "nope,Bad,\n"
            f"{PAGE},Good,{UID1}\n"
            f"{OTHER},Shortened,6.15E+13\n")
    result = transfer.import_csv(text)
    assert result["created"] == 1
    assert [(item["line"], item["name"]) for item in result["skipped"]] == [(2, "Bad"), (4, "Shortened")]
    assert "spreadsheet" in result["skipped"][1]["error"]
    response = _client().post("/api/page-manager/pages/import", json={"csv": "Name,Other\nx,y\n"})
    assert response.status_code == 400 and "Page ID" in response.json()["detail"]


def test_a_page_without_a_link_is_exported_and_imported_with_its_local_id(env, tmp_path):
    local = library.create_page("", "Heritage Daily")["page_id"]
    library.add_admin(local, UID1)
    _, text = _export(tmp_path)
    row = _rows(text)[0]
    assert (row["Page ID"], row["Page link"]) == (local, "")
    library.delete_page(local)
    result = transfer.import_csv(text)
    assert result["created"] == 1 and result["skipped"] == []
    assert [r["uid"] for r in next(p for p in library.pages() if p["page_id"] == local)["admin_rows"]] == [UID1]
