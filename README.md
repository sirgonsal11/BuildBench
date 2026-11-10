# Buildbench

A RAG chatbot for custom PC building (CS 2340, Project 3). Django backend, plain HTML/CSS/JS frontend.

## Run locally

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python manage.py migrate
python manage.py runserver
```

Open http://127.0.0.1:8000.

Run the tests with `python manage.py test`.

## Layout

```
config/            project settings and root URLs
chat/
  views.py         page view + POST /api/chat/ (JSON in, JSON out)
  services.py      generate_reply(): placeholder, replace with the RAG pipeline
  templates/chat/  chat page
  static/chat/     app.css, chat.js
templates/base.html
```

### Chat API

`POST /api/chat/` with `{"message": "...", "history": [{"role": "user", "content": "..."}]}`
returns `{"reply": "...", "sources": [{"title": "...", "url": "..."}]}`.
Sources render as numbered citations under the reply.

## Knowledge-base management (User Stories 5 and 11)

Dataset sources and indexed chunks are stored separately. Developers maintain
the source list in Django Admin; administrators use the website dashboard to
clear or rebuild the indexed copy.

1. Run `python manage.py migrate`.
2. Create an administrator with `python manage.py createsuperuser`.
3. Add or edit dataset sources under `/admin/chat/knowledgesource/`.
4. Open `/knowledge-base/` to inspect status, reload all enabled sources, or
   clear indexed knowledge. Clearing does not delete the configured sources.

The administrator JSON endpoints are session-authenticated, CSRF-protected, and
restricted to staff users:

| Method | Endpoint | Purpose |
| --- | --- | --- |
| `GET` | `/api/admin/knowledge-base/status/` | Current status and counts |
| `POST` | `/api/admin/knowledge-base/reload/` | Atomically rebuild indexed chunks |
| `POST` | `/api/admin/knowledge-base/clear/` | Delete indexed chunks only |

Other user stories should import `chat.knowledge_base` rather than access its
models directly. Its public service boundary consists of:

- `list_sources`, `add_source`, `update_source`, `remove_source`
- `get_knowledge_base_status`, `clear_knowledge_base`, `reload_knowledge_base`
- `retrieve(query, limit=5)`

`KnowledgeSource` uses the generic fields `source_type`, `location`, and
`configuration`. The current `web` loader scrapes HTTP(S) pages; later ingestion
stories can register file or API loaders without changing the reload workflow.
Likewise, `preprocess_text` is an explicit cleaning extension point.

`retrieve` currently uses a small local keyword implementation and returns
stable chunk/source identifiers, content, source metadata, and a score. Keeping
that response shape allows a vector database or embedding retriever to replace
the local implementation without changing chat consumers, while citation and
logging stories can retain the exact chunk and source identifiers used.

## Deploying

Settings read from environment variables:

| Variable | Purpose |
| --- | --- |
| `DJANGO_SECRET_KEY` | Required in production |
| `DJANGO_DEBUG` | `0` in production |
| `DJANGO_ALLOWED_HOSTS` | Comma-separated hostnames, e.g. `buildbench.onrender.com` |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | Comma-separated origins, e.g. `https://buildbench.onrender.com` |
| `DATABASE_URL` (or `POSTGRES_URL`) | Hosted Postgres URL. Required on Vercel; local dev falls back to SQLite |
| `KNOWLEDGE_BASE_RELOAD_BUDGET_SECONDS` | Max seconds a reload may run (default `25`); keep it below the function timeout |

### Database on Vercel

Vercel's filesystem is read-only and resets between invocations, so the SQLite
fallback cannot hold users, sessions, or the knowledge base there. Add a
Postgres database (e.g. Neon from the Vercel Marketplace) so `DATABASE_URL` or
`POSTGRES_URL` is set, preferring the pooled connection string. Vercel doesn't
run migrations, so apply them and create an admin from your machine against
that database:

```bash
DATABASE_URL='postgres://…' python manage.py migrate
DATABASE_URL='postgres://…' python manage.py createsuperuser
```

Re-run `migrate` whenever a deploy adds migrations.

### Knowledge-base reloads

Reloads run inside the admin's request, so they are time-bounded: sources load
in parallel, and if the budget runs out the reload fails with the slow sources
named while the previous index stays live. A reload that was killed anyway
(e.g. by a platform timeout) shows as an error after its budget plus a minute,
and can then be retried. Only one reload runs at a time; the API returns `409`
for a second one.

Build: `pip install -r requirements.txt && python manage.py collectstatic --no-input && python manage.py migrate`
Start: `gunicorn config.wsgi`

Static files are served by WhiteNoise, so no separate static host is needed.
