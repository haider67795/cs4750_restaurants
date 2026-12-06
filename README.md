# Curbside — CS4750 project

Curbside is a food discovery and management app for restaurants, food trucks, and pop-ups. It is built with Flask and backed by a MySQL database hosted on Google Cloud SQL.

## Where things are

| Path | What it holds |
|---|---|
| [curbside/](curbside/) | The web app: Flask routes, templates, static files |
| [curbside/README.md](curbside/README.md) | **How to install, configure, run, and deploy the app** |
| [curbside/app_permissions.sql](curbside/app_permissions.sql) | Database security for end users: grants for the `curbside_app` account |
| [curbside/dev_permissions.sql](curbside/dev_permissions.sql) | Database security for developers: the `curbside_dev` role |
| [milestone2/sql/](milestone2/sql/) | Table definitions, seed data, triggers, and app queries |
| [milestone2/README.md](milestone2/README.md) | What each SQL file and data folder contains |
| [media/](media/) | E-R diagram and report screenshots |
| `*.qmd` / `*.pdf` | Proposal and milestone reports (Quarto source and rendered PDF) |

## Run the app

Follow [curbside/README.md](curbside/README.md). In short:

1. Create a Python virtual environment in `curbside/` and install `requirements.txt`.
2. Copy `curbside/.env.example` to `curbside/.env`, add a `SECRET_KEY`, and add the `curbside_app` database password. The team provides the password privately.
3. Connect to Cloud SQL through the Cloud SQL Auth Proxy on port 3307, or connect directly from an authorized network.
4. Run `python -m flask --app app run --port=8080` from `curbside/` and open http://127.0.0.1:8080.

## Set up the database from scratch

Run these against an empty `restaurants` database, in this order:

1. [milestone2/sql/create_tables.sql](milestone2/sql/create_tables.sql): all 16 tables and their constraints
2. [milestone2/sql/populate_small.sql](milestone2/sql/populate_small.sql): seed data
3. [milestone2/sql/advanced_sql.sql](milestone2/sql/advanced_sql.sql): the photo triggers
4. [curbside/app_permissions.sql](curbside/app_permissions.sql) and [curbside/dev_permissions.sql](curbside/dev_permissions.sql): database accounts and privileges

## Features

- **Browse and search:** filter vendors by name, cuisine, type, and city, and sort by rating, name, reviews, or distance.
- **Accounts:** register and sign in. Passwords are hashed with bcrypt, and sign-in uses session cookies with CSRF-protected forms.
- **Reviews and favorites:** post, edit, and delete reviews, and save vendors. **My account** lists both.
- **Vendor management** (**My vendors**): create a listing, then manage its details, menu, hours, operating stops, and permits.
- **Export:** download search results, your saved vendors and reviews, or a vendor's records as JSON or CSV.
- **Import:** bulk-add menu items from a CSV file.
