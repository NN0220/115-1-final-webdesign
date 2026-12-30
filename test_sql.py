import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import sql


class SqlModuleTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_path = Path(self.temp_dir.name) / "test.db"
        self.database_path_patch = patch.dict(
            os.environ, {"DATABASE_PATH": str(self.database_path)}
        )
        self.database_path_patch.start()
        sql.init_db()

    def tearDown(self) -> None:
        self.database_path_patch.stop()
        self.temp_dir.cleanup()

    def test_seed_is_idempotent_and_reads_interactive_post(self) -> None:
        sql.init_db()
        self.assertTrue(sql.seed_sample_data())
        self.assertFalse(sql.seed_sample_data())

        posts = sql.get_all_posts(tag="冒險", keyword="互動 GIF")
        self.assertEqual(len(posts), 1)
        self.assertEqual(posts[0]["author_name"], "demo_user")
        self.assertEqual(posts[0]["tags"], ["冒險", "互動 GIF"])
        self.assertEqual(posts[0]["cover_media_url"], "/assets/gif/start.gif")

        post = sql.get_post_detail(posts[0]["id"])
        self.assertIsNotNone(post)
        assert post is not None
        self.assertEqual(len(post["current_node"]["choices"]), 2)
        self.assertEqual(len(post["comments"]), 1)
        self.assertEqual(
            sql.get_dashboard_stats(),
            {
                "total_users": 1,
                "total_posts": 1,
                "total_comments": 1,
                "total_story_nodes": 3,
                "tag_counts": {"冒險": 1, "互動 GIF": 1},
            },
        )

    def test_user_reads_hide_hash_and_admin_can_moderate_posts(self) -> None:
        user_id = sql.create_user(
            "member",
            password_hash="test-hash",
            avatar_config={"hair": "blue"},
        )
        self.assertNotIn("password_hash", sql.get_user(user_id))
        self.assertEqual(sql.get_user_by_name("member")["password_hash"], "test-hash")
        self.assertNotIn("password_hash", sql.get_all_users()[0])

        post_id = sql.create_post(user_id, "待審核文章")
        self.assertTrue(sql.update_post_status(post_id, "hidden"))
        self.assertEqual(sql.get_all_posts(), [])
        self.assertIsNone(sql.get_post_detail(post_id))
        self.assertEqual(
            sql.get_post_detail(post_id, include_hidden=True)["title"], "待審核文章"
        )

    def test_comment_replies_must_belong_to_same_post(self) -> None:
        user_id = sql.create_user("member")
        other_user_id = sql.create_user("other")
        post_id = sql.create_post(user_id, "第一篇")
        other_post_id = sql.create_post(user_id, "第二篇")
        comment_id = sql.add_comment(post_id, user_id, "主留言")

        reply_id = sql.add_comment(post_id, other_user_id, "回覆", comment_id)
        comments = sql.get_comments_by_post(post_id)
        self.assertEqual(comments[1]["parent_id"], comment_id)
        self.assertEqual(sql.get_all_comments()[0]["post_title"], "第一篇")
        self.assertTrue(sql.delete_comment(reply_id))

        with self.assertRaises(ValueError):
            sql.add_comment(other_post_id, other_user_id, "錯誤貼文回覆", comment_id)

    def test_comment_depth_is_limited_and_reactions_toggle(self) -> None:
        user_id = sql.create_user("member")
        other_user_id = sql.create_user("other")
        post_id = sql.create_post(user_id, "三層留言")
        first = sql.add_comment(post_id, user_id, "第一層")
        second = sql.add_comment(post_id, other_user_id, "第二層", first)
        third = sql.add_comment(post_id, user_id, "第三層", second)

        with self.assertRaises(ValueError):
            sql.add_comment(post_id, other_user_id, "不允許第四層", third)

        self.assertTrue(sql.toggle_comment_reaction(post_id, first, other_user_id, "👍"))
        comments = sql.get_comments_by_post(post_id)
        self.assertEqual(comments[0]["reactions"], [{"emoji": "👍", "count": 1}])
        self.assertFalse(sql.toggle_comment_reaction(post_id, first, other_user_id, "👍"))
        self.assertEqual(sql.get_comments_by_post(post_id)[0]["reactions"], [])

    def test_comment_reports_can_be_reviewed_and_duplicate_reports_are_rejected(self) -> None:
        author_id = sql.create_user("author")
        reporter_id = sql.create_user("reporter")
        post_id = sql.create_post(author_id, "需要審查")
        comment_id = sql.add_comment(post_id, author_id, "需要檢查的留言")

        report_id = sql.create_comment_report(
            post_id, comment_id, reporter_id, "可能違反規範"
        )
        report = sql.get_all_reports(status="pending")[0]
        self.assertEqual(report["id"], report_id)
        self.assertEqual(report["report_type"], "comment")
        self.assertEqual(report["reporter_name"], "reporter")
        self.assertEqual(report["reported_content"], "需要檢查的留言")

        with self.assertRaises(ValueError):
            sql.create_comment_report(post_id, comment_id, reporter_id)
        with self.assertRaises(ValueError):
            sql.create_comment_report(post_id, comment_id, author_id)

        self.assertTrue(sql.update_report_status(report_id, "resolved"))
        self.assertEqual(sql.get_all_reports(status="pending"), [])
        self.assertEqual(sql.get_all_reports(status="resolved")[0]["id"], report_id)

    def test_post_reports_join_comment_reports_and_review_by_type(self) -> None:
        author_id = sql.create_user("post-author")
        reporter_id = sql.create_user("post-reporter")
        post_id = sql.create_post(author_id, "待檢舉貼文", content="貼文內容")
        comment_id = sql.add_comment(post_id, author_id, "留言內容")
        comment_report_id = sql.create_comment_report(
            post_id, comment_id, reporter_id
        )
        post_report_id = sql.create_post_report(post_id, reporter_id, "檢查貼文")

        pending_reports = sql.get_all_reports(status="pending")
        self.assertEqual(
            {report["report_type"] for report in pending_reports},
            {"comment", "post"},
        )
        post_report = next(
            report for report in pending_reports if report["report_type"] == "post"
        )
        self.assertEqual(post_report["id"], post_report_id)
        self.assertEqual(post_report["reported_content"], "貼文內容")
        self.assertEqual(post_report["post_title"], "待檢舉貼文")

        with self.assertRaises(ValueError):
            sql.create_post_report(post_id, reporter_id)
        with self.assertRaises(ValueError):
            sql.create_post_report(post_id, author_id)

        self.assertTrue(
            sql.update_report_status(comment_report_id, "resolved", "comment")
        )
        self.assertTrue(sql.update_report_status(post_report_id, "dismissed", "post"))
        self.assertEqual(
            {report["report_type"] for report in sql.get_all_reports("resolved")},
            {"comment"},
        )
        self.assertEqual(
            {report["report_type"] for report in sql.get_all_reports("dismissed")},
            {"post"},
        )

    def test_user_profile_update_and_legacy_schema_migration(self) -> None:
        user_id = sql.create_user("profile-user")
        self.assertTrue(
            sql.update_user_profile(
                user_id, "**hello**", "https://r2.test/avatar.png"
            )
        )
        user = sql.get_user(user_id)
        self.assertEqual(user["bio"], "**hello**")
        self.assertEqual(user["avatar_url"], "https://r2.test/avatar.png")
        with self.assertRaises(ValueError):
            sql.update_user_profile(user_id, "x" * 101, "")

        legacy_path = Path(self.temp_dir.name) / "legacy.db"
        with sqlite3.connect(legacy_path) as connection:
            connection.execute(
                """
                CREATE TABLE users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT NOT NULL UNIQUE,
                    password_hash TEXT NOT NULL DEFAULT '',
                    role TEXT NOT NULL DEFAULT 'user',
                    status TEXT NOT NULL DEFAULT 'active',
                    avatar_config TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL
                )
                """
            )
        os.environ["DATABASE_PATH"] = str(legacy_path)
        sql.init_db()
        with closing(sql.get_db_connection()) as connection:
            columns = {
                row["name"]
                for row in connection.execute("PRAGMA table_info(users)").fetchall()
            }
        self.assertIn("bio", columns)
        self.assertIn("avatar_url", columns)


if __name__ == "__main__":
    unittest.main()
