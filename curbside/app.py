import os
from urllib.parse import urlsplit

import pymysql
from flask import Flask, abort, render_template, request, url_for
from pymysql.cursors import DictCursor

from data_exports import EXPORT_FORMATS, download_export, export_preview
from vendor_detail import create_vendor_detail_blueprint

app = Flask(__name__)

# One stable signing key for session cookies. Without it Flask refuses sessions,
# and a key that changes on restart would sign everyone out.
secret_key = os.environ.get("SECRET_KEY", "")
if not secret_key.strip():
    raise RuntimeError("Set SECRET_KEY in curbside/.env or the environment before starting Flask.")
app.secret_key = secret_key
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.getenv("CURBSIDE_HTTPS") == "1",
)

# Keep review and cuisine aggregates separate so cuisine joins cannot inflate ratings.
VENDOR_SQL = """
SELECT v.vendor_id, v.vendor_type, v.listing_status,
       CASE WHEN CAST(LEFT(v.name, 7) AS BINARY) = CAST('[DEMO] ' AS BINARY)
            THEN SUBSTRING(v.name, 8) ELSE v.name END AS display_name,
       COALESCE(tags.names, '') AS cuisines,
       CONCAT_WS(', ', NULLIF(l.city, ''), NULLIF(l.state, '')) AS location,
       COALESCE(photo.image_url, '') AS photo,
       (SELECT GROUP_CONCAT(DISTINCT p.image_url ORDER BY p.image_url SEPARATOR ' ')
        FROM Photo p JOIN MenuItemPhoto mp ON mp.photo_id = p.photo_id
        WHERE p.vendor_id = v.vendor_id) AS menu_photos,
       ratings.average_rating, COALESCE(ratings.review_count, 0) AS reviews{distance_column}
FROM Vendor v
LEFT JOIN VendorBase b ON b.vendor_id = v.vendor_id
LEFT JOIN Location l ON l.location_id = b.location_id
LEFT JOIN (
    SELECT vc.vendor_id, GROUP_CONCAT(c.cuisine_name ORDER BY c.cuisine_name SEPARATOR ', ') AS names
    FROM VendorCuisine vc JOIN Cuisine c ON c.cuisine_id = vc.cuisine_id
    GROUP BY vc.vendor_id
) tags ON tags.vendor_id = v.vendor_id
LEFT JOIN (
    SELECT vendor_id, AVG(rating) AS average_rating, COUNT(*) AS review_count
    FROM Review GROUP BY vendor_id
) ratings ON ratings.vendor_id = v.vendor_id
LEFT JOIN Photo photo ON photo.photo_id = (
    SELECT MIN(p.photo_id)
    FROM Photo p JOIN ReviewPhoto rp ON rp.photo_id = p.photo_id
    WHERE p.vendor_id = v.vendor_id AND p.caption LIKE '[IMPORTED]%%'
)
{distance_join}
WHERE v.listing_status IN ('active', 'imported', 'demo')
  AND (%(type)s = '' OR v.vendor_type = %(type)s)
  AND (%(cuisine)s = '' OR EXISTS (
      SELECT 1 FROM VendorCuisine vc JOIN Cuisine c ON c.cuisine_id = vc.cuisine_id
      WHERE vc.vendor_id = v.vendor_id AND c.cuisine_name = %(cuisine)s
  ))
  AND (%(city)s = '' OR l.city = %(city)s OR EXISTS (
      SELECT 1 FROM OperatingStop s JOIN Location stop_location ON stop_location.location_id = s.location_id
      WHERE s.vendor_id = v.vendor_id AND stop_location.city = %(city)s
        AND s.scheduled_end >= UTC_TIMESTAMP() AND s.stop_status NOT IN ('cancelled', 'demo_cancelled')
  ))
  AND (v.name LIKE %(pattern)s ESCAPE '!' OR v.description LIKE %(pattern)s ESCAPE '!'
       OR tags.names LIKE %(pattern)s ESCAPE '!')
ORDER BY """

CUISINE_SQL = """
SELECT DISTINCT c.cuisine_name FROM Cuisine c
JOIN VendorCuisine vc ON vc.cuisine_id = c.cuisine_id JOIN Vendor v ON v.vendor_id = vc.vendor_id
WHERE v.listing_status IN ('active', 'imported', 'demo') ORDER BY c.cuisine_name
"""

VENDOR_TYPE_SQL = """
SELECT DISTINCT vendor_type FROM Vendor
WHERE listing_status IN ('active', 'imported', 'demo') ORDER BY vendor_type
"""

# Milestone 2 query 4: both a base city and a city with upcoming stops can match.
CITY_SQL = """
SELECT DISTINCT l.city
FROM Vendor v
JOIN (
    SELECT vendor_id, location_id FROM VendorBase
    UNION
    SELECT vendor_id, location_id FROM OperatingStop
    WHERE scheduled_end >= UTC_TIMESTAMP() AND stop_status NOT IN ('cancelled', 'demo_cancelled')
) places ON places.vendor_id = v.vendor_id
JOIN Location l ON l.location_id = places.location_id
WHERE v.listing_status IN ('active', 'imported', 'demo') AND l.city <> ''
ORDER BY l.city
"""

# Milestone 2 query 7: the closest base or current stop, measured from Charlottesville.
DISTANCE_JOIN = """
LEFT JOIN (
    SELECT places.vendor_id,
           MIN(ST_Distance_Sphere(POINT(IF(l.longitude = -180, 180, l.longitude), l.latitude),
                                  POINT(-78.476678, 38.029306))) / 1609.344 AS distance_miles
    FROM (
        SELECT vendor_id, location_id FROM VendorBase
        UNION
        SELECT vendor_id, location_id FROM OperatingStop
        WHERE scheduled_start <= UTC_TIMESTAMP() AND scheduled_end > UTC_TIMESTAMP()
          AND stop_status NOT IN ('cancelled', 'demo_cancelled')
    ) places
    JOIN Location l ON l.location_id = places.location_id
    GROUP BY places.vendor_id
) distance ON distance.vendor_id = v.vendor_id
"""

SORT_ORDERS = {
    "rating": "ratings.average_rating DESC, ratings.review_count DESC, v.name, v.vendor_id",
    "name": "display_name, v.vendor_id",
    "reviews": "ratings.review_count DESC, ratings.average_rating DESC, v.name, v.vendor_id",
    "distance": "distance_miles IS NULL, distance_miles, display_name, v.vendor_id",
}

VENDOR_TYPES = {"restaurant": "Restaurant", "food_truck": "Food truck", "pop_up": "Pop-up"}


def connect_database():
    password = os.getenv("DB_PASSWORD")
    if not password:
        raise RuntimeError("Set DB_PASSWORD to the MySQL app account password.")

    host = os.getenv("DB_HOST", "127.0.0.1")
    socket = os.getenv("DB_SOCKET") or None
    direct = not socket and host not in {"127.0.0.1", "localhost", "::1"}
    ca_file = os.getenv("DB_SSL_CA")
    tls = None
    if direct:
        tls = {"check_hostname": False, "verify_mode": bool(ca_file)}
        if ca_file:
            tls["ca"] = ca_file

    return pymysql.connect(
        host=host,
        port=int(os.getenv("DB_PORT") or (3306 if direct else 3307)),
        unix_socket=socket,
        user=os.getenv("DB_USER", "curbside_app"),
        password=password,
        database="restaurants",
        charset="utf8mb4",
        cursorclass=DictCursor,
        autocommit=True,
        connect_timeout=5,
        read_timeout=8,
        write_timeout=8,
        ssl=tls,
    )


def load_vendors(cursor, filters):
    query = filters["q"].replace("!", "!!").replace("%", "!%").replace("_", "!_")
    parameters = {**filters, "pattern": f"%{query}%"}
    by_distance = filters["sort"] == "distance"
    sql = VENDOR_SQL.format(
        distance_join=DISTANCE_JOIN if by_distance else "",
        distance_column=", distance.distance_miles" if by_distance else "",
    )
    cursor.execute(sql + SORT_ORDERS[filters["sort"]], parameters)
    vendors = cursor.fetchall()
    for vendor in vendors:
        average = vendor["average_rating"]
        vendor["rating"] = f"{float(average):.1f}" if average is not None else ""
        vendor["stars"] = int(float(average) + 0.5) if average is not None else 0
        vendor["name"] = vendor.pop("display_name")
        vendor["type_label"] = type_label(vendor["vendor_type"])
        vendor["photo"] = https_photo(vendor["photo"])
    fill_missing_photos(vendors)
    return vendors


def fill_missing_photos(vendors):
    recent = []
    for vendor in vendors:
        options = [url for url in map(https_photo, (vendor.pop("menu_photos") or "").split()) if url]
        if not vendor["photo"] and options:
            fresh = [url for url in options if url not in recent]
            not_last = [url for url in options if url not in recent[-1:]]
            vendor["photo"] = (fresh or not_last or options)[0]
        if vendor["photo"]:
            recent = (recent + [vendor["photo"]])[-2:]


def load_directory(filters):
    with connect_database() as connection, connection.cursor() as cursor:
        vendors = load_vendors(cursor, filters)
        cursor.execute(CUISINE_SQL)
        cuisines = [row["cuisine_name"] for row in cursor.fetchall()]
        cursor.execute(VENDOR_TYPE_SQL)
        types = {row["vendor_type"]: type_label(row["vendor_type"]) for row in cursor.fetchall()}

        cursor.execute(CITY_SQL)
        cities = [row["city"] for row in cursor.fetchall()]
    return vendors, cuisines, types, cities


def type_label(vendor_type):
    return VENDOR_TYPES.get(vendor_type, vendor_type.replace("_", " "))


def https_photo(value):
    try:
        parsed = urlsplit(value)
        if parsed.scheme == "https" and parsed.hostname and not parsed.username:
            return value
    except ValueError:
        pass
    return ""


app.register_blueprint(create_vendor_detail_blueprint(connect_database, type_label, https_photo))
from owner import create_owner_blueprint  # vendor owner tools under /manage

app.register_blueprint(create_owner_blueprint(connect_database))

from auth import create_auth_blueprint  # register, sign in, sign out

app.register_blueprint(create_auth_blueprint(connect_database))

from account import create_account_blueprint  # my account: favorites and reviews

app.register_blueprint(create_account_blueprint(connect_database, type_label))



# Optional local testing helper (dev_login.py is not committed). Off unless CURBSIDE_DEV_LOGIN=1.
if os.getenv("CURBSIDE_DEV_LOGIN") == "1":
    from dev_login import dev_login

    app.register_blueprint(dev_login)


def directory_filters():
    filters = {
        "q": request.args.get("q", "").strip(),
        "cuisine": request.args.get("cuisine", "").strip(),
        "type": request.args.get("type", "").strip(),
        "city": request.args.get("city", "").strip(),
        "sort": request.args.get("sort", "rating"),
    }
    if filters["sort"] not in SORT_ORDERS:
        filters["sort"] = "rating"
    return filters


@app.get("/")
def vendor_directory():
    filters = directory_filters()
    try:
        vendors, cuisines, types, cities = load_directory(filters)
    except (pymysql.MySQLError, RuntimeError) as error:
        app.logger.error("Could not load the vendor directory: %s", error)
        return render_template("vendor_directory.html", filters=filters, unavailable=True), 503
    return render_template(
        "vendor_directory.html", filters=filters, vendors=vendors, cuisines=cuisines, types=types, cities=cities
    )


@app.get("/export")
def export_directory():
    filters = directory_filters()
    export_format = request.args.get("format", "json")
    action = request.args.get("action", "preview")
    if export_format not in EXPORT_FORMATS or action not in {"preview", "download"}:
        abort(400)
    try:
        with connect_database() as connection, connection.cursor() as cursor:
            vendors = load_vendors(cursor, filters)
    except (pymysql.MySQLError, RuntimeError) as error:
        app.logger.error("Could not export vendor results: %s", error)
        abort(503)

    fields = ("vendor_id", "name", "vendor_type", "listing_status", "cuisines", "location", "average_rating", "reviews")
    if filters["sort"] == "distance":
        fields += ("distance_miles",)
    rows = [{field: vendor[field] for field in fields} for vendor in vendors]
    for row, vendor in zip(rows, vendors):
        row["average_rating"] = float(vendor["rating"]) if vendor["rating"] else None
    datasets = {"vendors": (fields, rows)}
    if action == "download":
        return download_export("curbside-vendors", datasets, export_format)
    return render_template(
        "export.html", title="Export search results", subtitle=f"{len(rows)} matching vendors",
        back_url=url_for("vendor_directory", **filters), back_label="Back to results",
        filters=filters, export_format=export_format, preview=export_preview(datasets, export_format),
    )
