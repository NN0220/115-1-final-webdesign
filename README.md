# 115-1-final-webdesign
115-1網頁程式設計期末專題

## SQLite 資料庫

本專案使用 Python 內建的 `sqlite3`，不需要額外安裝資料庫套件。執行以下指令會建立 `instance/app.db`：

```bash
python sql.py
```

這會建立資料表並加入一次性的互動貼文範例資料。再次執行不會重複新增範例。可透過 `DATABASE_PATH` 環境變數指定資料庫檔案位置。

### 資料表規劃

| 資料表 | 用途 | 關聯/主要內容 |
| --- | --- | --- |
| `users` | 會員、管理員與可裝扮頭像 | 帳號、密碼雜湊、角色、狀態、`avatar_config` JSON |
| `posts` | 一般與互動文章 | 作者、標題、內文、`tags` JSON、起始劇情節點、公開/隱藏狀態、時間 |
| `story_nodes` | 文章中的圖片/GIF 畫面 | 媒體路徑、說明文字、是否為結局 |
| `story_choices` | 畫面結束後的按鈕與跳轉 | 起始節點、按鈕文字、目標節點、排序 |
| `comments` | 貼文留言與回覆 | 貼文、留言者、內容、回覆對象、時間 |

`init_db()` 可安全重複呼叫，會建立上述資料表、外鍵與常用索引。JSON 欄位從查詢函式回傳時會轉成 Python 的 `dict` 或 `list`；查無資料的單筆查詢回傳 `None`。

### 常用函式

- 前台：`create_user()`、`get_user()`、`get_user_by_name()`、`update_avatar()`、`create_story_node()`、`add_story_choice()`、`create_post()`、`get_all_posts()`、`get_post_detail()`、`get_node_with_choices()`、`add_comment()`、`get_comments_by_post()`
- 後台：`get_all_users()`、`update_user_status()`、`get_all_posts(include_hidden=True)`、`get_post_detail(post_id, include_hidden=True)`、`update_post_status()`、`delete_post()`、`get_all_comments()`、`delete_comment()`、`get_dashboard_stats()`

`get_user()` 和 `get_all_users()` 不會回傳密碼雜湊；`get_user_by_name()` 會包含雜湊，僅供後端登入驗證使用。使用 `create_user()` 時，`password_hash` 必須傳入後端已安全雜湊的密碼，不要傳原始密碼。隱藏貼文預設不會出現在前台列表或單篇查詢中。

執行自動測試：

```bash
python -m unittest
```

## Flask 網站

目前 Flask 路由會使用 `templates/home_page.html` 作為首頁、`templates/posts.html` 顯示文章列表，以及 `templates/content_template.html` 顯示單篇文章、劇情選項與留言。登入/註冊、發文和管理後台也有對應的模板。

第一次啟動時先建立資料庫與範例文章，再啟動 Flask：

```bash
python sql.py
flask --app main run
```

使用者可瀏覽文章、註冊/登入、發文和留言；`/admin` 提供會員停權、文章隱藏/刪除、留言刪除與統計。管理員帳號不開放自行註冊，請由專案管理者用 `sql.create_user(..., role="admin")` 建立。正式部署請設定固定且保密的 `SECRET_KEY`；資料庫位置可用 `DATABASE_PATH` 設定。

1. project idea planning
- title:
    human reference
- descripition:
    網頁式互動文章
- what to do:
    線上的易於操作的互動式編輯器與發表平台
- User actions:
    發表互動式文章與觀影
- Admin actions:
    後臺觀測熱度與審核貼文

2. template selection
    - 使用者端:
    - - name:
        blog-post
    - - url:
        https://startbootstrap.com/template/blog-post
    - 後台:
    - - name:
        sb-admin-angular
    - - url:
        https://startbootstrap.com/template/sb-admin-angular
- why:
    基礎的框架方便續變更
    簡潔清晰的後台
