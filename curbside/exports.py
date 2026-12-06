"""Turn query results into downloadable CSV or JSON files."""

import csv
import io
import json
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal

from flask import Response

EXPORT_FORMATS = {"csv", "json"}


def plain_value(value):
    """Convert a MySQL value into something CSV and JSON can hold."""
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, datetime):
        return value.isoformat(sep=" ")
    if isinstance(value, (date, time)):
        return value.isoformat()
    if isinstance(value, timedelta):  # PyMySQL returns TIME columns as timedelta
        minutes = int(value.total_seconds()) // 60
        return f"{minutes // 60:02d}:{minutes % 60:02d}"
    return value


def plain_rows(rows, fields):
    return [{field: plain_value(row.get(field)) for field in fields} for row in rows]


def stamp():
    return datetime.now(timezone.utc).strftime("%Y%m%d")


def attachment(body, mimetype, filename):
    return Response(
        body,
        mimetype=mimetype,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",  # exports can hold personal data
        },
    )


def csv_download(rows, fields, name):
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    for row in plain_rows(rows, fields):
        # Stop spreadsheet apps from running cell text that starts like a formula.
        writer.writerow({key: f"'{value}" if isinstance(value, str) and value[:1] in "=+-@" else value
                         for key, value in row.items()})
    # The byte-order mark lets Excel open UTF-8 accents and emoji correctly.
    return attachment("﻿" + buffer.getvalue(), "text/csv; charset=utf-8", f"{name}-{stamp()}.csv")


def json_download(data, name):
    body = json.dumps(data, indent=2, ensure_ascii=False, default=plain_value)
    return attachment(body, "application/json; charset=utf-8", f"{name}-{stamp()}.json")


def rows_download(rows, fields, name, fmt):
    """Send a flat list of rows as CSV or JSON."""
    if fmt == "csv":
        return csv_download(rows, fields, name)
    return json_download(plain_rows(rows, fields), name)
