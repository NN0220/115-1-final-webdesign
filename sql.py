import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Generator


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


@contextmanager
def _connection() -> Generator[sqlite3.Connection, None, None]:
    connection = get_db_connection()
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _decode_json(value: str) -> Any:
    return json.loads(value)


def _decode_user(row: sqlite3.Row, include_password_hash: bool = False) -> dict[str, Any]:
    user = dict(row)
    user["avatar_config"] = _decode_json(user["avatar_config"])
    if not include_password_hash:
        user.pop("password_hash", None)
    return user


def _decode_post(row: sqlite3.Row) -> dict[str, Any]:
    post = dict(row)
    post["tags"] = _decode_json(post["tags"])
    if post.get("author_avatar") is not None:
        post["author_avatar"] = _decode_json(post["author_avatar"])
    return post


def _get_node_with_choices(
    connection: sqlite3.Connection, node_id: int
) -> dict[str, Any] | None:
    node = connection.execute(
        "SELECT * FROM story_nodes WHERE id = ?", (node_id,)
    ).fetchone()
    if node is None:
        return None

    choices = connection.execute(
        """
        SELECT id, button_text, to_node_id, sort_order
        FROM story_choices
        WHERE from_node_id = ?
        ORDER BY sort_order ASC, id ASC
        """,
        (node_id,),
    ).fetchall()
    result = dict(node)
    result["is_ending"] = bool(result["is_ending"])
    result["choices"] = [dict(choice) for choice in choices]
    return result


def _get_comments_by_post(
    connection: sqlite3.Connection, post_id: int
) -> list[dict[str, Any]]:
    rows = connection.execute(
        """
        SELECT
            c.*,
            u.username AS commenter_name,
            u.avatar_config AS commenter_avatar
        FROM comments AS c
        JOIN users AS u ON c.user_id = u.id
        WHERE c.post_id = ?
        ORDER BY c.created_at ASC, c.id ASC
        """,
        (post_id,),
    ).fetchall()
    comments = []
    for row in rows:
        comment = dict(row)
        comment["commenter_avatar"] = _decode_json(comment["commenter_avatar"])
        comments.append(comment)
    return comments


def init_db() -> None:
    """Create the tables and indexes; safe to call repeatedly."""
    with _connection() as connection:
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL DEFAULT '',
                role TEXT NOT NULL DEFAULT 'user'
                    CHECK (role IN ('user', 'admin')),
                status TEXT NOT NULL DEFAULT 'active'
                    CHECK (status IN ('active', 'banned')),
                avatar_config TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS story_nodes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                media_url TEXT NOT NULL,
                caption TEXT NOT NULL DEFAULT '',
                is_ending INTEGER NOT NULL DEFAULT 0
                    CHECK (is_ending IN (0, 1))
            );

            CREATE TABLE IF NOT EXISTS story_choices (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                from_node_id INTEGER NOT NULL,
                button_text TEXT NOT NULL,
                to_node_id INTEGER NOT NULL,
                sort_order INTEGER NOT NULL DEFAULT 0,
                FOREIGN KEY (from_node_id)
                    REFERENCES story_nodes(id) ON DELETE CASCADE,
                FOREIGN KEY (to_node_id)
                    REFERENCES story_nodes(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS posts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                content TEXT NOT NULL DEFAULT '',
                tags TEXT NOT NULL DEFAULT '[]',
                root_node_id INTEGER,
                status TEXT NOT NULL DEFAULT 'published'
                    CHECK (status IN ('published', 'hidden')),
                created_at TEXT NOT NULL,
                FOREIGN KEY (user_id)
                    REFERENCES users(id) ON DELETE CASCADE,
                FOREIGN KEY (root_node_id)
                    REFERENCES story_nodes(id) ON DELETE SET NULL
            );

            CREATE TABLE IF NOT EXISTS comments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                post_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                content TEXT NOT NULL,
                parent_id INTEGER,
                created_at TEXT NOT NULL,
                FOREIGN KEY (post_id)
                    REFERENCES posts(id) ON DELETE CASCADE,
                FOREIGN KEY (user_id)
                    REFERENCES users(id) ON DELETE CASCADE,
                FOREIGN KEY (parent_id)
                    REFERENCES comments(id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_posts_created_at
                ON posts(created_at DESC, id DESC);
            CREATE INDEX IF NOT EXISTS idx_posts_user_id ON posts(user_id);
            CREATE INDEX IF NOT EXISTS idx_comments_post_id
                ON comments(post_id, created_at, id);
            CREATE INDEX IF NOT EXISTS idx_story_choices_from_node
                ON story_choices(from_node_id, sort_order, id);
            """
        )


def create_user(
    username: str,
    password_hash: str = "",
    avatar_config: dict[str, Any] | None = None,
    role: str = "user",
) -> int:
    """Create a user and return its ID. Pass a password hash, never a raw password."""
    with _connection() as connection:
        cursor = connection.execute(
            """
            INSERT INTO users
                (username, password_hash, role, avatar_config, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                username,
                password_hash,
                role,
                json.dumps(avatar_config or {}, ensure_ascii=False),
                _now(),
            ),
        )
        return cursor.lastrowid


def get_user(user_id: int) -> dict[str, Any] | None:
    """Get a user's public profile; password hashes are not included."""
    with _connection() as connection:
        row = connection.execute(
            "SELECT * FROM users WHERE id = ?", (user_id,)
        ).fetchone()
        return _decode_user(row) if row is not None else None


def get_user_by_name(username: str) -> dict[str, Any] | None:
    """Get a user by username, including its hash for backend login verification."""
    with _connection() as connection:
        row = connection.execute(
            "SELECT * FROM users WHERE username = ?", (username,)
        ).fetchone()
        return _decode_user(row, include_password_hash=True) if row is not None else None


def update_avatar(user_id: int, avatar_config: dict[str, Any]) -> bool:
    with _connection() as connection:
        cursor = connection.execute(
            "UPDATE users SET avatar_config = ? WHERE id = ?",
            (json.dumps(avatar_config, ensure_ascii=False), user_id),
        )
        return cursor.rowcount > 0


def get_all_users() -> list[dict[str, Any]]:
    """Get the admin user list without exposing password hashes."""
    with _connection() as connection:
        rows = connection.execute("SELECT * FROM users ORDER BY id DESC").fetchall()
        return [_decode_user(row) for row in rows]


def update_user_status(user_id: int, status: str) -> bool:
    with _connection() as connection:
        cursor = connection.execute(
            "UPDATE users SET status = ? WHERE id = ?", (status, user_id)
        )
        return cursor.rowcount > 0


def create_story_node(
    media_url: str, caption: str = "", is_ending: bool = False
) -> int:
    with _connection() as connection:
        cursor = connection.execute(
            """
            INSERT INTO story_nodes (media_url, caption, is_ending)
            VALUES (?, ?, ?)
            """,
            (media_url, caption, int(is_ending)),
        )
        return cursor.lastrowid


def add_story_choice(
    from_node_id: int,
    button_text: str,
    to_node_id: int,
    sort_order: int = 0,
) -> int:
    with _connection() as connection:
        cursor = connection.execute(
            """
            INSERT INTO story_choices
                (from_node_id, button_text, to_node_id, sort_order)
            VALUES (?, ?, ?, ?)
            """,
            (from_node_id, button_text, to_node_id, sort_order),
        )
        return cursor.lastrowid


def get_node_with_choices(node_id: int) -> dict[str, Any] | None:
    with _connection() as connection:
        return _get_node_with_choices(connection, node_id)


def create_post(
    user_id: int,
    title: str,
    tags: list[str] | None = None,
    root_node_id: int | None = None,
    content: str = "",
) -> int:
    with _connection() as connection:
        cursor = connection.execute(
            """
            INSERT INTO posts
                (user_id, title, content, tags, root_node_id, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                user_id,
                title,
                content,
                json.dumps(tags or [], ensure_ascii=False),
                root_node_id,
                _now(),
            ),
        )
        return cursor.lastrowid


def get_all_posts(
    tag: str | None = None,
    keyword: str | None = None,
    include_hidden: bool = False,
) -> list[dict[str, Any]]:
    """Get posts with author/avatar/cover data; public posts only by default."""
    query = """
        SELECT
            p.*,
            u.username AS author_name,
            u.avatar_config AS author_avatar,
            n.media_url AS cover_media_url
        FROM posts AS p
        JOIN users AS u ON p.user_id = u.id
        LEFT JOIN story_nodes AS n ON p.root_node_id = n.id
    """
    if not include_hidden:
        query += " WHERE p.status = 'published'"
    query += " ORDER BY p.created_at DESC, p.id DESC"

    with _connection() as connection:
        rows = connection.execute(query).fetchall()

    posts = []
    for row in rows:
        post = _decode_post(row)
        if tag is not None and tag not in post["tags"]:
            continue
        searchable_text = f'{post["title"]} {post["content"]}'.casefold()
        if keyword is not None and keyword.casefold() not in searchable_text:
            continue
        posts.append(post)
    return posts


def get_post_detail(
    post_id: int, include_hidden: bool = False
) -> dict[str, Any] | None:
    """Get one post with its starting scene and comments."""
    query = """
        SELECT
            p.*,
            u.username AS author_name,
            u.avatar_config AS author_avatar
        FROM posts AS p
        JOIN users AS u ON p.user_id = u.id
        WHERE p.id = ?
    """
    with _connection() as connection:
        row = connection.execute(query, (post_id,)).fetchone()
        if row is None or (row["status"] == "hidden" and not include_hidden):
            return None

        post = _decode_post(row)
        post["current_node"] = (
            _get_node_with_choices(connection, post["root_node_id"])
            if post["root_node_id"] is not None
            else None
        )
        post["comments"] = _get_comments_by_post(connection, post_id)
        return post


def update_post_status(post_id: int, status: str) -> bool:
    with _connection() as connection:
        cursor = connection.execute(
            "UPDATE posts SET status = ? WHERE id = ?", (status, post_id)
        )
        return cursor.rowcount > 0


def delete_post(post_id: int) -> bool:
    with _connection() as connection:
        cursor = connection.execute("DELETE FROM posts WHERE id = ?", (post_id,))
        return cursor.rowcount > 0


def add_comment(
    post_id: int,
    user_id: int,
    content: str,
    parent_id: int | None = None,
) -> int:
    with _connection() as connection:
        if parent_id is not None:
            parent = connection.execute(
                "SELECT post_id FROM comments WHERE id = ?", (parent_id,)
            ).fetchone()
            if parent is None or parent["post_id"] != post_id:
                raise ValueError("parent_id must refer to a comment on the same post")

        cursor = connection.execute(
            """
            INSERT INTO comments (post_id, user_id, content, parent_id, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (post_id, user_id, content, parent_id, _now()),
        )
        return cursor.lastrowid


def get_comments_by_post(post_id: int) -> list[dict[str, Any]]:
    with _connection() as connection:
        return _get_comments_by_post(connection, post_id)


def get_all_comments() -> list[dict[str, Any]]:
    """Get the newest comments for admin moderation."""
    with _connection() as connection:
        rows = connection.execute(
            """
            SELECT
                c.*,
                u.username AS commenter_name,
                p.title AS post_title
            FROM comments AS c
            JOIN users AS u ON c.user_id = u.id
            JOIN posts AS p ON c.post_id = p.id
            ORDER BY c.created_at DESC, c.id DESC
            """
        ).fetchall()
        return [dict(row) for row in rows]


def delete_comment(comment_id: int) -> bool:
    with _connection() as connection:
        cursor = connection.execute(
            "DELETE FROM comments WHERE id = ?", (comment_id,)
        )
        return cursor.rowcount > 0


def get_dashboard_stats() -> dict[str, Any]:
    """Get admin dashboard counts and the number of posts for each tag."""
    with _connection() as connection:
        stats = {
            "total_users": connection.execute(
                "SELECT COUNT(*) FROM users"
            ).fetchone()[0],
            "total_posts": connection.execute(
                "SELECT COUNT(*) FROM posts"
            ).fetchone()[0],
            "total_comments": connection.execute(
                "SELECT COUNT(*) FROM comments"
            ).fetchone()[0],
            "total_story_nodes": connection.execute(
                "SELECT COUNT(*) FROM story_nodes"
            ).fetchone()[0],
        }
        tag_rows = connection.execute("SELECT tags FROM posts").fetchall()

    tag_counts: dict[str, int] = {}
    for row in tag_rows:
        for tag in _decode_json(row["tags"]):
            tag_counts[tag] = tag_counts.get(tag, 0) + 1
    stats["tag_counts"] = tag_counts
    return stats


def seed_sample_data() -> bool:
    """Insert one demo user, interactive post, story path, and comments once."""
    with _connection() as connection:
        existing = connection.execute(
            "SELECT id FROM users WHERE username = ?", ("demo_user",)
        ).fetchone()
        if existing is not None:
            return False

        user_cursor = connection.execute(
            """
            INSERT INTO users
                (username, role, status, avatar_config, created_at)
            VALUES (?, 'user', 'active', ?, ?)
            """,
            (
                "demo_user",
                json.dumps({"hair": "short_01", "clothes": "hoodie"}),
                _now(),
            ),
        )
        user_id = user_cursor.lastrowid

        start_cursor = connection.execute(
            """
            INSERT INTO story_nodes (media_url, caption, is_ending)
            VALUES (?, ?, 0)
            """,
            ("/assets/gif/start.gif", "前面有兩扇門，要走哪邊？"),
        )
        good_cursor = connection.execute(
            """
            INSERT INTO story_nodes (media_url, caption, is_ending)
            VALUES (?, ?, 1)
            """,
            ("/assets/gif/good.gif", "找到寶藏了！"),
        )
        trap_cursor = connection.execute(
            """
            INSERT INTO story_nodes (media_url, caption, is_ending)
            VALUES (?, ?, 1)
            """,
            ("/assets/gif/trap.gif", "掉進洞裡了！"),
        )
        start_id = start_cursor.lastrowid

        connection.executemany(
            """
            INSERT INTO story_choices
                (from_node_id, button_text, to_node_id, sort_order)
            VALUES (?, ?, ?, ?)
            """,
            [
                (start_id, "走左邊的門", good_cursor.lastrowid, 1),
                (start_id, "走右邊的門", trap_cursor.lastrowid, 2),
            ],
        )
        post_cursor = connection.execute(
            """
            INSERT INTO posts
                (user_id, title, content, tags, root_node_id, status, created_at)
            VALUES (?, ?, ?, ?, ?, 'published', ?)
            """,
            (
                user_id,
                "我的第一個互動 GIF 冒險",
                "大家快來選選看會走到哪個結局！",
                json.dumps(["冒險", "互動 GIF"], ensure_ascii=False),
                start_id,
                _now(),
            ),
        )
        connection.execute(
            """
            INSERT INTO comments (post_id, user_id, content, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (
                post_cursor.lastrowid,
                user_id,
                "我選左邊的門！",
                _now(),
            ),
        )
        return True


if __name__ == "__main__":
    init_db()
    seeded = seed_sample_data()
    print(f"SQLite database initialized: {get_database_path()}")
    print("Sample data inserted." if seeded else "Sample data already exists.")
    print(f"Dashboard stats: {get_dashboard_stats()}")
