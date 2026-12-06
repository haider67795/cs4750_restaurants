"""My account: a signed-in user's profile, saved vendors, and reviews, with exports.

Security: every route needs a signed-in user, and every query filters on that
user's id from the session, so a user can only see or change their own rows.
Writes also need the form's CSRF token.
"""

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, url_for
from pymysql import MySQLError

from data_exports import EXPORT_FORMATS, download_export
from reviews import delete_review
from vendor_forms import require_vendor_submission, signed_in_user, vendor_form_token

PUBLIC_STATUSES = ("active", "imported", "demo")

PROFILE_SQL = "SELECT user_id, display_name, email, joined_at FROM `User` WHERE user_id = %s"

FAVORITES_SQL = """
SELECT v.vendor_id, v.name, v.vendor_type, v.listing_status, l.city, l.state, f.saved_at,
       (SELECT ROUND(AVG(r.rating), 1) FROM Review r WHERE r.vendor_id = v.vendor_id) AS average_rating,
       (SELECT COUNT(*) FROM Review r WHERE r.vendor_id = v.vendor_id) AS review_count
FROM Favorites f
JOIN Vendor v ON v.vendor_id = f.vendor_id
LEFT JOIN VendorBase b ON b.vendor_id = v.vendor_id
LEFT JOIN Location l ON l.location_id = b.location_id
WHERE f.user_id = %s
ORDER BY f.saved_at DESC, v.name, v.vendor_id
"""

MY_REVIEWS_SQL = """
SELECT r.review_id, r.vendor_id, v.name AS vendor_name, v.listing_status,
       r.rating, r.review_text, r.created_at, r.updated_at
FROM Review r JOIN Vendor v ON v.vendor_id = r.vendor_id
WHERE r.author_user_id = %s
ORDER BY r.created_at DESC, r.review_id DESC
"""

EXPORT_FIELDS = {
    "favorites": ["vendor_id", "name", "vendor_type", "city", "state", "average_rating", "review_count", "saved_at"],
    "reviews": ["review_id", "vendor_id", "vendor_name", "rating", "review_text", "created_at", "updated_at"],
}
EXPORT_SQL = {"favorites": FAVORITES_SQL, "reviews": MY_REVIEWS_SQL}


def create_account_blueprint(connect_database, type_label):
    account = Blueprint("account", __name__, url_prefix="/account")

    @account.before_request
    def require_sign_in():
        if signed_in_user() is None:
            if request.method == "GET":
                return redirect(url_for("auth.login_form", next=request.path))
            abort(401, description="Sign in before making changes.")
        return None

    @account.get("/")
    def overview():
        user_id = signed_in_user()
        try:
            with connect_database() as connection, connection.cursor() as cursor:
                cursor.execute(PROFILE_SQL, (user_id,))
                profile = cursor.fetchone()
                cursor.execute(FAVORITES_SQL, (user_id,))
                favorites = cursor.fetchall()
                cursor.execute(MY_REVIEWS_SQL, (user_id,))
                reviews = cursor.fetchall()
        except (MySQLError, RuntimeError) as error:
            current_app.logger.error("Could not load account %d: %s", user_id, error)
            return render_template("account.html", unavailable=True), 503
        if profile is None:  # the account was removed after this session started
            abort(404)

        for vendor in favorites:
            vendor["name"] = vendor["name"].removeprefix("[DEMO] ")
            vendor["type_label"] = type_label(vendor["vendor_type"])
            vendor["listed"] = vendor["listing_status"] in PUBLIC_STATUSES
        for review in reviews:
            review["vendor_name"] = review["vendor_name"].removeprefix("[DEMO] ")
            review["review_text"] = (review["review_text"] or "").removeprefix("[DEMO REVIEW]").strip()
            review["listed"] = review["listing_status"] in PUBLIC_STATUSES
        return render_template(
            "account.html", profile=profile, favorites=favorites, reviews=reviews,
            vendor_csrf_token=vendor_form_token(),
        )

    @account.post("/favorites/<int:vendor_id>/remove")
    def remove_favorite(vendor_id):
        user_id = require_vendor_submission()
        try:
            with connect_database() as connection, connection.cursor() as cursor:
                cursor.execute("DELETE FROM Favorites WHERE user_id = %s AND vendor_id = %s", (user_id, vendor_id))
        except (MySQLError, RuntimeError) as error:
            current_app.logger.error("Could not remove favorite %d: %s", vendor_id, error)
            flash("Could not remove that vendor. Try again.", "error")
        else:
            flash("Removed from your saved vendors.", "success")
        return redirect(url_for("account.overview", _anchor="favorites"), 303)

    @account.post("/reviews/<int:review_id>/delete")
    def remove_review(review_id):
        user_id = require_vendor_submission()
        try:
            with connect_database() as connection, connection.cursor() as cursor:
                connection.begin()
                cursor.execute(
                    "SELECT vendor_id FROM Review WHERE review_id = %s AND author_user_id = %s FOR UPDATE",
                    (review_id, user_id),
                )
                row = cursor.fetchone()
                if row is None:
                    connection.rollback()
                    abort(404)
                delete_review(cursor, review_id, row["vendor_id"], user_id)
                connection.commit()
        except (MySQLError, RuntimeError) as error:
            current_app.logger.error("Could not delete review %d: %s", review_id, error)
            flash("Could not delete that review. Try again.", "error")
        else:
            flash("Review deleted.", "success")
        return redirect(url_for("account.overview", _anchor="reviews"), 303)

    @account.get("/export/<any(favorites, reviews):dataset>.<fmt>")
    def export(dataset, fmt):
        if fmt not in EXPORT_FORMATS:
            abort(404)
        user_id = signed_in_user()
        try:
            with connect_database() as connection, connection.cursor() as cursor:
                cursor.execute(EXPORT_SQL[dataset], (user_id,))
                rows = cursor.fetchall()
        except (MySQLError, RuntimeError) as error:
            current_app.logger.error("Could not export %s for user %d: %s", dataset, user_id, error)
            abort(503, description="Could not prepare your download. Try again.")
        return download_export(f"curbside-my-{dataset}", {dataset: (EXPORT_FIELDS[dataset], rows)}, fmt)

    return account
