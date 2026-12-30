import json
import os
import secrets
import sqlite3
import uuid
from contextlib import closing
from functools import wraps
from pathlib import Path
from typing import Any, Callable, TypeVar
from urllib.parse import urlparse

import bleach
import boto3
import markdown
from flask import (
    Flask,
    abort,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
    url_for,
)
from flask_wtf.csrf import CSRFProtect
from botocore.exceptions import BotoCoreError, ClientError
from werkzeug.security import check_password_hash, generate_password_hash

import sql


PROJECT_ROOT = Path(__file__).resolve().parent
ViewFunction = TypeVar("ViewFunction", bound=Callable[..., Any])
BIO_ALLOWED_TAGS = {
    "a", "blockquote", "br", "code", "del", "em", "h1", "h2", "h3",
    "h4", "h5", "h6", "hr", "li", "ol", "p", "pre", "strong", "ul",
}
AVATAR_TYPES = {
    ".gif": ("image/gif", (b"GIF87a", b"GIF89a")),
    ".jpeg": ("image/jpeg", (b"\xff\xd8\xff",)),
    ".jpg": ("image/jpeg", (b"\xff\xd8\xff",)),
    ".png": ("image/png", (b"\x89PNG\r\n\x1a\n",)),
    ".webp": ("image/webp", (b"RIFF",)),
}


def is_valid_media_url(value: str) -> bool:
    parsed = urlparse(value)
    if parsed.scheme:
        return parsed.scheme.lower() in {"http", "https"} and bool(parsed.netloc)
    return (
        value.startswith(("/static/", "/assets/"))
        and not value.startswith("//")
        and "\\" not in value
    )


def _validate_story_tree(node: Any, depth: int = 0) -> dict[str, Any]:
    if not isinstance(node, dict):
        raise ValueError("互動分支資料格式錯誤。")
    if depth > 5:
        raise ValueError("互動分支最多支援 5 層深度。")

    media_url = str(node.get("media_url", "")).strip()
    caption = str(node.get("caption", "")).strip()
    if not media_url:
        raise ValueError("互動分支的每個畫面都必須填寫圖片或 GIF 網址。")
    if not is_valid_media_url(media_url):
        raise ValueError("圖片網址僅接受 http(s) 網址或 /static、/assets 路徑。")

    if depth > 0:
        button_text = str(node.get("button_text", "")).strip()
        if not button_text:
            raise ValueError("每個分支都必須填寫按鈕文字。")
        if len(button_text) > 60:
            raise ValueError("按鈕文字不可超過 60 個字元。")
    else:
        button_text = ""

    raw_children = node.get("children") or []
    if not isinstance(raw_children, list) or len(raw_children) > 2:
        raise ValueError("每個畫面最多只能設定 2 個分支按鈕（二元樹）。")

    children = [_validate_story_tree(child, depth + 1) for child in raw_children]
    return {
        "button_text": button_text,
        "media_url": media_url,
        "caption": caption,
        "children": children,
    }


def _save_story_tree(node: dict[str, Any]) -> int:
    children = node["children"]
    node_id = sql.create_story_node(
        media_url=node["media_url"],
        caption=node["caption"],
        is_ending=(len(children) == 0),
    )
    for order, child in enumerate(children, start=1):
        child_id = _save_story_tree(child)
        sql.add_story_choice(
            from_node_id=node_id,
            button_text=child["button_text"],
            to_node_id=child_id,
            sort_order=order,
        )
    return node_id


def render_bio_markdown(bio: str) -> str:
    rendered = markdown.markdown(bio, extensions=["extra"])
    return bleach.clean(
        rendered,
        tags=BIO_ALLOWED_TAGS,
        attributes={"a": ["href", "title"]},
        protocols={"http", "https", "mailto"},
        strip=True,
    )


def _avatar_content_type(file: Any) -> tuple[str, str]:
    extension = Path(file.filename or "").suffix.lower()
    image_type = AVATAR_TYPES.get(extension)
    if image_type is None:
        raise ValueError("頭貼只接受 PNG、JPG、GIF 或 WEBP 圖片。")

    file.stream.seek(0, 2)
    size = file.stream.tell()
    file.stream.seek(0)
    if size > 5 * 1024 * 1024:
        raise ValueError("頭貼圖片不可超過 5 MB。")

    content_type, signatures = image_type
    header = file.stream.read(12)
    file.stream.seek(0)
    valid_signature = any(header.startswith(signature) for signature in signatures)
    if extension == ".webp":
        valid_signature = header.startswith(b"RIFF") and header[8:12] == b"WEBP"
    if not valid_signature:
        raise ValueError("檔案內容不是有效的圖片格式。")
    return extension.lstrip("."), content_type


def upload_avatar_to_r2(file: Any, user_id: int) -> str:
    extension, content_type = _avatar_content_type(file)
    access_key = os.environ.get("R2_ACCESS_KEY_ID", "")
    secret_key = os.environ.get("R2_SECRET_ACCESS_KEY", "")
    if not access_key or not secret_key:
        raise RuntimeError(
            "尚未設定 R2_ACCESS_KEY_ID 與 R2_SECRET_ACCESS_KEY，請聯絡網站管理者。"
        )

    key = f"avatars/{user_id}/{uuid.uuid4().hex}.{extension}"
    client = boto3.client(
        "s3",
        endpoint_url=current_app.config["R2_ENDPOINT_URL"],
        region_name="auto",
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key,
    )
    file.stream.seek(0)
    try:
        client.upload_fileobj(
            file.stream,
            current_app.config["R2_BUCKET_NAME"],
            key,
            ExtraArgs={
                "ContentType": content_type,
                "CacheControl": "public, max-age=31536000",
            },
        )
    except (BotoCoreError, ClientError) as error:
        raise RuntimeError("頭貼上傳至 R2 失敗，請稍後再試。") from error

    return f"{current_app.config['R2_PUBLIC_BASE_URL'].rstrip('/')}/{key}"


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


def build_comment_tree(comments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    comment_by_id: dict[int, dict[str, Any]] = {}
    for comment in comments:
        node = dict(comment)
        node["children"] = []
        node["overflow_replies"] = []
        node["display_depth"] = 1
        node["can_reply"] = True
        comment_by_id[node["id"]] = node

    roots = []
    for node in comment_by_id.values():
        parent = comment_by_id.get(node["parent_id"])
        if parent is None:
            roots.append(node)
        else:
            parent["children"].append(node)

    def limit_depth(node: dict[str, Any], depth: int) -> None:
        node["display_depth"] = depth
        node["can_reply"] = depth < 3
        if depth < 3:
            for child in node["children"]:
                limit_depth(child, depth + 1)
            return

        pending = [
            (child, node["commenter_name"])
            for child in node["children"]
        ]
        node["children"] = []
        while pending:
            reply, replying_to = pending.pop(0)
            descendants = reply["children"]
            reply["children"] = []
            reply["display_depth"] = 3
            reply["can_reply"] = False
            reply["replying_to"] = replying_to
            reply["is_depth_capped"] = True
            node["overflow_replies"].append(reply)
            pending.extend(
                (child, reply["commenter_name"]) for child in descendants
            )

    for root in roots:
        limit_depth(root, 1)
    return roots


def create_app(test_config: dict[str, Any] | None = None) -> Flask:
    app = Flask(__name__)
    app.config.from_mapping(
        SECRET_KEY=os.environ.get("SECRET_KEY") or secrets.token_hex(32),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        MAX_CONTENT_LENGTH=6 * 1024 * 1024,
        R2_ENDPOINT_URL=os.environ.get(
            "R2_ENDPOINT_URL",
            "https://fa5e4d6d43e982de501e666fe60f447d.r2.cloudflarestorage.com",
        ),
        R2_BUCKET_NAME=os.environ.get("R2_BUCKET_NAME", "website-design-final"),
        R2_PUBLIC_BASE_URL=os.environ.get(
            "R2_PUBLIC_BASE_URL",
            "https://pub-7914161684ec48f5804abef5782cce58.r2.dev",
        ),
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

        post["comment_tree"] = build_comment_tree(post["comments"])
        return render_template(
            "content_template.html",
            post=post,
            comment_emojis=sql.COMMENT_EMOJIS,
        )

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

    @app.route("/account", methods=["GET", "POST"])
    @login_required
    def account_management():
        user = sql.get_user(session["user_id"])
        if user is None:
            abort(404)

        bio_value = user["bio"]
        if request.method == "POST":
            bio_value = request.form.get("bio", "").strip()
            avatar_file = request.files.get("avatar")

            if len(bio_value) > 100:
                flash("自介最多 100 字。", "danger")
            else:
                avatar_url = user["avatar_url"]
                if avatar_file is not None and avatar_file.filename:
                    try:
                        avatar_url = upload_avatar_to_r2(avatar_file, user["id"])
                    except (ValueError, RuntimeError) as error:
                        flash(str(error), "danger")
                    else:
                        if not sql.update_user_profile(
                            user["id"], bio_value, avatar_url
                        ):
                            abort(404)
                        flash("個人資料已更新。", "success")
                        return redirect(url_for("account_management"))
                else:
                    if not sql.update_user_profile(
                        user["id"], bio_value, avatar_url
                    ):
                        abort(404)
                    flash("個人資料已更新。", "success")
                    return redirect(url_for("account_management"))

        return render_template(
            "account.html",
            user=user,
            bio_value=bio_value,
            bio_preview=render_bio_markdown(bio_value),
        )

    @app.get("/users/<username>")
    def user_profile(username: str):
        user = sql.get_user_by_name(username)
        if user is None or user["status"] != "active":
            abort(404)
        user.pop("password_hash", None)
        return render_template(
            "user_profile.html",
            user=user,
            bio_html=render_bio_markdown(user["bio"]),
            is_own_profile=session.get("user_id") == user["id"],
        )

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

    @app.post("/posts/<int:post_id>/comments/<int:comment_id>/reactions")
    @login_required
    def react_to_comment(post_id: int, comment_id: int):
        emoji = request.form.get("emoji", "")
        try:
            sql.toggle_comment_reaction(
                post_id=post_id,
                comment_id=comment_id,
                user_id=session["user_id"],
                emoji=emoji,
            )
        except ValueError:
            abort(404)
        return redirect(url_for("post_detail", post_id=post_id))

    @app.post("/posts/<int:post_id>/comments/<int:comment_id>/report")
    @login_required
    def report_comment(post_id: int, comment_id: int):
        try:
            sql.create_comment_report(
                post_id=post_id,
                comment_id=comment_id,
                reporter_id=session["user_id"],
                reason=request.form.get("reason", ""),
            )
        except LookupError:
            abort(404)
        except ValueError as error:
            flash(str(error), "warning")
        else:
            flash("檢舉已送交管理員審查。", "success")
        return redirect(url_for("post_detail", post_id=post_id))

    @app.post("/posts/<int:post_id>/report")
    @login_required
    def report_post(post_id: int):
        try:
            sql.create_post_report(
                post_id=post_id,
                reporter_id=session["user_id"],
                reason=request.form.get("reason", ""),
            )
        except LookupError:
            abort(404)
        except ValueError as error:
            flash(str(error), "warning")
        else:
            flash("檢舉已送交管理員審查。", "success")
        return redirect(url_for("post_detail", post_id=post_id))

    @app.get("/admin")
    @admin_required
    def admin_dashboard():
        return render_template(
            "admin.html",
            stats=sql.get_dashboard_stats(),
            pending_report_count=len(sql.get_all_reports(status="pending")),
            users=sql.get_all_users(),
            posts=sql.get_all_posts(include_hidden=True),
            comments=sql.get_all_comments(),
        )

    @app.get("/admin/reports")
    @admin_required
    def admin_reports():
        status = request.args.get("status", "pending")
        if status not in sql.REPORT_STATUSES:
            abort(400)
        return render_template(
            "admin_reports.html",
            reports=sql.get_all_reports(status=status),
            selected_status=status,
            report_statuses=sql.REPORT_STATUSES,
        )

    @app.post("/admin/reports/<int:report_id>/status")
    @admin_required
    def change_report_status(report_id: int):
        status = request.form.get("status", "")
        report_type = request.form.get("report_type", "")
        if status not in sql.REPORT_STATUSES:
            abort(400)
        try:
            updated = sql.update_report_status(report_id, status, report_type)
        except ValueError:
            abort(400)
        if not updated:
            abort(404)
        flash("檢舉狀態已更新。", "success")
        return redirect(url_for("admin_reports", status=status))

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

    @app.get("/api/posts/<int:post_id>/nodes/<int:node_id>")
    def get_post_story_node(post_id: int, node_id: int):
        post = sql.get_post_detail(post_id)
        if post is None or post["root_node_id"] is None:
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
                (post["root_node_id"], node_id),
            ).fetchone()
        if reachable is None:
            abort(404)

        node = sql.get_node_with_choices(node_id)
        if node is None:
            abort(404)
        node["root_node_id"] = post["root_node_id"]
        return jsonify(node)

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
            media_mode = request.form.get("media_mode", "single")
            media_url = request.form.get("media_url", "").strip()
            caption = request.form.get("caption", "").strip()
            story_tree_raw = request.form.get("story_tree_json", "").strip()

            if not title:
                flash("請輸入文章標題。", "danger")
            elif media_mode == "tree":
                try:
                    parsed_tree = json.loads(story_tree_raw)
                    validated_tree = _validate_story_tree(parsed_tree)
                except (json.JSONDecodeError, ValueError) as error:
                    flash(str(error) if isinstance(error, ValueError) else "互動分支格式錯誤。", "danger")
                else:
                    root_node_id = _save_story_tree(validated_tree)
                    post_id = sql.create_post(
                        user_id=session["user_id"],
                        title=title,
                        content=content,
                        tags=tags,
                        root_node_id=root_node_id,
                    )
                    flash("互動式文章已發布。", "success")
                    return redirect(url_for("post_detail", post_id=post_id))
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
    
    return app

app = create_app()


if __name__ == "__main__":
    app.run(debug=os.environ.get("FLASK_DEBUG") == "1")