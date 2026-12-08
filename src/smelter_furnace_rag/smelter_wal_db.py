"""SQLite WAL persistence, optimistic locking primitives, and atomic JSON helpers."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
from typing import Any, Iterator


class EditionConflictError(RuntimeError):
    """Raised when an optimistic version check fails during a WAL write transaction."""


class StorageValidationError(ValueError):
    """Raised when configuration paths, timestamps, or JSON payloads are malformed."""


def project_root() -> Path:
    """Resolve the project root directory relative to this source module."""
    return Path(__file__).resolve().parents[2]


def default_policy_path() -> Path:
    """Return configured or default smelter RAG policy JSON path."""
    env_path = os.environ.get("SMELTER_RAG_POLICY")
    if env_path:
        return Path(env_path)
    return project_root() / "configs" / "smelter_rag_policy.json"


def default_seed_path() -> Path:
    """Return configured or default flash furnace SOP seed JSON path."""
    env_path = os.environ.get("SMELTER_RAG_SEED")
    if env_path:
        return Path(env_path)
    return project_root() / "configs" / "flash_sop_seed.json"


def default_db_path() -> Path:
    """Return configured or default SQLite WAL database path."""
    env_path = os.environ.get("SMELTER_RAG_DB")
    if env_path:
        return Path(env_path)
    return project_root() / "data" / "smelter_furnace_rag.sqlite3"


def utc_now_iso() -> str:
    """Return current UTC timestamp formatted as ISO-8601 with trailing Z."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_utc_timestamp(value: str) -> datetime:
    """Parse an ISO-8601 timestamp string into a UTC-aware datetime object."""
    text = str(value or "").strip()
    if not text:
        raise StorageValidationError("Timestamp string cannot be empty")
    normalized = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        dt = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise StorageValidationError(f"Invalid ISO-8601 timestamp: {value}") from exc
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def canonical_json(payload: Any) -> str:
    """Serialize a JSON-compatible object with deterministic key sorting."""
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def compute_config_hash(payload: dict[str, Any]) -> str:
    """Compute a deterministic SHA-256 hex digest for policy and SOP seed state."""
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


def load_json_file(path: Path | str) -> dict[str, Any]:
    """Load and validate a JSON object from disk with UTF-8 BOM handling."""
    resolved = Path(path)
    if not resolved.is_file():
        raise StorageValidationError(f"JSON configuration file not found: {resolved}")
    raw = resolved.read_text(encoding="utf-8-sig")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise StorageValidationError(f"Malformed JSON in {resolved}: {exc}") from exc
    if not isinstance(data, dict):
        raise StorageValidationError(f"Expected top-level JSON object in {resolved}")
    return data


def atomic_write_json(target_path: Path | str, payload: Any) -> Path:
    """Persist JSON atomically via temp file, fsync, and os.replace."""
    target = Path(target_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.parent / f".{target.name}.{os.getpid()}.tmp"
    serialized = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    try:
        with open(tmp_path, "w", encoding="utf-8") as handle:
            handle.write(serialized)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise
    return target


class SmelterWalDatabase:
    """Thread-safe SQLite WAL database manager with BEGIN IMMEDIATE transaction support."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.ensure_schema()

    def connect(self) -> sqlite3.Connection:
        """Open a SQLite connection configured with WAL mode and busy timeout."""
        conn = sqlite3.connect(
            str(self.db_path),
            timeout=10.0,
            isolation_level=None,
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA busy_timeout=5000;")
        return conn

    def ensure_schema(self) -> None:
        """Initialize edition governance, document revocation, and audit ledger tables."""
        conn = self.connect()
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS edition_versions (
                    version INTEGER PRIMARY KEY,
                    policy_key TEXT NOT NULL,
                    config_hash TEXT NOT NULL,
                    policy_json TEXT NOT NULL,
                    corpus_json TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    action TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS edition_head (
                    singleton_id INTEGER PRIMARY KEY CHECK (singleton_id = 1),
                    active_version INTEGER NOT NULL,
                    config_hash TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS cite_ledger_entries (
                    seq_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    entry_id TEXT NOT NULL UNIQUE,
                    event_type TEXT NOT NULL,
                    config_hash TEXT NOT NULL,
                    user_role TEXT NOT NULL,
                    workshop_zone TEXT NOT NULL,
                    decision TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    prev_hash TEXT NOT NULL,
                    entry_hash TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
            )
        finally:
            conn.close()

    def journal_mode(self) -> str:
        """Return the active SQLite journal mode string."""
        conn = self.connect()
        try:
            row = conn.execute("PRAGMA journal_mode;").fetchone()
            return str(row[0]).lower() if row else "unknown"
        finally:
            conn.close()

    @contextmanager
    def immediate_transaction(self) -> Iterator[sqlite3.Connection]:
        """Acquire an exclusive SQLite WAL write lock with BEGIN IMMEDIATE."""
        conn = self.connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            yield conn
            conn.execute("COMMIT;")
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()
