# Curbside vendor directory

A Flask app for browsing the CS4750 `restaurants` database. The directory shows public listings, including marked demo vendors, and hides inactive listings.

## Set up a database account

Use the existing `curbside_app` account on `cs4750restaurants:us-east4:cs4750-restaurants-v2`. The directory reads `Vendor`, `VendorBase`, `Location`, `Cuisine`, `VendorCuisine`, `Review`, `Photo`, and `ReviewPhoto`. The grants in [app_permissions.sql](app_permissions.sql) already cover these reads and the planned write features. Flask loads DB_USER and DB_PASSWORD from a local .env when you start it with the Flask CLI. The .env is ignored by Git.

Flask will enforce session and ownership checks when customer and vendor management routes are added. MySQL uses the shared app account for all queries.

## Run in Cloud Shell

Upload this app folder to Cloud Shell. Keep the Cloud SQL Auth Proxy running on port 3307. You can reuse the proxy from the database import. To start it in a new shell with the downloaded proxy binary, run this from your home directory:

```bash
./cloud-sql-proxy --port=3307 cs4750restaurants:us-east4:cs4750-restaurants-v2 &
```

From this app folder, run:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
export DB_USER=curbside_app
read -rsp 'MySQL app password: ' DB_PASSWORD
printf '\n'
export DB_PASSWORD
python -m flask --app app run --host=0.0.0.0 --port=8080
```

Choose **Web Preview → Preview on port 8080** in Cloud Shell. Seeing the vendor cards confirms a successful Cloud SQL query. The directory should show 25 public vendors from the seed dataset, with three inactive listings excluded. The three demo vendors are marked on their cards.

For local development, run the proxy on port 3307, install the requirements in a Python virtual environment, and set `DB_USER` and `DB_PASSWORD` in your local `.env` or shell. Run `python -m flask --app app run --port=8080` and visit `http://127.0.0.1:8080`. When deploying on Cloud Run, use a production WSGI server and set `DB_SOCKET=/cloudsql/cs4750restaurants:us-east4:cs4750-restaurants-v2` if attaching a Cloud SQL Unix socket.
