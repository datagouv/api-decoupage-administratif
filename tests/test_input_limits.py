"""Maximum sizes of the input parameters (SECURITY.md, point 7).

Limits in app/input_limits.py: nom 500 characters, codes 50 characters,
fields / type / zone 50 values. Over the limit: 422 before any SQL query; at
the limit, or for real values, the usual answer. The URL size (4 KB) is
nginx's, not tested here: the tests also run against the API alone.
"""

import pytest
from conftest import API_BASE_URL, TIMEOUT

from app.input_limits import CODE_MAX_LENGTH, LIST_MAX_VALUES, NOM_MAX_LENGTH

LONG_NOM = "a" * (NOM_MAX_LENGTH + 1)
LONG_CODE = "1" * (CODE_MAX_LENGTH + 1)
MANY = ",".join(["nom"] * (LIST_MAX_VALUES + 1))

TOO_LONG = [
    f"/communes?nom={LONG_NOM}",
    f"/departements?nom={LONG_NOM}",
    f"/groupement_collectivites_territoriales?nom={LONG_NOM}",
    f"/communes/{LONG_CODE}",
    f"/departements/{LONG_CODE}/communes",
    f"/aom/{LONG_CODE}",
    f"/communes?code={LONG_CODE}",
    f"/communes?codePostal={LONG_CODE}",
    f"/communes?codeDepartement={LONG_CODE}",
    f"/epcis?codeRegion={LONG_CODE}",
    f"/communes?fields={MANY}",
    f"/communes/75056?fields={MANY}",
    f"/communes_associees_deleguees?fields={MANY}",
    f"/regions?zone={','.join(['metro'] * (LIST_MAX_VALUES + 1))}",
]

ACCEPTED = [
    # At the limits.
    f"/communes?nom={'a' * NOM_MAX_LENGTH}",
    f"/communes?code={'1' * CODE_MAX_LENGTH}",
    f"/communes?fields={','.join(['nom'] * LIST_MAX_VALUES)}&limit=1",
    # Longest real name (a syndicat, 199 characters).
    "/groupement_collectivites_territoriales?nom=SI pour les compétences en la "
    "matière de plan d'occupation des sols et d'animations culturelles et "
    "sportives des communes de Courcelles-lès-Lens, Dourges, Évin-Malmaison, "
    "Leforest et Noyelles-Godault",
    # Typo URL from real usage: 200 [] as in the legacy API.
    "/communes?code=44109?fields=nom,code,siren",
]


@pytest.mark.parametrize("path", TOO_LONG, ids=lambda p: p[:40])
def test_over_the_limit_is_rejected(http, path):
    response = http.get(f"{API_BASE_URL}{path}", timeout=TIMEOUT)
    assert response.status_code == 422
    assert response.json()["detail"][0]["type"] in ("string_too_long", "too_long")


@pytest.mark.parametrize("path", ACCEPTED, ids=lambda p: p[:40])
def test_at_the_limit_is_accepted(http, path):
    response = http.get(f"{API_BASE_URL}{path}", timeout=TIMEOUT)
    assert response.status_code == 200
