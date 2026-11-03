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

## Deploying

Settings read from environment variables:

| Variable | Purpose |
| --- | --- |
| `DJANGO_SECRET_KEY` | Required in production |
| `DJANGO_DEBUG` | `0` in production |
| `DJANGO_ALLOWED_HOSTS` | Comma-separated hostnames, e.g. `buildbench.onrender.com` |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | Comma-separated origins, e.g. `https://buildbench.onrender.com` |

Build: `pip install -r requirements.txt && python manage.py collectstatic --no-input && python manage.py migrate`
Start: `gunicorn config.wsgi`

Static files are served by WhiteNoise, so no separate static host is needed.
