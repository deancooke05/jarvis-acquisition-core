from __future__ import annotations

import json
import shutil
import sqlite3
import tempfile
import zipfile
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from sqlalchemy.orm import Session

from ..config import Settings
from ..models import SystemEventRecord


class BackupError(RuntimeError):
    pass


def _sqlite_path(database_url: str) -> Path:
    if not database_url.startswith("sqlite:///"):
        raise BackupError(
            "Built-in file backup currently supports SQLite; use pg_dump for PostgreSQL"
        )
    return Path(database_url.removeprefix("sqlite:///")).expanduser().resolve()


def create_backup(settings: Settings, session: Session | None = None) -> Path:
    source_db = _sqlite_path(settings.database_url)
    if not source_db.exists():
        raise BackupError("Database file does not exist")
    settings.backup_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    archive = settings.backup_dir / f"jarvis-acquisition-backup-{timestamp}.zip"
    with tempfile.TemporaryDirectory(prefix="jarvis-acq-backup-") as temp_dir:
        temp_db = Path(temp_dir) / "acquisition.sqlite3"
        with sqlite3.connect(source_db) as source, sqlite3.connect(temp_db) as destination:
            source.backup(destination)
        manifest = {
            "format_version": "1.0.0",
            "created_at": datetime.now(UTC).isoformat(),
            "database_backend": "sqlite",
            "secrets_included": False,
            "contents": [
                "database/acquisition.sqlite3",
                "configuration/public-settings.json",
                "profiles/",
                "knowledge/",
            ],
        }
        safe_configuration = {
            **settings.public_status(),
            "ebay_marketplace_id": settings.ebay_marketplace_id,
            "ebay_cache_ttl_seconds": settings.ebay_cache_ttl_seconds,
            "listing_freshness_hours": settings.listing_freshness_hours,
            "alert_quiet_minutes": settings.alert_quiet_minutes,
            "notification_retry_minutes": settings.notification_retry_minutes,
            "max_image_bytes": settings.max_image_bytes,
            "secrets_included": False,
        }
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
            bundle.write(temp_db, "database/acquisition.sqlite3")
            bundle.writestr("manifest.json", json.dumps(manifest, indent=2))
            bundle.writestr(
                "configuration/public-settings.json",
                json.dumps(safe_configuration, indent=2),
            )
            for root_name, root in (
                ("profiles", settings.profile_dir),
                ("knowledge", settings.knowledge_dir),
            ):
                for path in root.glob("**/*"):
                    if (
                        path.is_file()
                        and not path.is_symlink()
                        and not path.name.startswith(".env")
                    ):
                        bundle.write(path, f"{root_name}/{path.relative_to(root).as_posix()}")
    if session:
        session.add(
            SystemEventRecord(
                event_type="BACKUP_COMPLETED",
                entity_type="backup",
                entity_id=archive.name,
                details={"path": str(archive), "secrets_included": False},
            )
        )
        session.flush()
    return archive


def restore_backup(settings: Settings, archive: Path, *, confirm: bool) -> None:
    if not confirm:
        raise BackupError("Restore requires explicit confirmation")
    archive = archive.expanduser().resolve()
    if not archive.is_file():
        raise BackupError("Backup archive does not exist")
    target_db = _sqlite_path(settings.database_url)
    with zipfile.ZipFile(archive) as bundle:
        names = bundle.namelist()
        for name in names:
            path = PurePosixPath(name)
            if path.is_absolute() or ".." in path.parts:
                raise BackupError("Unsafe path in backup archive")
            if any(part.startswith(".env") for part in path.parts):
                raise BackupError("Environment/secret files are not accepted in backup archives")
        manifest = json.loads(bundle.read("manifest.json"))
        if manifest.get("format_version") != "1.0.0":
            raise BackupError("Unsupported backup format")
        with tempfile.TemporaryDirectory(prefix="jarvis-acq-restore-") as temp_dir:
            staging = Path(temp_dir)
            bundle.extractall(staging)
            source_db = staging / "database" / "acquisition.sqlite3"
            if not source_db.exists():
                raise BackupError("Backup is missing its database")
            target_db.parent.mkdir(parents=True, exist_ok=True)
            with sqlite3.connect(source_db) as source, sqlite3.connect(target_db) as destination:
                source.backup(destination)
            for root_name, target in (
                ("profiles", settings.profile_dir),
                ("knowledge", settings.knowledge_dir),
            ):
                source_root = staging / root_name
                if source_root.exists():
                    target.mkdir(parents=True, exist_ok=True)
                    for source_path in source_root.rglob("*"):
                        if source_path.is_file():
                            destination_path = target / source_path.relative_to(source_root)
                            destination_path.parent.mkdir(parents=True, exist_ok=True)
                            shutil.copy2(source_path, destination_path)
