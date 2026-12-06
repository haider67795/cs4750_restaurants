"""Registration, sign in, and sign out for Curbside."""

from hmac import compare_digest
from secrets import token_urlsafe
from urllib.parse import urlsplit

import bcrypt
from flask import Blueprint, abort, current_app, redirect, render_template, request, session, url_for
from pymysql import IntegrityError, MySQLError

from vendor_forms import signed_in_user

CSRF_KEY = "auth_csrf_token"
MIN_PASSWORD_LENGTH = 8
MAX_DISPLAY_NAME = 100
MAX_EMAIL = 255
MAX_PASSWORD_BYTES = 72

# Imported vendor-contact rows carry this marker instead of a usable hash.
NO_LOGIN_MARKER = "!IMPORTED_NO_LOGIN!"

# One message for a missing account and a bad password, so the form cannot be
# used to discover which email addresses are registered.
SIGN_IN_FAILED = "Email or password is incorrect."
AUTH_UNAVAILABLE = "Account services are temporarily unavailable. Try again in a moment."

INSERT_USER_SQL = """
INSERT INTO `User` (display_name, email, password_hash, joined_at)
VALUES (%s, %s, %s, UTC_TIMESTAMP())
"""

FIND_USER_SQL = """
SELECT user_id, password_hash FROM `User` WHERE email = %s
"""


def auth_form_token():
    """Return this session's CSRF token, creating one on first use."""
    if CSRF_KEY not in session:
        session[CSRF_KEY] = token_urlsafe(32)
    return session[CSRF_KEY]


def check_csrf():
    """Reject a POST whose token does not match the one held in the session."""
    expected = session.get(CSRF_KEY, "")
    provided = request.form.get(CSRF_KEY, "")
    if not expected or not compare_digest(provided.encode(), expected.encode()):
        abort(400, description="The form expired. Refresh the page and try again.")


def safe_next(value):
    """Allow only a local path as a post-login destination."""
    if not value or not value.startswith("/") or value.startswith("//"):
        return None
    parsed = urlsplit(value)
    if parsed.scheme or parsed.netloc:
        return None
    return value


def read_credentials():
    return {
        "email": request.form.get("email", "").strip().lower(),
        "password": request.form.get("password", ""),
    }


def read_register_form():
    form = {
        "display_name": request.form.get("display_name", "").strip(),
        "email": request.form.get("email", "").strip().lower(),
        "password": request.form.get("password", ""),
    }
    error = None
    if not form["display_name"] or len(form["display_name"]) > MAX_DISPLAY_NAME:
        error = f"Enter a display name of {MAX_DISPLAY_NAME} characters or fewer."
    elif "@" not in form["email"] or len(form["email"]) > MAX_EMAIL:
        error = "Enter a valid email address."
    elif len(form["password"]) < MIN_PASSWORD_LENGTH:
        error = f"Use at least {MIN_PASSWORD_LENGTH} characters."
    elif len(form["password"].encode("utf-8")) > MAX_PASSWORD_BYTES:
        error = "That password is too long. Try a shorter one."
    return form, error


def password_matches(password, stored_hash):
    """Verify a password against a stored bcrypt hash.

    Accepts PHP-style ``$2y$`` hashes from the seed data as well as ``$2b$``
    hashes written by this app. Imported rows with no usable hash never match.
    """
    if not stored_hash or stored_hash == NO_LOGIN_MARKER:
        return False
    if not stored_hash.startswith(("$2a$", "$2b$", "$2y$")):
        return False
    try:
        return bcrypt.checkpw(password.encode(), stored_hash.encode())
    except (ValueError, TypeError):
        return False


def start_session(user_id):
    """Drop any existing session and sign the user in."""
    session.clear()
    session["user_id"] = int(user_id)


def create_auth_blueprint(connect_database):
    auth = Blueprint("auth", __name__)

    @auth.app_context_processor
    def auth_context():
        """Expose sign-in state and a CSRF token to every template."""
        return {
            "current_user_id": signed_in_user(),
            "auth_csrf_token": auth_form_token(),
        }

    @auth.before_request
    def redirect_signed_in_user():
        if request.endpoint != "auth.logout" and signed_in_user() is not None:
            return redirect(url_for("vendor_directory"), 303)
        return None

    def show_register(form=None, error=None, status=200):
        return render_template(
            "auth/register.html",
            form=form or {"display_name": "", "email": ""},
            error=error,
            auth_csrf=auth_form_token(),
            min_password_length=MIN_PASSWORD_LENGTH,
        ), status

    def show_login(form=None, error=None, status=200, next_url=None):
        return render_template(
            "auth/login.html",
            form=form or {"email": ""},
            error=error,
            next_url=next_url,
            auth_csrf=auth_form_token(),
        ), status

    @auth.get("/register")
    def register_form():
        return show_register()

    @auth.post("/register")
    def register_submit():
        check_csrf()
        form, error = read_register_form()
        if error:
            return show_register(form, error, 400)

        hashed = bcrypt.hashpw(form["password"].encode(), bcrypt.gensalt()).decode()

        try:
            with connect_database() as connection, connection.cursor() as cursor:
                cursor.execute(INSERT_USER_SQL, (form["display_name"], form["email"], hashed))
                user_id = cursor.lastrowid
        except (MySQLError, RuntimeError) as error:
            if isinstance(error, IntegrityError) and error.args[:1] == (1062,):
                return show_register(form, "That email is already registered.", 400)
            current_app.logger.error("Signup database error: %s", type(error).__name__)
            return show_register(form, AUTH_UNAVAILABLE, 503)

        start_session(user_id)
        return redirect(url_for("vendor_directory"))

    @auth.get("/login")
    def login_form():
        return show_login(next_url=safe_next(request.args.get("next")))

    @auth.post("/login")
    def login_submit():
        check_csrf()
        next_url = safe_next(request.form.get("next"))
        form = read_credentials()
        if not form["email"] or not form["password"]:
            return show_login(form, SIGN_IN_FAILED, 400, next_url)

        try:
            with connect_database() as connection, connection.cursor() as cursor:
                cursor.execute(FIND_USER_SQL, (form["email"],))
                row = cursor.fetchone()
        except (MySQLError, RuntimeError) as error:
            current_app.logger.error("Sign-in database error: %s", type(error).__name__)
            return show_login(form, AUTH_UNAVAILABLE, 503, next_url)

        if row is None or not password_matches(form["password"], row["password_hash"]):
            return show_login(form, SIGN_IN_FAILED, 401, next_url)

        start_session(row["user_id"])
        return redirect(next_url or url_for("vendor_directory"))

    @auth.post("/logout")
    def logout():
        check_csrf()
        session.clear()
        return redirect(url_for("vendor_directory"))

    return auth
