import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import sql
from werkzeug.security import generate_password_hash


class FlaskAppTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_path = Path(self.temp_dir.name) / "flask-test.db"
        self.database_path_patch = patch.dict(
            os.environ, {"DATABASE_PATH": str(self.database_path)}
        )
        self.database_path_patch.start()

        import main

        self.main = main
        self.app = main.create_app(
            {"TESTING": True, "SECRET_KEY": "test-key", "WTF_CSRF_ENABLED": False}
        )
        self.client = self.app.test_client()

    def tearDown(self) -> None:
        self.database_path_patch.stop()
        self.temp_dir.cleanup()

    def test_existing_templates_render_and_assets_are_served(self) -> None:
        home = self.client.get("/")
        self.assertEqual(home.status_code, 200)
        self.assertIn("哈巴姆特狗".encode(), home.data)
        self.assertEqual(self.client.get("/style/styles.css").status_code, 200)
        self.assertEqual(self.client.get("/static/logo.ico").status_code, 200)
        self.assertEqual(self.client.get("/posts").status_code, 200)

    def test_registration_login_posting_and_comment_flow(self) -> None:
        response = self.client.post(
            "/register",
            data={
                "username": "writer",
                "password": "secure-pass-123",
                "password_confirmation": "secure-pass-123",
            },
        )
        self.assertEqual(response.status_code, 302)
        user = sql.get_user_by_name("writer")
        self.assertIsNotNone(user)
        assert user is not None
        self.assertNotEqual(user["password_hash"], "secure-pass-123")

        response = self.client.post(
            "/posts/new",
            data={
                "title": "Flask 測試文章",
                "content": "這是文章內容",
                "tags": "測試, Flask",
            },
        )
        self.assertEqual(response.status_code, 302)
        post_id = sql.get_all_posts()[0]["id"]
        response = self.client.get(f"/posts/{post_id}")
        self.assertEqual(response.status_code, 200)
        self.assertIn("Flask 測試文章".encode(), response.data)

        response = self.client.post(
            f"/posts/{post_id}/comments", data={"content": "測試留言"}
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(sql.get_comments_by_post(post_id)), 1)

        self.client.post("/logout")
        self.assertEqual(self.client.get("/posts/new").status_code, 302)

        response = self.client.post(
            "/login", data={"username": "writer", "password": "secure-pass-123"}
        )
        self.assertEqual(response.status_code, 302)

    def test_admin_can_moderate_and_users_cannot_access_dashboard(self) -> None:
        user_id = sql.create_user("member", password_hash=generate_password_hash("password1"))
        post_id = sql.create_post(user_id, "待審核文章")

        self.assertEqual(self.client.get("/admin").status_code, 403)
        sql.create_user(
            "admin",
            password_hash=generate_password_hash("admin-pass-123"),
            role="admin",
        )
        response = self.client.post(
            "/login", data={"username": "admin", "password": "admin-pass-123"}
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.client.get("/admin").status_code, 200)

        response = self.client.post(
            f"/admin/posts/{post_id}/status", data={"status": "hidden"}
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(sql.get_all_posts(), [])

    def test_story_navigation_is_limited_to_nodes_reachable_from_post(self) -> None:
        user_id = sql.create_user("story_writer")
        root_id = sql.create_story_node("/static/placeholder_black.png")
        ending_id = sql.create_story_node(
            "/static/placeholder_black.png", is_ending=True
        )
        unrelated_id = sql.create_story_node("/static/placeholder_black.png")
        sql.add_story_choice(root_id, "繼續", ending_id)
        post_id = sql.create_post(user_id, "劇情測試", root_node_id=root_id)

        self.assertEqual(
            self.client.get(f"/posts/{post_id}?node_id={ending_id}").status_code, 200
        )
        self.assertEqual(
            self.client.get(f"/posts/{post_id}?node_id={unrelated_id}").status_code,
            404,
        )

    def test_post_form_rejects_non_http_media_schemes(self) -> None:
        self.client.post(
            "/register",
            data={
                "username": "writer",
                "password": "secure-pass-123",
                "password_confirmation": "secure-pass-123",
            },
        )
        response = self.client.post(
            "/posts/new",
            data={"title": "不安全圖片", "media_url": "javascript:alert(1)"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(sql.get_all_posts(), [])

        response = self.client.post(
            "/posts/new",
            data={"title": "安全圖片", "media_url": "/static/logo.ico"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(sql.get_all_posts()), 1)


if __name__ == "__main__":
    unittest.main()
