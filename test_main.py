import os
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

import sql
from werkzeug.datastructures import FileStorage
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
        user_links_css = self.client.get("/style/user-links.css")
        self.assertEqual(user_links_css.status_code, 200)
        user_links_css.close()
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

    def test_comment_tree_caps_display_at_three_layers(self) -> None:
        comments = [
            {"id": 1, "parent_id": None, "commenter_name": "A"},
            {"id": 2, "parent_id": 1, "commenter_name": "B"},
            {"id": 3, "parent_id": 2, "commenter_name": "C"},
            {"id": 4, "parent_id": 3, "commenter_name": "D"},
            {"id": 5, "parent_id": 4, "commenter_name": "E"},
        ]
        tree = self.main.build_comment_tree(comments)
        third_layer = tree[0]["children"][0]["children"][0]

        self.assertEqual(third_layer["display_depth"], 3)
        self.assertFalse(third_layer["can_reply"])
        self.assertEqual(
            [reply["display_depth"] for reply in third_layer["overflow_replies"]],
            [3, 3],
        )
        self.assertEqual(
            [reply["replying_to"] for reply in third_layer["overflow_replies"]],
            ["C", "D"],
        )

    def test_comment_reactions_reports_and_admin_review(self) -> None:
        author_id = sql.create_user("author")
        reporter_id = sql.create_user("reporter")
        admin_id = sql.create_user(
            "admin", password_hash=generate_password_hash("admin-pass-123"), role="admin"
        )
        post_id = sql.create_post(author_id, "檢舉測試")
        comment_id = sql.add_comment(post_id, author_id, "需要管理員檢查")

        with self.client.session_transaction() as user_session:
            user_session["user_id"] = reporter_id
        detail_page = self.client.get(f"/posts/{post_id}")
        self.assertEqual(detail_page.status_code, 200)
        self.assertIn(b"comment-emoji-menu", detail_page.data)
        response = self.client.post(
            f"/posts/{post_id}/comments/{comment_id}/reactions",
            data={"emoji": "❤️"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            sql.get_comments_by_post(post_id)[0]["reactions"],
            [{"emoji": "❤️", "count": 1}],
        )
        self.client.post(
            f"/posts/{post_id}/comments/{comment_id}/reactions",
            data={"emoji": "❤️"},
        )
        self.assertEqual(sql.get_comments_by_post(post_id)[0]["reactions"], [])

        response = self.client.post(
            f"/posts/{post_id}/comments/{comment_id}/report",
            data={"reason": "請協助審查"},
        )
        self.assertEqual(response.status_code, 302)
        response = self.client.post(
            f"/posts/{post_id}/report", data={"reason": "請協助審查貼文"}
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(sql.get_all_reports(status="pending")), 2)

        with self.client.session_transaction() as user_session:
            user_session["user_id"] = admin_id
        response = self.client.get("/admin/reports")
        self.assertEqual(response.status_code, 200)
        self.assertIn("需要管理員檢查".encode(), response.data)
        self.assertIn("貼文檢舉".encode(), response.data)

        report = next(
            report
            for report in sql.get_all_reports(status="pending")
            if report["report_type"] == "comment"
        )
        response = self.client.post(
            f"/admin/reports/{report['id']}/status",
            data={"status": "resolved", "report_type": report["report_type"]},
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(sql.get_all_reports(status="pending")), 1)
        self.assertEqual(sql.get_all_reports(status="resolved")[0]["report_type"], "comment")

    def test_post_and_comment_authors_render_clickable_avatars(self) -> None:
        author_id = sql.create_user("avatar-author")
        commenter_id = sql.create_user("avatar-commenter")
        post_id = sql.create_post(author_id, "頭像測試")
        sql.add_comment(post_id, commenter_id, "帶頭像的留言")
        sql.update_user_profile(author_id, "", "https://r2.test/author.png")
        sql.update_user_profile(commenter_id, "", "https://r2.test/commenter.png")

        list_page = self.client.get("/posts")
        self.assertIn(b"https://r2.test/author.png", list_page.data)
        self.assertIn(b"/users/avatar-author", list_page.data)

        detail_page = self.client.get(f"/posts/{post_id}")
        self.assertIn(b"https://r2.test/author.png", detail_page.data)
        self.assertIn(b"https://r2.test/commenter.png", detail_page.data)
        self.assertIn(b"/users/avatar-commenter", detail_page.data)

    def test_account_management_profile_markdown_and_admin_entry(self) -> None:
        user_id = sql.create_user("profile-user")
        with self.client.session_transaction() as user_session:
            user_session["user_id"] = user_id

        response = self.client.get("/account")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("管理員後台".encode(), response.data)

        response = self.client.post(
            "/account", data={"bio": "Hello **bold** <script>alert(1)</script>"}
        )
        self.assertEqual(response.status_code, 302)
        profile = sql.get_user(user_id)
        self.assertEqual(profile["bio"], "Hello **bold** <script>alert(1)</script>")

        response = self.client.get("/users/profile-user")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"<strong>bold</strong>", response.data)
        self.assertNotIn(b"<script>", response.data)

        response = self.client.post("/account", data={"bio": "x" * 101})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(sql.get_user(user_id)["bio"], "Hello **bold** <script>alert(1)</script>")

        admin_id = sql.create_user("profile-admin", role="admin")
        with self.client.session_transaction() as user_session:
            user_session["user_id"] = admin_id
        response = self.client.get("/account")
        self.assertIn("進入管理員後台".encode(), response.data)

    def test_avatar_upload_stores_public_r2_url_and_updates_profile(self) -> None:
        user_id = sql.create_user("avatar-user")
        with self.client.session_transaction() as user_session:
            user_session["user_id"] = user_id
        with patch.object(
            self.main,
            "upload_avatar_to_r2",
            return_value="https://public-r2.example/avatars/avatar-user.png",
        ) as upload:
            response = self.client.post(
                "/account",
                data={
                    "bio": "R2 avatar",
                    "avatar": (BytesIO(b"\x89PNG\r\n\x1a\nimage-data"), "avatar.png"),
                },
                content_type="multipart/form-data",
            )

        self.assertEqual(response.status_code, 302)
        upload.assert_called_once()
        self.assertEqual(
            sql.get_user(user_id)["avatar_url"],
            "https://public-r2.example/avatars/avatar-user.png",
        )

    def test_r2_upload_uses_configured_bucket_without_network_access(self) -> None:
        with (
            self.app.app_context(),
            patch.dict(
                os.environ,
                {
                    "R2_ACCESS_KEY_ID": "test-access-key",
                    "R2_SECRET_ACCESS_KEY": "test-secret-key",
                },
            ),
            patch.object(self.main.boto3, "client") as make_client,
        ):
            response = self.main.upload_avatar_to_r2(
                FileStorage(
                    stream=BytesIO(b"\x89PNG\r\n\x1a\nsample-image"),
                    filename="avatar.png",
                ),
                user_id=7,
            )

        make_client.assert_called_once_with(
            "s3",
            endpoint_url=self.app.config["R2_ENDPOINT_URL"],
            region_name="auto",
            aws_access_key_id="test-access-key",
            aws_secret_access_key="test-secret-key",
        )
        upload_call = make_client.return_value.upload_fileobj.call_args
        self.assertEqual(upload_call.args[1], "website-design-final")
        self.assertTrue(upload_call.args[2].startswith("avatars/7/"))
        self.assertTrue(response.startswith(self.app.config["R2_PUBLIC_BASE_URL"]))

    def test_avatar_validation_checks_file_signature_and_size(self) -> None:
        valid_file = FileStorage(
            stream=BytesIO(b"\x89PNG\r\n\x1a\nsample-image"),
            filename="avatar.png",
        )
        self.assertEqual(
            self.main._avatar_content_type(valid_file), ("png", "image/png")
        )
        invalid_file = FileStorage(stream=BytesIO(b"not-an-image"), filename="bad.png")
        with self.assertRaises(ValueError):
            self.main._avatar_content_type(invalid_file)

        large_file = FileStorage(
            stream=BytesIO(b"\x89PNG\r\n\x1a\n" + b"x" * (5 * 1024 * 1024)),
            filename="large.png",
        )
        with self.assertRaises(ValueError):
            self.main._avatar_content_type(large_file)


if __name__ == "__main__":
    unittest.main()
