from __future__ import annotations

import hmac
import os
import re
import secrets
import sqlite3
from datetime import datetime, timezone
from functools import wraps
from getpass import getpass
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote_plus

from flask import (
    Flask,
    abort,
    flash,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
    url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash

from seed_data import SEEDED_PROPERTIES

BASE_DIR = Path(__file__).resolve().parent
IMAGE_DIR = BASE_DIR / "images"
SCHEMA_FILE = BASE_DIR / "schema.sql"
ALLOWED_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
PHONE_PATTERN = re.compile(r"^[+0-9().\-\s]+$")


def connect_database(database_path: str | Path) -> sqlite3.Connection:
    connection = sqlite3.connect(str(database_path), timeout=15)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA busy_timeout = 15000")
    return connection


def initialize_database(database_path: str | Path) -> None:
    path = Path(database_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = connect_database(path)
    try:
        connection.executescript(SCHEMA_FILE.read_text(encoding="utf-8"))
        connection.execute("BEGIN IMMEDIATE")
        seed_record = connection.execute(
            "SELECT value FROM app_meta WHERE key = 'initial_properties_seeded'"
        ).fetchone()
        if seed_record is None:
            count = connection.execute("SELECT COUNT(*) FROM properties").fetchone()[0]
            if count == 0:
                connection.executemany(
                    """
                    INSERT INTO properties (
                        slug, legacy_path, name, category, address, phone,
                        image_filename, details, featured, published
                    )
                    VALUES (
                        :slug, :legacy_path, :name, :category, :address, :phone,
                        :image_filename, :details, :featured, :published
                    )
                    """,
                    SEEDED_PROPERTIES,
                )
            connection.execute(
                """
                INSERT INTO app_meta (key, value)
                VALUES ('initial_properties_seeded', ?)
                """,
                (current_time(),),
            )
        connection.commit()
    finally:
        connection.close()


def current_time() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug or "property"


def google_maps_url(address: str) -> str:
    return (
        "https://www.google.com/maps/search/?api=1&query="
        f"{quote_plus(address.strip())}"
    )


def telephone_uri(phone: str) -> str:
    digits = re.sub(r"\D", "", phone)
    return f"+{digits}" if phone.strip().startswith("+") else digits


def image_choices() -> list[str]:
    if not IMAGE_DIR.is_dir():
        return []
    return sorted(
        path.name
        for path in IMAGE_DIR.iterdir()
        if path.is_file()
        and path.suffix.lower() in ALLOWED_IMAGE_EXTENSIONS
        and path.name.lower() != "welcome-tree.png"
    )


def create_app(test_config: dict[str, Any] | None = None) -> Flask:
    secret_key = os.environ.get("DORMDINE_SECRET_KEY")
    is_production = os.environ.get("DORMDINE_ENV", "").lower() == "production"
    if not secret_key and is_production:
        raise RuntimeError("Set DORMDINE_SECRET_KEY before running in production.")
    if not secret_key:
        secret_key = secrets.token_hex(32)

    default_database = os.environ.get(
        "DATABASE_PATH", str(BASE_DIR / "instance" / "dormdine.sqlite3")
    )
    app = Flask(__name__, static_folder="static", static_url_path="/static")
    app.add_template_filter(google_maps_url, "maps_url")
    app.add_template_filter(telephone_uri, "telephone_uri")
    app.config.from_mapping(
        SECRET_KEY=secret_key,
        DATABASE_PATH=default_database,
        MAX_CONTENT_LENGTH=64 * 1024,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=is_production,
    )
    if test_config:
        app.config.update(test_config)

    database_path = Path(app.config["DATABASE_PATH"])
    if not database_path.is_absolute():
        database_path = BASE_DIR / database_path
    app.config["DATABASE_PATH"] = str(database_path)
    initialize_database(database_path)

    def get_db() -> sqlite3.Connection:
        if "database" not in g:
            g.database = connect_database(app.config["DATABASE_PATH"])
        return g.database

    @app.teardown_appcontext
    def close_db(_error: BaseException | None = None) -> None:
        database = g.pop("database", None)
        if database is not None:
            database.close()

    def csrf_token() -> str:
        token = session.get("_csrf_token")
        if not token:
            token = secrets.token_urlsafe(32)
            session["_csrf_token"] = token
        return token

    @app.context_processor
    def inject_template_values() -> dict[str, Any]:
        return {
            "csrf_token": csrf_token,
            "admin_signed_in": bool(session.get("admin_id")),
        }

    @app.before_request
    def protect_form_posts() -> None:
        if request.method not in {"POST", "PUT", "PATCH", "DELETE"}:
            return
        expected = session.get("_csrf_token", "")
        supplied = request.form.get("_csrf_token", "")
        if not expected or not supplied or not hmac.compare_digest(expected, supplied):
            abort(400, description="Form expired or invalid. Reload the page and try again.")

    def public_properties(category: str | None = None) -> list[dict[str, Any]]:
        query = "SELECT * FROM properties WHERE published = 1"
        parameters: tuple[Any, ...] = ()
        if category:
            query += " AND category = ?"
            parameters = (category,)
        query += " ORDER BY name COLLATE NOCASE"
        return [dict(row) for row in get_db().execute(query, parameters).fetchall()]

    def find_public_property(slug: str) -> dict[str, Any] | None:
        row = get_db().execute(
            "SELECT * FROM properties WHERE slug = ? AND published = 1", (slug,)
        ).fetchone()
        return dict(row) if row else None

    def render_property(property_data: dict[str, Any]):
        reviews = get_db().execute(
            """
            SELECT name, rating, review_text, created_at
            FROM reviews
            WHERE property_id = ? AND status = 'approved'
            ORDER BY created_at DESC, id DESC
            """,
            (property_data["id"],),
        ).fetchall()
        return render_template(
            "property_detail.html",
            property=property_data,
            reviews=reviews,
        )

    def admin_required(view: Callable[..., Any]) -> Callable[..., Any]:
        @wraps(view)
        def wrapped(*args: Any, **kwargs: Any):
            admin_id = session.get("admin_id")
            if not admin_id:
                return redirect(url_for("admin_login", next=request.path))
            admin = get_db().execute(
                "SELECT id, username FROM admins WHERE id = ?", (admin_id,)
            ).fetchone()
            if admin is None:
                session.clear()
                return redirect(url_for("admin_login"))
            return view(*args, **kwargs)

        return wrapped

    def get_property_form_values(form: Any) -> dict[str, Any]:
        return {
            "name": form.get("name", "").strip(),
            "category": form.get("category", "").strip(),
            "address": form.get("address", "").strip(),
            "phone": form.get("phone", "").strip(),
            "image_filename": form.get("image_filename", "").strip(),
            "details": form.get("details", "").strip(),
            "featured": 1 if form.get("featured") == "1" else 0,
            "published": 1 if form.get("published") == "1" else 0,
        }

    def validate_property(values: dict[str, Any]) -> list[str]:
        errors: list[str] = []
        if not values["name"]:
            errors.append("Enter a property name.")
        elif len(values["name"]) > 120:
            errors.append("Property names must be 120 characters or fewer.")
        if values["category"] not in {"hostel", "mess"}:
            errors.append("Choose Hostel or Mess.")
        if len(values["address"]) > 240:
            errors.append("Addresses must be 240 characters or fewer.")
        if len(values["phone"]) > 40:
            errors.append("Phone numbers must be 40 characters or fewer.")
        if len(values["details"]) > 3000:
            errors.append("Property details must be 3000 characters or fewer.")
        if values["published"]:
            for key, message in (
                ("address", "Add an address before publishing."),
                ("phone", "Add a phone number before publishing."),
                ("image_filename", "Choose a verified property photo before publishing."),
                ("details", "Add property details before publishing."),
            ):
                if not values[key]:
                    errors.append(message)
        if values["phone"]:
            digits = re.sub(r"\D", "", values["phone"])
            if not PHONE_PATTERN.fullmatch(values["phone"]) or not 7 <= len(digits) <= 15:
                errors.append("Enter a valid phone number.")
        if values["image_filename"] and values["image_filename"] not in image_choices():
            errors.append("Choose an existing property photo from the list.")
        return errors

    @app.get("/style.css")
    def site_stylesheet():
        return send_from_directory(BASE_DIR, "style.css")

    @app.get("/images/<path:filename>")
    def serve_image(filename: str):
        if Path(filename).name != filename:
            abort(404)
        path = IMAGE_DIR / filename
        if not path.is_file() or path.suffix.lower() not in (
            ALLOWED_IMAGE_EXTENSIONS | {".svg"}
        ):
            abort(404)
        return send_from_directory(IMAGE_DIR, filename)

    @app.get("/")
    @app.get("/index.html")
    def home():
        hostels = public_properties("hostel")
        messes = public_properties("mess")
        featured_hostels = [item for item in hostels if item["featured"]] or hostels[:3]
        featured_messes = [item for item in messes if item["featured"]] or messes[:3]
        return render_template(
            "home.html",
            featured_hostels=featured_hostels[:3],
            featured_messes=featured_messes[:3],
        )

    @app.get("/Hostels.html")
    def hostels():
        return render_template(
            "listing.html",
            title="Hostels",
            category="hostel",
            properties=public_properties("hostel"),
        )

    @app.get("/Mess.html")
    def messes():
        return render_template(
            "listing.html",
            title="Mess",
            category="mess",
            properties=public_properties("mess"),
        )

    @app.get("/property/<slug>")
    def property_detail(slug: str):
        property_data = find_public_property(slug)
        if property_data is None:
            abort(404)
        return render_property(property_data)

    @app.get("/<page_name>.html")
    def legacy_html(page_name: str):
        if page_name == "Contactus":
            return send_from_directory(BASE_DIR, "Contactus.html")
        if page_name == "user":
            return redirect(url_for("admin_login"))
        property_data = get_db().execute(
            """
            SELECT * FROM properties
            WHERE legacy_path = ? AND published = 1
            """,
            (f"{page_name}.html",),
        ).fetchone()
        if property_data is not None:
            return render_property(dict(property_data))
        abort(404)

    @app.get("/api/properties")
    def api_properties():
        category = request.args.get("category")
        if category and category not in {"hostel", "mess"}:
            return jsonify({"error": "category must be hostel or mess"}), 400
        items = public_properties(category)
        return jsonify(
            [
                {
                    "slug": item["slug"],
                    "name": item["name"],
                    "category": item["category"],
                    "address": item["address"],
                    "phone": item["phone"],
                    "image": url_for("serve_image", filename=item["image_filename"]),
                    "details": item["details"],
                }
                for item in items
            ]
        )

    @app.route("/PostQ.html", methods=["GET", "POST"])
    def question_form():
        properties = public_properties()
        selected = request.values.get("property", "").strip()
        if request.method == "POST":
            selected = request.form.get("property_slug", "").strip()
            property_data = find_public_property(selected)
            name = request.form.get("name", "").strip()
            email = request.form.get("email", "").strip()
            question = request.form.get("question", "").strip()
            errors = []
            if property_data is None:
                errors.append("Choose a listed hostel or mess.")
            if len(name) < 2 or len(name) > 80:
                errors.append("Enter your name.")
            if len(email) > 254 or not EMAIL_PATTERN.fullmatch(email):
                errors.append("Enter a valid email address.")
            if len(question) < 5 or len(question) > 2000:
                errors.append("Questions must be between 5 and 2000 characters.")
            if errors:
                for error in errors:
                    flash(error, "error")
                return render_template(
                    "question_form.html", properties=properties, selected=selected
                ), 400
            get_db().execute(
                """
                INSERT INTO questions (property_id, name, email, question)
                VALUES (?, ?, ?, ?)
                """,
                (property_data["id"], name, email, question),
            )
            get_db().commit()
            flash("Your question was sent privately to the DormDine team.", "success")
            return redirect(url_for("property_detail", slug=selected))
        return render_template(
            "question_form.html", properties=properties, selected=selected
        )

    @app.post("/property/<slug>/reviews")
    def submit_review(slug: str):
        property_data = find_public_property(slug)
        if property_data is None:
            abort(404)
        name = request.form.get("name", "").strip()
        review_text = request.form.get("review_text", "").strip()
        try:
            rating = int(request.form.get("rating", ""))
        except ValueError:
            rating = 0
        errors = []
        if len(name) < 2 or len(name) > 80:
            errors.append("Enter your name.")
        if rating not in range(1, 6):
            errors.append("Choose a rating from 1 to 5.")
        if len(review_text) < 10 or len(review_text) > 1200:
            errors.append("Reviews must be between 10 and 1200 characters.")
        if errors:
            for error in errors:
                flash(error, "error")
            return redirect(url_for("property_detail", slug=slug) + "#reviews")
        get_db().execute(
            """
            INSERT INTO reviews (property_id, name, rating, review_text)
            VALUES (?, ?, ?, ?)
            """,
            (property_data["id"], name, rating, review_text),
        )
        get_db().commit()
        flash("Thanks. Your review will appear after admin approval.", "success")
        return redirect(url_for("property_detail", slug=slug) + "#reviews")

    @app.get("/admin/login")
    @app.post("/admin/login")
    def admin_login():
        if session.get("admin_id"):
            return redirect(url_for("admin_dashboard"))
        if request.method == "POST":
            username = request.form.get("username", "").strip().lower()
            password = request.form.get("password", "")
            admin = get_db().execute(
                "SELECT id, password_hash FROM admins WHERE username = ?",
                (username,),
            ).fetchone()
            if admin and check_password_hash(admin["password_hash"], password):
                session.clear()
                session["admin_id"] = admin["id"]
                return redirect(url_for("admin_dashboard"))
            flash("Invalid username or password.", "error")
        return render_template("admin_login.html")

    @app.post("/admin/logout")
    @admin_required
    def admin_logout():
        session.clear()
        flash("You have signed out.", "success")
        return redirect(url_for("home"))

    @app.get("/admin")
    @admin_required
    def admin_dashboard():
        database = get_db()
        properties = database.execute(
            "SELECT * FROM properties ORDER BY published DESC, category, name COLLATE NOCASE"
        ).fetchall()
        questions = database.execute(
            """
            SELECT questions.*, properties.name AS property_name
            FROM questions JOIN properties ON properties.id = questions.property_id
            ORDER BY CASE questions.status WHEN 'new' THEN 0 ELSE 1 END,
                     questions.created_at DESC
            """
        ).fetchall()
        reviews = database.execute(
            """
            SELECT reviews.*, properties.name AS property_name
            FROM reviews JOIN properties ON properties.id = reviews.property_id
            ORDER BY CASE reviews.status WHEN 'pending' THEN 0 ELSE 1 END,
                     reviews.created_at DESC
            """
        ).fetchall()
        return render_template(
            "admin_dashboard.html",
            properties=properties,
            questions=questions,
            reviews=reviews,
        )

    @app.route("/admin/properties/new", methods=["GET", "POST"])
    @admin_required
    def admin_property_new():
        values = {
            "name": "",
            "category": "hostel",
            "address": "",
            "phone": "",
            "image_filename": "",
            "details": "",
            "featured": 0,
            "published": 0,
        }
        errors: list[str] = []
        if request.method == "POST":
            values = get_property_form_values(request.form)
            errors = validate_property(values)
            if not errors:
                database = get_db()
                base_slug = slugify(values["name"])
                slug = base_slug
                suffix = 2
                while database.execute(
                    "SELECT 1 FROM properties WHERE slug = ?", (slug,)
                ).fetchone():
                    slug = f"{base_slug}-{suffix}"
                    suffix += 1
                database.execute(
                    """
                    INSERT INTO properties (
                        slug, name, category, address, phone, image_filename,
                        details, featured, published, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        slug,
                        values["name"],
                        values["category"],
                        values["address"],
                        values["phone"],
                        values["image_filename"],
                        values["details"],
                        values["featured"],
                        values["published"],
                        current_time(),
                    ),
                )
                database.commit()
                flash("Property saved.", "success")
                return redirect(url_for("admin_dashboard"))
        return render_template(
            "admin_property_form.html",
            title="Add property",
            values=values,
            errors=errors,
            image_choices=image_choices(),
        )

    @app.route("/admin/properties/<int:property_id>/edit", methods=["GET", "POST"])
    @admin_required
    def admin_property_edit(property_id: int):
        database = get_db()
        row = database.execute(
            "SELECT * FROM properties WHERE id = ?", (property_id,)
        ).fetchone()
        if row is None:
            abort(404)
        values = dict(row)
        errors: list[str] = []
        if request.method == "POST":
            values = get_property_form_values(request.form)
            errors = validate_property(values)
            if not errors:
                database.execute(
                    """
                    UPDATE properties
                    SET name = ?, category = ?, address = ?, phone = ?,
                        image_filename = ?, details = ?, featured = ?,
                        published = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        values["name"],
                        values["category"],
                        values["address"],
                        values["phone"],
                        values["image_filename"],
                        values["details"],
                        values["featured"],
                        values["published"],
                        current_time(),
                        property_id,
                    ),
                )
                database.commit()
                flash("Property updated.", "success")
                return redirect(url_for("admin_dashboard"))
        return render_template(
            "admin_property_form.html",
            title="Edit property",
            values=values,
            errors=errors,
            image_choices=image_choices(),
        )

    @app.post("/admin/properties/<int:property_id>/delete")
    @admin_required
    def admin_property_delete(property_id: int):
        database = get_db()
        result = database.execute("DELETE FROM properties WHERE id = ?", (property_id,))
        if result.rowcount != 1:
            abort(404)
        database.commit()
        flash("Property and its related questions/reviews were deleted.", "success")
        return redirect(url_for("admin_dashboard"))

    @app.post("/admin/questions/<int:question_id>")
    @admin_required
    def admin_question_update(question_id: int):
        status = request.form.get("status", "")
        if status not in {"new", "resolved"}:
            abort(400)
        database = get_db()
        result = database.execute(
            "UPDATE questions SET status = ? WHERE id = ?", (status, question_id)
        )
        if result.rowcount != 1:
            abort(404)
        database.commit()
        flash("Question status updated.", "success")
        return redirect(url_for("admin_dashboard") + "#questions")

    @app.post("/admin/reviews/<int:review_id>")
    @admin_required
    def admin_review_update(review_id: int):
        status = request.form.get("status", "")
        if request.form.get("action") == "delete":
            result = get_db().execute(
                "DELETE FROM reviews WHERE id = ?", (review_id,)
            )
        elif status in {"pending", "approved", "rejected"}:
            result = get_db().execute(
                "UPDATE reviews SET status = ? WHERE id = ?", (status, review_id)
            )
        else:
            abort(400)
        if result.rowcount != 1:
            abort(404)
        get_db().commit()
        flash("Review updated.", "success")
        return redirect(url_for("admin_dashboard") + "#reviews")

    @app.cli.command("create-admin")
    def create_admin_command() -> None:
        username = input("Admin username: ").strip().lower()
        password = getpass("Admin password (at least 12 characters): ")
        confirmation = getpass("Confirm password: ")
        if not re.fullmatch(r"[a-z0-9_.-]{3,80}", username):
            raise SystemExit("Username must be 3-80 characters: letters, numbers, ., _ or -.")
        if len(password) < 12:
            raise SystemExit("Choose a password with at least 12 characters.")
        if password != confirmation:
            raise SystemExit("Passwords do not match.")
        database = connect_database(app.config["DATABASE_PATH"])
        try:
            database.execute(
                "INSERT INTO admins (username, password_hash) VALUES (?, ?)",
                (username, generate_password_hash(password)),
            )
            database.commit()
        except sqlite3.IntegrityError as error:
            raise SystemExit("That admin username already exists.") from error
        finally:
            database.close()
        print("Admin account created.")

    return app


app = create_app()


if __name__ == "__main__":
    app.run(debug=os.environ.get("DORMDINE_DEBUG") == "1")
