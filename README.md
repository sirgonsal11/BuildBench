# BuildBench

A RAG chatbot for custom PC building (CS 2340, Project 3). Django backend, plain HTML/CSS/JS frontend.

## Run locally

Requires **Python 3.12 or newer** (Django 6); tested on 3.14.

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

On Windows (PowerShell), create and activate the environment with:

```powershell
py -3.14 -m venv .venv
.venv\Scripts\Activate.ps1
```

The `py` launcher doesn't see conda's Python; use its full path instead, e.g.
`& "$HOME\miniconda3\python.exe" -m venv .venv`.

Get a Gemini API key at https://aistudio.google.com/apikey and set
`GEMINI_API_KEY` in `.env` (gitignored, never commit it). Optional:

- `GEMINI_MODEL` (default `gemini-3.6-flash`): writes the answers.
- `GEMINI_REWRITE_MODEL` (default `gemini-3.1-flash-lite`): the small query router.
- `GEMINI_MAX_OUTPUT_TOKENS` (default `8192`, includes the model's thinking tokens).

### Multiple API keys (rate limits)

Set any number of extra keys as `GEMINI_API_KEY_2`, `GEMINI_API_KEY_3`, ... or as
one list, `GEMINI_API_KEYS=key2,key3`. Each Gemini call starts on the next key in
turn. The answer call also retries on the next key after HTTP 429, 401 or 403;
the router call doesn't retry and falls back to the default route.
Each line in `.env` needs a `NAME=value` form; a bare key on its own line is ignored.

## How it works (RAG)

1. **Load (admin):** an admin lists web pages as *sources*. On reload, each page
   is downloaded, stripped of HTML, cleaned and cut into ~2,000-character
   *chunks* with 250 characters of overlap, which are stored in the database.
   Splits prefer paragraph breaks, then sentence endings, then whitespace.
   Changing the chunking only affects the database after a reload.
2. **Route:** one short model call (`temperature=0`, 70 output tokens) reads the
   last two messages and the question, and returns
   `CATEGORY | QUERY_TYPE | SEARCH_QUERY` (see *Prompt routing* below).
3. **Retrieve:** `knowledge_base.retrieve()` ranks the chunks against the search
   query by TF-IDF cosine similarity and returns the best 20. This matches words
   and two-word phrases, not meaning, so synonyms are not found.
4. **Generate:** the top chunks (max ~6,000 characters, so usually about three of
   the 20), numbered by source, go into Gemini's system prompt with the
   category's instructions and the last 4 plain-text messages. Gemini is told to
   answer **only** from that context, to say when the dataset doesn't cover a
   question, and to cite each source it uses as `[n]`. No search or grounding
   tool is enabled, so it can't use the internet.
5. **Cite:** the server returns only the dataset sources the reply actually
   cites (numbers that aren't in the prompt are ignored), shown under the reply.

## Prompt routing (User Story 8)

| `QUERY_TYPE` | Meaning | Search query |
| --- | --- | --- |
| `NEW` | Unrelated to earlier messages, or the first question | The question, unchanged |
| `FOLLOW_UP` | Depends on the previous turn ("why?") | Topic keywords with pronouns resolved |
| `HYBRID` | Same subject with a new angle or constraint | Old subject plus new keywords |

The category picks the system prompt. Categories live in
[`chat/categories.json`](chat/categories.json) (`FACTUAL`, `EXPLANATION`,
`CREATIVE`), and you can add, edit or remove them without touching Python:

```json
"TROUBLESHOOTING": {
  "description": "When the router should pick this category.",
  "system_prompt": "How the assistant should answer."
}
```

- The file is re-read on each request, so edits need no restart.
- The grounding and citation rules (`GROUNDING_RULES` in `chat/services.py`) are
  always appended to a category's prompt.
- `DEFAULT_PROMPT` is hardcoded in `chat/services.py` and used when the router
  answers `NONE` or an unknown category, the call fails, or the file is missing
  or malformed. Entries named `DEFAULT` or `NONE` in the file are ignored.
- Each request logs `CATEGORY`, `QUERY_TYPE` and `SEARCH_QUERY`, and the chat UI
  shows `Type: <category>` next to the token count.

These lines, and the retrieval latency, print in the `runserver` console.

### Check scripts

```bash
python scripts/verify_retrieval.py       # TF-IDF against your local chunks
python scripts/verify_query_rewrite.py   # live routing demo (calls Gemini)
```

## Features

- Chat UI with Markdown rendering, suggested questions, a token-usage line with
  the routed category under each reply, and "New conversation" (which also clears
  the context).
- Bounded context: only the last 4 messages are sent with each question.
- Intent-based prompt routing configured in `chat/categories.json`.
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
  services.py      Gemini client, key rotation, query router, prompts, citations
  categories.json  editable intent categories and their system prompts
  knowledge_base.py  sources, loading/chunking, reload, TF-IDF retrieve()
  models.py        KnowledgeSource, DocumentChunk, KnowledgeBaseState
  admin.py         Django Admin registrations
  templates/chat/  chat page, topics page, knowledge-base dashboard
  static/chat/     app.css, chat.js
ingestion/         page/PDF readers, text cleaning and chunking
scripts/           retrieval and routing check scripts
templates/base.html
```

### Chat API

`POST /api/chat/` with `{"message": "...", "history": [{"role": "user" | "assistant", "content": "..."}]}`
returns `{"reply": "...", "sources": [{"number": 1, "title": "...", "url": "..."}], "usage": {...},
"truncated": false, "category": "FACTUAL", "query_type": "NEW"}`.
The client may send the whole earlier conversation (oldest turns are dropped past
200,000 characters), but only the last 4 messages reach the answer call.
Malformed history gets a 400. `sources` lists only the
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
- `retrieve(query, limit=20)`

`KnowledgeSource` uses the generic fields `source_type`, `location`, and
`configuration`. The current `web` loader scrapes HTTP(S) pages; later ingestion
stories can register file or API loaders without changing the reload workflow.
Likewise, `preprocess_text` is an explicit cleaning extension point.

`retrieve` uses local TF-IDF with cosine similarity (`scikit-learn`). It loads
every chunk per query and caches the fitted index until the texts change, which
is fine for thousands of chunks, not millions. It logs its latency in ms and returns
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

## System performance (User Story 10)

After applying migrations (`python manage.py migrate`), sign in as a staff
administrator and open `/system-performance/`. Links are available from the
chat sidebar and the knowledge-base dashboard. The Django Admin home (`/admin/`)
also includes a **System monitoring**
link to this page. Consecutive hours with no requests are collapsed by default;
expand a period to inspect the unchanged hourly details. Use **Refresh** to update the
snapshot. `GET /api/admin/performance/` returns the same data as JSON and requires
an active staff session (otherwise HTTP 403).

The dashboard covers a rolling 24-hour window: request count, success/failure
rates, average and nearest-rank P95 backend response time, slow requests,
per-stage averages, hourly activity, and the most recent 20 system failures.
Set `CHAT_SLOW_REQUEST_MS` in the environment to choose the response target;
its initial value is 10,000 ms, not a course-specified requirement.

The **Traffic & health** indicator uses the last five minutes. It turns yellow
at 10 requests/minute (five-minute average), 5% system failures, or P95 above
the response target; red at 30 requests/minute, 20% failures, or P95 above twice
the target. The highest level wins. Configure the volume thresholds with
`CHAT_TRAFFIC_WARNING_RPM` and `CHAT_TRAFFIC_CRITICAL_RPM`. Green with no recent
requests is explicitly labeled idle, not evidence of a successful health check.
The indicator reflects recorded requests, not live concurrency, and small
samples can change its color quickly. Refresh the page to recalculate it.

All requests to the chat endpoint are measured, including method/CSRF/input
rejections. HTTP 429 and 5xx responses count as system failures; other 4xx
responses are reported separately as client errors. Percentages use all
requests as the denominator. Latencies include successful and failed requests;
stage averages exclude stages a request did not reach. Hourly buckets include
the partial first and current hours of the rolling window. Non-chat endpoints
and evaluation CLI runs are not counted.

The independent `ChatRequestMetric` table stores a random request identifier,
timestamp, response status, timings, and a fixed error category. It stores no
message text, answer text, API keys, user identifiers, or raw exceptions.
`chat.monitoring` provides recording/summary/hourly/failure functions that future
usage-log work can reuse. Knowledge-base Clear/Reload does not delete metrics.
Metrics are currently retained until explicitly removed from the database.

The collector records backend time through response creation, excluding its
own metrics insert, network transfer, and browser rendering. A metrics write
failure is logged without altering the chat response. A worker forcibly killed
by the hosting platform may not persist a record; investigate such failures
using platform logs.

## Deploying

Settings read from environment variables:

| Variable | Purpose |
| --- | --- |
| `DJANGO_SECRET_KEY` | Required in production |
| `DJANGO_DEBUG` | `0` in production |
| `DJANGO_ALLOWED_HOSTS` | Comma-separated hostnames, e.g. `buildbench.onrender.com` |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | Comma-separated origins, e.g. `https://buildbench.onrender.com` |
| `GEMINI_API_KEY` | Required. Gemini API key (set as a secret on the host) |
| `GEMINI_API_KEY_2`, `_3`, ... / `GEMINI_API_KEYS` | Optional extra keys (any number; comma/space-separated list also works). Calls rotate through all keys and skip a rate-limited one |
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
