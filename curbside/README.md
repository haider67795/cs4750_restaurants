# Curbside

Curbside is a Flask app backed by the CS4750 `restaurants` MySQL database. Browse public vendors, filter by city, cuisine, or vendor type, sort by distance from Charlottesville, and export search results as JSON or CSV. Sign in to save vendors and write or manage your own reviews. Under **My vendors**, create a listing or manage its details, menu, hours, operating stops, and permits. A vendor manager can also export records for that vendor.

## 1. Install the app

Open a terminal at the repository root and enter the `curbside` folder.

**macOS, Linux, or Google Cloud Shell**

```bash
cd curbside
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

**Windows PowerShell**

```powershell
cd curbside
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

On Windows, use `.\.venv\Scripts\python.exe` in place of `python` in the remaining commands.

## 2. Create your local environment file

Run this once from `curbside`. It copies `.env.example` to `.env` and fills in a unique `SECRET_KEY` for signing session cookies. If `.env` already exists, keep it and check that it has a `SECRET_KEY`.

```text
python -c "from pathlib import Path; from secrets import token_hex; config = Path('.env.example').read_text(encoding='utf-8'); target = Path('.env').open('x', encoding='utf-8'); target.write(config.replace('SECRET_KEY=', 'SECRET_KEY=' + token_hex(32), 1)); target.close()"
```

Flask loads `.env` when you start it from the command line. Git ignores this file. Keep the key stable between runs so existing sessions stay valid. To generate a replacement manually, run `python -c "import secrets; print(secrets.token_hex(32))"` and paste the output into `SECRET_KEY` in `.env`.

## 3. Connect to Cloud SQL

The team provides the `curbside_app` database password privately. Set `DB_PASSWORD` in your local `.env`. Use quotes around a value containing spaces or a `#`. The grants in [app_permissions.sql](app_permissions.sql) define this account's database access. Flask checks the signed-in user before allowing review changes, favorites, and vendor management.

**With the Cloud SQL Auth Proxy**

Use a Google Cloud identity with access to the instance. With the proxy binary installed, start it in a separate terminal and leave it running. On Windows, use the path to the `cloud-sql-proxy.exe` binary.

```bash
./cloud-sql-proxy --port=3307 cs4750restaurants:us-east4:cs4750-restaurants-v2
```

The `.env.example` defaults use `DB_HOST=127.0.0.1` and `DB_PORT=3307` for this connection.

**Direct connection from an authorized network**

Set `DB_HOST=136.70.83.143` and `DB_PORT=3306`. Set `DB_SSL_CA` to the Cloud SQL server CA PEM file to verify the server certificate.

## 4. Start Flask

```bash
python -m flask --app app run --port=8080
```

Open [Curbside](http://127.0.0.1:8080/). In Google Cloud Shell, add `--host=0.0.0.0` to the command and open **Web Preview → Preview on port 8080**. Vendor cards on the directory confirm that the app can query the database.

## Demo walkthrough

- Browse the directory as a guest, choose a city or sort by distance, then use **Export results** to download the filtered list.
- Use **Create account** to make a demo user, or use a test login supplied by the team. These website accounts are separate from the MySQL account in `.env`. Open a vendor to save it or post, edit, and delete a review. **My account** lists your saved vendors and reviews, lets you remove or delete them, and downloads either list as CSV or JSON.
- Open **My vendors** and create a test listing to try the management tools. Use **Export records** on its dashboard to preview and download selected data.
- In that listing's **Menu** section, use **Import menu CSV** to preview and add menu items in one batch. The CSV needs `item_name` and `price` headers. It can also include `description`, `category`, `availability_status`, and `photo_url`. Leave the status blank to mark items available.

## Deploy to Cloud Run

The `Procfile` starts Gunicorn on the port Cloud Run assigns. Deploy from `curbside/` so the build sees the app files and uses this directory's `.gcloudignore`. Check the upload list with `gcloud meta list-files-for-upload` before deploying.

In project `cs4750restaurants`, create a service account named `curbside-run` and grant it **Cloud SQL Client**. In Secret Manager, create `curbside-secret-key` with a newly generated Flask signing key and `curbside-db-password` with the password for `curbside_app`. Grant the service account **Secret Manager Secret Accessor** on those two secrets. The Google Cloud account deploying the service also needs permission to use the service account.

In Cloud Shell, from the `curbside/` directory, run the following. Replace `:1` if you stored either secret in a different version.

```bash
gcloud run deploy curbside \
  --source . \
  --project cs4750restaurants \
  --region us-east4 \
  --service-account curbside-run@cs4750restaurants.iam.gserviceaccount.com \
  --add-cloudsql-instances cs4750restaurants:us-east4:cs4750-restaurants-v2 \
  --set-env-vars DB_USER=curbside_app,DB_SOCKET=/cloudsql/cs4750restaurants:us-east4:cs4750-restaurants-v2,CURBSIDE_HTTPS=1 \
  --set-secrets SECRET_KEY=curbside-secret-key:1,DB_PASSWORD=curbside-db-password:1 \
  --no-invoker-iam-check
```

Open the HTTPS `run.app` URL shown after deployment in a private browser window. Check that vendor cards load, then sign in and try a review and an owner action with a test account. Use the hosted URL for the demo and submission.
