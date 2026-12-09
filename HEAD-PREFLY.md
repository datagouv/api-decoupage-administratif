# HEAD requests, CORS preflight and the cache

Investigation of 2026-12-09, run on throwaway copies (a wrapper around
`app.main` and an nginx container) and checked in Chrome. **Applied the same
day** (section 7); sections 2 and 4 describe the state before.

## 1. Summary

- **A browser preflight is an `OPTIONS` request, not `HEAD`.** The browser sends
  it before a cross-origin request that isn't "simple" (custom header such as
  `X-Requested-With` or `Authorization`, method other than GET/HEAD/POST…).
  A plain `fetch(url)` sends no preflight. `HEAD` is sent by `fetch(url,
  {method: 'HEAD'})`, link checkers, download tools (to read `Content-Length`)
  and some monitoring.
- **Bigger issue than HEAD: the API sends no CORS header at all.** No
  `Access-Control-Allow-Origin` on any answer, so **every cross-origin call
  from a browser is blocked**, even a simple GET. The legacy API allows it.
  This is a regression for every web map or page calling the API from another
  domain.
- **The cache adds a trap:** if the API only sends CORS headers when the request
  has an `Origin` (which is what Starlette's `CORSMiddleware` does), an entry
  filled by a client without `Origin` (curl, a server, the warm-up script) is
  then served to browsers without the header, and they block it. Demonstrated
  below.
- **Recommendation:** nginx owns CORS (constant `Access-Control-Allow-Origin:
  *` on every answer, preflights answered by nginx with 204), and the API
  gets HEAD support plus a CORS middleware for direct use without nginx.
  Tested end to end, in Chrome included.

## 2. Current state (measured)

| Request | API alone (uvicorn) | Through nginx (current config) | Legacy API |
|---|---|---|---|
| `GET` + `Origin` | 200, **no** `Access-Control-Allow-Origin` | 200, **no** ACAO | 200, ACAO = the origin, `Vary: Origin` |
| `HEAD` | **405** (`Allow: GET`) | 200 (nginx sends a `GET` to the API, then caches it) | 200 |
| `OPTIONS` preflight | **405** | **403** (`limit_except GET`) | 204 with `Allow-Methods`, `Allow-Headers` |

Causes:
- **HEAD at the API:** FastAPI's `@app.get` routes accept `GET` only.
  Starlette adds `HEAD` automatically to its own `Route`, but FastAPI's
  `APIRoute` doesn't.
- **CORS:** no CORS middleware in `app/main.py`.
- **nginx:** `limit_except GET` lets `GET` and `HEAD` through, and returns 403
  for everything else, `OPTIONS` included. `HEAD` already works there:
  `proxy_cache_convert_head` (on by default) sends the API a `GET`, and since
  the key has no method, `HEAD` and `GET` share the same entry.

## 3. API level

### HEAD

Two ways:

- **A. A small pure ASGI middleware (recommended)** that routes `HEAD` as `GET`:

  ```python
  class HeadAsGetMiddleware:
      """HEAD est traité comme GET ; uvicorn n'envoie pas le corps."""
      def __init__(self, app):
          self.app = app
      async def __call__(self, scope, receive, send):
          if scope["type"] == "http" and scope["method"] == "HEAD":
              scope = dict(scope, method="GET")
          await self.app(scope, receive, send)
  ```

  It's one place for the 22 endpoints, the same pattern as
  `SplitCommaListParamsMiddleware`. Uvicorn decides whether to send the body
  from **its own** copy of the scope, which still says `HEAD`, so the body is
  dropped and `Content-Length` stays correct. Tested: `HEAD /communes/75056` →
  200, `Content-Length: 320`, no body; `HEAD /communes/99999` → 404.
- **B. `@app.api_route(path, methods=["GET", "HEAD"])`** on each of the 22
  endpoints: more explicit, more lines, and every new endpoint must remember it.

Either way, **a HEAD costs as much as the GET** at the API: the answer is
computed, then thrown away. For the 727 MB lists that matters without nginx.
With nginx it doesn't: a HEAD miss reaches the API as a GET and fills the
cache, so a HEAD even warms the cache.

### CORS

Starlette's `CORSMiddleware`, for a public API without credentials:

```python
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET", "HEAD", "OPTIONS"],
    allow_headers=["*"],
    expose_headers=["X-Cache-Status"],
    max_age=86400,
)
```

Tested behavior:

| Request | Answer |
|---|---|
| `GET` without `Origin` | 200, **no ACAO**, `Vary: Origin` |
| `GET` / `HEAD` with `Origin` | 200, `Access-Control-Allow-Origin: *` |
| Preflight (`OPTIONS` + `Access-Control-Request-Method`) | 200, `Allow-Methods`, `Allow-Headers` (echoes the requested headers), `Max-Age` |
| `OPTIONS` that isn't a preflight | 405 |

Notes:
- **`*` rather than echoing the origin like the legacy API:** the data is
  public and requests carry no cookies, so `*` is enough. It's a **constant**,
  so it doesn't fragment the cache by origin. Echoing (or an allowlist) is
  only needed with credentials.
- **Order with the other middlewares:** the tested version has the HEAD
  middleware **outermost** (the last `add_middleware`, or wrapping the app), so
  every middleware and the routing see a `GET`. CORS only looks at the method
  for `OPTIONS`, so the order doesn't change its behavior.
- **`Max-Age`:** browsers cap it (Chrome at 2 hours, Firefox at 24 hours);
  86400 is fine.

**On its own, this is not enough behind the cache** (section 4).

## 4. Cache level

### The trap: entries without CORS headers

nginx stores **one copy per URL** and ignores `Vary` (`proxy_ignore_headers
Vary`, so that gzip and plain clients share one compressed entry). With the
API's `CORSMiddleware` alone, whoever fills the entry decides whether it has
the CORS header.

Demonstrated with the current nginx config in front of the API +
`CORSMiddleware`:

1. `curl` without `Origin` → `MISS`, answer without ACAO, stored.
2. A browser on another origin → **`HIT` without ACAO → blocked** ("No
   'Access-Control-Allow-Origin' header is present"). Same for HEAD.

Honoring `Vary: Origin` instead would not help: nginx keeps one variant per
key, so curl and browser requests would keep replacing each other, and each
distinct origin would replace the last one.

### The fix: nginx owns CORS

- **On every answer, cached or not, errors included:** a constant
  `Access-Control-Allow-Origin: *` (`add_header … always`), plus
  `Access-Control-Expose-Headers: X-Cache-Status` so pages can read the cache
  status. `Content-Length` is already readable (CORS-safelisted).
- **Preflights answered by nginx** with 204, without the API or the cache: they
  cost nothing and aren't rate-limited by the miss limit.
- **`proxy_hide_header Access-Control-Allow-Origin`** so a header from the API
  (if it gets the middleware) is never duplicated: two ACAO headers make the
  browser reject the answer.

Tested configuration, to add to `nginx/templates/default.conf.template`
(public server):

```nginx
    location / {
        # Préflight CORS : répondu par nginx, sans l'API ni le cache.
        if ($request_method = OPTIONS) {
            add_header Access-Control-Allow-Origin "*";
            add_header Access-Control-Allow-Methods "GET, HEAD, OPTIONS";
            add_header Access-Control-Allow-Headers $http_access_control_request_headers;
            add_header Access-Control-Max-Age 86400;
            add_header Vary "Access-Control-Request-Headers";
            return 204;
        }
        # OPTIONS doit être autorisé ici : limit_except est appliqué avant le if.
        limit_except GET OPTIONS { deny all; }
        proxy_hide_header Access-Control-Allow-Origin;
        ...
        add_header Access-Control-Allow-Origin "*" always;
        add_header Access-Control-Expose-Headers "X-Cache-Status" always;
        add_header X-Cache-Status $upstream_cache_status always;
        add_header Cache-Control $api_cache_control;
    }
```

Two nginx gotchas found while testing:
- **`limit_except GET` blocks the preflight even with the `if` before it:**
  nginx applies `limit_except` when it selects the location configuration,
  before the `if … return` runs. Hence `limit_except GET OPTIONS`. Other
  methods (POST…) still get 403.
- **`add_header` isn't inherited** by a block that has its own `add_header`:
  the CORS headers must be repeated in each block that sets headers (the
  `location`, and the `if` for the preflight).

Allowing the request headers the browser asks for
(`$http_access_control_request_headers`) is safe here: the API reads none of
them, and there are no credentials.

## 5. Results with the recommended setup

Through the throwaway nginx (fix applied) in front of the API with
`CORSMiddleware` and the HEAD middleware:

| Request | Answer |
|---|---|
| `curl` without `Origin` (fills the cache) | 200, ACAO `*`, `MISS` |
| Browser `GET`, same URL | 200, ACAO `*`, **`HIT`** |
| `HEAD` + `Origin` | 200, ACAO `*`, `HIT` |
| Preflight | **204**, `Allow-Methods: GET, HEAD, OPTIONS`, requested headers allowed, `Max-Age` |
| `404` + `Origin` | 404, ACAO `*` |
| `POST` | 403 |

**In Chrome**, from a page on another origin (`http://127.0.0.1:8890`), on a
URL first cached by curl:

| `fetch` | Current config | Recommended setup |
|---|---|---|
| `GET` | blocked | 200, `HIT` |
| `HEAD` | blocked | 200, `HIT` |
| `GET` with `X-Requested-With` (preflight) | blocked | 200 |

nginx's log for that run: the browser sent **`OPTIONS`** (answered 204 by
nginx in 0 ms), then the `GET`. No `HEAD` as preflight.

## 6. Proposed changes (applied, see section 7)

1. `app/main.py`: `HeadAsGetMiddleware` (outermost) and `CORSMiddleware`
   (`*`, GET/HEAD/OPTIONS, `max_age`), so the API alone (dev, tests,
   deployment without nginx) matches the legacy behavior.
2. `nginx/templates/default.conf.template`: the block in section 4 (CORS on
   every answer, preflight answered by nginx, `limit_except GET OPTIONS`,
   `proxy_hide_header`).
3. Tests: `HEAD` returns the same status and headers as `GET` without a body;
   preflight returns 204/200 with the CORS headers; every answer carries
   `Access-Control-Allow-Origin: *` with or without `Origin`.
4. `NGINX.md` and `SECURITY.md` (point 12): update once applied.

Only point 1 is needed without nginx; with nginx, point 2 is what makes
browsers work reliably, whatever fills the cache.

## 7. Applied (2026-12-09, uncommitted)

- **`app/main.py`:** `HeadAsGetMiddleware`, added last so it's outermost, and
  `CORSMiddleware` (`*`, GET/HEAD/OPTIONS, all request headers,
  `X-Cache-Status` exposed, `max_age` 86400).
- **`nginx/templates/default.conf.template`:** the section 4 block. Also:
  `proxy_hide_header` on the API's `Access-Control-Expose-Headers` and `Vary`,
  replaced by `Vary: Accept-Encoding`. The API's `Vary: Origin` would make
  browsers and CDNs keep one copy per origin for an answer that no longer
  depends on it.
- **`tests/test_head_cors.py`** (28 tests): HEAD = GET without body (200,
  404, 400), CORS on GET/HEAD and on errors, `X-Cache-Status` exposed,
  preflight, other methods refused. They pass against the API alone and
  through nginx (statuses differ: preflight 200 vs 204, POST 405 vs 403).

Results:
- **Test suite: 709 passed**, against the API alone (uvicorn, 4 workers) and
  through nginx with a cold then a warm cache (rate limit raised for the
  suite).
- **Cache trap fixed:** an entry filled by curl without `Origin` is served
  with `Access-Control-Allow-Origin: *` on the next `HIT`; a single such
  header; preflights answered 204 by nginx, none reached the API.
- **Chrome**, page on another origin against the compose stack: `GET` (entry
  filled by curl) 200 `HIT`, `HEAD` 200 `HIT`, `GET` with a custom header
  (preflight) 200; `X-Cache-Status` readable from the page.
