"""Versioned ``status.db`` schema migrations via ``PRAGMA user_version``.

Each migration runs in its own savepoint with its version bump; a failure is
undone and propagates. A newer database fails instead of being downgraded.
Works on a caller-owned connection.
"""

from __future__ import annotations

import sqlite3

from .emulator_repository import create_emulator_default_tables, create_emulator_tables
from .history_repository import create_filter_usage_tables, create_history_tables
from .sqlite import write_savepoint
from .status_repository import (
    create_favorite_tables,
    create_sid_favorite_tables,
    create_spc_favorite_tables,
    create_status_tables,
    create_vgm_favorite_tables,
)

CURRENT_VERSION = 7


def _apply_version_1(connection: sqlite3.Connection) -> None:
    """Declare the complete version-1 ``status.db`` schema."""

    cursor = connection.cursor()
    try:
        create_status_tables(cursor)
        create_emulator_tables(cursor)
        create_history_tables(cursor)
        cursor.execute("PRAGMA user_version = 1")
    finally:
        cursor.close()


def _apply_version_2(connection: sqlite3.Connection) -> None:
    """Add the ``favorites`` table."""

    cursor = connection.cursor()
    try:
        create_favorite_tables(cursor)
        cursor.execute("PRAGMA user_version = 2")
    finally:
        cursor.close()


def _apply_version_3(connection: sqlite3.Connection) -> None:
    """Add the ``vgm_favorites`` table."""

    cursor = connection.cursor()
    try:
        create_vgm_favorite_tables(cursor)
        cursor.execute("PRAGMA user_version = 3")
    finally:
        cursor.close()


def _apply_version_4(connection: sqlite3.Connection) -> None:
    """Add ``filter_usage`` and register the existing filters as never used."""

    cursor = connection.cursor()
    try:
        create_filter_usage_tables(cursor)
        cursor.execute(
            "INSERT OR IGNORE INTO filter_usage (filter_name, last_used) "
            "SELECT DISTINCT filter_name, 0 FROM filter_selections"
        )
        cursor.execute("PRAGMA user_version = 4")
    finally:
        cursor.close()


def _apply_version_5(connection: sqlite3.Connection) -> None:
    """Add the ``emu_default`` table."""

    cursor = connection.cursor()
    try:
        create_emulator_default_tables(cursor)
        cursor.execute("PRAGMA user_version = 5")
    finally:
        cursor.close()


def _apply_version_6(connection: sqlite3.Connection) -> None:
    """Add the ``sid_favorites`` table."""

    cursor = connection.cursor()
    try:
        create_sid_favorite_tables(cursor)
        cursor.execute("PRAGMA user_version = 6")
    finally:
        cursor.close()


def _apply_version_7(connection: sqlite3.Connection) -> None:
    """Add the ``spc_favorites`` table."""

    cursor = connection.cursor()
    try:
        create_spc_favorite_tables(cursor)
        cursor.execute("PRAGMA user_version = 7")
    finally:
        cursor.close()


def apply_migrations(connection: sqlite3.Connection) -> int:
    """Migrate ``status.db`` up to :data:`CURRENT_VERSION` and return the version.

    Each step runs in its own savepoint and is committed only when no caller
    transaction is open. A failing step is undone and the error propagates.

    Raises:
        RuntimeError: If the database version is newer than
            :data:`CURRENT_VERSION`.
    """

    cursor = connection.cursor()
    try:
        row = cursor.execute("PRAGMA user_version").fetchone()
        version = int(row[0]) if row else 0
    finally:
        cursor.close()

    if version == CURRENT_VERSION:
        return version

    if version > CURRENT_VERSION:
        raise RuntimeError(
            f"status.db user_version {version} is newer than the supported "
            f"version {CURRENT_VERSION}"
        )

    # Step ``i`` migrates to version ``i + 1``.
    steps = (
        _apply_version_1,
        _apply_version_2,
        _apply_version_3,
        _apply_version_4,
        _apply_version_5,
        _apply_version_6,
        _apply_version_7,
    )
    for step in steps[version:]:
        with write_savepoint(connection, "umsa_status_migration"):
            step(connection)
    return CURRENT_VERSION
