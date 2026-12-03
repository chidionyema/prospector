"""Unit tests and fail-closed falsifiers for Mumchimp Modal cloud deployment."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from hydrate import hydrate_store_db, sha256_file, verify_backup_against_receipt
from modal_app import (
    API_MAX_CONTAINERS,
    API_PORT,
    WEB_PORT,
    build_api_env,
    build_web_build_args,
)


def _make_store_db(path: Path, pack_count: int) -> dict[str, object]:
    conn = sqlite3.connect(path)
    conn.execute("create table Packs (Id integer primary key, Slug text not null)")
    for i in range(pack_count):
        conn.execute("insert into Packs (Slug) values (?)", (f"pack-{i}",))
    conn.commit()
    conn.close()
    return {
        "stamp": "20261203T031700Z",
        "object": "shop/store-20261203T031700Z.db",
        "integrity": "ok",
        "bytes": path.stat().st_size,
        "packs": pack_count,
        "sha256": sha256_file(path),
    }


def test_single_writer_sqlite_invariant_and_ports() -> None:
    assert API_MAX_CONTAINERS == 1
    assert API_PORT == 8080
    assert WEB_PORT == 3000
    env = build_api_env()
    assert env["ASPNETCORE_ENVIRONMENT"] == "Production"
    assert env["ConnectionStrings__DefaultConnection"] == "Data Source=/data/store.db"
    assert "https://mumchimp.com" in env["STORE_ALLOWED_ORIGIN"]
    assert "https://www.mumchimp.com" in env["STORE_ALLOWED_ORIGIN"]
    assert env["STORE_PUBLIC_URL"] == "https://api.mumchimp.com"


def test_build_web_args_rejects_non_https_urls() -> None:
    args = build_web_build_args({})
    assert args["NEXT_PUBLIC_API_URL"] == "https://api.mumchimp.com"
    assert args["NEXT_PUBLIC_SITE_URL"] == "https://mumchimp.com"
    with pytest.raises(ValueError, match="NEXT_PUBLIC_API_URL"):
        build_web_build_args({"NEXT_PUBLIC_API_URL": "http://localhost:8080"})
    with pytest.raises(ValueError, match="NEXT_PUBLIC_SITE_URL"):
        build_web_build_args({"NEXT_PUBLIC_SITE_URL": "http://mumchimp.com"})


def test_hydrate_installs_verified_backup_and_preserves_existing(tmp_path: Path) -> None:
    backup_db = tmp_path / "backup.db"
    receipt = tmp_path / "latest.json"
    receipt.write_text(json.dumps(_make_store_db(backup_db, 5)), encoding="utf-8")

    target_db = tmp_path / "vol" / "store.db"
    first = hydrate_store_db(target_db, backup_db, receipt)
    assert first.action == "hydrated"
    assert first.packs == 5
    assert target_db.exists()

    # Mutate live DB with a new pack; re-hydration MUST NOT overwrite live data.
    conn = sqlite3.connect(target_db)
    conn.execute("insert into Packs (Slug) values ('live-new-pack')")
    conn.commit()
    conn.close()

    second = hydrate_store_db(target_db, backup_db, receipt)
    assert second.action == "kept_existing"
    assert second.packs == 6


def test_falsifier_rejects_sha256_mismatch_empty_catalogue_and_corruption(tmp_path: Path) -> None:
    # 1. Tampered sha256 fails closed
    backup_db = tmp_path / "good.db"
    receipt_data = _make_store_db(backup_db, 3)
    bad_sha_receipt = tmp_path / "bad-sha.json"
    bad_sha_receipt.write_text(
        json.dumps({**receipt_data, "sha256": "0" * 64}), encoding="utf-8"
    )
    with pytest.raises(ValueError, match="sha256 mismatch"):
        verify_backup_against_receipt(backup_db, bad_sha_receipt)

    # 2. Empty catalogue fails closed
    empty_db = tmp_path / "empty.db"
    empty_receipt = tmp_path / "empty.json"
    empty_receipt.write_text(json.dumps(_make_store_db(empty_db, 0)), encoding="utf-8")
    with pytest.raises(ValueError, match="empty catalogue"):
        verify_backup_against_receipt(empty_db, empty_receipt)

    # 3. Corrupt non-SQLite bytes fail closed
    corrupt_db = tmp_path / "corrupt.db"
    corrupt_db.write_bytes(b"not a sqlite database at all")
    corrupt_receipt = tmp_path / "corrupt.json"
    corrupt_receipt.write_text(
        json.dumps(
            {
                "bytes": corrupt_db.stat().st_size,
                "sha256": sha256_file(corrupt_db),
                "packs": 1,
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="SQLite"):
        verify_backup_against_receipt(corrupt_db, corrupt_receipt)
