import os
import sqlite3
from contextlib import closing
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent


def get_database_path() -> Path:
    configured_path = os.getenv("DATABASE_PATH")
    path = Path(configured_path).expanduser() if configured_path else Path("instance/app.db")
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    return path


def get_db_connection() -> sqlite3.Connection:
    database_path = get_database_path()
    database_path.parent.mkdir(parents=True, exist_ok=True)

    connection = sqlite3.connect(database_path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def init_db() -> None:
    with closing(get_db_connection()):
        pass


if __name__ == "__main__":
    init_db()
    print(f"SQLite database initialized: {get_database_path()}")