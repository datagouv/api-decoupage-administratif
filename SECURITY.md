# Security review of the API

Review of 2026-12-09, on `main` after the merge of PR #43 (`147a243`), plus the
`nom=` rules committed in `e1e72de`.

**Scope:** `app/`, the Dockerfiles, the requirements files and the installed
Python packages. `build_data/` is out of scope: it never runs exposed on a
network.

**Method:** reading the code and configuration, plus the timings measured during
the performance work (`BENCHMARK.md`). No attack was run, no vulnerability
scanner was run, and the Docker image was not built.

## Summary

| # | Point | Priority | Status |
|---|---|---|---|
| 1 | Some requests produce enormous answers | 1: denial of service | Mostly handled: `nom=` rules; nginx caches every answer, one API call per cold URL; rate limit on cache misses |
| 2 | One slow request blocks all the others | 1: denial of service | Mostly handled: `def` endpoints, 4 workers, query timeout |
| 3 | No concurrency settings in the deployment | 1: denial of service | Handled: 4 workers, `--limit-concurrency`, nginx with cache, rate and connection limits per IP |
| 4 | Internal errors are sent to clients | 2: information leak | Handled: generic message + reference to clients, details in the log |
| 5 | Debug options exist in production code | 2: information leak | Handled: warned at startup, clear error when unavailable, configurable profile path |
| 6 | SQL built by concatenating strings | 3: SQL | Handled: no request value pasted into SQL; `LIKE` wildcards fixed; guard test on every parameter |
| 7 | Little validation of input sizes | 3: input | Handled: `nom` 500 characters, codes 50, `fields`/`type`/`zone` 50 values, URL 4 KB in nginx |
| 8 | Dependencies aren't pinned | 4: supply chain | Handled: lock files with exact versions and hashes, `--require-hashes` in the Dockerfile |
| 9 | No vulnerability scanning | 4: supply chain | Handled: `security_scan.sh` (pip-audit + osv-scanner, locks and image), pre-commit hooks, weekly GitHub Actions job |
| 10 | The runtime image doesn't match the code | 4: supply chain | Handled: monitor imported only when enabled; compose uses the main `Dockerfile` |
| 11 | The container runs with too many privileges and too much trust | 5: container | Handled: non-root API, base images pinned by digest, read-only containers without capabilities in compose |
| 12 | Exposure settings are left at their defaults | 5: container | Handled: public docs confirmed as deliberate; proxy headers trusted from nginx only; CORS `*` and HEAD support (`HEAD-PREFLY.md`) |

Suggested order: 1–3, then 4, then 8–10, then 11, then 6, 7 and 12.

## Priority 1: denial of service

Points 1 and 2 come from the same thing: one small, anonymous request can make
the server do a lot of work. Point 1 is about how much work a single request
can cause; point 2 is about why the server can't do anything else while that
work runs.

### 1. Some requests produce enormous answers

**What happens.** The list endpoints (`/communes`, `/departements`, `/regions`,
`/epcis`, `/aom`, `/groupement_collectivites_territoriales`) all work the same
way:

- **No default cap:** `limit` is optional. When it's absent, the API returns
  every row that matches.
- **No limit on what each row contains:** `format=geojson&geometry=contour`
  attaches each entity's full outline, and the list endpoints also accept
  `fields=contour`.
- **Built whole in memory:** the answer is assembled as one big string, then
  sent.

**The heaviest requests measured:**

| Request (about 60–100 bytes) | Answer | Server time |
|---|---|---|
| `/departements?format=geojson&geometry=contour` | 66 MB | 0.64 s |
| `/regions?format=geojson&geometry=contour` | 39 MB | 0.46 s |
| `/groupement_collectivites_territoriales?fields=code,population&format=geojson` | not measured | 1.2 s |
| `/communes?fields=code,nom,bbox` | 6.4 MB | 0.17–0.4 s |

A 100-byte request producing a 66 MB answer is a ratio of about 660,000 to 1.
The contour sizes were measured before coordinates were rounded at build time;
they are smaller now, but of the same order.

**Three resources an attacker can drain:**

1. **CPU, and in practice the whole worker:** each heavy request takes 0.5–1.2 s
   of the server's only processing thread (see point 2).
2. **Memory:** a 66 MB answer exists several times over while it's being built
   (the rows returned by SQLite, the string that joins them, the bytes sent),
   probably around 200 MB per request at peak (estimate, not measured). Once
   built, the answer stays in memory until the client has downloaded it all. A
   client that reads very slowly holds those megabytes for minutes; twenty such
   clients take several GB, enough to trigger the kernel's out-of-memory killer.
3. **Outgoing bandwidth:** 66 MB per request, which can cost money and saturate
   the link for legitimate users.

**Why it's easy to exploit:** the API is public and anonymous; there is no rate
limit, no response-size cap and no request timeout in the repository; a `curl`
loop on one URL is enough.

**Decisions taken (2026-12-09):**

- Lists without `nom=` stay unlimited: big answers will be handled by a cache
  (the data only changes at each rebuild).
- `nom=` searches are bounded. Done, committed in `e1e72de`:
  - without `limit`, at most **50** results (an explicit `limit` still accepts
    1–1000);
  - no letter once normalized (`nom=123`, `nom=--`, `nom=%20`): **400**;
  - 1–2 letters: **exact name only** (16 communes have such names: Y, Eu, Oz,
    Oô…), so `nom=sa` returns `[]` instead of thousands of matches;
  - 3 letters or more: substring search, as before.
  - Code in `app/nom_search.py`; tests in `tests/test_nom_rules.py`.

**Done since:** nginx in front of the API caches every answer,
the big ones included, with one API call per cold URL (`proxy_cache_lock`),
and rate-limits cache misses per IP (`NGINX.md`). Note that `nom=` with nothing after it returns the full list: the
comma-splitting middleware drops empty parameters, so the request is treated
as having no `nom`.

### 2. One slow request blocks all the others

**What happens.** uvicorn runs the app in one process with one event loop: a
single thread that takes turns between all requests, switching only at each
`await`. The endpoints are `async def`, but the call they make is synchronous
(`db.execute(...).fetchall()`). While SQLite works, the thread never reaches an
`await`, so the worker:

- doesn't accept or read new requests;
- doesn't send answers that are already built, even small ones;
- doesn't answer `/health`.

**The effect, in numbers.** While a 0.64 s request runs, a `/communes/75056`
that normally takes 4 ms waits until it finishes, roughly 160 times longer. The
worker's ceiling is about 1.5 heavy requests per second; sending 2 per second
builds an endless queue, and every user ends up with timeouts. The pool of 10
database connections doesn't help: the queries run one after another on the
same thread.

**What makes it worse:**

- **Abandoned requests still run:** a SQLite query isn't interrupted when the
  client disconnects.
- **Health checks fail:** an orchestrator may restart the container, which then
  starts with a cold cache, slowing the next requests even more.
- **Not just attacks:** a few legitimate users downloading the full commune
  list at the same moment produce the same effect.

**Why points 1 and 2 add up:** point 1 alone, on a server able to work in
parallel, would spread the load and stay absorbable for a while. Point 2 alone,
with only fast requests, would go unnoticed. Together, a few heavy requests per
second, from a single machine, are enough to make the whole API unavailable.

**Done (2026-12-09): options A + C.**

- **A:** every endpoint that queries the database is now a plain `def`
  (`app/main.py`; only `root()` and `lifespan()` stay `async`). FastAPI runs
  them in its thread pool (40 threads), and `sqlite3` releases the GIL during
  queries, so they run in parallel while the event loop stays free.
- **Pool:** `DB_POOL_SIZE = 40` connections (one per thread) plus 10 extra, in
  `app/database.py`, instead of 10 + 20.
- **C:** `ENV WEB_CONCURRENCY=4` in the `Dockerfile`:
  uvicorn starts 4 worker processes, adjustable at deployment
  (`-e WEB_CONCURRENCY=...`).

Measured on the dev VM (4 cores): a 4 ms request (`/communes/75056`) timed
every 50 ms while heavy requests (`/departements?format=geojson&geometry=contour`,
36.5 MB) run in parallel:

| Setup | Heavy in parallel | Small request meanwhile (median / max) |
|---|---|---|
| Before: `async def`, 1 worker | 4 | 3,773 ms / 3,773 ms (blocked until all finished) |
| `def`, 1 worker | 4 | 12 ms / 186 ms |
| `def`, 4 workers | 4 | 15 ms / 134 ms |
| `def`, 4 workers | 8 | 23 ms / 348 ms |

The test client (one Python process downloading all the answers) was probably
the bottleneck, which is why 1 and 4 workers look similar here; the difference
should show on a real multi-client load.

**Also done: option D, bounding requests.**

- **Concurrency limit:** `ENV UVICORN_LIMIT_CONCURRENCY=100` in both
  Dockerfiles. Per worker, beyond 100 open connections (idle keep-alive ones
  included) or running requests, uvicorn answers 503 at once instead of
  queuing. Behind a reverse proxy, keep it above the number of connections the
  proxy keeps open to each worker. Measured with a limit of 5 and 20 parallel
  full lists: 4 served, 16 refused with 503 in 27–52 ms.
- **Query timeout:** a SQLite progress handler (`app/database.py`) aborts any
  SQL query, execution and row reading included, after `SQLITE_QUERY_TIMEOUT`
  seconds (`ENV SQLITE_QUERY_TIMEOUT=60`; 0 disables it). The endpoint then
  answers **503** "La requête a dépassé le temps maximal autorisé." without
  SQL details: the 21 `except` blocks of `app/main.py` go through
  `server_error()`, which keeps the existing 500 for every other error (point 4
  is still open). Measured with a 50 ms limit: queries cut at 57–104 ms, and
  the connection keeps serving normally afterwards.
- **Handler limit:** it runs every 100 SQLite instructions (cost measured
  negligible). A query with few but very expensive rows (all 18 region
  contours) can finish before the first call; its cost is bounded by the table
  size (under 1 s). Queries that can run away (big lists, name searches, cold
  cache) go through many instructions and are cut.
- **Why 60 s:** full lists must never be cut. With 10 s, two of them always
  were: `/groupement_collectivites_territoriales` and `/communes` with
  `format=geojson&geometry=contour`. Measured on the dev VM (sshfs mount, where
  the kernel drops the file cache at each open, so each new connection starts
  cold), with 4 workers and a cold start:

  | Endpoint (GeoJSON, contours) | Answer | Cold | Warm |
  |---|---|---|---|
  | `/communes_associees_deleguees` | 24.8 MB | 2.4 s | 1.9 s |
  | `/departements` | 36.5 MB | 1.7 s | 0.3 s |
  | `/regions` | 21.5 MB | 0.9 s | 0.2 s |
  | `/epcis` | 91.6 MB | 6.4 s | 0.9 s |
  | `/groupement_collectivites_territoriales` | 726.6 MB | 30.7 s | 7.0 s |
  | `/aom` | 71.2 MB | 4.3 s | 0.9 s |
  | `/communes` | 353.4 MB | 29.5 s | 3.5 s |

  All answer 200 with 60 s. Margin left: about 2× the slowest cold call. Under
  load (several of these in parallel, each slower), a cold
  `/groupement_collectivites_territoriales` could still pass 60 s: the planned
  cache for big answers removes that risk. On production's local disk, time
  these calls once after a restart to confirm the margin.
- **Memory (point 1):** the 727 MB answer brings one worker to about 2.3 GB of
  RAM. Several such requests at once, across 4 workers, can exhaust memory;
  another reason to serve big answers from the cache.

**What remains:** blocking is pushed back, not removed: enough simultaneous
heavy requests still fill all threads up to the concurrency limit. Next: the
planned cache, a rate limit at the proxy, and separate limits for heavy and
light requests (option B) if measurements show heavy requests still starve
light ones.

### 3. No concurrency settings in the deployment

The Dockerfile starts uvicorn with a single worker and no limit on simultaneous
connections. Nothing upstream (reverse proxy, rate limiter, response cache)
appears in the repository.

**Handled:** 4 workers and `UVICORN_LIMIT_CONCURRENCY=100` (point
2), and an nginx in `docker-compose.yml` (`NGINX.md`): cache of every answer,
the API no longer published on the host, 20 r/s per IP on cache misses (burst
100) and 20 simultaneous connections per IP, then 429. Behind another proxy,
`set_real_ip_from` must be set, or all clients share these limits.

## Priority 2: information leaks

### 4. Internal errors are sent to clients

- **Error pages:** about 20 endpoints turn any exception into a 500 whose
  `detail` contains `str(e)` (`"Erreur serveur: {str(e)}"` in `app/main.py`).
  During this review, a missing view produced answers containing the full SQL
  query, table names and SQLite messages.
- **`/health`:** it returns the raw exception text in an `error` field.
- **Why it matters:** this shows the schema to anyone probing the API and makes
  crafted attacks easier.

**Handled:** `server_error()` (`app/main.py`, used by every
endpoint) and `/health` no longer send the exception's text.

- **To the client:** a generic message with a short random reference, for
  example `{"detail": "Erreur interne du serveur (référence : 7b6d202b)."}`
  (500), or the timeout message with its reference (503). `/health` answers
  `{"status": "unhealthy", "database": "disconnected", "reference": "…"}`.
- **In the server log:** the same reference with the exception and its full
  traceback (`Erreur serveur [ref 7b6d202b]` followed by the SQLAlchemy and
  SQLite errors), so a reported error can be found.
- **Checked:** on an API started on an empty database, three endpoints
  answered 500 with only the generic message, while the log had the
  references, the `no such table` errors and the tracebacks. Unit tests in
  `tests/test_server_errors.py` (they call the helpers directly: an internal
  error can't be triggered over HTTP). Full suite through compose: 713 passed.
- Exceptions raised outside these handlers already get Starlette's plain
  `Internal Server Error`, without details.

### 5. Debug options exist in production code

- **`PROFILING`:** writes a profile to a fixed path, `/tmp/output.pstats`.
- **`SQLALCHEMY_MONITOR_GLOBAL` / `SQLALCHEMY_MONITOR_EACH`:** log every SQL
  query.
- **The risk:** both are off by default, but they're controlled by environment
  variables, and `config.env` shows they get toggled. Turned on by mistake in
  production, they leak data into logs and cost performance.

**Handled:** the options stay (they're useful in development),
but can no longer be on unnoticed.
- **Warned at startup:** each option turned on logs a warning in every worker,
  saying what it does and that it isn't for production, e.g. `Option de
  diagnostic SQLALCHEMY_MONITOR_EACH activée : chaque requête SQL et ses
  paramètres, dans le journal. Ralentit l'API ; à ne pas utiliser en
  production.` A normal run logs none.
- **Clear error:** `SQLALCHEMY_MONITOR_GLOBAL` in the API image (where the
  monitor isn't installed) crashed with a bare `ModuleNotFoundError`; it now
  stops with a `RuntimeError` explaining why.
- **Profile path:** `PROFILING_FILE` (default `/tmp/output.pstats`, which is in
  memory in compose) instead of a fixed path.
- **Correction about `config.env`:** its names are lowercase (`profiling`,
  `sqlalchemy_monitor`), while the code reads `PROFILING` and
  `SQLALCHEMY_MONITOR_GLOBAL`. Environment variables are case-sensitive on
  Linux and nothing loads that file, so it doesn't actually turn anything on.
- **Checked:** unit tests (`tests/test_debug_options.py`); a local server with
  `PROFILING` and `SQLALCHEMY_MONITOR_EACH` on (both warnings, SQL logged,
  profile written to `PROFILING_FILE`); the API image with
  `SQLALCHEMY_MONITOR_GLOBAL` on (exit 1 with the message); test suite through
  compose: 715 passed.

## Priority 3: SQL and input

### 6. SQL built by concatenating strings

Columns, `ORDER BY`, and the `zone` and `type` filters are pasted into the SQL
text.

- **No injection found:** user values are passed as bound parameters, and what
  is pasted comes from fixed lists (allowed zones, field-to-column
  dictionaries, `Literal` types).
- **The weakness:** safety relies on every one of these checks being right, in
  each entity file. One forgotten check in a future change becomes an
  injection. A single shared way to build these fragments would make that
  mistake harder.

**Handled, 2026-12-09.** Inventory: 43 distinct pieces pasted
into SQL text (104 uses), nearly all column names and fragments written in
the code. Only `zone` and `type` pasted request values (checked first, but
in separate lines, 4 copies).

- **No request value pasted into SQL any more:** `app/sql_params.py` holds
  the shared helpers. `sql_in(column, values, params, prefix)` binds each
  value (`:zone_0, :zone_1`); it replaces the `zone` copies (communes,
  departements, regions), `type` (communes), the `code_insee IN` list and the
  interco `nature` filter. Behavior unchanged: an invalid `zone` still
  ignores the whole filter, as in the legacy API.
- **`LIKE` wildcards (a real bug, not an injection):** values were bound but
  `%` and `_` weren't escaped. `codePostal=%` returned all 34,964 communes,
  `codeDepartement=%` (intercommunalities, EPCI) all of them up to `limit`,
  `codeDepartement=4_` departments 40–49. These filters now use `instr()`, a
  literal search with no wildcard: `code_postal_sql` (exact code in the list)
  and `json_code_list_sql` (exact code in the JSON list). A value with a
  comma (or a quote for JSON lists) matches nothing. Same speed as `LIKE`
  (measured: 9.7 vs 10.9 ms, 9.1 vs 9.3 ms).
- **Name search:** no `LIKE` any more. The search uses word tables, and the
  query is a bound parameter split in SQL (`app/nom_search.py`,
  `SCORING_LEGACY.md`); `nom` is ignored with `lat`/`lon`. Until then,
  `like_contains` refused `%`, `_` and `\` instead of escaping them
  (`LIKE … ESCAPE` measured up to +44% on the name search); it is removed.
- **Guard test, `tests/test_sql_guard.py`:** reads `/openapi.json`, so it
  covers every route and text parameter, including future ones. Hostile
  values (quotes, `--`, `;`, `\`, `%`, `_`) must never give a 500, and `%`/`_`
  must answer like a value matching nothing (except `nom`: 400). On the
  previous code it finds exactly the 5 wildcard cases above; on the new code,
  none. About 800 requests: through nginx, raise the rate limit as for the
  whole suite.
- **Unit tests, `tests/test_sql_params.py`:** the helpers on an in-memory
  SQLite database; the SQL text never depends on the value.
- **Checked:** valid queries return the same results as before (postal
  codes, departments including `2A`, regions, zones, types, natures, name
  search with `lat`/`lon`); test suite through compose: 770 passed.
- **Not done, deliberately:** moving to a query builder (SQLAlchemy Core)
  would rewrite every entity, with a regression risk in the tuned
  JSON-building SQL, for code without an injection.

### 7. Little validation of input sizes

- **Strings:** `nom`, `code` and `codePostal` have no maximum length.
- **Lists:** there's no limit on the number of `fields`, nor on the query
  string as a whole.
- **Name search:** `LIKE '%…%'` scans the whole table and doesn't escape `%`
  and `_` (they're removed by normalization today, but nothing enforces it),
  then up to 500 candidates are scored in Python. Cheap per request, but it
  adds up under the load described in point 1.
- **Done:** `nom=` must now contain at least one letter, and 1–2 letters use an
  exact match (see point 1).

**Handled, sizes chosen on 2026-12-09** from the data and from
real URLs (`urls_to_test.txt`: query strings under 160 characters, at most
9 `fields`):

| Input | Limit | Why | Over the limit |
|---|---|---|---|
| `nom` | 500 characters | Longest name in the database: 199 (a syndicat), 45 for a commune | 422 |
| Codes: `code` (path and query), `codePostal`, `codeDepartement`, `codeRegion`, `codeEpci`, `codeParent`, `siren`, `ancienCode`, `chefLieu`, `boost` | 50 characters | Real codes are 2 to 9 characters; 50 keeps typo URLs such as `code=44109?fields=…` answering `200 []`, as in the legacy API | 422 |
| `fields`, `type`, `zone` | 50 values | 21 known fields at most; `a,b,c` counts as 3 values | 422 |
| Request line (URL) | 4 KB in nginx | 20 times the longest real URL; the same buffer caps each header line | 414 (400 for a header line) |

- **Where:** the limits are in `app/input_limits.py`, applied with
  `max_length` on every `Query`/`Path`, so they're checked before any SQL
  query and published in the OpenAPI schema (`maxLength`, `maxItems`). nginx:
  `large_client_header_buffers 4 4k` (default `4 8k`).
- **Fixed on the way:** `get_commune_fields` had `description=…` as a function
  argument instead of a `Query` argument, so 7 routes published a useless,
  unbounded `description` query parameter.
- **Checked:** `tests/test_input_limits.py` (19 tests: over the limit → 422,
  at the limit and real values → 200); through nginx, a 4.2 KB URL → 414 and
  a 5 KB cookie → 400; test suite through compose: 734 passed.
- **`LIKE` wildcards:** handled in point 6.

## Priority 4: dependencies and supply chain

### 8. Dependencies aren't pinned

`requirements-api.txt` only gives minimum versions (`fastapi>=0.104.0`, and so
on), with no lock file and no integrity hashes. Each Docker build installs
whatever is newest that day, possibly a broken or compromised release. No two
builds are guaranteed identical, and it's hard to know what runs in production.

**Handled:**
- **Inputs and locks:** the direct dependencies are in `requirements-api.in`
  and `requirements.in` (which includes the API's). `update_requirements.sh`
  (`uv pip compile --universal --generate-hashes`) generates
  `requirements-api.txt` (25 packages) and `requirements.txt` (58): every
  package, indirect ones included, at an exact version with its hashes. The
  API lock is constrained by the build lock, so the database build and the API
  image get the same versions of shared packages.
- **Dockerfile:** `pip install --require-hashes` of `requirements-api.txt`. The
  database is built outside Docker, with `requirements.txt`.
- **Checked:** both locks install in `python:3.13-slim-trixie`; with every
  hash of one package altered, pip refuses it ("THESE PACKAGES DO NOT MATCH
  THE HASHES"). Test suite through compose on the new image: 713 passed.
- **Versions changed by the lock:** fastapi 0.166.0 and uvicorn 0.56.0 (the
  dev venv had 0.165.2 and 0.55.0).
- **Not locked:** `requirements-dev.txt` (tests and tools, not in the images).

### 9. No vulnerability scanning

- **Python packages:** no `pip-audit` or `osv-scanner`, locally or in CI. The
  versions installed in the dev venv are recent (FastAPI 0.165.2, Starlette
  1.10.0, uvicorn 0.55.0, SQLAlchemy 2.1.10, Pydantic 2.14.4, Shapely 2.2.0,
  pyproj 3.8.0), but without a scan their known vulnerabilities are unknown.
- **The Docker image:** the base image and system packages (GEOS, PROJ,
  SpatiaLite, curl) aren't scanned either, for example with Trivy.
- **Note:** these tools query online vulnerability databases.

**Handled:** `security_scan.sh` runs pip-audit 2.10.1 and
osv-scanner 2.7.1 (its official Docker image, pinned by digest) on both locks,
then osv-scanner on the API's Docker image.
- **Fails** on any Python package vulnerability, and on any Debian
  vulnerability whose fix is published for trixie (fixed by rebuilding the
  image). Debian vulnerabilities without a trixie fix are only counted:
  failing on them would make the scan always fail.
- **First run (2026-12-09):**
  - Python, both locks and both tools: no known vulnerability.
  - **The image was behind Debian's security updates:** 27 vulnerabilities in
    glibc, openssl, libzstd and shadow had fixes in trixie-security (DSA-6693,
    6682, 6657, 6661) but weren't in `python:3.13-slim-trixie`. The image
    stages now run `apt-get upgrade`; the rebuilt image has 0 fixable.
  - Left: 215 Debian vulnerabilities in 32 packages with no trixie fix yet,
    including 14 in sqlite3 (fixed only in 3.53+/3.54, Debian testing) and
    libxml2, expat, tiff, curl. These come back fixable through the scan when
    Debian publishes fixes.
- **Checked that it fails when it should:** on the unpatched base image (exit
  1, the 27 listed), and with `requests==2.19.1` (both tools exit 1).
- **Leftover library:** `curl` the tool is gone, but `libcurl3t64-gnutls` is
  still in the API image, pulled in by PROJ (`libproj25`); 44 of the open
  curl CVEs are in it. Unused by the API, but present.
- **Run regularly:** new vulnerabilities are published while
  the repository doesn't change.
  - **Weekly GitHub Actions job** (`.github/workflows/security-scan.yml`):
    builds the API image (`--pull`, so with the latest Debian updates) and
    runs `security_scan.sh` every Monday, on changes to the dependencies, the
    `Dockerfile` or the script (on `main` and in pull requests), and on
    demand. Reports kept 30 days as an artifact. Actions pinned by commit,
    read-only token. Checked with actionlint 1.7.12; **not yet run on
    GitHub**.
  - **Pre-commit hooks:** `pip-compile` (uv) regenerates the locks when a
    `.in` or `.txt` changes, so a lock can't drift from its inputs (tested: an
    added dependency fails the commit with both locks updated); `pip-audit`
    checks the locks when they change. The full scan stays out of the hooks:
    it needs Docker, the network and a built image, and would fail unrelated
    commits.

### 10. The runtime image doesn't match the code

- **Missing package (fixed):** `app/main.py` always imported
  `fastapi_sqlalchemy_monitor`, which is only in `requirements.txt`, so the
  image would probably have crashed at startup. It is now imported only when
  `SQLALCHEMY_MONITOR_GLOBAL` is on, so the API image doesn't need this
  diagnostic tool; install `requirements.txt` to use that option.
- **Diverging Dockerfiles (fixed):** `docker-compose.yml` used
  `dockerfile.local`, older (Python 3.11 on Bookworm, no SpatiaLite, so
  `lat`/`lon` searches couldn't work). Compose now builds the
  main `Dockerfile`, database included. `docker-compose.dev.yml` builds its
  `api` stage only (`target: api`), the same image minus the database, which
  it mounts from `data/apigeo.db`. Checked: image
  built, `/health`, `lat`/`lon`, `nom=` rules and 4 workers OK.
  `dockerfile.local` has been deleted.
- **What that meant:** the image tested was probably not the one deployed.

## Priority 5: container

### 11. The container runs with too many privileges and too much trust

- **Root (fixed):** there was no `USER` line in the Dockerfile,
  so the API ran as root. The `api` stage now creates a system user `apigeo`
  with a fixed numeric UID/GID, 10001 (so `runAsNonRoot` can be checked under
  Kubernetes), and runs as `USER 10001:10001`. Code and packages stay owned by
  root, so the API can't modify them; it reads the database (mode 644) and
  only writes to `/tmp` (`PROFILING`). The full image (`FROM api`) inherits
  the user. The `sqlite-mmap` build stage still runs as root: it never runs
  exposed.
- **Unchecked download (optional check):** the database is built outside
  Docker, and the full image downloads it over HTTPS from `DB_URL`. Its
  checksum is only verified when `DB_SHA256` is given
  (`docker build --build-arg DB_SHA256=…`): without it, whoever can replace the
  file at that address chooses the data in the image. A checksum read from
  the same place as the database (`WORKFLOW.md`) only catches damaged or
  incomplete files; to catch a replaced file, it must come from somewhere
  else. The `build_data/` scripts still download their sources without
  checksum checks.
- **Leftover tool (fixed):** `curl` is no longer installed in the
  API image.
- **Floating base image (fixed):** `python:3.13-slim-trixie` was a
  tag, which can change between builds. It's now pinned by its multi-platform
  index digest (`ARG PYTHON_IMAGE=…@sha256:168d3a…`), and nginx too
  (`nginx:1.30.8-alpine@sha256:8eb04f…`). Debian security updates still reach
  the images through `apt-get upgrade`. Moving to a newer base image is a
  deliberate change: take the new digest with
  `docker buildx imagetools inspect <image>` (Dependabot could propose these
  updates; it isn't configured).
- **Container privileges in compose (added):**
  - **API:** read-only root filesystem, `/tmp` in memory, **all Linux
    capabilities dropped**, `no-new-privileges`. Checked in the container:
    UID 10001, `CapEff 0`, `NoNewPrivs 1`, `/app` not writable.
  - **nginx:** read-only root filesystem except the generated configuration,
    `/run` and `/tmp` (in memory) and the cache volume; capabilities reduced
    to `CHOWN`, `SETGID` and `SETUID`, needed by its root master process to
    start the workers as `nginx`; `no-new-privileges`. Checked: master
    `CapEff 0xc1`, workers UID 101 with no capabilities; cache, gzip and
    preflights work, also on a fresh cache volume.
  - Test suite through the hardened stack: 713 passed, no permission errors.
  - These settings are in `docker-compose.yml`: another deployment
    (Kubernetes, `docker run`) must set its own equivalents (`--read-only`,
    `--cap-drop ALL`, `--security-opt no-new-privileges`).
- **Rebuilt SQLite (deliberate trade-off):** the images install a
  `libsqlite3-0` rebuilt from Debian's own source with a higher
  `SQLITE_MAX_MMAP_SIZE` (`build_sqlite_mmap.sh`), held with `apt-mark hold`.
  It carries every Debian patch of the version it was built from (7 CVE
  fixes in 3.46.1-7+deb13u2), but a **new Debian security update of sqlite3
  no longer reaches the image by itself**: rebuild without cache
  (`docker build --pull --no-cache`), which rebuilds from the current Debian
  version. Worth a scheduled rebuild or a check of
  `https://security-tracker.debian.org/tracker/source-package/sqlite3`.

### 12. Exposure settings are left at their defaults

- **Docs (decided 2026-12-09: public, deliberately):** `/docs` (Swagger UI),
  `/redoc` and `/openapi.json` stay public, as FastAPI's defaults: it's a
  public API, and the schema only describes the public endpoints. They go
  through nginx like the rest (cache, CORS, limits). Note: `/docs` and
  `/redoc` load their JavaScript and CSS from the jsDelivr CDN at a floating
  major version (`swagger-ui-dist@5`), so a compromised or changed CDN file
  would run in visitors' browsers on the API's origin. Serving these files
  from the API (pinned) would remove that dependency, if wanted later.
- **Proxies (handled):** in compose, uvicorn trusts the
  `X-Forwarded-*` headers (`FORWARDED_ALLOW_IPS`), which is safe because only
  nginx can reach the API; nginx limits per client IP.
- **CORS (handled):** there was no CORS policy, so cross-origin
  use from browsers broke (the legacy API allows it). Now
  `Access-Control-Allow-Origin: *`, from the API's `CORSMiddleware` and from
  nginx on every answer, cache included; preflights answered; HEAD supported.
  `*` is fine for public data without cookies or authentication. Details in
  `HEAD-PREFLY.md`.

## Already good

- **Read-only database:** SQLite runs with `PRAGMA query_only = ON`, and
  the database can't be modified in compose: the container's filesystem is
  read-only, and `docker-compose.dev.yml` mounts the local file read-only.
- **Extension loading:** turned back off right after SpatiaLite is loaded.
- **Bound parameters:** user values go into SQL as parameters, not pasted into
  the text.
- **Typed inputs:** `limit` is bounded to 1–1000 when given, and FastAPI and
  Pydantic check the types of query parameters.
