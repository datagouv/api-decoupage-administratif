# Plan: nginx in front of the API, with a cache for big answers

Plan of 2026-12-09. Nothing is implemented yet. Related: `SECURITY.md`
(points 1, 3, 10, 11 and 12).

## 1. Compose layout

- **New `nginx` service** in `docker-compose.yml`:
  - an official image pinned to an exact version (for example
    `nginx:1.27-alpine`, or by digest, which also answers point 11 of
    `SECURITY.md`);
  - its configuration in a new `nginx/` folder, mounted read-only;
  - a **named volume** for the cache, so it survives container restarts.
- **The API is no longer published on the host.** `ports: "8000:8000"` becomes
  `expose: 8000`, so all traffic goes through nginx, which takes over host
  port 8000 so clients see no change.
- **`depends_on` with a health check** on the API's `/health`, so nginx only
  forwards to a ready API. The API image has no `curl`, so the check would use
  Python.
- **Done (prerequisite):** compose now builds the `api` stage of the main
  `Dockerfile` (`target: api`) and mounts the local `data/apigeo.db`.

## 2. Which answers are cached

A `map` on the query string sets a "cacheable" flag when:

- **there are no query parameters** (`/communes`, `/departements`, but also
  `/communes/75056`, which is small and harmless to cache);
- **`format=geojson`** is present;
- **`fields` mentions `contour`, `centre`, `mairie` or `bbox`**, whether
  written with commas, repeated (`fields=a&fields=b`) or URL-encoded (`%2C`).

Everything else, notably `nom=` searches and `lat`/`lon`, goes straight to the
API. Only `GET`/`HEAD` with status **200** are stored: never the 503 from the
query timeout or the concurrency limit, nor 500s. 404s are not stored at first.

**Option:** since the data only changes at each rebuild, caching *every* 200
answer would be simpler and would also absorb small requests. The rule above
is the targeted version requested. Extending it later is a one-line change.

## 3. Cache key and invalidation

- **Key:** method + path + query string, prefixed by a **data version**
  (`DATA_VERSION`, passed as an environment variable through the nginx image's
  built-in templates).
- **Invalidation at each rebuild:** bump `DATA_VERSION`. Old entries are no
  longer used and are evicted over time. Open-source nginx has no selective
  purge, so the alternative is to empty the cache volume when deploying.
- **Lifetime:** a long one (for example 7 days, or until the next rebuild),
  with `max_size` (for example 10–20 GB) and least-recently-used eviction. A
  single `/groupement_collectivites_territoriales` contour answer is 727 MB, so
  the size needs choosing with care.
- **Known limit:** `?a=1&b=2` and `?b=2&a=1` are two different entries, and
  someone can vary the URL to dodge the cache. Normalizing the query string
  would need nginx's JavaScript module (njs), which is optional and for later.

## 4. Big answers, cold calls and simultaneous requests

Measured on the dev VM (`SECURITY.md`, point 2): with contours, the biggest
answers are `/groupement_collectivites_territoriales` (727 MB, 31–37 s cold,
7 s warm) and `/communes` (353 MB, 23–30 s cold, 3.3 s warm).

- **`proxy_cache_lock on`:** if 50 clients ask for the same missing URL, only
  one request reaches the API and the others wait for its answer. That's the
  main protection for the 30 s cold calls. Its `proxy_cache_lock_timeout` must
  exceed the API's 60 s query timeout, or the waiting requests go to the API
  anyway.
- **`proxy_cache_use_stale` (updating, error, timeout, `http_503`) and
  `proxy_cache_background_update`:** if the API is slow, overloaded or down,
  nginx serves the copy it already has.
- **`proxy_read_timeout`** above the API's 60 s, for example 120 s. Otherwise
  nginx gives up first.
- **Buffering:** keep it on. nginx reads the API's answer quickly, which frees
  the worker, then sends it to the client at the client's pace. That removes
  the "slow client holds 727 MB in the API's memory" problem.

## 5. Compression

GeoJSON compresses very well, probably 5–10 times smaller (to be measured),
which saves a lot of bandwidth. Two options:

- **A. gzip in nginx:** simple, but nginx recompresses the cached answer **on
  every hit**. For 727 MB that's seconds of CPU per request.
- **B. gzip in the API** (Starlette's `GZipMiddleware`), with nginx caching the
  compressed variant (it handles `Vary: Accept-Encoding`). Each answer is
  compressed once, then served from the cache at almost no CPU cost.

Recommendation: **B** for the big answers, or A at a low level (1–2) to start,
measuring the CPU.

## 6. Protection (points 1, 3 and 12 of `SECURITY.md`)

- **`limit_req` per IP**, for example 10 requests/s with a burst of 20,
  possibly stricter on cache misses; **`limit_conn` per IP**, for example 10
  simultaneous connections.
- **`server_tokens off`**, small request-size limits (the API only receives
  `GET`s).
- **Real client IP:** nginx sends `X-Forwarded-For`, and uvicorn gets
  `--proxy-headers --forwarded-allow-ips` set to the nginx container. Otherwise
  the API's logs, and any IP rule, only see nginx.
- **Consistency with uvicorn:** the number of connections nginx keeps open to
  the API must stay below `UVICORN_LIMIT_CONCURRENCY` (100 per worker).

## 7. Observability

- An **`X-Cache-Status`** response header (`HIT`, `MISS`, `BYPASS`…) to check
  behavior.
- An access log with the cache status and response time.
- A **`Cache-Control: public, max-age=…`** header for cached answers, so
  browsers and any CDN can keep them too.

## 8. Warm-up after a deploy

A short script that requests the heavy URLs through nginx (the seven contour
lists, the full lists without parameters). The first real users then find them
already cached instead of waiting 30 s.

## 9. Verification

1. Two identical calls: `MISS` then `HIT`, the second fast.
2. Not cached: `nom=` searches, `lat`/`lon`, 503 and 500 errors.
3. Cached: the three rules (no parameters, `format=geojson`, geometry fields),
   in all the forms of `fields` described in section 2.
4. 20 identical requests on a cold URL: only one reaches the API
   (`proxy_cache_lock`).
5. Changing `DATA_VERSION`: everything becomes `MISS` again.
6. The `limit_req` and `limit_conn` limits answer 429 or 503.
7. The test suite (681 tests) runs **through nginx**.
8. Compressed sizes and CPU for the big answers.

## Decisions to take

1. **Host port:** nginx on 8000 (no change for clients) or 80/443? Is HTTPS
   handled by nginx or by something in front?
2. **Scope:** the targeted cache rule as requested, or every 200 answer?
3. **Invalidation:** a `DATA_VERSION` key, or emptying the volume at each
   deploy?
4. **Compression:** A (nginx) or B (API + cache)?
5. **Rate limits:** the proposed values, or values based on real traffic?
6. ~~**`dockerfile.local`:** align compose on the main `Dockerfile` first?~~
   Done: compose uses the `api` stage of the `Dockerfile`.
