"""Fail-closed SQLite backup verification and hydration for Mumchimp Store.Api on Modal.

Never overwrites an existing valid `/data/store.db` (protects live orders and accounts).
Refuses any backup that fails byte-length, SHA-256, SQLite `pragma integrity_check`,
or non-empty `Packs` table verification.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class HydrationResult:
    action: str  # "kept_existing" | "hydrated"
    db_path: Path
    packs: int
    sha256: str
    bytes: int


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def inspect_sqlite_db(path: Path) -> tuple[str, int]:
    """Return (integrity_check_result, packs_count). Raises ValueError on corrupt DB."""
    if not path.exists() or path.stat().st_size == 0:
        raise ValueError(f"SQLite file missing or empty: {path}")
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    except sqlite3.Error as exc:
        raise ValueError(f"cannot open SQLite file {path}: {exc}") from exc
    try:
        integrity = str(conn.execute("pragma integrity_check").fetchone()[0])
        if integrity != "ok":
            raise ValueError(f"integrity_check failed: {integrity!r}")
        row = conn.execute(
            "select name from sqlite_master where type='table' and name='Packs'"
        ).fetchone()
        if row is None:
            raise ValueError("missing required Packs table")
        packs = int(conn.execute("select count(*) from [Packs]").fetchone()[0])
        return integrity, packs
    except sqlite3.Error as exc:
        raise ValueError(f"SQLite verification error on {path}: {exc}") from exc
    finally:
        conn.close()


def verify_backup_against_receipt(backup_db: Path, receipt_path: Path) -> tuple[int, str, int]:
    """Verify backup SQLite bytes against the OCI backup receipt.

    Returns (packs, sha256, byte_size). Raises ValueError on any mismatch or corruption.
    """
    if not receipt_path.exists():
        raise ValueError(f"backup receipt missing: {receipt_path}")
    try:
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise ValueError(f"backup receipt is not valid JSON: {exc}") from exc

    if not backup_db.exists():
        raise ValueError(f"backup SQLite file missing: {backup_db}")

    got_bytes = backup_db.stat().st_size
    exp_bytes = int(receipt.get("bytes", -1))
    if exp_bytes <= 0 or got_bytes != exp_bytes:
        raise ValueError(f"byte size mismatch: got {got_bytes}, receipt says {exp_bytes}")

    got_sha = sha256_file(backup_db)
    exp_sha = str(receipt.get("sha256", "")).strip().lower()
    if not exp_sha or got_sha != exp_sha:
        raise ValueError(f"sha256 mismatch: got {got_sha}, receipt says {exp_sha}")

    integrity, packs = inspect_sqlite_db(backup_db)
    if integrity != "ok":
        raise ValueError(f"integrity_check answered {integrity!r}")
    if packs <= 0:
        raise ValueError("refusing empty catalogue backup (packs == 0)")

    exp_packs = int(receipt.get("packs", -1))
    if exp_packs >= 0 and packs != exp_packs:
        raise ValueError(f"pack count mismatch: got {packs}, receipt says {exp_packs}")

    return packs, got_sha, got_bytes


def hydrate_store_db(
    target_db: Path,
    backup_db: Path,
    receipt_path: Path,
) -> HydrationResult:
    """Atomically install verified backup_db to target_db only if target_db does not exist."""
    if target_db.exists() and target_db.stat().st_size > 0:
        _, packs = inspect_sqlite_db(target_db)
        return HydrationResult(
            action="kept_existing",
            db_path=target_db,
            packs=packs,
            sha256=sha256_file(target_db),
            bytes=target_db.stat().st_size,
        )

    packs, digest, size = verify_backup_against_receipt(backup_db, receipt_path)
    target_db.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target_db.with_suffix(".db.staging")
    shutil.copy2(backup_db, tmp_path)
    with tmp_path.open("rb") as fh:
        os.fsync(fh.fileno())
    os.replace(tmp_path, target_db)
    return HydrationResult(
        action="hydrated",
        db_path=target_db,
        packs=packs,
        sha256=digest,
        bytes=size,
    )
