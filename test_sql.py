import os
import tempfile
import unittest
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


if __name__ == "__main__":
    unittest.main()
