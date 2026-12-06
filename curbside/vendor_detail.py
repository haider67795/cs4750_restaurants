import re
from datetime import datetime
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from flask import Blueprint, abort, current_app, redirect, render_template, request, url_for
from pymysql import MySQLError

from reviews import (
    MAX_REVIEW_LENGTH,
    delete_review,
    insert_review,
    latest_user_review_id,
    owned_review,
    read_review_form,
    update_review,
)
from vendor_forms import require_vendor_submission, signed_in_user, vendor_form_token

VENDOR_SQL = """
SELECT v.name, v.vendor_type, v.listing_status, v.description, v.phone_number, v.website_url,
       v.timezone, l.street_address, l.city, l.state, l.postal_code,
       DAYNAME(CONVERT_TZ(UTC_TIMESTAMP(), '+00:00', v.timezone)) AS local_day,
       TIME_TO_SEC(TIME(CONVERT_TZ(UTC_TIMESTAMP(), '+00:00', v.timezone))) AS local_seconds
FROM Vendor v
LEFT JOIN VendorBase b ON b.vendor_id = v.vendor_id
LEFT JOIN Location l ON l.location_id = b.location_id
WHERE v.vendor_id = %s AND v.listing_status IN ('active', 'imported', 'demo')
"""

PHOTOS_SQL = """
SELECT DISTINCT p.photo_id, p.image_url FROM Photo p
JOIN ReviewPhoto rp ON rp.photo_id = p.photo_id
WHERE p.vendor_id = %s AND p.caption LIKE '[IMPORTED]%%'
ORDER BY p.photo_id DESC LIMIT 4
"""

MENU_SQL = """
SELECT mi.item_name, mi.description, mi.price, mi.category, mi.availability_status,
       (SELECT p.image_url FROM MenuItemPhoto mp
        JOIN Photo p ON p.photo_id = mp.photo_id AND p.vendor_id = mi.vendor_id
        WHERE mp.menu_item_id = mi.menu_item_id ORDER BY p.photo_id DESC LIMIT 1) AS photo_url
FROM MenuItem mi WHERE mi.vendor_id = %s ORDER BY mi.category, mi.item_name, mi.menu_item_id
"""

HOURS_SQL = """
SELECT day_of_week, TIME_FORMAT(opening_time, '%%l:%%i %%p') AS opens,
       TIME_FORMAT(closing_time, '%%l:%%i %%p') AS closes,
       opening_time > closing_time AS overnight,
       TIME_TO_SEC(opening_time) AS opens_at, TIME_TO_SEC(closing_time) AS closes_at
FROM OperatingHours WHERE vendor_id = %s ORDER BY day_of_week, opening_time, hours_number
"""

STOPS_SQL = """
SELECT l.location_name, l.street_address, l.city, l.state,
       COALESCE(CONVERT_TZ(s.scheduled_start, '+00:00', %(timezone)s), s.scheduled_start) AS starts_at,
       COALESCE(CONVERT_TZ(s.scheduled_end, '+00:00', %(timezone)s), s.scheduled_end) AS ends_at
FROM OperatingStop s JOIN Location l ON l.location_id = s.location_id
WHERE s.vendor_id = %(vendor_id)s AND s.scheduled_end > UTC_TIMESTAMP()
  AND s.stop_status NOT IN ('cancelled', 'demo_cancelled')
ORDER BY s.scheduled_start, s.stop_id LIMIT 5
"""

REVIEWS_SQL = """
SELECT r.review_id, r.author_user_id, u.display_name, r.rating, r.review_text,
       UNIX_TIMESTAMP(r.created_at) AS created_epoch
FROM Review r JOIN `User` u ON u.user_id = r.author_user_id
WHERE r.vendor_id = %s
ORDER BY {order}
LIMIT %s OFFSET %s
"""

REVIEW_ORDERS = {
    "recent": "r.created_at DESC, r.review_id DESC",
    "highest": "r.rating DESC, r.created_at DESC, r.review_id DESC",
    "lowest": "r.rating, r.created_at DESC, r.review_id DESC",
}
REVIEWS_PER_PAGE = 4
WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
DISPLAY_WEEK = WEEKDAYS[6:] + WEEKDAYS[:6]
EASTERN_TIME = ZoneInfo("America/New_York")
REVIEW_NOTICES = {"posted": "Review posted.", "updated": "Review updated.", "deleted": "Review deleted."}

SAVE_FAVORITE_SQL = """
INSERT INTO Favorites (user_id, vendor_id)
SELECT u.user_id, v.vendor_id FROM Vendor v JOIN `User` u ON u.user_id = %s
WHERE v.vendor_id = %s AND v.listing_status IN ('active', 'imported', 'demo')
ON DUPLICATE KEY UPDATE saved_at = Favorites.saved_at
"""


def is_favorite(cursor, user_id, vendor_id):
    cursor.execute("SELECT 1 FROM Favorites WHERE user_id = %s AND vendor_id = %s", (user_id, vendor_id))
    return cursor.fetchone() is not None


def open_status(hours, local_day, now):
    """Describe whether the vendor is open at local time `now` (seconds since midnight)."""
    if local_day not in WEEKDAYS or now is None or not hours:
        return None
    today = WEEKDAYS.index(local_day)
    yesterday = WEEKDAYS[today - 1]
    for row in hours.get(yesterday, []):
        if row["overnight"] and now < row["closes_at"]:
            return {"open": True, "headline": "Open now", "detail": f"Closes at {row['closes']}"}
    for row in hours.get(local_day, []):
        if row["opens_at"] <= now and (row["overnight"] or now < row["closes_at"]):
            return {"open": True, "headline": "Open now", "detail": f"Closes at {row['closes']}"}

    headline = "Closed now" if hours.get(local_day) else "Closed today"
    later_today = [row for row in hours.get(local_day, []) if row["opens_at"] > now]
    if later_today:
        first = min(later_today, key=lambda row: row["opens_at"])
        return {"open": False, "headline": headline, "detail": f"Opens today at {first['opens']}"}
    for offset in range(1, 8):
        day = WEEKDAYS[(today + offset) % 7]
        if hours.get(day):
            first = min(hours[day], key=lambda row: row["opens_at"])
            when = "tomorrow" if offset == 1 else f"next {day}" if offset == 7 else day
            return {"open": False, "headline": headline, "detail": f"Opens {when} at {first['opens']}"}
    return None


PLACEHOLDER_CUISINES = {"cuisine unspecified", "unspecified"}


def capitalize_first(text):
    return text[:1].upper() + text[1:]


def tidy_display_text(vendor):
    """Strip seed-data markers and placeholders so they never reach the page."""
    if (vendor["description"] or "").startswith("[DEMO PLACEHOLDER]"):
        vendor["description"] = ""
    vendor["cuisines"] = [name for name in vendor["cuisines"] if name.strip().lower() not in PLACEHOLDER_CUISINES]
    for review in vendor["reviews"]:
        review["review_text"] = (review["review_text"] or "").removeprefix("[DEMO REVIEW]").strip()

    groups = []
    for item in vendor["menu"]:
        item["item_name"] = capitalize_first(item["item_name"].removeprefix("[DEMO] ").strip())
        item["description"] = (item["description"] or "").removeprefix("[DEMO] ").strip()
        label = capitalize_first((item["category"] or "Other").removeprefix("Demo ").strip()) or "Other"
        if groups and groups[-1]["label"] == label:
            groups[-1]["items"].append(item)
        else:
            groups.append({"label": label, "items": [item]})
    vendor["menu_groups"] = groups
    # Headings only help when a category actually groups several items.
    vendor["show_categories"] = len(groups) > 1 and any(len(group["items"]) > 1 for group in groups)


def load_vendor(cursor, vendor_id, sort, page):
    cursor.execute(VENDOR_SQL, (vendor_id,))
    vendor = cursor.fetchone()
    if vendor is None:
        return None

    cursor.execute(
        "SELECT c.cuisine_name FROM VendorCuisine vc JOIN Cuisine c ON c.cuisine_id = vc.cuisine_id "
        "WHERE vc.vendor_id = %s ORDER BY c.cuisine_name",
        (vendor_id,),
    )
    vendor["cuisines"] = [row["cuisine_name"] for row in cursor.fetchall()]

    cursor.execute(PHOTOS_SQL, (vendor_id,))
    vendor["photos"] = [row["image_url"] for row in cursor.fetchall()]
    cursor.execute(MENU_SQL, (vendor_id,))
    vendor["menu"] = cursor.fetchall()

    cursor.execute(HOURS_SQL, (vendor_id,))
    hours = {}
    for row in cursor.fetchall():
        hours.setdefault(row["day_of_week"], []).append(row)
    vendor["hours"] = hours
    vendor["week"] = [
        {"label": day[:3], "ranges": hours.get(day, []), "today": day == vendor["local_day"]}
        for day in DISPLAY_WEEK
    ]
    vendor["status"] = open_status(hours, vendor["local_day"], vendor["local_seconds"])

    cursor.execute(STOPS_SQL, {"vendor_id": vendor_id, "timezone": vendor["timezone"]})
    vendor["stops"] = cursor.fetchall()

    cursor.execute("SELECT AVG(rating) AS average, COUNT(*) AS total FROM Review WHERE vendor_id = %s", (vendor_id,))
    ratings = cursor.fetchone()
    average = ratings["average"]
    vendor["rating"] = f"{float(average):.1f}" if average is not None else ""
    vendor["stars"] = int(float(average) + 0.5) if average is not None else 0
    vendor["review_count"] = ratings["total"]
    vendor["review_pages"] = max(1, (ratings["total"] + REVIEWS_PER_PAGE - 1) // REVIEWS_PER_PAGE)
    vendor["review_page"] = min(page, vendor["review_pages"])
    cursor.execute(
        REVIEWS_SQL.format(order=REVIEW_ORDERS[sort]),
        (vendor_id, REVIEWS_PER_PAGE, (vendor["review_page"] - 1) * REVIEWS_PER_PAGE),
    )
    vendor["reviews"] = cursor.fetchall()
    return vendor


def create_vendor_detail_blueprint(connect_database, type_label, https_url):
    detail = Blueprint("vendors", __name__)

    @detail.app_template_filter("calendar_date")
    def calendar_date(value):
        return f"{value:%b} {value.day}, {value:%Y}"

    @detail.app_template_filter("review_eastern_time")
    def review_eastern_time(created_epoch):
        return datetime.fromtimestamp(created_epoch, tz=EASTERN_TIME)

    def render_vendor(vendor_id, *, editing=None, form=None, review_error=None, status=200):
        sort = request.args.get("review_sort", "recent")
        if sort not in REVIEW_ORDERS:
            sort = "recent"
        page = max(1, request.args.get("review_page", 1, type=int))
        user_id = signed_in_user()
        saved_vendor = False
        existing_review_id = None
        if editing is not None and user_id is None:
            abort(401, description="Sign in before editing a review.")
        try:
            with connect_database() as connection, connection.cursor() as cursor:
                vendor = load_vendor(cursor, vendor_id, sort, page)
                if vendor is not None and user_id is not None:
                    saved_vendor = is_favorite(cursor, user_id, vendor_id)
                    existing_review_id = latest_user_review_id(cursor, vendor_id, user_id)
                if vendor is not None and editing is not None:
                    saved = owned_review(cursor, editing, vendor_id, user_id)
                    if saved is None:
                        abort(404)
                    if form is None:
                        form = saved
        except (MySQLError, RuntimeError) as error:
            current_app.logger.error("Could not load vendor %d: %s", vendor_id, error)
            return render_template("vendor_detail.html", unavailable=True), 503

        if vendor is None:
            return render_template("vendor_detail.html", missing=True), 404
        vendor["name"] = vendor["name"].removeprefix("[DEMO] ")
        vendor["type_label"] = type_label(vendor["vendor_type"])
        vendor["website_url"] = https_url(vendor["website_url"] or "")
        # The seed uses reserved URLs and phone numbers for missing contact details.
        if vendor["website_url"] and urlsplit(vendor["website_url"]).hostname.endswith(".invalid"):
            vendor["website_url"] = ""
        if re.fullmatch(r"\+1-202-555-01\d{2}", vendor["phone_number"] or ""):
            vendor["phone_number"] = ""
        for item in vendor["menu"]:
            item["photo_url"] = https_url(item["photo_url"] or "")
        menu_photos = [item["photo_url"] for item in vendor["menu"] if item["photo_url"]]
        imported_photos = map(https_url, vendor["photos"])
        vendor["photos"] = list(dict.fromkeys(url for url in [*menu_photos, *imported_photos] if url))[:4]
        tidy_display_text(vendor)
        has_login = any(rule.rule == "/login" and "GET" in rule.methods for rule in current_app.url_map.iter_rules())
        return render_template(
            "vendor_detail.html",
            vendor=vendor,
            vendor_id=vendor_id,
            sort=sort,
            user_id=user_id,
            has_login=has_login,
            saved_vendor=saved_vendor,
            vendor_csrf_token=vendor_form_token() if user_id is not None else None,
            editing=editing,
            existing_review_id=existing_review_id,
            review_form=form or {"rating": "", "review_text": ""},
            max_review_length=MAX_REVIEW_LENGTH,
            review_error=review_error,
            review_notice=REVIEW_NOTICES.get(request.args.get("review_notice")) if user_id is not None else None,
        ), status

    @detail.get("/vendors/<int:vendor_id>")
    def show(vendor_id):
        return render_vendor(vendor_id, editing=request.args.get("edit_review", type=int))

    @detail.post("/vendors/<int:vendor_id>/favorite")
    def change_favorite(vendor_id):
        user_id = require_vendor_submission()
        action = request.form.get("action")
        if action not in {"save", "remove"}:
            abort(400, description="Choose whether to save or remove this vendor.")

        try:
            with connect_database() as connection, connection.cursor() as cursor:
                if action == "save":
                    cursor.execute(SAVE_FAVORITE_SQL, (user_id, vendor_id))
                    if not cursor.rowcount and not is_favorite(cursor, user_id, vendor_id):
                        abort(404)
                else:
                    cursor.execute("DELETE FROM Favorites WHERE user_id = %s AND vendor_id = %s", (user_id, vendor_id))
        except (MySQLError, RuntimeError) as exc:
            current_app.logger.error("Could not update favorite for vendor %d: %s", vendor_id, exc)
            abort(503, description="Could not update your favorites. Try again.")

        return redirect(url_for("vendors.show", vendor_id=vendor_id, _anchor="favorite"), 303)

    @detail.post("/vendors/<int:vendor_id>/reviews")
    def post_review(vendor_id):
        user_id = require_vendor_submission()
        form, error = read_review_form()
        if error:
            return render_vendor(vendor_id, form=form, review_error=error, status=400)
        try:
            with connect_database() as connection, connection.cursor() as cursor:
                connection.begin()
                # Serialize submissions by this author so concurrent requests cannot both insert.
                cursor.execute("SELECT user_id FROM `User` WHERE user_id = %s FOR UPDATE", (user_id,))
                if cursor.fetchone() is None:
                    abort(404)
                existing_review_id = latest_user_review_id(cursor, vendor_id, user_id)
                if existing_review_id is None and insert_review(cursor, vendor_id, user_id, form) is None:
                    abort(404)
                connection.commit()
        except (MySQLError, RuntimeError) as exc:
            current_app.logger.error("Could not post review for vendor %d: %s", vendor_id, exc)
            return render_vendor(vendor_id, form=form, review_error="Could not post your review. Try again.", status=503)
        if existing_review_id is not None:
            return render_vendor(vendor_id, review_error="You already reviewed this vendor.", status=409)
        return redirect(url_for("vendors.show", vendor_id=vendor_id, review_notice="posted", _anchor="reviews"), 303)

    @detail.post("/vendors/<int:vendor_id>/reviews/<int:review_id>/edit")
    def edit_review(vendor_id, review_id):
        user_id = require_vendor_submission()
        form, error = read_review_form()
        if error:
            return render_vendor(vendor_id, editing=review_id, form=form, review_error=error, status=400)
        try:
            with connect_database() as connection, connection.cursor() as cursor:
                connection.begin()
                if owned_review(cursor, review_id, vendor_id, user_id, lock=True) is None:
                    abort(404)
                update_review(cursor, review_id, vendor_id, user_id, form)
                connection.commit()
        except (MySQLError, RuntimeError) as exc:
            current_app.logger.error("Could not update review %d: %s", review_id, exc)
            return render_vendor(vendor_id, editing=review_id, form=form, review_error="Could not update your review. Try again.", status=503)
        return review_redirect(vendor_id, "updated")

    @detail.post("/vendors/<int:vendor_id>/reviews/<int:review_id>/delete")
    def remove_review(vendor_id, review_id):
        user_id = require_vendor_submission()
        try:
            with connect_database() as connection, connection.cursor() as cursor:
                connection.begin()
                if owned_review(cursor, review_id, vendor_id, user_id, lock=True) is None:
                    abort(404)
                delete_review(cursor, review_id, vendor_id, user_id)
                connection.commit()
        except (MySQLError, RuntimeError) as exc:
            current_app.logger.error("Could not delete review %d: %s", review_id, exc)
            return render_vendor(vendor_id, review_error="Could not delete your review. Try again.", status=503)
        return review_redirect(vendor_id, "deleted")

    return detail


def review_redirect(vendor_id, notice):
    return redirect(
        url_for(
            "vendors.show", vendor_id=vendor_id, review_notice=notice,
            review_sort=request.args.get("review_sort"),
            review_page=request.args.get("review_page", type=int), _anchor="reviews",
        ),
        303,
    )
