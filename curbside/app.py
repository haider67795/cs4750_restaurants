import os
from urllib.parse import urlsplit

import pymysql
from flask import Flask, render_template, request
from pymysql.cursors import DictCursor


app = Flask(__name__)

# Keep review and cuisine aggregates separate so cuisine joins cannot inflate ratings.
VENDOR_SQL = """
SELECT v.name, v.vendor_type, v.listing_status,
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
    "name": "v.name, v.vendor_id",
    "reviews": "ratings.review_count DESC, ratings.average_rating DESC, v.name, v.vendor_id",
}

VENDOR_TYPES = {"restaurant": "Restaurant", "food_truck": "Food truck", "pop_up": "Pop-up"}


def connect_database():
    password = os.getenv("DB_PASSWORD")
    if not password:
        raise RuntimeError("Set DB_PASSWORD to the MySQL app account password.")

    return pymysql.connect(
        host="127.0.0.1",
        port=3307,
        unix_socket=os.getenv("DB_SOCKET") or None,
        user=os.getenv("DB_USER", "curbside_app"),
        password=password,
        database="restaurants",
        charset="utf8mb4",
        cursorclass=DictCursor,
        autocommit=True,
        connect_timeout=5,
        read_timeout=8,
        write_timeout=8,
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
        vendor["name"] = vendor["name"].removeprefix("[DEMO] ")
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
