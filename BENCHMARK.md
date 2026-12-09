# Speed: legacy API vs current API

Run on 2026-12-09. Both APIs were called on the same machine:

- **legacy:** `http://localhost:5000`;
- **current:** `http://localhost:8765`, running the current code including the uncommitted changes, with `data/apigeo.db`, one uvicorn worker.

The `nom=` searches were measured again the same day, after the switch to the legacy scoring in SQL (commit `8334f1d`), with the same method: see "Name search (`nom=`)". The other figures are from the first run.

## Bottom line

- **Small answers (most calls): legacy is about 2× faster.** Under 10 kB, the median is 2.9 ms on legacy against 6.3 ms on current. It's a fixed cost of 3–4 ms per request on current (FastAPI, a database session, a SQL query). Both stay under 10 ms, so no user will notice.
- **Medium answers: current is about 1.6× faster.** Commune lists of a département or an EPCI take 15 ms on current against 27 ms on legacy. This is where the work is real, and current wins 54 of these 65 URLs.
- **Name searches (`nom=`): current is about 5× faster** since the scoring moved to SQL. Over 104 search URLs, the median is 8.2 ms on current against 40.2 ms on legacy. Both now return the same results with the same `_score`. Current is faster on every `/communes` search. Small searches on départements, régions and EPCIs stay about 2–3 ms slower, the fixed cost per request.
- **Full commune list: same speed, unless a geometry field is requested.**
  - Without a geometry field: about 0.2 s on both.
  - With `surface`, `centre` or `bbox`: **0.8–0.9 s on current against 0.12–0.27 s on legacy**, the only real slowdown found.
- **Overall, on 368 like-for-like URLs:** 7.50 s in total on each side.

## Method

**URLs**
- I captured the 790 distinct URLs called by the test suite (`tests/`, 630 tests), which include `tests/urls_to_test.txt`.
- 612 of them exist in both APIs. Of those, 581 return 200 on both.
- The other 178 are only in the current API: `/aom`, `/groupement_collectivites_territoriales` and `/regions/{code}/communes`.

**Timing**
- One client, one request at a time, alternating between legacy and current.
- For each URL: one warm-up call each, then 3 timed calls each, keeping the **median**.
- The time covers sending the request until the full body is downloaded.

**Like-for-like:** a URL counts only if both answers are about the same size (within ±25 %). That leaves 368 URLs. The other 213 return different content, so their times can't be compared directly (see "Different content" below).

**Limits**
- Sequential calls only. Nothing was tested under concurrent load, which is where server settings (workers, caching) matter most.
- How the legacy server is configured is unknown.
- Times under 10 ms move by ±1–2 ms between runs.

## Results

### Like-for-like URLs, by response size

| Response size | URLs | Legacy, median | Current, median | Legacy, total | Current, total | Current / legacy (median) | Current faster on |
|---|---|---|---|---|---|---|---|
| **All** | 368 | 3.7 ms | 8.7 ms | 7.50 s | 7.50 s | 1.87× | 165 |
| < 10 kB | 292 | 2.9 ms | 6.3 ms | 3.59 s | 2.67 s | 2.00× | 103 |
| 10–200 kB | 65 | 26.9 ms | 15.0 ms | 1.57 s | 0.93 s | **0.61×** | 54 |
| 200 kB–2 MB | 1 | 16.7 ms | 15.2 ms | 0.02 s | 0.02 s | 0.91× | 1 |
| > 2 MB (full commune lists) | 10 | 248.6 ms | 207.8 ms | 2.33 s | 3.88 s | 0.83× | 7 |

In the last row, the current API is faster on 7 of the 10 URLs, but its total is higher. The other 3 URLs ask for `surface` or `centre`, which costs about 0.7 s more (see "Where current is slower").

The minimum time per request is 1.8 ms on legacy and 2.2 ms on current.

### By endpoint (all 581 URLs that return 200 on both)

The ratio is the current time divided by the legacy time: below 1, current is faster.

| Endpoint | URLs | Legacy, median | Current, median | Current / legacy | Current faster on |
|---|---|---|---|---|---|
| `/communes` (lists) | 64 | 26.9 ms | 16.9 ms | **0.65×** | 61/64 |
| `/communes` with `lat`/`lon` | 42 | 27.0 ms | 9.6 ms | **0.35×** | 29/42 |
| `/communes` with `nom=` (re-measured) | 77 | 43.6 ms | 9.3 ms | **0.21×** | 77/77 |
| `/communes/{code}` | 50 | 2.3 ms | 4.8 ms | 2.09× | 0/50 |
| `/communes_associees_deleguees` | 31 | 3.1 ms | 6.3 ms | 2.02× | 1/31 |
| `/communes_associees_deleguees` with `lat`/`lon` | 13 | 2.3 ms | 28.7 ms | 13.25× | 0/13 |
| `/communes_associees_deleguees` with `nom=` (re-measured) | 6 | 5.5 ms | 7.4 ms | 1.35× | 1/6 |
| `/communes_associees_deleguees/{code}` | 26 | 2.4 ms | 5.1 ms | 2.13× | 0/26 |
| `/departements` | 25 | 2.4 ms | 5.2 ms | 2.11× | 0/25 |
| `/departements/{code}` | 25 | 2.3 ms | 5.3 ms | 2.23× | 0/25 |
| `/departements/{code}/communes` | 31 | 29.1 ms | 15.3 ms | **0.57×** | 31/31 |
| `/regions` | 32 | 2.1 ms | 5.6 ms | 2.36× | 0/32 |
| `/regions/{code}` | 24 | 2.2 ms | 5.1 ms | 2.23× | 0/24 |
| `/regions/{code}/departements` | 24 | 2.2 ms | 6.6 ms | 2.96× | 0/24 |
| `/epcis` (lists) | 44 | 5.1 ms | 10.6 ms | 2.23× | 2/44 |
| `/epcis` with `nom=` (re-measured) | 14 | 4.2 ms | 6.7 ms | 1.61× | 0/14 |
| `/epcis/{code}` | 34 | 2.3 ms | 5.1 ms | 2.16× | 0/34 |
| `/epcis/{code}/communes` | 31 | 29.6 ms | 9.9 ms | **0.34×** | 31/31 |

Name searches on départements and régions (3–4 URLs each, not in the table) follow the same pattern as their lists: about 2.5–3 ms on legacy, 5.5–8 ms on current (re-measured).

**About the 13× on `/communes_associees_deleguees` with `lat`/`lon`:**
- Legacy answers in 2 ms because it doesn't search at all: it returns `[]`.
- Current runs a real spatial search, in 29 ms. So the two APIs aren't doing the same work.

## Name search (`nom=`)

Re-measured after the switch to the legacy scoring in SQL (`app/nom_search.py`, see `SCORING_LEGACY.md`). Same method as above:

- the 183 distinct `nom=` URLs of the test suite (784 tests, the guard test excluded);
- `lat`/`lon` URLs are left out, because `nom` is ignored there;
- 104 search URLs return 200 on both APIs. The others are 400 or 422 on current for invalid `nom` (no letter, too long), or 404 on legacy for `/aom`, `/groupement_collectivites_territoriales` and `/regions/{code}/communes`.

| URLs | Count | Legacy, median | Current, median | Legacy, total | Current, total | Current faster on |
|---|---|---|---|---|---|---|
| All searches | 104 | 40.2 ms | 8.2 ms | 5.11 s | 1.41 s | 78 |
| Like-for-like (same size ±25 %) | 81 | 40.0 ms | 8.0 ms | 3.70 s | 1.02 s | 60 |

Examples:

| URL | Legacy | Current |
|---|---|---|
| `/communes?nom=nantes` | 56 ms | 9 ms |
| `/communes?nom=Paris&fields=nom` | 39 ms | 9 ms |
| `/communes?nom=Saint-Agnan` | 52 ms | 21 ms |
| `/communes?nom=saint&limit=3` | 80 ms | 34 ms |
| `/communes?nom=saint&limit=1000` (191 kB on both) | 94 ms | 47 ms |
| `/communes?nom=saint&boost=population&limit=1000` | 107 ms | 46 ms |
| `/epcis?nom=nantes` | 4 ms | 6 ms |
| `/departements?nom=loire&limit=3` | 4 ms | 8 ms |

- **Cost of frequent words:** a query word that starts many names (`saint`: 4,437 communes) costs 20–45 ms, because every match is scored before sorting. Other searches take 6–10 ms.
- **Nested lists:** `/departements/13/communes?nom=saint` took 43–57 ms: the ranking ran on all the communes of France before keeping those of the département. Nested lists now ignore `nom`, as legacy does, so they answer like the plain list.
- **Compared with the former scoring** (first run): the median of `/communes` searches went from 20.3 ms to 9.3 ms. `nom=saint` alone went from 15 ms to 32 ms. The former code only scored the first 500 rows found, in table order, which is why its top results were wrong. The new search ranks all 4,437 matches.

## Where current is slower

**1. A geometry field on the full commune list (about 35,000 communes):**

| URL | Legacy | Current |
|---|---|---|
| `/communes?fields=code,nom` | 0.09 s | 0.07 s |
| `/communes?fields=code,nom,population,departement,zone` | 0.21 s | 0.27 s |
| `/communes?fields=code,nom,surface` | 0.12 s | **0.78 s** |
| `/communes?fields=code,nom,centre` | 0.16 s | **0.83 s** |
| `/communes?fields=code,nom,bbox` | 0.27 s | **0.88 s** |
| `/communes?fields=code,nom,surface,departement,zone,population,deleguees` | 0.26 s | **0.89 s** |

- Asking for any of `surface`, `centre` or `bbox` adds about 0.7 s. That suggests reading the geometry table for every commune is what's slow.
- **Suggestion:** look at the plan of that query first. Storing `surface`, `centre` and `bbox` next to the commune data, the way it's already done for intercommunalités, should bring it down to the legacy level.

**2. Fixed cost per request:** about 3–4 ms more than legacy on small answers, from FastAPI, a database session and a SQL query per request. It only matters for clients making thousands of small calls one after another.

## Different content: not comparable

These 213 URLs return 200 on both APIs, but with answers of different sizes, so a time difference partly measures different work:

- **GeoJSON on départements and régions.** Legacy ignores `format=geojson` there and returns a few kB of JSON in 2 ms. Current returns real GeoJSON:
  - `/departements?format=geojson&geometry=contour`: 66 MB in 0.64 s;
  - `/regions?format=geojson&geometry=contour`: 39 MB in 0.46 s;
  - with the default `centre`: about 65 ms.
- **Contours are about 2.5× larger on current**, so they're less simplified than legacy's. For example:
  - `/communes?codeDepartement=2A&format=geojson&geometry=contour`: 5.5 MB in 48 ms on current, against 2.2 MB in 70 ms on legacy;
  - `/communes/2A004?fields=contour`: 191 kB against 63 kB.

  Current is still as fast or faster, but clients download more. Simplifying the contours more when building the data would help.
- **`/communes?nom=saint`:** legacy returns every match, 872 kB in 122 ms. Current returns the first 50 of the same ranking (default `limit`), 9.5 kB in 32 ms.

## Different status: not timed against each other

31 URLs have a different status on each API, or a 404 on both (typos in the URLs, such as `/epci/…`). The ones that matter:

- **`/epcis?format=geojson`:** legacy answers 400, current answers 200 in 0.19 s. That's decision 3 in `DIFFERENCE_LEGACY.md`.
- **`/communes_associees_deleguees?format=geojson`:** legacy answers 400, current answers 200 in 72 ms.
- **`/communes?lat=abc&lon=1` and `/communes?type=arrondissement-municipa`:** legacy answers 200, current answers 422.
- **`lat`/`lon` searches with no match:** legacy answers 200 with `[]`, current answers 404.

The last two points haven't been reviewed for compatibility yet.

## Endpoints only in the current API

178 URLs:

- median 7.7 ms, 95th percentile 27 ms;
- slowest: `/groupement_collectivites_territoriales?fields=code,population&format=geojson`, at 1.2 s for all groupements as GeoJSON. Next come the AOM contour lists, at 0.14–0.17 s.
