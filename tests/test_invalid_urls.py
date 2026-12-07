"""Tests for malformed URLs of urls_to_test.txt: they must answer 404."""

import pytest


@pytest.mark.parametrize(
    "url",
    [
        "/regionss?zone=metro,drom,com",
        "/zones?zone=metro,drom,com",
        "/epci/200071884/communes",
        "/communes:443?code=01004",
        # A whole URL pasted after /communes/.
        "/communes/https://geo.api.gouv.fr/communes/49126",
        "/communes/https://geo.api.gouv.fr/communes/49126/",
        "/communes/https://geo.api.gouv.fr/communes/49126?fileds=nom,code,codeDepartement,"
        "siren,codeEpci,CodeRegion,codesPostaux,population,region",
        "/communes/https://geo.api.gouv.fr/communes/49126?fieds=nom,code,codeDepartement,"
        "siren,codeEpci,CodeRegion,codesPostaux,population,region",
    ],
)
def test_unknown_route_is_404(api_get, url):
    response = api_get(url)
    assert response.status_code == 404
    assert "detail" in response.json()
