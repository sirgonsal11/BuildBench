# Buildbench

A RAG chatbot for custom PC building (CS 2340, Project 3). Django backend, plain HTML/CSS/JS frontend.

## Run locally

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # then put your Gemini key in .env
python manage.py migrate
python manage.py createsuperuser
python manage.py runserver
```

Open http://127.0.0.1:8000. Run the tests with `python manage.py test`.

Get a Gemini API key at https://aistudio.google.com/apikey and set
`GEMINI_API_KEY` in `.env` (gitignored, never commit it). Optional:
`GEMINI_MODEL` (default `gemini-3.6-flash`) and `GEMINI_MAX_OUTPUT_TOKENS`
(default `8192`, includes the model's thinking tokens).

## How it works (RAG)

1. **Load (admin):** an admin lists web pages as *sources*. On reload, each page
   is downloaded, stripped of HTML, cleaned and cut into ~1,000-character
   *chunks* (150 overlap), which are stored in the database.
2. **Retrieve:** for each question, `knowledge_base.retrieve()` scores every
   chunk by keyword matches (ignoring filler words like "the") and keeps the
   top 5. The search query is the question plus the previous user question, so
   follow-ups still match.
3. **Generate:** the top chunks (max ~6,000 characters), numbered by source, go
   into Gemini's system prompt, along with the whole conversation so far. Gemini
   is told to answer **only** from that context, to say when the dataset doesn't
   cover a question, and to cite each source it uses as `[n]`. No search or
   grounding tool is enabled, so it can't use the internet.
4. **Cite:** the server returns only the dataset sources the reply actually
   cites (numbers that aren't in the prompt are ignored), shown under the reply.

## Features

- Chat UI with Markdown rendering, suggested questions, a token-usage line under
  each reply, and "New conversation" (which also clears the context).
- Whole-conversation context: earlier turns are sent with every question.
- Answers grounded in the loaded dataset, with source citations from the dataset.
- Public `/topics/` page ("What can I ask?") listing the loaded sources and a
  one-line description of each; the chat sidebar lists the same sources.
- Staff-only knowledge-base dashboard and JSON endpoints (status, reload, clear).
- Django Admin for sources (title, URL, description, enabled); chunks are
  read-only there.
- **3D assembly guide** (`/build/`): users pick their parts (socket, board size,
  RAM sticks, storage, GPU, cooler, PSU, plus optional model names) and get a
  step-by-step guide tailored to them, with a Three.js animation for every step
  and "common mistake" warnings. See below.

## Layout

```
config/            project settings (.env loader, Gemini settings) and root URLs
chat/
  views.py         chat page, topics page, POST /api/chat/, admin dashboard + APIs
  services.py      Gemini client, context building, citation filtering
  knowledge_base.py  sources, loading/chunking, reload, retrieve()
  models.py        KnowledgeSource, DocumentChunk, KnowledgeBaseState
  admin.py         Django Admin registrations
  templates/chat/  chat page, topics page, knowledge-base dashboard
  static/chat/     app.css, chat.js
templates/base.html
```

### Chat API

`POST /api/chat/` with `{"message": "...", "history": [{"role": "user" | "assistant", "content": "..."}]}`
returns `{"reply": "...", "sources": [{"number": 1, "title": "...", "url": "..."}], "usage": {...}}`.
`history` is the whole earlier conversation (oldest turns are dropped past
200,000 characters); malformed history gets a 400. `sources` lists only the
dataset sources the reply cites with `[n]`, never internet sources.

## Assembly guide (3D, step by step)

1. `/build/` — form for what the user bought. The last build is remembered in the
   browser (localStorage); there are no accounts.
2. `/build/guide/?socket=am5&board=atx&...` — the guide. The build lives in the
   URL, so a guide can be bookmarked or shared. Ticked-off steps are saved per build.
3. `chat/assembly.py` turns the build into ordered steps with fixed rules (no LLM):
   e.g. AM4 vs LGA CPU seating, A2/B2 RAM slots, AIO radiator before the board and
   pump after, a SATA step only with a SATA drive, an iGPU warning without a card.
4. `chat/static/chat/js/assembly-scene.js` draws the parts from simple Three.js
   shapes (loaded from jsDelivr) and animates each step; parts from finished steps
   stay in place, so the PC comes together as you go. `guide.js` runs the step
   panel and works even if WebGL is unavailable.

## What can I ask? (public topics page)

`/topics/` is public and lists the enabled sources that have been loaded, with
each source's one-line description and link, so users know what the bot can
answer. Admins write the description on each source in Django Admin
(`description` field). Chunk text is never shown. The chat sidebar lists the
same sources.

## Knowledge-base management (User Stories 5 and 11)

Dataset sources and indexed chunks are stored separately. Developers maintain
the source list in Django Admin; administrators use the website dashboard to
clear or rebuild the indexed copy.

1. Run `python manage.py migrate`.
2. Create an administrator with `python manage.py createsuperuser`.
3. Add or edit dataset sources under `/admin/chat/knowledgesource/`.
4. Open `/knowledge-base/` to inspect status, **reload** all enabled sources, or
   clear indexed knowledge. Clearing does not delete the configured sources.

**Shared starter dataset.** The database file (`db.sqlite3`) is gitignored, so the
source list is committed as `chat/fixtures/knowledge_sources.json`. After
`migrate`, anyone can load it into their own (or the hosted) database:

```bash
python manage.py load_sources            # create/update the sources (no downloads)
python manage.py load_sources --reload   # ...and build the chunks (downloads every page)
```

Or run `load_sources` and then click reload at `/knowledge-base/`. It is safe to
re-run. To share new sources, add them in Admin and re-export them to that file.

Adding or editing a source does not change what the chatbot knows: chunks are
only rebuilt when you reload. Sources can also be added from code with
`knowledge_base.add_source(...)` (that is how the starter dataset was loaded).
Pages are read as plain HTML, so pick pages whose content is in the served HTML
(not JavaScript-rendered), and keep each page under 6 MB of HTML.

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

`retrieve` currently uses a small local keyword implementation (it scans every
chunk, which is fine for thousands of chunks, not millions) and returns
stable chunk/source identifiers, content, source metadata, and a score
(`source_url` is the chunk's own citation, e.g. a PDF page with `#page=N`;
`source_link` is the whole document's link, used to number chat citations). Keeping
that response shape allows a vector database or embedding retriever to replace
the local implementation without changing chat consumers, while citation and
logging stories can retain the exact chunk and source identifiers used.

### Evaluate response accuracy

The evaluator calls the Gemini service and local retriever directly. Prepare the
same database and knowledge base the chatbot uses before running it:

```bash
python manage.py migrate
python manage.py load_sources --reload
```

Set `GEMINI_API_KEY` in `.env` (see `.env.example`) and load the source chunks
before evaluating. An empty or stale knowledge base will produce dataset-coverage
misses rather than a useful model score.

Run a quick, rate-limited subset:

```bash
python manage.py evaluate_chat --limit 25
```

The evaluator waits four seconds between questions by default and retries Gemini
429 rate limits up to three times with exponential backoff. The full question
file contains 256 questions; use `--sample 25 --seed 42` for a repeatable random
subset. Available options include:

```text
--file path/to/questions.json
--limit N                 Evaluate the first N questions
--sample N --seed S       Evaluate a repeatable random sample
--delay SECONDS           Delay between questions and initial retry delay
--retries N               Number of retries for HTTP 429 responses
--output results.json     Save raw replies and per-question outcomes
```

Question items require `id`, `type`, `question`, and `answer`; multiple-choice
items also require labeled `options`. True/false answers are JSON booleans.
An optional `source` string can identify the supporting source title or URL.

The report separates correct, incorrect, **NOT COVERED**, and **ERROR** results.
Dataset-coverage replies count as incorrect; service errors are excluded from the
accuracy denominator. Inline source citations and answer formatting are ignored
when parsing bare answers. Explanations or unrelated text still fail.

## Deploying

Settings read from environment variables:

| Variable | Purpose |
| --- | --- |
| `DJANGO_SECRET_KEY` | Required in production |
| `DJANGO_DEBUG` | `0` in production |
| `DJANGO_ALLOWED_HOSTS` | Comma-separated hostnames, e.g. `buildbench.onrender.com` |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | Comma-separated origins, e.g. `https://buildbench.onrender.com` |
| `GEMINI_API_KEY` | Required. Gemini API key (set as a secret on the host) |
| `GEMINI_MODEL` | Optional, default `gemini-3.6-flash` |
| `DATABASE_URL` (or `POSTGRES_URL`) | Hosted Postgres URL. Required on Vercel; local dev falls back to SQLite |
| `KNOWLEDGE_BASE_RELOAD_BUDGET_SECONDS` | Max seconds a reload may run (default `25`); keep it below the function timeout |
| `AWS_STORAGE_BUCKET_NAME` | S3-compatible bucket for uploaded PDFs. Required on Vercel; local dev uses `media/` |
| `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` | Bucket credentials |
| `AWS_S3_ENDPOINT_URL`, `AWS_S3_REGION_NAME` | Needed for non-AWS providers, e.g. R2 (`https://<account>.r2.cloudflarestorage.com`, `auto`) |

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

### Uploaded PDFs on Vercel

Uploaded knowledge-source files can't live on Vercel's filesystem either. Create
a private bucket with any S3-compatible provider (AWS S3, Cloudflare R2, or
Supabase Storage) and set the `AWS_*` variables above; files are stored under
`media/` in the bucket. Until a bucket is configured, the admin rejects uploads
on Vercel instead of failing on save.

Citations link to `/knowledge-sources/<id>/file/#page=N`, which redirects to a
fresh signed bucket URL (or streams the file locally), so links keep working
after signed URLs expire. Vercel limits request bodies to 4.5 MB, which caps
the size of a PDF uploaded through the admin.

### Knowledge-base reloads

Reloads run inside the admin's request, so they are time-bounded: sources load
in parallel (4 at a time, with one retry after a dropped connection). A source
that fails, times out, or has no readable text is **skipped**: the rest are
indexed, and the skipped ones are listed in the dashboard message, in the
dashboard's Note, in the API's `skipped` field, and by `load_sources --reload`.
If *no* source can be loaded, the reload fails and the previous index stays live. A reload that was killed anyway
(e.g. by a platform timeout) shows as an error after its budget plus a minute,
and can then be retried. Only one reload runs at a time; the API returns `409`
for a second one.

Build: `pip install -r requirements.txt && python manage.py collectstatic --no-input && python manage.py migrate`
Start: `gunicorn config.wsgi`

Static files are served by WhiteNoise, so no separate static host is needed.
