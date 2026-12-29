# nginx in front of the API, with a cache

Implemented on 2026-12-09 (plan of the same day, then broadened: everything
is cached by default). Files: `docker-compose.yml` (service `nginx`),
`nginx/templates/default.conf.template`, `nginx/warm_cache.sh`, gzip in
`app/main.py`. Related: `SECURITY.md` (points 1, 3, 11 and 12) and
`HEAD-PREFLY.md` (HEAD, CORS and the cache).

## 1. Compose layout

- **`nginx` service**, image pinned to `nginx:1.30.8-alpine` (the current
  stable version; update it deliberately). Its configuration is the
  `nginx/templates/` folder, mounted read-only: at startup the image runs
  `envsubst` on it with the `NGINX_*` and `DATA_VERSION` variables and writes
  `/etc/nginx/conf.d/default.conf`.
- **Named volume `nginx_cache`** for the cache: it survives restarts and
  recreations of the container.
- **The API is no longer published on the host**: `expose: 8000` only. nginx
  takes host port 8000, so clients see no change.
- **Health check** on the API (`/health`, in Python: the image has no `curl`);
  nginx starts once the API is healthy.
- `FORWARDED_ALLOW_IPS: "*"` on the API: uvicorn trusts the `X-Forwarded-*`
  headers from nginx and logs the client's IP. Safe because only nginx can
  reach the API.

## 2. What is cached

**Every `GET`, whatever its parameters**, except `/health`. Stored statuses:
200 and the ones that only depend on the data, **400, 404, 422**. Never 5xx
(SQL timeout, uvicorn's concurrency limit, server errors), nor 429 or 307.

`HEAD` uses the same entry as `GET`: nginx forwards a `HEAD` miss to the API
as a `GET` (`proxy_cache_convert_head`, on by default) and the key has no
method.

## 3. Key, lifetime, invalidation

- **Key:** `DATA_VERSION|path|query string`.
- **Invalidation:** set a new `DATA_VERSION` when deploying a new database,
  and when deploying code that changes answers (e.g. the `LIKE` wildcard fix
  of SECURITY.md point 6: otherwise `codePostal=%` keeps its cached answer
  for up to `NGINX_CACHE_VALID`)
  (`DATA_VERSION=2026-12-09 docker compose up -d --build`). Old entries are no longer
  served and are evicted over time. Or empty the volume:
  `docker compose down && docker volume rm <project>_nginx_cache`.
- **Lifetime:** `NGINX_CACHE_VALID` (30 days); an entry not requested during
  that time is evicted too. Size capped by `NGINX_CACHE_MAX_SIZE` (20 GB),
  least recently used first.
- **To clients:** `Cache-Control: public, max-age=NGINX_CLIENT_MAX_AGE` (1 h)
  on 2xx/3xx; `no-store` on `/health`.
- **ETag and 304:** the API adds `ETag: W/"<DATA_VERSION>"` to its 200
  answers (`DataVersionEtagMiddleware`, `app/main.py`; `DATA_VERSION` is
  passed to the API container too). nginx stores it with the cached answer
  and answers `If-None-Match` with a **304 itself**, on a cached answer and on
  an uncached one alike: with the cache on, nginx doesn't pass
  `If-None-Match` to the API, it fetches the full answer, stores it, then
  compares. After `max-age`, a browser or CDN revalidates without downloading
  the answer again. The ETag is weak (`W/`) because nginx serves the same
  answer gzipped or not. A version-only ETag is enough because an ETag
  applies to one URL: it relies on the same rule as the cache key, a new
  `DATA_VERSION` whenever answers change. No ETag on errors nor on
  `/health`. Tests: `tests/test_etag.py` (skipped without nginx).
- **Calling uvicorn directly gives no 304:** the API sends the ETag but never
  compares `If-None-Match`, so it always answers 200 with the full body. A
  deployment that serves the API without this nginx (another proxy without
  this cache, or uvicorn exposed directly) needs a change first: answer 304
  in the API when `If-None-Match` matches `DATA_VERSION_ETAG` (in the same
  middleware, before running the route), or have its own proxy do it.
- **Known limit:** `?a=1&b=2` and `?b=2&a=1` are two entries, so a client can
  dodge the cache by varying the URL. The rate limit (section 6) is what
  protects the API there.

## 4. Big answers, cold calls, simultaneous requests

- **`proxy_cache_lock`** (timeout 150 s, above the API's 60 s SQL timeout):
  measured, 20 simultaneous requests on a cold URL → 1 request to the API,
  19 `HIT`s.
- **`proxy_cache_use_stale`** (error, timeout, updating, 500/502/503/504) and
  **`proxy_cache_background_update`**: if the API is slow or down, nginx
  serves the copy it has.
- **`proxy_read_timeout 180s`**; buffering on, through temporary files up to
  4 GB (`proxy_max_temp_file_size`): nginx reads the API's answer quickly, and
  a slow client no longer holds an API worker.

## 5. Compression (option B)

- The API compresses (Starlette `GZipMiddleware`, **level 1**, above 1000
  bytes). Measured on GeoJSON: ratio 2.5× at level 1 against 2.6× at level 9,
  but 86 MB/s instead of 6 MB/s (the 727 MB answer would take 2 minutes at
  level 9).
- nginx always asks the API for gzip (`Accept-Encoding: gzip`) and ignores
  `Vary` for the cache, so there is **one compressed copy per URL**. Clients get
  `Vary: Accept-Encoding`. Clients
  that don't accept gzip get it decompressed by nginx (`gunzip`); nginx never
  recompresses.

Measured through nginx (dev VM, database on sshfs):

| Answer | Size (gzip / plain) | MISS | HIT, gzip client | HIT, plain client |
|---|---|---|---|---|
| `/communes?format=geojson&geometry=contour` | 123 MB / 353 MB | 13–42 s | 0.09 s | 1.8 s |
| `/groupement_collectivites_territoriales?…contour` | 254 MB / 727 MB | 17–34 s | — | 3.7 s |

Content after decompression is byte-identical to the uncompressed answer.

## 6. Protection

- **Rate limit per IP on cache misses only**: `NGINX_RATE_LIMIT` (20 r/s) with
  a burst of `NGINX_RATE_BURST` (100), then 429. Misses go through a second,
  internal `server` (127.0.0.1:8001) that applies the limit, keyed on the
  client IP sent by the public server (`X-Real-IP`). nginx checks rate limits
  before looking in the cache, hence the second server. Cache hits are not
  rate-limited: they cost almost nothing. Measured: 300 quick requests on a
  cached URL → 300 × 200; on 300 distinct URLs → 192 × 200, 108 × 429.
- **Simultaneous connections per IP**: `NGINX_CONN_PER_IP` (20), on all
  requests, then 429. Measured: 40 parallel → 20 × 200, 20 × 429.
- Only `GET`/`HEAD`, plus CORS preflights (`OPTIONS`) answered by nginx with
  204; other methods get 403. `server_tokens off`, `client_max_body_size 16k`,
  `large_client_header_buffers 4 4k` (URL over 4 KB → 414; SECURITY.md,
  point 7).
- **CORS:** `Access-Control-Allow-Origin: *` added by nginx to every answer,
  cached or not, errors included; the API's CORS headers are hidden so a cache
  entry filled without `Origin` still works in browsers. Details in
  `HEAD-PREFLY.md`.
- **Behind another proxy** (HTTPS in front): every request then comes from that
  proxy's IP, so all clients share the limits. Configure
  `set_real_ip_from` / `real_ip_header` before production.
- At most 8 idle connections per nginx process to the API, well below
  `UVICORN_LIMIT_CONCURRENCY` (100 per worker).

## 7. Observability

- `X-Cache-Status` header on every answer (`HIT`, `MISS`, `BYPASS`, `STALE`…).
- Access log with the cache status and times:
  `... 200 123261575 cache=MISS rt=13.201 urt=13.150`.

## 8. Warm-up after a deploy

`nginx/warm_cache.sh [base URL]` requests, one by one, the heavy answers of
the seven list endpoints (no parameter, `fields=contour`, GeoJSON with
contours or centres) and prints the status, time and cache status of each.

## 9. Verification (2026-12-09)

1. Two identical calls: `MISS` then `HIT`. Cache kept across a restart. ✅
2. Cached in every form: no parameter, `nom=`, `lat`/`lon`, 404, 400.
   `/health`: `BYPASS`. ✅
3. Same content for gzip and plain clients, from one cache entry. ✅
4. 20 simultaneous cold requests: 1 reaches the API. ✅
5. New `DATA_VERSION`: `MISS`, then `HIT`; back to the old one: `HIT`. ✅
6. Rate and connection limits: 429 (numbers in section 6). ✅
7. **Test suite through nginx: 681 passed (709 with the HEAD/CORS tests), cold cache (22 s) and warm cache
   (10 s)**, run with the rate limit raised
   (`NGINX_RATE_LIMIT=1000r/s NGINX_RATE_BURST=1000`). With the default limits
   it fails with 429s: it sends about 60 distinct, uncached requests per
   second from one IP, which is the traffic the limit is there to slow down.
8. Fixed along the way: redirects (`/communes/` → `/communes`) lost the port;
   nginx now forwards the client's `Host` (`$http_host`).
9. ETag and 304 (2026-12-10, `tests/test_etag.py`): `If-None-Match` with the
   current ETag gives a 304 with no body, with `ETag`, `Cache-Control` and
   CORS headers, on a `HIT` and on a `MISS`, with or without gzip, for GET
   and HEAD; another ETag gives the full 200. ✅

## 10. Open points

- **One 502 on a cold `/groupement_collectivites_territoriales` contour list:**
  a uvicorn worker died while building the answer, and uvicorn restarted it.
  Not reproduced in the next three tries. The API container's memory peaks at
  3.3–4.3 GB while building that 727 MB answer (with or without gzip), so the
  most likely cause is memory pressure on the 11 GB dev VM; the kernel log
  wasn't readable to confirm it. nginx didn't cache the 502, and the retry
  succeeded. Warming the cache after deploy (`nginx/warm_cache.sh`) makes it
  a one-time cost.
- **HTTPS:** not handled here; nginx listens on 8000 in plain HTTP.
- **Rate limit values:** defaults to adjust with real traffic.
