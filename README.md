# DormDine

DormDine is a responsive hostel and mess directory for Nanded, built with Flask, SQLite, HTML, and CSS. Property listings are served from the database, and the admin dashboard manages listings, private questions, and review moderation.

## Features

- Database-backed hostel and mess listings with local property photos.
- Property pages with detail text, contact links, and approved reviews.
- Private questions saved for the admin team; they are not shown publicly.
- Reviews remain pending until an admin approves them.
- Admin tools to add, edit, publish, and remove properties, resolve questions, and moderate reviews.
- Publishing a listing requires a name, category, address, valid phone number, existing project photo, and details. Incomplete drafts stay private.
- JSON endpoint: `GET /api/properties` and optional `?category=hostel` or `?category=mess`.

## Run locally

Python 3.10 or newer is recommended.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python app.py
```

Keep the terminal open while the server is running. Then open [http://127.0.0.1:5000](http://127.0.0.1:5000) in a browser on the same computer. This is a local-only address; it will not open from GitHub unless the app is running on your computer. The SQLite database is created at `instance/dormdine.sqlite3` and the initial 12 complete property listings are seeded automatically.

## Create the first admin

In a second terminal with the virtual environment active:

```powershell
flask --app app:create_app create-admin
```

The command prompts for a username and password. Passwords are stored as hashes; no default admin credentials are included in the repository. Open `/admin/login` to sign in.

## Online deployment

The app is a WSGI service; `Procfile` uses `gunicorn wsgi:app`. Configure these environment variables in the hosting provider:

- `DORMDINE_ENV=production`
- `DORMDINE_SECRET_KEY` — a long, unique random value; never commit it.
- `DATABASE_PATH` — a path on persistent storage, for example `/var/data/dormdine.sqlite3`.

SQLite needs a persistent disk/volume on the host. If the provider has an ephemeral filesystem, the database will be lost on redeploy; use a persistent disk or switch to a managed database before launch. Create the admin account with the same Flask CLI command after deployment.

## GitHub Pages

The static site is published at [https://vaishnavipadmawar.github.io/Dormdine/](https://vaishnavipadmawar.github.io/Dormdine/). The Pages workflow deploys on pushes to `main` and can also be run manually. In the repository's **Settings > Pages**, select **GitHub Actions** as the build and deployment source if it is not already selected.

GitHub Pages serves only the static HTML, CSS, and image files; it does not run the Python backend, admin dashboard, or SQLite database. Question and review submissions therefore require the app to run on a Python host. Property photos are excluded from this repository and will not appear on Pages unless authorized image files are added to version control.

## Images

Property photos and the photographic home-page background are excluded from this public repository. Add authorized image files locally under `images/` to display them; confirm redistribution permission before publishing any photos.
