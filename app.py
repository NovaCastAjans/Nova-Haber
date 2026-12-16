
import os
import sqlite3
import hmac
from pathlib import Path
from datetime import datetime
from functools import wraps
from xml.sax.saxutils import escape

from flask import (
    Flask, render_template, request, redirect,
    url_for, session, flash, abort, Response
)
from flask_wtf.csrf import CSRFProtect
from werkzeug.utils import secure_filename
from dotenv import load_dotenv

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent
INSTANCE = BASE_DIR / "instance"
UPLOADS = BASE_DIR / "static" / "uploads"

INSTANCE.mkdir(exist_ok=True)
UPLOADS.mkdir(parents=True, exist_ok=True)

app = Flask(__name__)
app.config["SECRET_KEY"] = os.getenv("SECRET_KEY")
app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

if not app.config["SECRET_KEY"]:
    raise RuntimeError("SECRET_KEY .env dosyasinda tanimlanmamis!")

CSRFProtect(app)

ADMIN_USERNAME = os.getenv("ADMIN_USERNAME")
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD")

DB_PATH = INSTANCE / "nova.db"

ALLOWED_EXTENSIONS = {"jpg", "jpeg", "png", "webp"}

CATEGORIES = [
    "Gündem", "Kayseri", "Türkiye", "Dünya",
    "Magazin", "Medya", "Spor", "Teknoloji",
    "Ekonomi", "Kültür Sanat"
]


def get_db():
    db = sqlite3.connect(DB_PATH)
    db.row_factory = sqlite3.Row
    return db


def init_db():
    with get_db() as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS news (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                category TEXT NOT NULL,
                summary TEXT NOT NULL,
                content TEXT NOT NULL,
                image TEXT,
                created_at TEXT NOT NULL,
                published INTEGER DEFAULT 1
            )
        """)


init_db()


def admin_required(func):
    @wraps(func)
    def wrapper(*args, **kwargs):
        if not session.get("admin"):
            return redirect(url_for("admin_login"))
        return func(*args, **kwargs)
    return wrapper


def allowed_file(filename):
    return (
        "." in filename and
        filename.rsplit(".", 1)[1].lower() in ALLOWED_EXTENSIONS
    )


@app.route("/")
def index():
    kategori = request.args.get("kategori", "").strip()

    with get_db() as db:
        if kategori in CATEGORIES:
            haberler = db.execute("""
                SELECT * FROM news
                WHERE published = 1 AND category = ?
                ORDER BY id DESC
            """, (kategori,)).fetchall()
        else:
            haberler = db.execute("""
                SELECT * FROM news
                WHERE published = 1
                ORDER BY id DESC
            """).fetchall()

    return render_template(
        "index.html",
        haberler=haberler,
        secili_kategori=kategori
    )


@app.route("/hakkimizda")
def about():
    return render_template("about.html")


@app.route("/iletisim")
def contact():
    return render_template("contact.html")


@app.route("/yayin-ilkeleri")
def editorial():
    return render_template("editorial.html")


@app.route("/gizlilik-politikasi")
def privacy():
    return render_template("privacy.html")


@app.route("/kunye")
def imprint():
    return render_template("kunye.html")


@app.route("/haber/<int:news_id>")
def news_detail(news_id):
    with get_db() as db:
        haber = db.execute("""
            SELECT * FROM news
            WHERE id = ? AND published = 1
        """, (news_id,)).fetchone()

    if haber is None:
        abort(404)

    return render_template("news_detail.html", haber=haber)


@app.route("/admin", methods=["GET", "POST"])
def admin_login():
    if session.get("admin"):
        return redirect(url_for("dashboard"))

    if request.method == "POST":
        username = request.form.get("username", "")
        password = request.form.get("password", "")

        if (
            ADMIN_USERNAME and ADMIN_PASSWORD
            and hmac.compare_digest(username, ADMIN_USERNAME)
            and hmac.compare_digest(password, ADMIN_PASSWORD)
        ):
            session.clear()
            session["admin"] = True
            session.permanent = True
            return redirect(url_for("dashboard"))

        flash("Kullanıcı adı veya şifre hatalı.")

    return render_template("admin_login.html")


@app.route("/admin/panel")
@admin_required
def dashboard():
    with get_db() as db:
        haberler = db.execute("""
            SELECT * FROM news ORDER BY id DESC
        """).fetchall()

    return render_template("dashboard.html", haberler=haberler)


@app.route("/admin/haber-ekle", methods=["GET", "POST"])
@admin_required
def add_news():
    if request.method == "POST":
        title = request.form.get("title", "").strip()
        category = request.form.get("category", "").strip()
        summary = request.form.get("summary", "").strip()
        content = request.form.get("content", "").strip()

        if not all([title, category, summary, content]):
            flash("Bütün alanları doldurun.")
            return redirect(url_for("add_news"))

        if category not in CATEGORIES:
            abort(400)

        image_name = None
        image = request.files.get("image")

        if image and image.filename:
            if not allowed_file(image.filename):
                flash("Geçersiz fotoğraf formatı.")
                return redirect(url_for("add_news"))

            safe_name = secure_filename(image.filename)

            if not safe_name:
                abort(400)

            image_name = (
                datetime.now().strftime("%Y%m%d%H%M%S%f")
                + "_" + safe_name
            )

            image.save(UPLOADS / image_name)

        with get_db() as db:
            db.execute("""
                INSERT INTO news
                (title, category, summary, content, image, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (
                title, category, summary, content,
                image_name,
                datetime.now().strftime("%d.%m.%Y %H:%M")
            ))

        flash("Haber başarıyla yayınlandı.")
        return redirect(url_for("dashboard"))

    return render_template("news_form.html", haber=None)


@app.route("/admin/haber-duzenle/<int:news_id>", methods=["GET", "POST"])
@admin_required
def edit_news(news_id):
    with get_db() as db:
        haber = db.execute(
            "SELECT * FROM news WHERE id = ?",
            (news_id,)
        ).fetchone()

        if haber is None:
            abort(404)

        if request.method == "POST":
            title = request.form.get("title", "").strip()
            category = request.form.get("category", "").strip()
            summary = request.form.get("summary", "").strip()
            content = request.form.get("content", "").strip()

            if not all([title, category, summary, content]):
                flash("Bütün alanları doldurun.")
                return redirect(
                    url_for("edit_news", news_id=news_id)
                )

            if category not in CATEGORIES:
                abort(400)

            image_name = haber["image"]
            image = request.files.get("image")

            if image and image.filename:
                if not allowed_file(image.filename):
                    flash("Geçersiz fotoğraf formatı.")
                    return redirect(
                        url_for("edit_news", news_id=news_id)
                    )

                safe_name = secure_filename(image.filename)

                if not safe_name:
                    abort(400)

                image_name = (
                    datetime.now().strftime("%Y%m%d%H%M%S%f")
                    + "_" + safe_name
                )

                image.save(UPLOADS / image_name)

            db.execute("""
                UPDATE news
                SET title=?, category=?, summary=?,
                    content=?, image=?
                WHERE id=?
            """, (
                title, category, summary,
                content, image_name, news_id
            ))

            flash("Haber güncellendi.")
            return redirect(url_for("dashboard"))

    return render_template("news_form.html", haber=haber)


@app.route("/admin/haber-sil/<int:news_id>", methods=["POST"])
@admin_required
def delete_news(news_id):
    with get_db() as db:
        haber = db.execute(
            "SELECT image FROM news WHERE id=?",
            (news_id,)
        ).fetchone()

        if haber is None:
            abort(404)

        db.execute("DELETE FROM news WHERE id=?", (news_id,))

    if haber["image"]:
        image_path = UPLOADS / haber["image"]
        if image_path.is_file():
            image_path.unlink()

    flash("Haber silindi.")
    return redirect(url_for("dashboard"))


@app.route("/admin/cikis", methods=["POST"])
@admin_required
def admin_logout():
    session.clear()
    return redirect(url_for("admin_login"))


@app.route("/sitemap.xml")
def sitemap():
    with get_db() as db:
        haberler = db.execute("""
            SELECT id FROM news
            WHERE published = 1
            ORDER BY id DESC
        """).fetchall()

    urls = [
        url_for("index", _external=True),
        url_for("about", _external=True),
        url_for("contact", _external=True),
        url_for("editorial", _external=True),
        url_for("privacy", _external=True),
        url_for("imprint", _external=True)
    ]

    for haber in haberler:
        urls.append(url_for(
            "news_detail",
            news_id=haber["id"],
            _external=True
        ))

    xml = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
    ]

    for item in urls:
        xml.append(
            f"<url><loc>{escape(item)}</loc></url>"
        )

    xml.append("</urlset>")

    return Response(
        "\n".join(xml),
        mimetype="application/xml"
    )


@app.route("/robots.txt")
def robots():
    content = (
        "User-agent: *\n"
        "Allow: /\n"
        f"Sitemap: {url_for('sitemap', _external=True)}\n"
    )
    return Response(content, mimetype="text/plain")


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=False)

