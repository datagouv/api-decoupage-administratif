# Differences between the legacy API and the new implementation

I compared the legacy API on `http://localhost:5000` with the new one on 157 URLs. On every URL where both return GeoJSON they agree on Feature vs FeatureCollection. The real compatibility breaks were elsewhere: the 422s on bad values (now fixed, see section 2), the GeoJSON now returned by départements and régions, and a few smaller differences below.

The comparison covered `/communes`, `/communes_associees_deleguees`, `/departements`, `/regions` and `/epcis` (lists, `/{code}` and sub-lists). Each was tried plain, with `format=geojson`, with each `geometry` value, with geometry fields, with `geometry=foo`, `geometry=mairie` and `format=foo`. 60 URLs are identical, ignoring Polygon vs MultiPolygon and coordinates. `/groupement_collectivites_territoriales` and `/aom` aren't in the legacy API, so they weren't compared.

## 1. Response shape differs: départements and régions

Legacy ignores `format=geojson` and `geometry` here and returns plain JSON. The new API returns GeoJSON:

| Endpoint | Legacy | New |
|---|---|---|
| `/departements?format=geojson` | JSON list | FeatureCollection |
| `/regions?format=geojson` | JSON list | FeatureCollection |
| `/regions/94/departements?format=geojson` | JSON list | FeatureCollection |
| `/departements/2A?format=geojson` | JSON object | Feature |
| `/regions/94?format=geojson` | JSON object | Feature |

The two `/{code}` rows already returned a Feature in the new implementation before the `format` / `geometry` changes. Legacy also ignores `fields=centre,contour,bbox` on these endpoints, while the new API adds those properties. That one is an addition, not a break.

Decided (decision 2 below): GeoJSON stays on départements and régions, as an addition to legacy. Without `geometry=`, the geometry is `centre` on every endpoint, including `/departements/{code}`, `/regions/{code}` and `/aom/{code}`, which used to default to `contour`.

## 2. Bad values: resolved, the new API now falls back like legacy

Legacy never errors on a bad `format` or `geometry` value:

- **`geometry=foo`, or `mairie` where there's no mairie:** legacy quietly falls back to `centre`. The response is byte-for-byte the default Feature or FeatureCollection, on communes, communes associées/déléguées and `/epcis/{code}`. On départements and régions it simply ignores the parameter.
- **`format=foo`:** legacy returns plain JSON.

The new API first answered **422** to these values. It now falls back the same way (decision 1 below):

- an unknown `format` gives `json`;
- an unknown or empty `geometry` gives the default geometry, `centre`, on every endpoint;
- `geometry=mairie` where there's no mairie (communes associées/déléguées and all non-commune endpoints) gives `centre`, like legacy.

Swagger still lists the allowed values. Replaying `geometry=foo`, `geometry=mairie`, an empty `geometry=`, `format=foo` and `format=GEOJSON` on 12 endpoints (60 URLs): 43 are identical to legacy. The 17 others differed only for reasons listed elsewhere in this file: GeoJSON on départements and régions (section 1), and the `/epcis` list order (section 3, since fixed).

## 3. Other differences

| Topic | Legacy | New |
|---|---|---|
| `/epcis?format=geojson` with no filter | **400**: "This endpoint does not support an unfiltered API call with a geojson format output or a field with contour" | 200, all 1,255 EPCIs, with the `centre` as geometry unless `geometry=` says otherwise (kept as an addition, decision 3). With a filter (`codeDepartement`, `codeRegion`, `nom`, `code`), both return the same EPCIs, in the same order. |
| Geometry fields in GeoJSON properties | never: `centre`, `bbox`, `contour` and `mairie` are left out of the properties even when `fields` asks for them (lists and single entities) | resolved (decision 4): same rule on every endpoint. The new API first repeated the Feature's geometry in the properties of `/epcis/{code}`, `/departements/{code}` and `/regions/{code}`, and kept the other requested geometry fields everywhere, communes included. Checked on 26 URLs: identical property names. |
| A field the endpoint doesn't offer (`inconnu`, `mairie`, `population`, `codesPostaux`…) | ignored, 200. If no requested field is known: `nom` and `code` only. An empty `fields=` gives the default fields. | resolved (decision 7): same rule on every endpoint, `/aom` and `/groupement_collectivites_territoriales` included. It used to answer **422** on communes associées/déléguées and **400** on départements, régions, EPCI and AOM, and `/communes` returned the default fields when no requested field was known. Fields of the new API offered only on some endpoints (`aom`, `competences`, `intercommunalites`) are ignored elsewhere too. Checked on 117 URLs over 13 endpoints: identical. |
| List orders | `/regions`: metro, then DROM, then COM, each by code (`11` … `94`, then `01` … `06`). `/communes_associees_deleguees`: associées, then déléguées, each by code. `/epcis`: metropolitan EPCIs, then overseas ones (régions `01` … `06`), each by code. | resolved (decision 5): same orders, in JSON and GeoJSON, with `limit`/`offset` applied after sorting. It used to sort `/regions` and communes associées/déléguées by code only, and `/epcis` by name. Checked on 17 URLs: 14 identical, and the 3 others differ only by data or status (decision 3, a few EPCIs, legacy ignoring `type=` on communes associées/déléguées). `/groupement_collectivites_territoriales`, not in legacy, is still sorted by name. A `nom=` search is ranked by relevance on both. |
| EPCI `population` type | integer (`1939077`) | resolved (decision 6): integer in JSON and GeoJSON, on `/epcis` and `/groupement_collectivites_territoriales`. It used to be a float in JSON (`1944405.0`) and a **string** in GeoJSON (`"1944405"`): `build_data/7_load_into_spatialite.py` stored the column as text, because its type fix was never committed. |
| `/regions/{code}/communes` | 404 (doesn't exist) | 200: new endpoint |
| `nom=` search: results, `_score`, order | lunr 1.0 index (TF-IDF, cosine, query words expanded to the indexed words starting with them), `boost=population` multiplies by 1 + population / 100000 | resolved: same computation, in SQL (`app/nom_search.py`, tables built by step 7), on every list: same results and `_score` (to floating-point rounding), same order except between equal scores. It used to be a hand-made 0–1 score on the first 500 substring matches. Kept on purpose: the exact name comes first whatever the case and accents (legacy: only for a lowercase query without accents, `paris` but not `Paris`); 1–2 letters match the exact name only, no letter is 400, 50 results without `limit`; Nested lists (`/departements/{code}/communes`, `/regions/{code}/departements`, `/epcis/{code}/communes`…) ignore `nom` and `boost`, as in legacy. `boost` is accepted on `/epcis` too, as in legacy. With `lat`/`lon`, `nom` is ignored: the commune at the point, without `_score` (legacy filters by name and adds `_score`). See [SCORING_LEGACY.md](SCORING_LEGACY.md). |

## 4. Data differences, not code

- **EPCI values:** `population` differs on 1,251 EPCIs and `nom` on 24, for example "CA Agglomération du Grand Longwy" vs "Grand Longwy Agglomération". The two databases were built from different data vintages.
- **EPCI codes:** legacy has `992367730` (CA Thionville Fensch Agglomération) and `994579670` (CC du Lévézou), which the new database lacks. Instead it has 4 older EPCIs: `241200658`, `241200765`, `245701222` and `245701362`. These are the same 4 as `KNOWN_EPCIS_WITHOUT_COMMUNES` in the tests, so the two legacy entities look like their mergers, under temporary 99… codes.

## Identical

All `/communes` variants (list, name search, `lat`/`lon`, `/{code}`, `mairie`, geometry fields), communes associées/déléguées, `/departements/{code}/communes`, `/epcis/{code}/communes`, and the order of every list (section 3). Bad `format` and `geometry` values now behave the same too (section 2).

## Decisions to make

1. **Bad `geometry` / `format` values:** decided and done: fall back like legacy (section 2).
2. **GeoJSON on départements and régions:** decided and done: keep it as an addition, with `centre` as the default geometry (section 1).
3. **Unfiltered `/epcis?format=geojson`:** decided: keep the full FeatureCollection, with the `centre` by default (section 3). This was already the behaviour; a test now covers it.
4. **Geometry fields in GeoJSON properties:** decided and done: none, like legacy (section 3).
5. **Orders:** decided and done: match legacy for `/regions`, `/communes_associees_deleguees` and `/epcis` (section 3).
6. **EPCI `population`:** decided and done: an integer, like legacy, fixed in `build_data/` (section 3). `data/apigeo.db` was migrated in place; the next full build gives the same result.
7. **Fields an endpoint doesn't offer:** decided and done: ignored, like legacy (section 3).
