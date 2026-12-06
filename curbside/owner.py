"""Vendor owner tools: create a listing, then manage its details, cuisines, menu,
weekly hours, operating stops, food permits, and listing status.

Security: every page requires a signed-in user (session["user_id"], set by the
login feature). Every read checks the Manages table for that user, and every
write repeats the check inside the SQL statement itself
(``AND EXISTS (SELECT 1 FROM Manages ...)``), so a forged form cannot change a
vendor the user does not manage. These follow milestone 2 queries 20, 22-24,
27-34, 36, 38, 40, and 41.
"""
import csv
import io
import os
import re
from contextlib import contextmanager
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
from hmac import compare_digest
from secrets import token_urlsafe
from urllib.parse import urlsplit

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, session, url_for
from itsdangerous import BadData, URLSafeTimedSerializer
from pymysql import IntegrityError, MySQLError

from data_exports import EXPORT_FORMATS, download_export, export_preview

VENDOR_TYPES = {"restaurant": "Restaurant", "food_truck": "Food truck", "pop_up": "Pop-up"}
TIMEZONES = [
    "America/New_York", "America/Chicago", "America/Denver", "America/Phoenix",
    "America/Los_Angeles", "America/Anchorage", "Pacific/Honolulu",
]
DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
PUBLIC_STATUSES = {"active", "imported", "demo"}
AVAILABILITY = {"available": "Available", "unavailable": "Unavailable", "demo_available": "Available (demo)"}
STOP_STATUSES = {
    "scheduled": "Scheduled", "completed": "Completed", "cancelled": "Cancelled",
    "demo_scheduled": "Scheduled (demo)", "demo_completed": "Completed (demo)", "demo_cancelled": "Cancelled (demo)",
}
CSRF_KEY = "owner_csrf_token"
MENU_IMPORT_MAX_BYTES = 64 * 1024
MENU_IMPORT_MAX_ROWS = 100
MENU_IMPORT_REQUIRED = {"item_name", "price"}
MENU_IMPORT_FIELDS = MENU_IMPORT_REQUIRED | {"description", "category", "availability_status", "photo_url"}


# --------------------------------------------------------------------------- SQL

MANAGED_VENDORS_SQL = """
SELECT v.vendor_id, v.name, v.vendor_type, v.listing_status, m.management_role,
       (SELECT COUNT(*) FROM Review r WHERE r.vendor_id = v.vendor_id) AS review_count,
       (SELECT COUNT(*) FROM MenuItem mi WHERE mi.vendor_id = v.vendor_id) AS menu_count
FROM Manages m JOIN Vendor v ON v.vendor_id = m.vendor_id
WHERE m.user_id = %s
ORDER BY v.name, v.vendor_id
"""

MANAGED_VENDOR_SQL = """
SELECT v.vendor_id, v.name, v.description, v.vendor_type, v.phone_number, v.website_url,
       v.listing_status, v.timezone, v.created_at, m.management_role,
       b.location_id, l.location_name, l.street_address, l.city, l.state, l.postal_code,
       l.latitude, l.longitude
FROM Vendor v
JOIN Manages m ON m.vendor_id = v.vendor_id AND m.user_id = %s
LEFT JOIN VendorBase b ON b.vendor_id = v.vendor_id
LEFT JOIN Location l ON l.location_id = b.location_id
WHERE v.vendor_id = %s
"""

# Appended to writes so the ownership check happens in the same statement.
MANAGES = "EXISTS (SELECT 1 FROM Manages m WHERE m.vendor_id = {table}.vendor_id AND m.user_id = %s)"

MENU_SQL = """
SELECT mi.menu_item_id, mi.item_name, mi.description, mi.price, mi.category, mi.availability_status,
       (SELECT p.image_url FROM MenuItemPhoto mp JOIN Photo p ON p.photo_id = mp.photo_id
        WHERE mp.menu_item_id = mi.menu_item_id ORDER BY p.photo_id DESC LIMIT 1) AS photo_url
FROM MenuItem mi WHERE mi.vendor_id = %s
ORDER BY mi.category, mi.item_name, mi.menu_item_id
"""

HOURS_SQL = """
SELECT hours_number, day_of_week, TIME_FORMAT(opening_time, '%%H:%%i') AS opens,
       TIME_FORMAT(closing_time, '%%H:%%i') AS closes
FROM OperatingHours WHERE vendor_id = %s
ORDER BY day_of_week, opening_time, hours_number
"""

STOPS_SQL = """
SELECT s.stop_id, s.stop_status, s.notes,
       CONVERT_TZ(s.scheduled_start, '+00:00', %(timezone)s) AS starts_at,
       CONVERT_TZ(s.scheduled_end, '+00:00', %(timezone)s) AS ends_at,
       l.location_name, l.street_address, l.city, l.state
FROM OperatingStop s JOIN Location l ON l.location_id = s.location_id
WHERE s.vendor_id = %(vendor_id)s AND {window}
ORDER BY s.scheduled_start {direction}, s.stop_id
LIMIT 15
"""

KNOWN_LOCATIONS_SQL = """
SELECT l.location_id, l.location_name, l.street_address, l.city, l.state
FROM Location l
WHERE l.location_id IN (
    SELECT location_id FROM VendorBase WHERE vendor_id = %s
    UNION
    SELECT location_id FROM OperatingStop WHERE vendor_id = %s
)
ORDER BY l.location_name, l.city, l.location_id
"""

PERMITS_SQL = """
SELECT permit_id, permit_number, issuing_authority, permit_type, issued_date, expiration_date, document_url
FROM FoodPermit WHERE vendor_id = %s ORDER BY expiration_date DESC, permit_id
"""

# Milestone 2 query 22: reviews of a vendor, visible only to its managers.
OWNER_REVIEWS_SQL = """
SELECT u.display_name, r.rating, r.review_text, UNIX_TIMESTAMP(r.created_at) AS created_epoch
FROM Review r
JOIN Manages m ON m.vendor_id = r.vendor_id AND m.user_id = %s
JOIN `User` u ON u.user_id = r.author_user_id
WHERE r.vendor_id = %s
ORDER BY r.created_at DESC, r.review_id DESC
LIMIT 5
"""

REVIEW_SUMMARY_SQL = "SELECT AVG(rating) AS average, COUNT(*) AS total FROM Review WHERE vendor_id = %s"

EXPORT_CUISINES_SQL = """
SELECT GROUP_CONCAT(c.cuisine_name ORDER BY c.cuisine_name SEPARATOR ', ') AS cuisines
FROM VendorCuisine vc JOIN Cuisine c ON c.cuisine_id = vc.cuisine_id WHERE vc.vendor_id = %s
"""
EXPORT_REVIEWS_SQL = """
SELECT r.review_id, u.display_name, r.rating, r.review_text, r.created_at, r.updated_at
FROM Review r JOIN `User` u ON u.user_id = r.author_user_id
WHERE r.vendor_id = %s ORDER BY r.created_at DESC, r.review_id DESC
"""
EXPORT_STOPS_SQL = """
SELECT s.stop_id, s.stop_status, s.notes, s.scheduled_start AS scheduled_start_utc,
       s.scheduled_end AS scheduled_end_utc, s.actual_start AS actual_start_utc,
       s.actual_end AS actual_end_utc, l.location_name, l.street_address, l.city, l.state,
       l.postal_code, l.latitude, l.longitude
FROM OperatingStop s JOIN Location l ON l.location_id = s.location_id
WHERE s.vendor_id = %s ORDER BY s.scheduled_start, s.stop_id
"""
EXPORT_SECTIONS = {
    "profile": "Vendor profile",
    "reviews": "Customer reviews",
    "stops": "Operating logs and stops",
    "menu": "Menu items",
}
EXPORT_QUERIES = {"reviews": EXPORT_REVIEWS_SQL, "stops": EXPORT_STOPS_SQL, "menu": MENU_SQL}


# ------------------------------------------------------------------ form reading

class FormError(ValueError):
    """A problem with submitted form data, shown to the user as-is."""


def text(name, label, *, max_len, required=False, fields=None):
    value = (request.form if fields is None else fields).get(name, "").strip()
    if required and not value:
        raise FormError(f"{label} is required.")
    if len(value) > max_len:
        raise FormError(f"{label} must be {max_len:,} characters or fewer.")
    return value or None


def choice(name, label, options, *, fields=None):
    value = (request.form if fields is None else fields).get(name, "")
    if value not in options:
        raise FormError(f"Choose a valid {label.lower()}.")
    return value


def https_link(name, label, *, fields=None):
    value = text(name, label, max_len=500, fields=fields)
    if value:
        try:
            parts = urlsplit(value)
        except ValueError:
            parts = None
        if not parts or parts.scheme != "https" or not parts.hostname or parts.username:
            raise FormError(f"{label} must be a full https:// link.")
    return value


def decimal_number(name, label, low, high, places, *, fields=None):
    raw = (request.form if fields is None else fields).get(name, "").strip()
    try:
        value = Decimal(raw).quantize(Decimal(1).scaleb(-places))
    except (InvalidOperation, ValueError):
        raise FormError(f"{label} must be a number.") from None
    if not value.is_finite() or not low <= value <= high:
        raise FormError(f"{label} must be between {low} and {high}.")
    return value


def clock(name, label):
    try:
        return time.fromisoformat(request.form.get(name, ""))
    except ValueError:
        raise FormError(f"Enter a valid time for {label.lower()}.") from None


def local_datetime(name, label):
    try:
        return datetime.fromisoformat(request.form.get(name, ""))
    except ValueError:
        raise FormError(f"Enter a valid date and time for {label.lower()}.") from None


def optional_date(name, label):
    raw = request.form.get(name, "").strip()
    if not raw:
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError:
        raise FormError(f"Enter a valid date for {label.lower()}.") from None


def read_location(prefix=""):
    return {
        "location_name": text(prefix + "location_name", "Location name", max_len=150),
        "street_address": text(prefix + "street_address", "Street address", max_len=255),
        "city": text(prefix + "city", "City", max_len=100, required=True),
        "state": text(prefix + "state", "State", max_len=50),
        "postal_code": text(prefix + "postal_code", "ZIP code", max_len=20),
        "latitude": decimal_number(prefix + "latitude", "Latitude", -90, 90, 6),
        "longitude": decimal_number(prefix + "longitude", "Longitude", -180, 180, 6),
    }


def read_vendor_details():
    phone = text("phone_number", "Phone number", max_len=30)
    if phone and not re.fullmatch(r"[0-9+().\- ]{7,30}", phone):
        raise FormError("Phone number can only contain digits, spaces, and + ( ) - .")
    return {
        "name": text("name", "Name", max_len=150, required=True),
        "description": text("description", "Description", max_len=2000),
        "vendor_type": choice("vendor_type", "Vendor type", VENDOR_TYPES),
        "phone_number": phone,
        "website_url": https_link("website_url", "Website"),
        "timezone": choice("timezone", "Time zone", TIMEZONES),
    }


def read_cuisine_ids():
    ids = {int(value) for value in request.form.getlist("cuisine_id") if value.isdigit()}
    if len(ids) > 10:
        raise FormError("Choose up to 10 cuisines.")
    return sorted(ids)


def read_menu_item(fields=None):
    return {
        "item_name": text("item_name", "Item name", max_len=150, required=True, fields=fields),
        "description": text("description", "Description", max_len=2000, fields=fields),
        "price": decimal_number("price", "Price", 0, Decimal("99999.99"), 2, fields=fields),
        "category": text("category", "Category", max_len=100, fields=fields),
        "availability_status": choice("availability_status", "Availability", AVAILABILITY, fields=fields),
        "photo_url": https_link("photo_url", "Photo link", fields=fields),
    }


def menu_item_key(item):
    return item["item_name"].casefold(), (item["category"] or "").strip().casefold()


def read_menu_csv(upload):
    if upload is None or not upload.filename:
        raise FormError("Choose a CSV file.")
    data = upload.stream.read(MENU_IMPORT_MAX_BYTES + 1)
    if len(data) > MENU_IMPORT_MAX_BYTES:
        raise FormError("Choose a CSV file no larger than 64 KB.")
    try:
        source = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise FormError("Save the file as a UTF-8 CSV and try again.") from None

    reader = csv.reader(io.StringIO(source, newline=""), strict=True)
    items, seen = [], set()
    try:
        headers = next(reader, [])
        columns = set(headers)
        if not MENU_IMPORT_REQUIRED <= columns:
            raise FormError("Include the item_name and price column headers.")
        if len(headers) != len(columns) or columns - MENU_IMPORT_FIELDS:
            raise FormError("Use the supported column headers once each.")
        for row in reader:
            if not row:
                continue
            if len(items) >= MENU_IMPORT_MAX_ROWS:
                raise FormError("Import up to 100 menu items at a time.")
            if len(row) != len(headers):
                raise FormError(f"Line {reader.line_num}: The number of values must match the header.")
            fields = {name: value.strip() for name, value in zip(headers, row)}
            fields["availability_status"] = fields.get("availability_status") or "available"
            try:
                item = read_menu_item(fields)
            except FormError as error:
                raise FormError(f"Line {reader.line_num}: {error}") from error
            if item["item_name"].startswith(("=", "+", "-", "@")):
                raise FormError(f"Line {reader.line_num}: Item names cannot start with =, +, - or @.")
            key = menu_item_key(item)
            if key in seen:
                raise FormError(f"Line {reader.line_num}: This item name and category appear twice in the CSV.")
            seen.add(key)
            item["price"] = format(item["price"], "f")
            items.append(item)
    except csv.Error:
        raise FormError(f"Could not read the CSV near line {reader.line_num}. Check commas and quotation marks.") from None
    if not items:
        raise FormError("Add at least one menu item below the column headers.")
    return items


def read_hours():
    hours = {
        "day_of_week": choice("day_of_week", "Day", DAYS),
        "opening_time": clock("opening_time", "Opening time"),
        "closing_time": clock("closing_time", "Closing time"),
    }
    if hours["opening_time"] == hours["closing_time"]:
        raise FormError("Opening and closing times must be different.")
    return hours


def read_stop_times():
    starts = local_datetime("scheduled_start", "Start")
    ends = local_datetime("scheduled_end", "End")
    if ends <= starts:
        raise FormError("A stop must end after it starts.")
    return starts, ends


def read_permit():
    permit = {
        "permit_number": text("permit_number", "Permit number", max_len=100, required=True),
        "issuing_authority": text("issuing_authority", "Issuing authority", max_len=150, required=True),
        "permit_type": text("permit_type", "Permit type", max_len=100, required=True),
        "issued_date": optional_date("issued_date", "Issued date"),
        "expiration_date": optional_date("expiration_date", "Expiration date"),
        "document_url": https_link("document_url", "Document link"),
    }
    if permit["issued_date"] and permit["expiration_date"] and permit["expiration_date"] < permit["issued_date"]:
        raise FormError("A permit cannot expire before it was issued.")
    return permit


# ------------------------------------------------------------------- sessions

def signed_in_user():
    user_id = session.get("user_id")
    return user_id if type(user_id) is int and user_id > 0 else None


def owner_token():
    if CSRF_KEY not in session:
        session[CSRF_KEY] = token_urlsafe(32)
    return session[CSRF_KEY]


# ------------------------------------------------------------------ blueprint

def create_owner_blueprint(connect_database):
    owner = Blueprint("owner", __name__, url_prefix="/manage")

    @owner.record_once
    def configure_sessions(state):
        app = state.app
        if not app.secret_key and os.environ.get("SECRET_KEY"):
            app.secret_key = os.environ["SECRET_KEY"]

    @contextmanager
    def reading():
        connection = connect_database()
        try:
            with connection.cursor() as cursor:
                yield cursor
        finally:
            connection.close()

    @contextmanager
    def transaction():
        connection = connect_database()
        try:
            connection.begin()
            with connection.cursor() as cursor:
                yield cursor
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    def managed_vendor(cursor, vendor_id, user_id):
        cursor.execute(MANAGED_VENDOR_SQL, (user_id, vendor_id))
        vendor = cursor.fetchone()
        if vendor is None:
            abort(404)
        return vendor

    def back_to(vendor_id, anchor):
        return redirect(url_for("owner.dashboard", vendor_id=vendor_id, _anchor=anchor))

    def save(vendor_id, anchor, success, change):
        """Run a write in one transaction and report the outcome on the dashboard."""
        try:
            with transaction() as cursor:
                managed_vendor(cursor, vendor_id, request_user())
                change(cursor)
        except FormError as error:
            flash(str(error), "error")
        except IntegrityError as error:
            current_app.logger.warning("Owner change rejected for vendor %d: %s", vendor_id, error)
            flash("That conflicts with existing data. Check for duplicates and try again.", "error")
        except MySQLError as error:
            current_app.logger.error("Owner change failed for vendor %d: %s", vendor_id, error)
            # 1644: a trigger rejected the change; 3819: a CHECK constraint failed.
            if error.args and error.args[0] in (1644, 3819):
                flash(f"The database rejected that change: {error.args[1]}", "error")
            else:
                flash("Could not save your change. Try again in a moment.", "error")
        else:
            flash(success, "success")
        return back_to(vendor_id, anchor)

    def request_user():
        return signed_in_user()

    @owner.before_request
    def require_signed_in_owner():
        if signed_in_user() is None:
            return render_template("owner/sign_in_needed.html"), 401
        if request.method == "POST":
            if request.endpoint == "owner.import_menu":
                request.max_content_length = 160 * 1024
            expected = session.get(CSRF_KEY, "")
            provided = request.form.get(CSRF_KEY, "")
            if not expected or not compare_digest(provided.encode(), expected.encode()):
                flash("That form expired. Please try again.", "error")
                return redirect(url_for("owner.index"))
        return None

    @owner.context_processor
    def owner_template_values():
        values = {
            "vendor_types": VENDOR_TYPES, "timezones": TIMEZONES, "days": DAYS,
            "availability_options": AVAILABILITY, "stop_statuses": STOP_STATUSES,
            "public_statuses": PUBLIC_STATUSES,
        }
        if signed_in_user() is not None:
            values["owner_csrf"] = owner_token()
        return values

    # ---------------------------------------------------------------- pages

    @owner.get("/")
    def index():
        try:
            with reading() as cursor:
                cursor.execute(MANAGED_VENDORS_SQL, (signed_in_user(),))
                vendors = cursor.fetchall()
        except MySQLError as error:
            current_app.logger.error("Could not load managed vendors: %s", error)
            return render_template("owner/index.html", unavailable=True), 503
        return render_template("owner/index.html", vendors=vendors)

    def all_cuisines(cursor):
        cursor.execute("SELECT cuisine_id, cuisine_name FROM Cuisine ORDER BY cuisine_name")
        return cursor.fetchall()

    @owner.route("/new", methods=["GET", "POST"])
    def new_vendor():
        user_id = signed_in_user()
        form, error = request.form, None
        if request.method == "POST":
            try:
                details = read_vendor_details()
                location = read_location()
                cuisine_ids = read_cuisine_ids()
                with transaction() as cursor:
                    vendor_id = create_vendor(cursor, user_id, details, location, cuisine_ids)
            except FormError as problem:
                error = str(problem)
            except MySQLError as problem:
                current_app.logger.error("Could not create a vendor: %s", problem)
                error = "Could not create the listing. Try again in a moment."
            else:
                flash("Your listing is live. Add a menu, hours, and stops below.", "success")
                return redirect(url_for("owner.dashboard", vendor_id=vendor_id))
        try:
            with reading() as cursor:
                cuisines = all_cuisines(cursor)
        except MySQLError as problem:
            current_app.logger.error("Could not load cuisines: %s", problem)
            return render_template("owner/index.html", unavailable=True), 503
        selected = {int(value) for value in form.getlist("cuisine_id") if value.isdigit()}
        return render_template("owner/new_vendor.html", form=form, error=error,
                               cuisines=cuisines, selected=selected), 400 if error else 200

    @owner.get("/<int:vendor_id>")
    def dashboard(vendor_id):
        user_id = signed_in_user()
        try:
            with reading() as cursor:
                vendor = managed_vendor(cursor, vendor_id, user_id)
                cuisines = all_cuisines(cursor)
                cursor.execute("SELECT cuisine_id FROM VendorCuisine WHERE vendor_id = %s", (vendor_id,))
                selected = {row["cuisine_id"] for row in cursor.fetchall()}
                cursor.execute(MENU_SQL, (vendor_id,))
                menu = cursor.fetchall()
                cursor.execute(HOURS_SQL, (vendor_id,))
                hours = cursor.fetchall()
                stop_params = {"vendor_id": vendor_id, "timezone": vendor["timezone"]}
                cursor.execute(STOPS_SQL.format(window="s.scheduled_end >= UTC_TIMESTAMP()", direction="ASC"),
                               stop_params)
                upcoming = cursor.fetchall()
                cursor.execute(STOPS_SQL.format(window="s.scheduled_end < UTC_TIMESTAMP()", direction="DESC"),
                               stop_params)
                past = cursor.fetchall()
                cursor.execute(KNOWN_LOCATIONS_SQL, (vendor_id, vendor_id))
                locations = cursor.fetchall()
                cursor.execute(PERMITS_SQL, (vendor_id,))
                permits = cursor.fetchall()
                cursor.execute(REVIEW_SUMMARY_SQL, (vendor_id,))
                summary = cursor.fetchone()
                cursor.execute(OWNER_REVIEWS_SQL, (user_id, vendor_id))
                reviews = cursor.fetchall()
        except MySQLError as error:
            current_app.logger.error("Could not load owner dashboard for vendor %d: %s", vendor_id, error)
            return render_template("owner/index.html", unavailable=True), 503
        return render_template(
            "owner/dashboard.html", vendor=vendor, cuisines=cuisines, selected=selected, menu=menu,
            hours=hours, upcoming=upcoming, past=past, locations=locations, permits=permits,
            summary=summary, reviews=reviews, today=date.today(),
        )

    @owner.get("/<int:vendor_id>/export")
    def export_vendor(vendor_id):
        action = request.args.get("action", "preview")
        export_format = request.args.get("format", "json")
        if action not in {"preview", "download"} or export_format not in EXPORT_FORMATS:
            abort(400)
        selected = set(request.args.getlist("include"))
        if "action" not in request.args and "include" not in request.args:
            selected = {"profile", "reviews", "stops"}
        if selected - EXPORT_SECTIONS.keys():
            abort(400)

        datasets = {}
        try:
            with transaction() as cursor:
                vendor = managed_vendor(cursor, vendor_id, request_user())
                if "profile" in selected:
                    profile = {field: value for field, value in vendor.items() if field != "management_role"}
                    cursor.execute(EXPORT_CUISINES_SQL, (vendor_id,))
                    profile.update(cursor.fetchone())
                    datasets["profile"] = (tuple(profile), [profile])
                for section, query in EXPORT_QUERIES.items():
                    if section in selected:
                        cursor.execute(query, (vendor_id,))
                        datasets[section] = (tuple(column[0] for column in cursor.description), cursor.fetchall())
        except (MySQLError, RuntimeError) as error:
            current_app.logger.error("Could not export vendor %d: %s", vendor_id, error)
            abort(503)

        if action == "download" and datasets:
            return download_export(f"curbside-vendor-{vendor_id}", datasets, export_format)
        response = current_app.make_response(render_template(
            "export.html", title="Export your records", subtitle=vendor["name"],
            back_url=url_for("owner.dashboard", vendor_id=vendor_id), back_label="Back to vendor",
            sections=EXPORT_SECTIONS, selected=selected, export_format=export_format,
            preview=export_preview(datasets, export_format) if datasets else "",
            empty_selection=not datasets,
        ))
        response.cache_control.no_store = True
        if not datasets:
            response.status_code = 400
        return response

    # ------------------------------------------------------- vendor details

    @owner.post("/<int:vendor_id>/details")
    def update_details(vendor_id):
        user_id = signed_in_user()

        def change(cursor):
            details = read_vendor_details()
            location = read_location()
            cuisine_ids = read_cuisine_ids()
            # Milestone 2 query 34: update vendor contact details.
            cursor.execute(
                f"""UPDATE Vendor v SET v.name = %s, v.description = %s, v.vendor_type = %s,
                       v.phone_number = %s, v.website_url = %s, v.timezone = %s
                    WHERE v.vendor_id = %s AND {MANAGES.format(table='v')}""",
                (*details.values(), vendor_id, user_id),
            )
            current = managed_vendor(cursor, vendor_id, user_id)
            if any(current[key] != value for key, value in location.items()):
                # Locations can be shared by stops, so a changed address becomes a new row.
                location_id = insert_location(cursor, location)
                if current["location_id"] is None:
                    cursor.execute("INSERT INTO VendorBase (vendor_id, location_id) VALUES (%s, %s)",
                                   (vendor_id, location_id))
                else:
                    cursor.execute(
                        f"UPDATE VendorBase vb SET vb.location_id = %s "
                        f"WHERE vb.vendor_id = %s AND {MANAGES.format(table='vb')}",
                        (location_id, vendor_id, user_id),
                    )
            cursor.execute(
                f"DELETE FROM VendorCuisine WHERE vendor_id = %s AND {MANAGES.format(table='VendorCuisine')}",
                (vendor_id, user_id),
            )
            add_cuisines(cursor, vendor_id, cuisine_ids)

        return save(vendor_id, "details", "Listing details saved.", change)

    @owner.post("/<int:vendor_id>/status")
    def update_status(vendor_id):
        # Milestone 2 query 41: take a listing down (or put it back) without deleting its history.
        listed = request.form.get("action") == "relist"

        def change(cursor):
            cursor.execute(
                f"UPDATE Vendor v SET v.listing_status = %s WHERE v.vendor_id = %s AND {MANAGES.format(table='v')}",
                ("active" if listed else "inactive", vendor_id, signed_in_user()),
            )

        message = "Your listing is public again." if listed else "Your listing was taken down. It is hidden from the directory."
        return save(vendor_id, "status", message, change)

    # ------------------------------------------------------------------ menu

    @owner.route("/<int:vendor_id>/menu/import", methods=["GET", "POST"])
    def import_menu(vendor_id):
        user_id = request_user()
        try:
            with reading() as cursor:
                vendor = managed_vendor(cursor, vendor_id, user_id)
        except (MySQLError, RuntimeError) as error:
            current_app.logger.error("Could not load menu import for vendor %d: %s", vendor_id, error)
            return render_template("owner/index.html", unavailable=True), 503

        if request.method == "GET":
            return render_template("owner/import_menu.html", vendor=vendor)

        signer = URLSafeTimedSerializer(current_app.secret_key, salt="curbside-menu-import")
        try:
            if request.form.get("action") == "preview":
                items = read_menu_csv(request.files.get("menu_csv"))
                payload = signer.dumps({"vendor_id": vendor_id, "user_id": user_id, "items": items})
                return render_template("owner/import_menu.html", vendor=vendor, items=items, payload=payload)
            if request.form.get("action") != "confirm":
                abort(400)
            try:
                batch = signer.loads(request.form.get("payload", ""), max_age=900)
            except BadData:
                raise FormError("That preview expired or could not be verified. Upload the CSV again.") from None
            if batch["vendor_id"] != vendor_id or batch["user_id"] != user_id:
                abort(403)
            items = batch["items"]

            with transaction() as cursor:
                # Lock the vendor before checking current menu rows or writing the batch.
                cursor.execute(
                    f"SELECT v.vendor_id FROM Vendor v WHERE v.vendor_id = %s "
                    f"AND {MANAGES.format(table='v')} FOR UPDATE", (vendor_id, user_id),
                )
                if cursor.fetchone() is None:
                    abort(404)
                cursor.execute("SELECT item_name, category FROM MenuItem WHERE vendor_id = %s", (vendor_id,))
                existing = {menu_item_key(item) for item in cursor.fetchall()}
                for item in items:
                    if menu_item_key(item) in existing:
                        raise FormError(f'{item["item_name"]} already exists in that category. Check the CSV and try again.')
                    insert_menu_item(cursor, vendor_id, user_id, item)
        except FormError as error:
            return render_template("owner/import_menu.html", vendor=vendor, error=str(error)), 400
        except (MySQLError, RuntimeError) as error:
            current_app.logger.error("Menu import failed for vendor %d: %s", vendor_id, error)
            return render_template(
                "owner/import_menu.html", vendor=vendor, error="Could not import this menu. Try again in a moment."
            ), 503
        flash(f"Imported {len(items)} menu {'item' if len(items) == 1 else 'items'}.", "success")
        return back_to(vendor_id, "menu")

    @owner.post("/<int:vendor_id>/menu")
    def add_menu_item(vendor_id):
        user_id = signed_in_user()

        def change(cursor):
            insert_menu_item(cursor, vendor_id, user_id, read_menu_item())

        return save(vendor_id, "menu", "Menu item added.", change)

    @owner.post("/<int:vendor_id>/menu/<int:item_id>")
    def update_menu_item(vendor_id, item_id):
        user_id = signed_in_user()

        def change(cursor):
            item = read_menu_item()
            owned_menu_item(cursor, vendor_id, item_id)
            cursor.execute(
                f"""UPDATE MenuItem mi SET mi.item_name = %s, mi.description = %s, mi.price = %s,
                       mi.category = %s, mi.availability_status = %s
                    WHERE mi.menu_item_id = %s AND mi.vendor_id = %s AND {MANAGES.format(table='mi')}""",
                (item["item_name"], item["description"], item["price"], item["category"],
                 item["availability_status"], item_id, vendor_id, user_id),
            )
            if item["photo_url"]:
                add_menu_photo(cursor, vendor_id, item_id, user_id, item)

        return save(vendor_id, "menu", "Menu item updated.", change)

    @owner.post("/<int:vendor_id>/menu/<int:item_id>/delete")
    def delete_menu_item(vendor_id, item_id):
        user_id = signed_in_user()

        def change(cursor):
            owned_menu_item(cursor, vendor_id, item_id)
            # Milestone 2 query 40: remove photo links first so foreign keys stay valid.
            cursor.execute("SELECT photo_id FROM MenuItemPhoto WHERE menu_item_id = %s", (item_id,))
            photo_ids = [row["photo_id"] for row in cursor.fetchall()]
            cursor.execute("DELETE FROM MenuItemPhoto WHERE menu_item_id = %s", (item_id,))
            if photo_ids:
                marks = ", ".join(["%s"] * len(photo_ids))
                cursor.execute(
                    f"""DELETE FROM Photo WHERE photo_id IN ({marks}) AND vendor_id = %s
                        AND NOT EXISTS (SELECT 1 FROM ReviewPhoto rp WHERE rp.photo_id = Photo.photo_id)""",
                    (*photo_ids, vendor_id),
                )
            cursor.execute(
                f"DELETE FROM MenuItem WHERE menu_item_id = %s AND vendor_id = %s AND {MANAGES.format(table='MenuItem')}",
                (item_id, vendor_id, user_id),
            )

        return save(vendor_id, "menu", "Menu item deleted.", change)

    def owned_menu_item(cursor, vendor_id, item_id):
        cursor.execute("SELECT 1 FROM MenuItem WHERE menu_item_id = %s AND vendor_id = %s", (item_id, vendor_id))
        if cursor.fetchone() is None:
            abort(404)

    # ----------------------------------------------------------------- hours

    @owner.post("/<int:vendor_id>/hours")
    def add_hours(vendor_id):
        user_id = signed_in_user()

        def change(cursor):
            hours = read_hours()
            # hours_number is part of the key, so number new rows after the vendor's highest one.
            cursor.execute(
                "SELECT COALESCE(MAX(hours_number), 0) + 1 AS next_number FROM OperatingHours "
                "WHERE vendor_id = %s FOR UPDATE",
                (vendor_id,),
            )
            next_number = cursor.fetchone()["next_number"]
            cursor.execute(
                f"""INSERT INTO OperatingHours (vendor_id, hours_number, day_of_week, opening_time, closing_time)
                    SELECT v.vendor_id, %s, %s, %s, %s FROM Vendor v
                    WHERE v.vendor_id = %s AND {MANAGES.format(table='v')}""",
                (next_number, hours["day_of_week"], hours["opening_time"], hours["closing_time"], vendor_id, user_id),
            )

        return save(vendor_id, "hours", "Hours added.", change)

    @owner.post("/<int:vendor_id>/hours/<int:number>")
    def update_hours(vendor_id, number):
        def change(cursor):
            hours = read_hours()
            cursor.execute(
                f"""UPDATE OperatingHours h SET h.day_of_week = %s, h.opening_time = %s, h.closing_time = %s
                    WHERE h.vendor_id = %s AND h.hours_number = %s AND {MANAGES.format(table='h')}""",
                (hours["day_of_week"], hours["opening_time"], hours["closing_time"], vendor_id, number,
                 signed_in_user()),
            )

        return save(vendor_id, "hours", "Hours updated.", change)

    @owner.post("/<int:vendor_id>/hours/<int:number>/delete")
    def delete_hours(vendor_id, number):
        def change(cursor):
            cursor.execute(
                f"""DELETE FROM OperatingHours WHERE vendor_id = %s AND hours_number = %s
                    AND {MANAGES.format(table='OperatingHours')}""",
                (vendor_id, number, signed_in_user()),
            )

        return save(vendor_id, "hours", "Hours removed.", change)

    # ----------------------------------------------------------------- stops

    @owner.post("/<int:vendor_id>/stops")
    def add_stop(vendor_id):
        user_id = signed_in_user()

        def change(cursor):
            vendor = managed_vendor(cursor, vendor_id, user_id)
            starts, ends = read_stop_times()
            notes = text("notes", "Notes", max_len=1000)
            choice_value = request.form.get("location_id", "")
            if choice_value == "new":
                location_id = insert_location(cursor, read_location("stop_"))
            else:
                cursor.execute(KNOWN_LOCATIONS_SQL, (vendor_id, vendor_id))
                known = {str(row["location_id"]) for row in cursor.fetchall()}
                if choice_value not in known:
                    raise FormError("Choose one of your locations or add a new one.")
                location_id = int(choice_value)
            # Milestone 2 query 32: schedule a stop; times are entered in the vendor's time zone and stored in UTC.
            cursor.execute(
                f"""INSERT INTO OperatingStop (vendor_id, location_id, scheduled_start, scheduled_end, stop_status, notes)
                    SELECT v.vendor_id, %s, CONVERT_TZ(%s, %s, '+00:00'), CONVERT_TZ(%s, %s, '+00:00'), 'scheduled', %s
                    FROM Vendor v WHERE v.vendor_id = %s AND {MANAGES.format(table='v')}""",
                (location_id, starts, vendor["timezone"], ends, vendor["timezone"], notes, vendor_id, user_id),
            )

        return save(vendor_id, "stops", "Stop scheduled.", change)

    @owner.post("/<int:vendor_id>/stops/<int:stop_id>")
    def update_stop(vendor_id, stop_id):
        user_id = signed_in_user()

        def change(cursor):
            vendor = managed_vendor(cursor, vendor_id, user_id)
            starts, ends = read_stop_times()
            status = choice("stop_status", "Status", STOP_STATUSES)
            notes = text("notes", "Notes", max_len=1000)
            completed = status.endswith("completed")
            # A completed stop records when it actually ran; reopening one clears that.
            actuals = ("s.actual_start = COALESCE(s.actual_start, s.scheduled_start), "
                       "s.actual_end = COALESCE(s.actual_end, s.scheduled_end)") if completed else \
                      ("s.actual_start = NULL, s.actual_end = NULL" if not status.endswith("cancelled") else
                       "s.actual_start = s.actual_start")
            cursor.execute(
                f"""UPDATE OperatingStop s
                    SET s.scheduled_start = CONVERT_TZ(%s, %s, '+00:00'),
                        s.scheduled_end = CONVERT_TZ(%s, %s, '+00:00'),
                        s.stop_status = %s, s.notes = %s
                    WHERE s.stop_id = %s AND s.vendor_id = %s AND {MANAGES.format(table='s')}""",
                (starts, vendor["timezone"], ends, vendor["timezone"], status, notes, stop_id, vendor_id, user_id),
            )
            cursor.execute(
                f"UPDATE OperatingStop s SET {actuals} WHERE s.stop_id = %s AND s.vendor_id = %s "
                f"AND {MANAGES.format(table='s')}",
                (stop_id, vendor_id, user_id),
            )

        return save(vendor_id, "stops", "Stop updated.", change)

    # --------------------------------------------------------------- permits

    @owner.post("/<int:vendor_id>/permits")
    def add_permit(vendor_id):
        def change(cursor):
            permit = read_permit()
            # Milestone 2 query 38: record a food permit for a managed vendor.
            cursor.execute(
                f"""INSERT INTO FoodPermit (vendor_id, permit_number, issuing_authority, permit_type,
                                            issued_date, expiration_date, document_url)
                    SELECT v.vendor_id, %s, %s, %s, %s, %s, %s FROM Vendor v
                    WHERE v.vendor_id = %s AND {MANAGES.format(table='v')}""",
                (*permit.values(), vendor_id, signed_in_user()),
            )

        return save(vendor_id, "permits", "Permit added.", change)

    @owner.post("/<int:vendor_id>/permits/<int:permit_id>")
    def update_permit(vendor_id, permit_id):
        def change(cursor):
            permit = read_permit()
            cursor.execute(
                f"""UPDATE FoodPermit fp SET fp.permit_number = %s, fp.issuing_authority = %s, fp.permit_type = %s,
                       fp.issued_date = %s, fp.expiration_date = %s, fp.document_url = %s
                    WHERE fp.permit_id = %s AND fp.vendor_id = %s AND {MANAGES.format(table='fp')}""",
                (*permit.values(), permit_id, vendor_id, signed_in_user()),
            )

        return save(vendor_id, "permits", "Permit updated.", change)

    return owner


# ------------------------------------------------------------------ writes

def insert_location(cursor, location):
    cursor.execute(
        """INSERT INTO Location (location_name, street_address, city, state, postal_code, latitude, longitude)
           VALUES (%s, %s, %s, %s, %s, %s, %s)""",
        tuple(location.values()),
    )
    return cursor.lastrowid


def add_cuisines(cursor, vendor_id, cuisine_ids):
    if not cuisine_ids:
        return
    marks = ", ".join(["%s"] * len(cuisine_ids))
    cursor.execute(
        f"INSERT INTO VendorCuisine (vendor_id, cuisine_id) SELECT %s, cuisine_id FROM Cuisine WHERE cuisine_id IN ({marks})",
        (vendor_id, *cuisine_ids),
    )


def insert_menu_item(cursor, vendor_id, user_id, item):
    # Milestone 2 query 33: add a menu item only to a managed vendor.
    cursor.execute(
        f"""INSERT INTO MenuItem (vendor_id, item_name, description, price, category, availability_status)
            SELECT v.vendor_id, %s, %s, %s, %s, %s FROM Vendor v
            WHERE v.vendor_id = %s AND {MANAGES.format(table='v')}""",
        (item["item_name"], item["description"], item["price"], item["category"],
         item["availability_status"], vendor_id, user_id),
    )
    if not cursor.rowcount:
        abort(404)
    if item["photo_url"]:
        add_menu_photo(cursor, vendor_id, cursor.lastrowid, user_id, item)


def add_menu_photo(cursor, vendor_id, item_id, user_id, item):
    # Milestone 2 query 36. The check_menuitemphoto_insert trigger confirms the
    # photo and the menu item belong to the same vendor.
    cursor.execute(
        "INSERT INTO Photo (uploader_user_id, vendor_id, image_url, caption) VALUES (%s, %s, %s, %s)",
        (user_id, vendor_id, item["photo_url"], f"Menu photo: {item['item_name']}"[:255]),
    )
    cursor.execute("INSERT INTO MenuItemPhoto (photo_id, menu_item_id) VALUES (%s, %s)", (cursor.lastrowid, item_id))


def create_vendor(cursor, user_id, details, location, cuisine_ids):
    """Milestone 2 queries 27-30: a listing, its base location, its manager, and its cuisines, all at once."""
    cursor.execute(
        """INSERT INTO Vendor (name, description, vendor_type, phone_number, website_url, timezone,
                               listing_status, submitted_by_user_id)
           VALUES (%s, %s, %s, %s, %s, %s, 'active', %s)""",
        (*details.values(), user_id),
    )
    vendor_id = cursor.lastrowid
    location_id = insert_location(cursor, location)
    cursor.execute("INSERT INTO VendorBase (vendor_id, location_id) VALUES (%s, %s)", (vendor_id, location_id))
    cursor.execute(
        "INSERT INTO Manages (user_id, vendor_id, management_role) VALUES (%s, %s, 'owner')",
        (user_id, vendor_id),
    )
    add_cuisines(cursor, vendor_id, cuisine_ids)
    return vendor_id
