"""Format downloadable datasets and short previews from the same records."""

import csv
import json
from datetime import date
from decimal import Decimal
from io import BytesIO, StringIO
from zipfile import ZIP_DEFLATED, ZipFile

from flask import send_file

EXPORT_FORMATS = {"json", "csv"}


def json_value(value):
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    raise TypeError(f"Cannot export {type(value).__name__} as JSON")


def json_text(datasets):
    return json.dumps(
        {name: rows for name, (_, rows) in datasets.items()},
        default=json_value, ensure_ascii=False, indent=2,
    ) + "\n"


def csv_cell(value):
    # Keep user-entered text from becoming a spreadsheet formula on opening.
    if isinstance(value, str) and (
        value.lstrip().startswith(("=", "+", "-", "@")) or value.startswith(("\t", "\r", "\n"))
    ):
        return "'" + value
    return value


def csv_text(fields, rows):
    output = StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(fields)
    for row in rows:
        writer.writerow(csv_cell(row[field]) for field in fields)
    return output.getvalue()


def export_preview(datasets, export_format):
    sample = {name: (fields, rows[:2]) for name, (fields, rows) in datasets.items()}
    if export_format == "json":
        return json_text(sample)
    if len(sample) == 1:
        return csv_text(*next(iter(sample.values())))
    return "\n".join(f"{name}.csv\n{csv_text(fields, rows)}" for name, (fields, rows) in sample.items())


def download_export(filename, datasets, export_format):
    if export_format == "json":
        content, mime, extension = BytesIO(json_text(datasets).encode("utf-8")), "application/json", "json"
    elif len(datasets) == 1:
        content = BytesIO(csv_text(*next(iter(datasets.values()))).encode("utf-8-sig"))
        mime, extension = "text/csv", "csv"
    else:
        content = BytesIO()
        with ZipFile(content, "w", compression=ZIP_DEFLATED) as archive:
            for name, (fields, rows) in datasets.items():
                archive.writestr(f"{name}.csv", csv_text(fields, rows).encode("utf-8-sig"))
        content.seek(0)
        mime, extension = "application/zip", "zip"
    response = send_file(content, mimetype=mime, as_attachment=True, download_name=f"{filename}.{extension}")
    response.cache_control.no_store = True
    return response
