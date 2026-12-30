# 115-1-final-webdesign
115-1網頁程式設計期末專題

## SQLite 資料庫

本專案使用 Python 內建的 `sqlite3`，不需要額外安裝資料庫套件。執行以下指令會建立 `instance/app.db`：

```bash
python sql.py
```

可透過 `DATABASE_PATH` 環境變數指定其他資料庫檔案位置。程式中可使用 `get_db_connection()` 取得連線，使用完畢後請關閉連線；`init_db()` 目前只建立資料庫檔案，尚未建立資料表。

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
