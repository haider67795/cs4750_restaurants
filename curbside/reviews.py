from flask import request


MAX_REVIEW_LENGTH = 2000

OWNED_REVIEW_SQL = """
SELECT r.review_id, r.rating, r.review_text
FROM Review r
WHERE r.review_id = %s AND r.vendor_id = %s AND r.author_user_id = %s
  AND EXISTS (
    SELECT 1 FROM Vendor v
    WHERE v.vendor_id = r.vendor_id AND v.listing_status IN ('active', 'imported', 'demo')
  )
"""


def read_review_form():
    rating = request.form.get("rating", "")
    text = request.form.get("review_text", "").strip()
    error = None
    if rating not in {"1", "2", "3", "4", "5"}:
        error = "Choose a rating from 1 to 5."
    elif not text or len(text) > MAX_REVIEW_LENGTH:
        error = f"Write a review between 1 and {MAX_REVIEW_LENGTH:,} characters."
    return {"rating": rating, "review_text": text}, error


def owned_review(cursor, review_id, vendor_id, user_id, *, lock=False):
    cursor.execute(OWNED_REVIEW_SQL + (" FOR UPDATE" if lock else ""), (review_id, vendor_id, user_id))
    return cursor.fetchone()


def latest_user_review_id(cursor, vendor_id, user_id):
    cursor.execute(
        "SELECT review_id FROM Review WHERE vendor_id = %s AND author_user_id = %s "
        "ORDER BY created_at DESC, review_id DESC LIMIT 1",
        (vendor_id, user_id),
    )
    review = cursor.fetchone()
    return review["review_id"] if review is not None else None


def insert_review(cursor, vendor_id, user_id, form):
    cursor.execute(
        """
        INSERT INTO Review (author_user_id, vendor_id, rating, review_text)
        SELECT u.user_id, v.vendor_id, %s, %s
        FROM Vendor v JOIN `User` u ON u.user_id = %s
        WHERE v.vendor_id = %s AND v.listing_status IN ('active', 'imported', 'demo')
        """,
        (form["rating"], form["review_text"], user_id, vendor_id),
    )
    return cursor.lastrowid if cursor.rowcount else None


def update_review(cursor, review_id, vendor_id, user_id, form):
    cursor.execute(
        """
        UPDATE Review SET rating = %s, review_text = %s, updated_at = UTC_TIMESTAMP()
        WHERE review_id = %s AND vendor_id = %s AND author_user_id = %s
        """,
        (form["rating"], form["review_text"], review_id, vendor_id, user_id),
    )


def delete_review(cursor, review_id, vendor_id, user_id):
    cursor.execute("DELETE FROM ReviewPhoto WHERE review_id = %s", (review_id,))
    cursor.execute(
        "DELETE FROM Review WHERE review_id = %s AND vendor_id = %s AND author_user_id = %s",
        (review_id, vendor_id, user_id),
    )
