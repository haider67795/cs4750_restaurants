import os
from urllib.parse import urlsplit

import pymysql
from flask import Flask, render_template, request
from pymysql.cursors import DictCursor

from vendor_detail import create_vendor_detail_blueprint

app = Flask(__name__)

# One stable signing key for session cookies. Without it Flask refuses sessions,
# and a key that changes on restart would sign everyone out.
app.secret_key = os.environ.get("SECRET_KEY") or ""
if not app.secret_key:
    # Fall back to a per-process key so pages still load; sessions reset on restart.
    import secrets

    app.secret_key = secrets.token_hex(32)
    app.logger.warning("SECRET_KEY is not set; using a temporary key. Set it in .env to keep users signed in.")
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
       ratings.average_rating, COALESCE(ratings.review_count, 0) AS reviews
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
WHERE v.listing_status IN ('active', 'imported', 'demo')
  AND (%(type)s = '' OR v.vendor_type = %(type)s)
  AND (%(cuisine)s = '' OR EXISTS (
      SELECT 1 FROM VendorCuisine vc JOIN Cuisine c ON c.cuisine_id = vc.cuisine_id
      WHERE vc.vendor_id = v.vendor_id AND c.cuisine_name = %(cuisine)s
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

SORT_ORDERS = {
    "rating": "ratings.average_rating DESC, ratings.review_count DESC, v.name, v.vendor_id",
    "name": "display_name, v.vendor_id",
    "reviews": "ratings.review_count DESC, ratings.average_rating DESC, v.name, v.vendor_id",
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


def load_directory(filters):
    query = filters["q"].replace("!", "!!").replace("%", "!%").replace("_", "!_")
    parameters = {**filters, "pattern": f"%{query}%"}
    with connect_database() as connection, connection.cursor() as cursor:
        cursor.execute(VENDOR_SQL + SORT_ORDERS[filters["sort"]], parameters)
        vendors = cursor.fetchall()
        cursor.execute(CUISINE_SQL)
        cuisines = [row["cuisine_name"] for row in cursor.fetchall()]
        cursor.execute(VENDOR_TYPE_SQL)
        types = {row["vendor_type"]: type_label(row["vendor_type"]) for row in cursor.fetchall()}

    for vendor in vendors:
        average = vendor["average_rating"]
        vendor["rating"] = f"{float(average):.1f}" if average is not None else ""
        vendor["stars"] = int(float(average) + 0.5) if average is not None else 0
        vendor["name"] = vendor.pop("display_name")
        vendor["type_label"] = type_label(vendor["vendor_type"])
        vendor["photo"] = https_photo(vendor["photo"])
    return vendors, cuisines, types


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


@app.get("/")
def vendor_directory():
    filters = {
        "q": request.args.get("q", "").strip(),
        "cuisine": request.args.get("cuisine", "").strip(),
        "type": request.args.get("type", "").strip(),
        "sort": request.args.get("sort", "rating"),
    }
    if filters["sort"] not in SORT_ORDERS:
        filters["sort"] = "rating"

    try:
        vendors, cuisines, types = load_directory(filters)
    except (pymysql.MySQLError, RuntimeError) as error:
        app.logger.error("Could not load the vendor directory: %s", error)
        return render_template("vendor_directory.html", filters=filters, unavailable=True), 503
    return render_template(
        "vendor_directory.html", filters=filters, vendors=vendors, cuisines=cuisines, types=types
    )
