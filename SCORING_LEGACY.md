# `_score` in `nom=` searches: legacy API vs current API

Investigation of 2026-12-09, then implementation the same day. Compared
the legacy API (`http://localhost:5000`) with the current one
(`http://localhost:8000`, compose stack), read the legacy source
(`datagouv/api-geo`, formerly `etalab/api-geo`, `master` branch), and
prototyped the legacy scoring, first in Python, then **in SQL only**.

## Short answer

- **Implemented: the API now computes `_score` like the legacy API, in SQL
  only** (`app/nom_search.py`, one statement per search; tables built by
  `build_data/7_load_into_spatialite.py`, section 6). Same results and
  `_score` (to floating-point rounding, ≤ 2e-15) on every commune,
  commune associée/déléguée, département and région query tested, `boost`
  included; same order except between equal scores. `/epcis` differs only
  by data (section 5).
- **Kept on purpose** (decisions of 2026-12-09, section 7): the exact name
  comes first whatever the case and accents of the query (legacy: only for
  `paris`, not `Paris`); 1–2 letters match the exact name only; a query
  without letters is 400; 50 results without `limit`; `nom` is ignored with
  `lat`/`lon`. Nested lists ignore `nom`, as in legacy.
- **Before** (sections 2–4): the API returned a hand-made 0–1 `_score`,
  computed in Python on the first 500 substring matches, with wrong top
  results for frequent words such as `saint` (bug 4.1).

## 1. Legacy scoring (api-geo)

Source files: `lib/searchableCollection/indexes/text.js`,
`lib/searchableCollection/normalizeString.js`, `lib/communes.js`,
`lib/epcis.js`, `server.js`.

- **Engine:** lunr `1.0.0`, one index per collection on `nom`
  (`ref: 'code'`). The default lunr pipeline (stemmer, stop words) is
  removed; the only pipeline step is api-geo's `normalizeString`.
- **Words:** lunr splits the name on spaces and hyphens. Each word is
  lowercased, loses a leading `d'`/`l'`, is deburred (lodash: `é` → `e`,
  `œ` → `oe`), and keeps only `a-z`. "Saint-Denis-des-Murs" →
  `saint`, `denis`, `des`, `murs`.
- **Matching:** each query word is expanded to every indexed word that
  **starts with it** (`saint` → `saint`, `sainte`, `saintes`, `saintonge`…).
  A document must match **every** query word (AND).
- **Score:** cosine similarity between the query vector and the document
  vector, with TF-IDF weights:
  - document weight of a word = (occurrences / words in the name) × idf;
  - idf = 1 + ln(documents in the collection / documents with the word),
    computed on the **whole collection**, not on the filtered results;
  - query weight = idf × (1 / number of query words), multiplied by
    1 / ln(max(3, extra letters)) when the indexed word is longer than the
    query word (prefix match).

  So `_score` is between 0 and 1, but 1 only when the query covers the name
  exactly and nothing else expands from it. `Paris` scores 0.43 for
  `nom=paris`: `paris` also expands to `parisis`, `parisot`…, which takes
  weight from the query vector.
- **Order:** lunr sorts by score; api-geo then moves the names equal to the
  query (normalized) to the front. `nom=loire` gives Loire (0.60) before
  Loiret (0.80).
- **`boost=population`** (communes and EPCIs only):
  `_score × (1 + population / 100000)`, not capped (Paris: 0.43 → 9.54).
  The whole list is then sorted by score, with no exact-first rule.
- **Output:** `_score` is added to the fields whenever `nom` is present,
  whatever `fields` says, in JSON and in GeoJSON properties.
- **No minimum length, no minimum score, no default limit:** `nom=saint`
  returns 4,437 communes; `nom=eu` 65.

## 2. Former scoring (replaced)

Until 2026-12-09: `app/nom_search.py` (`nom_match_score`, `nom_search_sql_clause`),
`app/sql_json.py` (`rank_by_nom`, `ranked_json_rows`),
`app/entities/communes.py` (`commune_nom_search_json_rows`).

1. SQL pre-filter on `nom_recherche` (the name normalized **without
   spaces**: `saintdenisdesmurs`): `LIKE '%query%'`, or equality for 1–2
   letters. At most 500 candidates (`NOM_SEARCH_CANDIDATE_LIMIT`).
2. Python score per candidate, 0 to 1:

   | Case | Score |
   |---|---|
   | Equal | 1 |
   | Name starts with the query | 0.85 + 0.15 × query length / name length |
   | Query inside the name, at position i | max(0.2, 0.5 − 0.008 × i) |
   | Otherwise (`SequenceMatcher` ratio ≥ 0.45) | ratio × 0.35 |
   | `boost=population` | min(1, score × (1 + population / 100000)) |

3. Sort by score, then by name; then `offset`/`limit` (default limit 50
   with `nom`, see the `nom=` rules); SQLite builds the JSON objects of the
   kept rows with the score.

## 3. Side-by-side examples (before the change)

`legacy` / `former`, first results with their `_score`. The current API now
gives the legacy column, except `Paris` first for `nom=Paris` and `eu`
(exact match). The nested list ignores `nom` again, as in legacy.

| Query | Legacy | Former |
|---|---|---|
| `communes?nom=nantes` | 2 results: Nantes 1, Nantes-en-Ratier 0.66 | 6 results: Nantes 1.0, Nantes-en-Ratier 0.91, Senantes 0.48, Vinantes 0.48… |
| `communes?nom=paris` | Paris 0.43, Parisot 0.51, Parisot 0.51, Fontenay-en-Parisis 0.39… (28) | Paris 1.0, Parisot 0.96, Paris-l'Hôpital 0.91, Damparis 0.48… (10) |
| `communes?nom=saint` | Saintes 0.37, Saintry-sur-Seine 0.35, Saintigny 0.33… (4,437) | Saint-Cyr 0.94, Saint-Lyé 0.94, Saint-Jurs 0.93… (50) |
| `communes?nom=saintes` | Saintes 1, Nieul-lès-Saintes 0.68, Mas-Saintes-Puelles 0.57… | Saintes 1.0, Sainte-Sève 0.96, Saint-Esprit 0.95, Saint-Estève 0.95… |
| `communes?nom=paris&boost=population` | Paris **9.54**, Parisot 0.51… | Paris 1.0, Parisot 0.97… |
| `communes?nom=eu` | 65 results (Eu, Eurre, Eup…) | 1 result: Eu (1–2 letters: exact match, a deliberate rule) |
| `departements?nom=loire` | Loire 0.60, Loiret 0.80, Haute-Loire 0.44… (7) | Loire 1.0, Loiret 0.98, Loir-et-Cher 0.93… (8) |
| `epcis?nom=nantes&boost=population` | Nantes Métropole **6.87** | Nantes Métropole 0.91 (`boost` not accepted on `/epcis`) |
| `communes?nom=paris&lat=48.85&lon=2.35` | 1 result, `_score` 0.43 | 1 result, **no `_score`** |
| `departements/44/communes?nom=nantes` | `nom` ignored: 207 communes, no `_score` | filtered: Nantes, `_score` 1.0 |

Main differences in behavior:

- **Words vs substring:** the legacy API matches the **start of a word**;
  the current one matches **anywhere in the name with spaces removed**. So
  the current API finds Senantes or Damparis, and mixes words together
  (`saintes` matches "Saint-Esprit" = `saintesprit`), but misses nothing the
  legacy finds by word prefix… within its 500 candidates (see 4.1).
- **Scale:** legacy scores are rarely 1 and depend on the collection (idf);
  current scores are high for any prefix (0.85 minimum). A client that
  filtered on a threshold (`_score > 0.5`) gets different results.
- **Order:** legacy: exact name first, then relevance; current: relevance
  then name.

## 4. Bugs found in the former search

1. **Candidate truncation (wrong top results).** The pre-filter takes the
   first 500 rows matching `LIKE '%query%'` **with no `ORDER BY`**, i.e. in
   table order (department 01 first), and only these are scored. 4,856
   names contain `saint`: Saintes, the best match by the API's own formula
   (0.957), isn't among the 500, so `nom=saint` returns Saint-Cyr (0.94)
   first. Any word frequent enough (`saint`, `sur`, `la`…) gets results
   chosen by table order, not by relevance.
2. **`boost=population` is capped at 1.0**, so large communes all tie at
   1.0 and are then sorted by name: `nom=saint&boost=population` gives five
   communes at 1.0. The legacy score isn't capped.
3. **`boost` isn't accepted on `/epcis`**, where the legacy API applies it.
4. **No `_score` with `lat`/`lon` + `nom`** (the legacy API has one).
   **Decided:** `nom` is now ignored with `lat`/`lon` (the commune at the
   point, no filter, no `_score`).
5. **Dead code:** the `SequenceMatcher` branch of `nom_match_score` (and
   the `idx == 0` case) can't be reached: the SQL pre-filter only returns
   names that contain the query, which the earlier branches handle. The
   legacy API has no fuzzy matching either (`nom=nantse`: 0 results in
   both), so nothing is lost.

Bugs 1, 2, 3 and 5 are fixed by the SQL search: every match is scored (no
500-row cap), the boost isn't capped, `/epcis` accepts `boost`, and the
Python scoring is gone.

## 5. Reproducing the legacy score in Python (first prototype)

A ~60-line Python prototype of lunr 1.0 first validated the algorithm (same
result sets, `_score` within 4e-16 on communes, départements, régions; index
built in 0.45 s, searches ≤ 11 ms). It found the details that matter, used
again by the SQL version:

- lodash's `deburr` turns `œ` into `oe` (Lalœuf) and `ø` into `o`, which
  Unicode decomposition doesn't. Without it, scores were off by up to 0.016.
- A word starting with a quote or parenthesis (`"L'âge`) keeps its `l`:
  api-geo removes `d'`/`l'` before removing other characters.
- When two query words expand to the same indexed word (`saint saint`),
  lunr 1.0 keeps both entries in the query vector: both count in its norm,
  only the first in the dot product.
- The EPCI comparison differs by ±2 results and up to 0.016 on scores: the
  two APIs don't have the same EPCIs (1,253 vs 1,255) nor always the same
  names (`DIFFERENCE_LEGACY.md`), and idf depends on the collection. That's
  data, not the algorithm.

## 6. SQL-only solution (implemented)

### Tables (built in SQL, 9 MB)

| Table | Content | Rows |
|---|---|---|
| `char_fold (c, f)` | What api-geo makes of each character: `É` → `e`, `œ` → `oe`, `-` → separator… lodash's `deburr` only covers U+00C0–U+017F, so the table is fixed: a static SQL file | 248 |
| `nom_postings (collection, word, code, tf)` | Words of each name, with their frequency in the name | 136,092 |
| `nom_idf (collection, word, idf)` | 1 + ln(names in the collection / names with the word) | 43,774 |
| `nom_norm (collection, code, norm, population)` | Length of each name's TF-IDF vector, and the population for `boost=population` | 49,271 |

Files: `build_data/sql/char_fold.sql`, then `nom_index.sql` (the names),
`nom_words.sql` (the word tables, a template shared with the
`/historique_communes` index `history_nom_*`) and `nom_population.sql`, run in
one transaction by `build_nom_index` at the end of
`build_data/7_load_into_spatialite.py` (after the views), or alone on an
existing database:

```sh
python3 build_data/7_load_into_spatialite.py --migrate-nom-index
```

It took 9 s on `data/apigeo.db` (35 s on a cold cache: reading the commune
populations goes through the geometry rows). It needs SQLite's math
functions (`ln`, `sqrt`), present on Debian and in the API image (SQLite
3.46.1); the script stops with a message otherwise.

`collection` is one index per list, like the legacy API (idf depends on the
collection): `communes` (COM + ARM), `communes_associees_deleguees` (COMA +
COMD), `departements`, `regions`, `epcis` (CA, CU, CC, MET69, METRO),
`groupements` (every interco) and `aom`. On the four collections of the
prototype, the tables are identical (same keys, same values) to the ones of
the Python prototype.

The population is in `nom_norm` because the commune population is in the
geometry rows: reading it from the view for 4,437 `saint` names took 2.5 s
on a cold cache, against 30 ms from `nom_norm`.

### Search (one statement)

`nom_search_rows` (`app/nom_search.py`) receives the raw `nom`, the
normalized one (for the exact-name rule and the 400), the list's filters,
`boost`, `limit` and `offset`. Its statement:

1. **Tokenizes** the query like api-geo: each character through
   `char_fold` (recursive CTE), split on spaces, `d'`/`l'` removed.
2. **Expands** each query word to the indexed words starting with it: a
   range on the `nom_idf` primary key (`word >= w AND word < w || '{'`).
3. **Scores** in one pass over the postings of these words: words matched
   per name (a name must match every query word) and dot product; divided by
   the query and name norms.
4. **Keeps the page** (`top`): joins the ranked codes to the list's view
   with the usual filters (`codeDepartement`, `zone`, `type`…, and the exact
   name for 1–2 letters), orders (exact name first unless `boost`, score or
   boosted score, code), applies `limit`/`offset`, on light columns only.
5. **Builds the JSON** of these rows only, with `_score`.

Two `CROSS JOIN`s and `MATERIALIZED` are needed: without them SQLite scans
all the postings, or the whole view (30–40 ms on every search instead of
1.5 ms).

### Results

Against the legacy API (`limit=1000`, fields `nom,code`): same results and
`_score` (≤ 2e-15) on 31 queries over `/communes` (with `boost`,
`codeDepartement`, `zone`, `type`), `/communes_associees_deleguees`,
`/departements` and `/regions`. Order: identical, except between names
whose scores are equal to the last bit (Saint-Étienne-sur-Usson vs
Saint-Étienne-sur-Suippe at 14 for `Saint-Étienne`, at 416 for `sur`): the
legacy order there depends on the order of JavaScript's floating-point
additions. JSON: SQLite writes 15 significant digits
(`0.432685837085927`), the legacy API 17 (`0.43268583708592734`).

Expected differences:

- `Paris`, `Bourg`, `Marseille 13`: the exact name comes first (decision
  below).
- `la`, `st`: 1–2 letters, exact name only (0 results).
- `/epcis`: ±2 results and up to 0.14 on boosted scores, because the two
  APIs don't have the same EPCIs (1,253 vs 1,255) nor the same names. Run on
  the legacy API's own EPCI names, the same SQL gives its results and
  `_score` exactly (7 queries, ≤ 4.4e-16).

Time, API container called directly (no nginx cache), warm database:

| Query | Time |
|---|---|
| `communes?nom=nantes`, `Paris`, `departements?nom=loire`, `aom?nom=bordeaux` | 4–8 ms |
| `communes_associees_deleguees?nom=saint`, `groupement_collectivites_territoriales?nom=syndicat` | 9–10 ms |
| `departements/44/communes?nom=saint` | 29 ms |
| `communes?nom=saint` (with or without `boost`, or GeoJSON contours) | 34–36 ms |
| `communes?nom=s&limit=1000` | 57 ms |

The former search took about 0.5 s for `nom=saint`.

## 7. Decisions (2026-12-09)

Option B was chosen: reproduce the legacy scoring, in SQL only. The former
Python scoring (`nom_match_score`, `rank_by_nom`, `ranked_json_rows`, the
500-candidate `LIKE` pre-filter) is removed. Where the current API differs
from the legacy one on purpose:

- **Exact name first: compared with the normalized query**, whatever its
  case and accents: `nom=Paris`, `PARIS` and `pàris` all put Paris first,
  like `paris` in legacy. Not with `boost=population` (legacy doesn't
  either).
- **1–2 letters:** exact name only (`eu` → Eu; legacy: 65 communes), with the
  legacy score. No letter: 400.
- **Default limit 50 with `nom`** (legacy has none).
- **Nested routes** (`/departements/{code}/communes`,
  `/regions/{code}/departements`, `/regions/{code}/communes`,
  `/epcis/{code}/communes`, `/groupement_collectivites_territoriales/{code}/communes`,
  `/aom/{code}/communes`): no name search. `nom` and `boost` are ignored, as
  in legacy: the whole list, without `_score`. They first filtered and
  ranked, but the ranking ran over the whole collection (all the communes of
  France) before keeping the département's: 43–57 ms for `saint`.
- **Matching inside words is lost**, as in legacy: `nantes` no longer finds
  Senantes, `saints` no longer finds Saint-Sauveur.
- **`/groupement_collectivites_territoriales` and `/aom`** have no legacy
  reference: they use the same algorithm on their own collection.

- **`lat`/`lon` + `nom`:** `nom` is ignored, the commune at the point is
  returned without `_score` (legacy filters it by name and adds `_score`).
