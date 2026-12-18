import os
import hmac
import logging
import uuid
from pathlib import Path
from datetime import datetime
from functools import wraps
from xml.sax.saxutils import escape

import psycopg2
from psycopg2.extras import RealDictCursor
from supabase import create_client

from flask import (
    Flask, render_template, request, redirect,
    url_for, session, flash, abort, Response
)
from flask_wtf.csrf import CSRFProtect
from werkzeug.utils import secure_filename
from dotenv import load_dotenv

load_dotenv()

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent
UPLOADS = BASE_DIR / "static" / "uploads"
UPLOADS.mkdir(parents=True, exist_ok=True)

app = Flask(__name__)
app.config["SECRET_KEY"] = os.getenv("SECRET_KEY")
app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

if not app.config["SECRET_KEY"]:
    raise RuntimeError("SECRET_KEY .env dosyasinda tanimlanmamis!")

DATABASE_URL = os.getenv("DATABASE_URL")
if not DATABASE_URL:
    raise RuntimeError("DATABASE_URL .env dosyasinda tanimlanmamis!")

SUPABASE_URL = os.getenv("SUPABASE_URL")
SUPABASE_SECRET_KEY = os.getenv("SUPABASE_SECRET_KEY")
STORAGE_BUCKET = "haber-fotograflari"

if not SUPABASE_URL or not SUPABASE_SECRET_KEY:
    raise RuntimeError(
        "SUPABASE_URL veya SUPABASE_SECRET_KEY .env dosyasinda eksik!"
    )

try:
    supabase = create_client(SUPABASE_URL, SUPABASE_SECRET_KEY)
except Exception as exc:
    raise RuntimeError("Supabase istemcisi baslatilamadi. .env ayarlarini kontrol edin.") from exc

ADMIN_USERNAME = os.getenv("ADMIN_USERNAME")
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD")

CSRFProtect(app)

ALLOWED_EXTENSIONS = {"jpg", "jpeg", "png", "webp"}
MIME_TYPES = {
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "png": "image/png",
    "webp": "image/webp",
}

CATEGORIES = [
    "Gündem", "Kayseri", "Türkiye", "Dünya",
    "Magazin", "Medya", "Spor", "Teknoloji",
    "Ekonomi", "Kültür Sanat"
]


# -----------------------------
# SUPABASE POSTGRESQL BAĞLANTISI
# -----------------------------

class Database:
    def __enter__(self):
        self.connection = psycopg2.connect(
            DATABASE_URL,
            sslmode="require",
            connect_timeout=15
        )
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        try:
            if exc_type is None:
                self.connection.commit()
            else:
                self.connection.rollback()
        finally:
            self.connection.close()

    def execute(self, query, params=None):
        cursor = self.connection.cursor(cursor_factory=RealDictCursor)
        query = query.replace("?", "%s")
        cursor.execute(query, params or ())
        return cursor


def get_db():
    return Database()


# -----------------------------
# VERİTABANI TABLOSU
# -----------------------------

def init_db():
    with get_db() as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS news (
                id BIGSERIAL PRIMARY KEY,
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


# -----------------------------
# SUPABASE STORAGE YARDIMCILARI
# -----------------------------

def upload_image(file_storage):
    """Fotoğrafı Supabase Storage'a yükler ve nesne yolunu döndürür."""
    original_name = secure_filename(file_storage.filename or "")
    if not original_name or not allowed_file(original_name):
        raise ValueError("Geçersiz fotoğraf formatı. JPG, JPEG, PNG veya WEBP kullanın.")

    extension = original_name.rsplit(".", 1)[1].lower()
    object_path = f"news/{datetime.utcnow():%Y%m%d}/{uuid.uuid4().hex}.{extension}"
    file_bytes = file_storage.read()
    if not file_bytes:
        raise ValueError("Seçilen fotoğraf boş veya okunamadı.")

    supabase.storage.from_(STORAGE_BUCKET).upload(
        object_path,
        file_bytes,
        file_options={
            "content-type": MIME_TYPES[extension],
            "upsert": "false"
        }
    )
    return object_path


def remove_image(image_value):
    """Yeni Storage dosyalarını, varsa eski yerel dosyaları temizler."""
    if not image_value:
        return

    try:
        if image_value.startswith("news/"):
            supabase.storage.from_(STORAGE_BUCKET).remove([image_value])
        elif not image_value.startswith(("http://", "https://")):
            # Eski sürümden kalmış yerel fotoğraflar için geriye dönük destek.
            local_name = Path(image_value).name
            local_path = UPLOADS / local_name
            if local_path.is_file():
                local_path.unlink()
    except Exception:
        logger.exception("Fotoğraf silinirken hata oluştu: %s", image_value)


def image_url(image_value):
    """Şablonların kullanacağı herkese açık fotoğraf adresini üretir."""
    if not image_value:
        return ""

    if image_value.startswith(("http://", "https://")):
        return image_value

    if image_value.startswith("news/"):
        try:
            return supabase.storage.from_(STORAGE_BUCKET).get_public_url(image_value)
        except Exception:
            logger.exception("Fotoğraf URL'si alınamadı: %s", image_value)
            return ""

    # Eski yerel dosya isimleri için geriye dönük destek.
    return url_for("static", filename=f"uploads/{Path(image_value).name}")


app.jinja_env.globals["image_url"] = image_url


# -----------------------------
# YARDIMCI FONKSİYONLAR
# -----------------------------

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


# -----------------------------
# ANA SAYFA
# -----------------------------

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


# -----------------------------
# SABİT SAYFALAR
# -----------------------------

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


# -----------------------------
# HABER DETAYI
# -----------------------------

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


# -----------------------------
# YÖNETİCİ GİRİŞİ
# -----------------------------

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


# -----------------------------
# YÖNETİM PANELİ
# -----------------------------

@app.route("/admin/panel")
@admin_required
def dashboard():
    with get_db() as db:
        haberler = db.execute("""
            SELECT * FROM news
            ORDER BY id DESC
        """).fetchall()

    return render_template("dashboard.html", haberler=haberler)


# -----------------------------
# HABER EKLEME
# -----------------------------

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

        image_path = None
        image = request.files.get("image")

        try:
            if image and image.filename:
                image_path = upload_image(image)

            with get_db() as db:
                db.execute("""
                    INSERT INTO news
                    (title, category, summary, content, image, created_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                """, (
                    title,
                    category,
                    summary,
                    content,
                    image_path,
                    datetime.now().strftime("%d.%m.%Y %H:%M")
                ))
        except ValueError as exc:
            if image_path:
                remove_image(image_path)
            flash(str(exc))
            return redirect(url_for("add_news"))
        except Exception:
            if image_path:
                remove_image(image_path)
            logger.exception("Haber eklenirken hata oluştu.")
            flash("Haber kaydedilemedi. Supabase ve veritabanı ayarlarını kontrol edin.")
            return redirect(url_for("add_news"))

        flash("Haber başarıyla yayınlandı.")
        return redirect(url_for("dashboard"))

    return render_template("news_form.html", haber=None)


# -----------------------------
# HABER DÜZENLEME
# -----------------------------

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
            return redirect(url_for("edit_news", news_id=news_id))

        if category not in CATEGORIES:
            abort(400)

        old_image = haber["image"]
        new_image = old_image
        uploaded_image = None
        image = request.files.get("image")

        try:
            if image and image.filename:
                uploaded_image = upload_image(image)
                new_image = uploaded_image

            with get_db() as db:
                db.execute("""
                    UPDATE news
                    SET title = ?, category = ?, summary = ?,
                        content = ?, image = ?
                    WHERE id = ?
                """, (
                    title,
                    category,
                    summary,
                    content,
                    new_image,
                    news_id
                ))
        except ValueError as exc:
            if uploaded_image:
                remove_image(uploaded_image)
            flash(str(exc))
            return redirect(url_for("edit_news", news_id=news_id))
        except Exception:
            if uploaded_image:
                remove_image(uploaded_image)
            logger.exception("Haber güncellenirken hata oluştu.")
            flash("Haber güncellenemedi. Supabase ve veritabanı ayarlarını kontrol edin.")
            return redirect(url_for("edit_news", news_id=news_id))

        if uploaded_image and old_image and old_image != uploaded_image:
            remove_image(old_image)

        flash("Haber güncellendi.")
        return redirect(url_for("dashboard"))

    return render_template("news_form.html", haber=haber)


# -----------------------------
# HABER SİLME
# -----------------------------

@app.route("/admin/haber-sil/<int:news_id>", methods=["POST"])
@admin_required
def delete_news(news_id):
    with get_db() as db:
        haber = db.execute(
            "SELECT image FROM news WHERE id = ?",
            (news_id,)
        ).fetchone()

        if haber is None:
            abort(404)

        db.execute("DELETE FROM news WHERE id = ?", (news_id,))

    if haber["image"]:
        remove_image(haber["image"])

    flash("Haber silindi.")
    return redirect(url_for("dashboard"))


# -----------------------------
# YÖNETİCİ ÇIKIŞI
# -----------------------------

@app.route("/admin/cikis", methods=["POST"])
@admin_required
def admin_logout():
    session.clear()
    return redirect(url_for("admin_login"))


# -----------------------------
# SITEMAP
# -----------------------------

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
        urls.append(url_for("news_detail", news_id=haber["id"], _external=True))

    xml = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
    ]

    for item in urls:
        xml.append(f"<url><loc>{escape(item)}</loc></url>")

    xml.append("</urlset>")
    return Response("\n".join(xml), mimetype="application/xml")


# -----------------------------
# ROBOTS.TXT
# -----------------------------

@app.route("/robots.txt")
def robots():
    content = (
        "User-agent: *\n"
        "Allow: /\n"
        f"Sitemap: {url_for('sitemap', _external=True)}\n"
    )
    return Response(content, mimetype="text/plain")


# -----------------------------
# UYGULAMAYI ÇALIŞTIR
# -----------------------------

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=False)
