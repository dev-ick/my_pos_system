# Phone POS Django API

This repository contains the Django server only. The Flutter client remains in
the separate `mobile/` project.

## Deploy to Render

Create a Render Blueprint from this repository's root `render.yaml`. It builds
the Docker image from this directory and provisions the API and PostgreSQL 17
in Frankfurt. Render generates `DJANGO_SECRET_KEY` and `JWT_SIGNING_KEY`; set
`DJANGO_ALLOWED_HOSTS` to the actual service hostname if it differs from the
configured default.

The container applies Django migrations before starting Gunicorn. Keep local
`.env` files, database exports, and production secrets out of Git. The app
uses `DATABASE_URL` in Render and the existing `DB_*` variables for local
development.

The configured free PostgreSQL tier is temporary: Render Free Postgres expires
30 days after creation, has no managed backups, and is deleted after its
14-day upgrade grace period. The free API can sleep when idle. Upgrade the
database before expiry if the hosted demo data must remain available.

Product images should be stored in Cloudinary; do not commit product-image
directories or local media uploads to this repository.
