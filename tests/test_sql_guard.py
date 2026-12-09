"""Hostile values in every text parameter of every route (SECURITY.md, point 6).

The routes and parameters come from /openapi.json, so a new route or
parameter is covered without changing this file. For each one:
- SQL-like values (quotes, comments, ;) never cause a 500;
- % and _ are never wildcards: they answer exactly like a value that matches
  nothing (except nom, where a value without a letter answers 400).

Through nginx, run it with the rate limit raised, like the whole suite
(NGINX_RATE_LIMIT=1000r/s NGINX_RATE_BURST=1000, see WORKFLOW.md): it sends
about 800 requests.
"""

from urllib.parse import quote

from conftest import API_BASE_URL, TIMEOUT

HOSTILE = ["'", '"', "\\", "') OR 1=1 --", "1; DROP TABLE communes; --", "%", "_"]
NOTHING = "zz9zz"
SKIPPED = {"lat", "lon", "limit", "offset"}  # numbers: validated by FastAPI


def _cases(http):
    spec = http.get(f"{API_BASE_URL}/openapi.json", timeout=TIMEOUT).json()
    cases = []
    for path, ops in spec["paths"].items():
        get = ops.get("get")
        if get is None or path == "/health":
            continue
        params = get.get("parameters", [])
        has_limit = any(p["name"] == "limit" for p in params)
        for p in params:
            if p["name"] in SKIPPED:
                continue
            cases.append((path, p["name"], p["in"], has_limit))
    return cases


def _get(http, path, name, where, has_limit, value):
    query = {"limit": 5} if has_limit else {}
    if where == "path":
        url = API_BASE_URL + path.replace("{" + name + "}", quote(value, safe=""))
    else:
        url = API_BASE_URL + path.replace("{code}", "75056")
        query[name] = value
    return http.get(url, params=query, timeout=TIMEOUT)


def test_every_text_parameter(http):
    cases = _cases(http)
    assert len(cases) > 50  # the spec was read
    errors = []
    for path, name, where, has_limit in cases:
        baseline = _get(http, path, name, where, has_limit, NOTHING)
        for value in HOSTILE:
            r = _get(http, path, name, where, has_limit, value)
            label = f"{path} {where}:{name}={value!r}"
            if r.status_code >= 500:
                errors.append(f"{label} -> {r.status_code}")
            elif value in ("%", "_") and name != "nom":
                # Same status; same body for a success (an error body
                # repeats the value: 422 "input", 404 message).
                same = r.status_code == baseline.status_code and (
                    r.status_code >= 400 or r.content == baseline.content
                )
                if not same:
                    errors.append(f"{label} answers unlike {NOTHING!r}: wildcard?")
    assert errors == []
