"""
SQLite state store for the RAIOS control plane.

Phase 3 MVP responsibilities:
- Region and node inventory
- Workload tracking
- Current workload placement
- Placement history
- Transaction management
- Idempotent database initialization and seeding
"""

import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator


BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("RAIOS_DATA_DIR", str(Path(".raios") / "data")))
DB_PATH = DATA_DIR / "raios.db"

DEFAULT_REGION = "ap-sg-1"

DEFAULT_NODES = (
    {
        "name": "cp-1",
        "role": "controlplane",
        "status": "running",
    },
    {
        "name": "dp-1",
        "role": "dataplane",
        "status": "running",
    },
    {
        "name": "dp-2",
        "role": "dataplane",
        "status": "running",
    },
    {
        "name": "dp-3",
        "role": "dataplane",
        "status": "running",
    },
)


def get_connection() -> sqlite3.Connection:
    """
    Create and configure a SQLite database connection.

    Each caller owns the returned connection and must close it.
    Prefer using transaction() for database writes.
    """
    DATA_DIR.mkdir(
        parents=True,
        exist_ok=True,
    )

    conn = sqlite3.connect(
        DB_PATH,
        timeout=30,
    )

    conn.row_factory = sqlite3.Row

    conn.execute(
        "PRAGMA foreign_keys = ON"
    )

    conn.execute(
        "PRAGMA busy_timeout = 30000"
    )

    return conn


@contextmanager
def transaction(
    *,
    immediate: bool = True,
) -> Iterator[sqlite3.Connection]:
    """
    Provide a reusable database transaction.

    The transaction commits automatically when the context exits
    successfully. If an exception occurs, the transaction is rolled
    back and the original exception is re-raised.

    BEGIN IMMEDIATE is used by default to acquire the write lock at
    the beginning of the transaction instead of failing later during
    a write.

    Example:

        with transaction() as conn:
            conn.execute(
                "UPDATE workloads SET status = ? WHERE id = ?",
                ("running", workload_id),
            )
    """
    conn = get_connection()

    try:
        if immediate:
            conn.execute("BEGIN IMMEDIATE")
        else:
            conn.execute("BEGIN")

        yield conn

    except Exception:
        conn.rollback()
        raise

    else:
        conn.commit()

    finally:
        conn.close()


def _get_columns(
    conn: sqlite3.Connection,
    table_name: str,
) -> set[str]:
    """Return the column names belonging to a SQLite table."""
    rows = conn.execute(
        f"PRAGMA table_info({table_name})"
    ).fetchall()

    return {
        row["name"]
        for row in rows
    }


def _add_column_if_missing(
    conn: sqlite3.Connection,
    table_name: str,
    column_name: str,
    column_definition: str,
) -> None:
    """
    Add a column when upgrading an existing Phase 2 database.

    SQLite CREATE TABLE IF NOT EXISTS does not add newly introduced
    columns to an existing table, so Phase 3 columns are migrated
    explicitly.
    """
    columns = _get_columns(
        conn,
        table_name,
    )

    if column_name not in columns:
        conn.execute(
            f"""
            ALTER TABLE {table_name}
            ADD COLUMN {column_name} {column_definition}
            """
        )


def _create_tables(
    conn: sqlite3.Connection,
) -> None:
    """Create the core Phase 3 control-plane tables."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS regions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT UNIQUE NOT NULL,
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL
                DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL
                DEFAULT CURRENT_TIMESTAMP
        )
        """
    )

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS nodes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT UNIQUE NOT NULL,
            region_id INTEGER NOT NULL,
            role TEXT NOT NULL
                CHECK (role IN ('controlplane', 'dataplane')),
            ip_address TEXT,
            status TEXT NOT NULL DEFAULT 'unknown',
            created_at TEXT NOT NULL
                DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL
                DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (region_id)
                REFERENCES regions(id)
                ON DELETE CASCADE
        )
        """
    )

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS workloads (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT UNIQUE NOT NULL,
            image TEXT NOT NULL,
            node_id INTEGER,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT NOT NULL
                DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL
                DEFAULT CURRENT_TIMESTAMP,
            scheduled_at TEXT,
            started_at TEXT,
            finished_at TEXT,
            FOREIGN KEY (node_id)
                REFERENCES nodes(id)
                ON DELETE SET NULL
        )
        """
    )

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS placements (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            workload_id INTEGER NOT NULL,
            node_id INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'assigned',
            reason TEXT,
            created_at TEXT NOT NULL
                DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL
                DEFAULT CURRENT_TIMESTAMP,
            released_at TEXT,
            FOREIGN KEY (workload_id)
                REFERENCES workloads(id)
                ON DELETE CASCADE,
            FOREIGN KEY (node_id)
                REFERENCES nodes(id)
                ON DELETE CASCADE
        )
        """
    )


def _migrate_existing_tables(
    conn: sqlite3.Connection,
) -> None:
    """
    Upgrade databases created by earlier RAIOS phases.

    These migrations are additive and preserve existing rows.
    """
    _add_column_if_missing(
        conn,
        "regions",
        "created_at",
        "TEXT",
    )

    _add_column_if_missing(
        conn,
        "regions",
        "updated_at",
        "TEXT",
    )

    _add_column_if_missing(
        conn,
        "nodes",
        "created_at",
        "TEXT",
    )

    _add_column_if_missing(
        conn,
        "nodes",
        "updated_at",
        "TEXT",
    )

    _add_column_if_missing(
        conn,
        "workloads",
        "created_at",
        "TEXT",
    )

    _add_column_if_missing(
        conn,
        "workloads",
        "updated_at",
        "TEXT",
    )

    _add_column_if_missing(
        conn,
        "workloads",
        "scheduled_at",
        "TEXT",
    )

    _add_column_if_missing(
        conn,
        "workloads",
        "started_at",
        "TEXT",
    )

    _add_column_if_missing(
        conn,
        "workloads",
        "finished_at",
        "TEXT",
    )

    # Backfill timestamps for rows created before Phase 3.
    conn.execute(
        """
        UPDATE regions
        SET created_at = COALESCE(
                created_at,
                CURRENT_TIMESTAMP
            ),
            updated_at = COALESCE(
                updated_at,
                CURRENT_TIMESTAMP
            )
        """
    )

    conn.execute(
        """
        UPDATE nodes
        SET created_at = COALESCE(
                created_at,
                CURRENT_TIMESTAMP
            ),
            updated_at = COALESCE(
                updated_at,
                CURRENT_TIMESTAMP
            )
        """
    )

    conn.execute(
        """
        UPDATE workloads
        SET created_at = COALESCE(
                created_at,
                CURRENT_TIMESTAMP
            ),
            updated_at = COALESCE(
                updated_at,
                CURRENT_TIMESTAMP
            )
        """
    )


def _create_indexes(
    conn: sqlite3.Connection,
) -> None:
    """Create indexes used by the scheduler and control-plane APIs."""
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_regions_status
        ON regions(status)
        """
    )

    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_nodes_region_id
        ON nodes(region_id)
        """
    )

    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_nodes_region_role
        ON nodes(region_id, role)
        """
    )

    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_nodes_role_status
        ON nodes(role, status)
        """
    )

    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_workloads_node_id
        ON workloads(node_id)
        """
    )

    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_workloads_status
        ON workloads(status)
        """
    )

    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_workloads_status_created_at
        ON workloads(status, created_at)
        """
    )

    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_placements_workload_id
        ON placements(workload_id)
        """
    )

    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_placements_node_id
        ON placements(node_id)
        """
    )

    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_placements_workload_created_at
        ON placements(workload_id, created_at DESC)
        """
    )

    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_placements_node_status
        ON placements(node_id, status)
        """
    )

    # A workload may have many historical placements, but only one
    # currently active placement.
    conn.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS
            idx_placements_one_active_per_workload
        ON placements(workload_id)
        WHERE released_at IS NULL
        """
    )


def _create_timestamp_triggers(
    conn: sqlite3.Connection,
) -> None:
    """Keep updated_at timestamps current after row updates."""
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS trg_regions_updated_at
        AFTER UPDATE ON regions
        FOR EACH ROW
        WHEN NEW.updated_at = OLD.updated_at
        BEGIN
            UPDATE regions
            SET updated_at = CURRENT_TIMESTAMP
            WHERE id = NEW.id;
        END
        """
    )

    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS trg_nodes_updated_at
        AFTER UPDATE ON nodes
        FOR EACH ROW
        WHEN NEW.updated_at = OLD.updated_at
        BEGIN
            UPDATE nodes
            SET updated_at = CURRENT_TIMESTAMP
            WHERE id = NEW.id;
        END
        """
    )

    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS trg_workloads_updated_at
        AFTER UPDATE ON workloads
        FOR EACH ROW
        WHEN NEW.updated_at = OLD.updated_at
        BEGIN
            UPDATE workloads
            SET updated_at = CURRENT_TIMESTAMP
            WHERE id = NEW.id;
        END
        """
    )

    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS trg_placements_updated_at
        AFTER UPDATE ON placements
        FOR EACH ROW
        WHEN NEW.updated_at = OLD.updated_at
        BEGIN
            UPDATE placements
            SET updated_at = CURRENT_TIMESTAMP
            WHERE id = NEW.id;
        END
        """
    )


def seed_db(
    conn: sqlite3.Connection | None = None,
) -> None:
    """
    Seed the Phase 3 MVP region and nodes.

    The operation is idempotent. Running it repeatedly does not
    duplicate the region or nodes.

    If a connection is supplied, seeding participates in the caller's
    transaction. Otherwise, a new transaction is created.
    """
    if conn is None:
        with transaction() as transaction_conn:
            seed_db(transaction_conn)
        return

    conn.execute(
        """
        INSERT INTO regions (
            name,
            status
        )
        VALUES (?, ?)
        ON CONFLICT(name) DO UPDATE SET
            status = excluded.status
        """,
        (
            DEFAULT_REGION,
            "active",
        ),
    )

    region = conn.execute(
        """
        SELECT id
        FROM regions
        WHERE name = ?
        """,
        (DEFAULT_REGION,),
    ).fetchone()

    if region is None:
        raise RuntimeError(
            f"Failed to seed region: {DEFAULT_REGION}"
        )

    region_id = region["id"]

    for node in DEFAULT_NODES:
        conn.execute(
            """
            INSERT INTO nodes (
                name,
                region_id,
                role,
                status
            )
            VALUES (?, ?, ?, ?)
            ON CONFLICT(name) DO UPDATE SET
                region_id = excluded.region_id,
                role = excluded.role,
                status = CASE
                    WHEN nodes.status IS NULL
                         OR nodes.status = 'unknown'
                    THEN excluded.status
                    ELSE nodes.status
                END
            """,
            (
                node["name"],
                region_id,
                node["role"],
                node["status"],
            ),
        )


def init_db(
    *,
    seed: bool = True,
) -> None:
    """
    Initialize the RAIOS Phase 3 control-plane database.

    This operation is safe to run on every control-plane startup.
    It creates missing tables, performs additive migrations, creates
    indexes and triggers, and optionally seeds the MVP topology.
    """
    with transaction() as conn:
        _create_tables(conn)
        _migrate_existing_tables(conn)
        _create_indexes(conn)
        _create_timestamp_triggers(conn)

        if seed:
            seed_db(conn)