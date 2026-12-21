"""Account configuration in the active storage generation."""

import json
from pathlib import Path
from backend.db.runtime import database_for
from backend.stores import sql_accounts


def config_path(profile_dir: Path) -> Path:
    return profile_dir / "config.json"


def exists(profile_dir: Path) -> bool:
    if database := database_for("accounts", profile_dir):
        return sql_accounts.exists(database, profile_dir.name)
    return config_path(profile_dir).is_file()


def directories(profiles_root: Path):
    if database := database_for("accounts", profiles_root):
        return (profiles_root / name for name in sql_accounts.ids(database))
    return (path.parent for path in profiles_root.glob("*/config.json") if path.is_file())


def inventory(profiles_root: Path):
    if database := database_for("accounts", profiles_root):
        yield from ((profiles_root / name, config) for name, config in sql_accounts.inventory(database))
        return
    for entry in directories(profiles_root):
        try:
            yield entry, read(entry)
        except (OSError, ValueError):
            continue


def reserved_ids(profiles_root: Path):
    database = database_for("accounts", profiles_root)
    return sql_accounts.ids(database, all_rows=True) if database else ()


def read(profile_dir: Path) -> dict:
    if database := database_for("accounts", profile_dir):
        return sql_accounts.read(database, profile_dir.name)
    value = json.loads(config_path(profile_dir).read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("Account configuration must be a JSON object")
    return value


def write(profile_dir: Path, value: dict) -> None:
    if database := database_for("accounts", profile_dir):
        sql_accounts.write(database, profile_dir.name, value)
        return
    from backend.services.profile_service import atomic_write_json

    atomic_write_json(config_path(profile_dir), value)


def remove(profile_dir: Path) -> None:
    if database := database_for("accounts", profile_dir):
        sql_accounts.remove(database, profile_dir.name)
        return
    config_path(profile_dir).unlink(missing_ok=True)


def backup_for_schema_version(profile_dir: Path, version: int) -> None:
    if database_for("accounts", profile_dir):
        return
    source = config_path(profile_dir)
    backup = source.with_name(f"{source.name}.v{version}.bak")
    if source.is_file() and not backup.exists():
        backup.write_bytes(source.read_bytes())
