from hmac import compare_digest
from secrets import token_urlsafe

from flask import abort, request, session


CSRF_KEY = "vendor_csrf_token"


def signed_in_user():
    user_id = session.get("user_id")
    return user_id if type(user_id) is int and user_id > 0 else None


def vendor_form_token():
    if CSRF_KEY not in session:
        session[CSRF_KEY] = token_urlsafe(32)
    return session[CSRF_KEY]


def require_vendor_submission():
    user_id = signed_in_user()
    if user_id is None:
        abort(401, description="Sign in before making changes.")
    expected = session.get(CSRF_KEY, "")
    provided = request.form.get(CSRF_KEY, "")
    if not expected or not compare_digest(provided.encode(), expected.encode()):
        abort(400, description="The form expired. Refresh the page and try again.")
    return user_id
