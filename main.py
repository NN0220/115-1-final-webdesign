import os
import secrets
import sqlite3
from contextlib import closing
from functools import wraps
from pathlib import Path
from typing import Any, Callable, TypeVar
from urllib.parse import urlparse

from flask import (
    Flask,
    abort,
    flash,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
    url_for,
)
from flask_wtf.csrf import CSRFProtect
from werkzeug.security import check_password_hash, generate_password_hash

import sql


PROJECT_ROOT = Path(__file__).resolve().parent
ViewFunction = TypeVar("ViewFunction", bound=Callable[..., Any])


def is_valid_media_url(value: str) -> bool:
    parsed = urlparse(value)
    if parsed.scheme:
        return parsed.scheme.lower() in {"http", "https"} and bool(parsed.netloc)
    return (
        value.startswith(("/static/", "/assets/"))
        and not value.startswith("//")
        and "\\" not in value
    )


def login_required(view: ViewFunction) -> ViewFunction:
    @wraps(view)
    def wrapped(*args: Any, **kwargs: Any) -> Any:
        user_id = session.get("user_id")
        user = sql.get_user(user_id) if user_id else None
        if user is None or user["status"] != "active":
            session.clear()
            flash("請先登入才能使用這項功能。", "warning")
            return redirect(url_for("login", next=request.full_path))
        return view(*args, **kwargs)

    return wrapped  # type: ignore[return-value]


def admin_required(view: ViewFunction) -> ViewFunction:
    @wraps(view)
    def wrapped(*args: Any, **kwargs: Any) -> Any:
        user = sql.get_user(session["user_id"]) if session.get("user_id") else None
        if user is None or user["role"] != "admin":
            abort(403)
        if user["status"] != "active":
            session.clear()
            abort(403)
        return view(*args, **kwargs)

    return wrapped  # type: ignore[return-value]


def create_app(test_config: dict[str, Any] | None = None) -> Flask:
    app = Flask(__name__)
    app.config.from_mapping(
        SECRET_KEY=os.environ.get("SECRET_KEY") or secrets.token_hex(32),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
    )
    if test_config:
        app.config.update(test_config)

    CSRFProtect(app)
    sql.init_db()

    @app.context_processor
    def inject_current_user() -> dict[str, Any]:
        user_id = session.get("user_id")
        return {"current_user": sql.get_user(user_id) if user_id else None}

    @app.get("/style/<path:filename>")
    def style_file(filename: str):
        return send_from_directory(PROJECT_ROOT / "style", filename)

    @app.get("/")
    def home():
        return render_template("home_page.html")

    @app.get("/posts")
    def post_list():
        keyword = request.args.get("q", "").strip() or None
        tag = request.args.get("tag", "").strip() or None
        return render_template(
            "posts.html",
            posts=sql.get_all_posts(keyword=keyword, tag=tag),
            keyword=keyword or "",
            selected_tag=tag or "",
        )

    @app.get("/posts/<int:post_id>")
    def post_detail(post_id: int):
        post = sql.get_post_detail(post_id)
        if post is None:
            abort(404)

        node_id = request.args.get("node_id", type=int)
        if node_id is not None:
            root_node_id = post["root_node_id"]
            if root_node_id is None:
                abort(404)
            with closing(sql.get_db_connection()) as connection:
                reachable = connection.execute(
                    """
                    WITH RECURSIVE reachable(node_id) AS (
                        SELECT ?
                        UNION
                        SELECT choice.to_node_id
                        FROM story_choices AS choice
                        JOIN reachable ON choice.from_node_id = reachable.node_id
                    )
                    SELECT 1 FROM reachable WHERE node_id = ?
                    """,
                    (root_node_id, node_id),
                ).fetchone()
            if reachable is None:
                abort(404)

            node = sql.get_node_with_choices(node_id)
            if node is None:
                abort(404)
            post["current_node"] = node

        return render_template("content_template.html", post=post)

    @app.route("/register", methods=["GET", "POST"])
    def register():
        if request.method == "POST":
            username = request.form.get("username", "").strip()
            password = request.form.get("password", "")
            confirmation = request.form.get("password_confirmation", "")

            if not 2 <= len(username) <= 32:
                flash("帳號長度需為 2 到 32 個字元。", "danger")
            elif len(password) < 8:
                flash("密碼至少需要 8 個字元。", "danger")
            elif password != confirmation:
                flash("兩次輸入的密碼不一致。", "danger")
            else:
                try:
                    user_id = sql.create_user(
                        username,
                        password_hash=generate_password_hash(password),
                    )
                except sqlite3.IntegrityError:
                    flash("這個帳號名稱已經有人使用。", "danger")
                else:
                    session.clear()
                    session["user_id"] = user_id
                    flash("註冊成功，歡迎加入！", "success")
                    return redirect(url_for("post_list"))

        return render_template("account_form.html", mode="register")

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if request.method == "POST":
            username = request.form.get("username", "").strip()
            password = request.form.get("password", "")
            user = sql.get_user_by_name(username)

            if (
                user is None
                or user["status"] != "active"
                or not user["password_hash"]
                or not check_password_hash(user["password_hash"], password)
            ):
                flash("帳號、密碼錯誤，或帳號目前無法使用。", "danger")
            else:
                session.clear()
                session["user_id"] = user["id"]
                flash("登入成功。", "success")
                return redirect(url_for("post_list"))

        return render_template("account_form.html", mode="login")

    @app.post("/logout")
    @login_required
    def logout():
        session.clear()
        flash("已安全登出。", "success")
        return redirect(url_for("home"))

    @app.route("/posts/new", methods=["GET", "POST"])
    @login_required
    def create_post():
        if request.method == "POST":
            title = request.form.get("title", "").strip()
            content = request.form.get("content", "").strip()
            tags = [
                tag.strip()
                for tag in request.form.get("tags", "").split(",")
                if tag.strip()
            ]
            media_url = request.form.get("media_url", "").strip()
            caption = request.form.get("caption", "").strip()

            if not title:
                flash("請輸入文章標題。", "danger")
            elif media_url and not is_valid_media_url(media_url):
                flash(
                    "圖片網址僅接受 http(s) 網址或 /static、/assets 路徑。",
                    "danger",
                )
            else:
                root_node_id = (
                    sql.create_story_node(media_url, caption, is_ending=True)
                    if media_url
                    else None
                )
                post_id = sql.create_post(
                    user_id=session["user_id"],
                    title=title,
                    content=content,
                    tags=tags,
                    root_node_id=root_node_id,
                )
                flash("文章已發布。", "success")
                return redirect(url_for("post_detail", post_id=post_id))

        return render_template("post_form.html")

    @app.post("/posts/<int:post_id>/comments")
    @login_required
    def create_comment(post_id: int):
        post = sql.get_post_detail(post_id)
        content = request.form.get("content", "").strip()
        parent_value = request.form.get("parent_id", "").strip()
        if post is None:
            abort(404)
        if not content:
            flash("留言內容不能為空。", "danger")
            return redirect(url_for("post_detail", post_id=post_id))

        try:
            parent_id = int(parent_value) if parent_value else None
            sql.add_comment(
                post_id=post_id,
                user_id=session["user_id"],
                content=content,
                parent_id=parent_id,
            )
        except (ValueError, sqlite3.IntegrityError):
            flash("留言回覆對象無效，請重新操作。", "danger")
        else:
            flash("留言已送出。", "success")
        return redirect(url_for("post_detail", post_id=post_id))

    @app.get("/admin")
    @admin_required
    def admin_dashboard():
        return render_template(
            "admin.html",
            stats=sql.get_dashboard_stats(),
            users=sql.get_all_users(),
            posts=sql.get_all_posts(include_hidden=True),
            comments=sql.get_all_comments(),
        )

    @app.post("/admin/users/<int:user_id>/status")
    @admin_required
    def change_user_status(user_id: int):
        status = request.form.get("status", "")
        if status not in {"active", "banned"}:
            abort(400)
        if user_id == session["user_id"] and status == "banned":
            flash("不能停權目前登入中的管理員。", "danger")
            return redirect(url_for("admin_dashboard"))
        if not sql.update_user_status(user_id, status):
            abort(404)
        flash("會員狀態已更新。", "success")
        return redirect(url_for("admin_dashboard"))

    @app.post("/admin/posts/<int:post_id>/status")
    @admin_required
    def change_post_status(post_id: int):
        status = request.form.get("status", "")
        if status not in {"published", "hidden"}:
            abort(400)
        if not sql.update_post_status(post_id, status):
            abort(404)
        flash("文章狀態已更新。", "success")
        return redirect(url_for("admin_dashboard"))

    @app.post("/admin/posts/<int:post_id>/delete")
    @admin_required
    def remove_post(post_id: int):
        if not sql.delete_post(post_id):
            abort(404)
        flash("文章及其留言已刪除。", "success")
        return redirect(url_for("admin_dashboard"))

    @app.post("/admin/comments/<int:comment_id>/delete")
    @admin_required
    def remove_comment(comment_id: int):
        if not sql.delete_comment(comment_id):
            abort(404)
        flash("留言已刪除。", "success")
        return redirect(url_for("admin_dashboard"))

    return app


app = create_app()


if __name__ == "__main__":
    app.run(debug=os.environ.get("FLASK_DEBUG") == "1")