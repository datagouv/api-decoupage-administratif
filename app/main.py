"""
API Géo 2 - FastAPI main application
API pour accéder aux données des communes françaises
"""

import cProfile
import logging
import os
import secrets
from contextlib import asynccontextmanager
from typing import Any, List, Literal, Optional, Union
from urllib.parse import parse_qs, urlencode

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.responses import JSONResponse, Response
from sqlalchemy import text
from sqlalchemy.orm import Session
from starlette.middleware.cors import CORSMiddleware
from starlette.middleware.gzip import GZipMiddleware

from app.communes_history import (
    COMMUNES_HISTORY_PARAMS,
    CommuneHistorySchema,
    list_communes_history,
    reject_unknown_history_params,
)
from app.database import SQLALCHEMY_MONITOR_EACH, engine, get_db, is_query_timeout
from app.entities.aom import (
    AOM_LIST_PARAMS,
    AomGeometry,
    get_aom_commune_codes,
    get_aom_entity_by_code,
    list_aom_entities,
)
from app.entities.communes import (
    COMMUNE_LIST_PARAMS,
    COMMUNES_ASSOCIEES_CONFIG,
    COMMUNES_ASSOCIEES_DEFAULT_FIELDS,
    COMMUNES_CONFIG,
    CommuneAssocieeDelegueeGeometry,
    CommuneField,
    CommuneGeometry,
    Format,
    get_commune_entity_by_code,
    get_commune_fields,
    list_commune_entities,
    normalize_commune_associees_deleguees_fields,
    normalize_commune_fields,
    resolve_code_departement_filter,
)
from app.entities.departements import (
    DEPARTEMENT_LIST_PARAMS,
    DepartementGeometry,
    departement_exists,
    get_departement_entity_by_code,
    list_departement_entities,
)
from app.entities.epcis import (
    EPCI_LIST_PARAMS,
    EpciNature,
    get_epci_commune_codes,
    get_epci_entity_by_code,
    list_epci_entities,
)
from app.entities.intercommunalites import (
    INTERCOMMUNALITE_LIST_PARAMS,
    IntercommunaliteGeometry,
    get_groupement_commune_codes,
    get_intercommunalite_entity_by_code,
    list_intercommunalite_entities,
)
from app.entities.regions import (
    REGION_LIST_PARAMS,
    RegionGeometry,
    get_region_entity_by_code,
    list_region_entities,
    region_exists,
)
from app.input_limits import CODE_MAX_LENGTH, LIST_MAX_VALUES, CodePath
from app.query_params import (
    AomGeometryOrCentre,
    CommuneAssocieeDelegueeFields,
    CommuneAssocieeDelegueeGeometryOrCentre,
    CommuneGeometryOrCentre,
    DepartementGeometryOrCentre,
    FormatOrJson,
    IntercommunaliteGeometryOrCentre,
    JsonOrGeojson,
    RegionGeometryOrCentre,
)
from app.schemas import (
    AomGeoJSONResponse,
    AomGeoJSONResponseFeatureCollection,
    AomResponseSchema,
    CommuneAssocieeDelegueeGeoJSONResponseFeature,
    CommuneAssocieeDelegueeGeoJSONResponseFeatureCollection,
    CommuneAssocieeDelegueeResponseSchema,
    CommuneGeoJSONResponseFeature,
    CommuneGeoJSONResponseFeatureCollection,
    CommuneResponseSchema,
    DepartementGeoJSONResponse,
    DepartementGeoJSONResponseFeatureCollection,
    DepartementResponseSchema,
    EpciGeoJSONResponseFeature,
    EpciGeoJSONResponseFeatureCollection,
    EpciResponseSchema,
    ErrorResponse,
    IntercommunaliteGeoJSONResponse,
    IntercommunaliteGeoJSONResponseFeatureCollection,
    IntercommunaliteResponseSchema,
    RegionGeoJSONResponse,
    RegionGeoJSONResponseFeatureCollection,
    RegionResponseSchema,
)
from app.utils import getenv_bool

logger = logging.getLogger(__name__)

# Options de diagnostic (SECURITY.md, point 5). Désactivées par défaut ; pas
# pour la production : elles coûtent en performances et écrivent dans le
# journal ou sur disque. Chacune activée est signalée au démarrage.
PROFILING = getenv_bool("PROFILING", False)
PROFILING_FILE = os.getenv("PROFILING_FILE", "/tmp/output.pstats")
SQLALCHEMY_MONITOR_GLOBAL = getenv_bool("SQLALCHEMY_MONITOR_GLOBAL", False)

DEBUG_OPTIONS = {
    "PROFILING": "profil cProfile de tout le processus, écrit à l'arrêt",
    "SQLALCHEMY_MONITOR_GLOBAL": "statistiques des requêtes SQL de chaque "
    "requête HTTP, dans le journal",
    "SQLALCHEMY_MONITOR_EACH": "chaque requête SQL et ses paramètres, dans le journal",
}


def warn_debug_options(enabled: dict[str, bool]) -> list[str]:
    """Avertit, dans le journal, pour chaque option de diagnostic activée."""
    names = [name for name, on in enabled.items() if on]
    for name in names:
        detail = DEBUG_OPTIONS[name]
        if name == "PROFILING":
            detail += f" ({PROFILING_FILE})"
        logger.warning(
            "Option de diagnostic %s activée : %s. Ralentit l'API ; à ne pas "
            "utiliser en production.",
            name,
            detail,
        )
    return names


warn_debug_options(
    {
        "PROFILING": PROFILING,
        "SQLALCHEMY_MONITOR_GLOBAL": SQLALCHEMY_MONITOR_GLOBAL,
        "SQLALCHEMY_MONITOR_EACH": SQLALCHEMY_MONITOR_EACH,
    }
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    profiler = cProfile.Profile()
    profiler.enable()

    yield

    profiler.disable()
    profiler.dump_stats(PROFILING_FILE)


# Create FastAPI app
app_params: dict[str, Any] = {
    "title": "API Découpage Administratif",
    "description": "API pour accéder aux structures administratives territoriales françaises",
    "version": "1.1.0",
}

if PROFILING:
    app_params["lifespan"] = lifespan

# Paramètres acceptant « a,b,c » en plus de « x=a&x=b&x=c ».
COMMA_LIST_PARAMS = ("fields", "type", "zone")


def split_comma_list_params(query_string: bytes) -> bytes:
    """
    « fields=code,nom » → « fields=code&fields=nom » (de même pour type et
    zone), pour que FastAPI les lise comme des listes.
    parse_qs retire les paramètres vides (« nom= ») : les endpoints reçoivent
    alors None, pas "" ; ne pas court-circuiter cette réécriture.
    """
    q_params = parse_qs(query_string.decode("utf-8"))
    for name in COMMA_LIST_PARAMS:
        values = q_params.get(name)
        if values is not None and len(values) == 1:
            q_params[name] = [value.strip() for value in values[0].split(",")]
    return urlencode(q_params, doseq=True).encode("utf-8")


class SplitCommaListParamsMiddleware:
    """
    Middleware ASGI pur : réécrit la query string, sans toucher à la réponse.
    (@app.middleware("http") / BaseHTTPMiddleware ferait passer chaque
    réponse par une tâche et un canal supplémentaires.)
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            # Copie de scope : le dictionnaire d'origine appartient au serveur.
            scope = dict(
                scope, query_string=split_comma_list_params(scope["query_string"])
            )
        await self.app(scope, receive, send)


class HeadAsGetMiddleware:
    """
    Middleware ASGI pur : une requête HEAD est traitée comme un GET.
    Les routes FastAPI (@app.get) n'acceptent pas HEAD (405). uvicorn décide
    d'envoyer ou non le corps d'après sa propre copie du scope, qui indique
    toujours HEAD : le corps n'est pas envoyé et Content-Length reste celui du
    GET. Une requête HEAD coûte donc autant qu'un GET côté API (voir
    HEAD-PREFLY.md ; derrière nginx, elle est servie par le cache).
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["method"] == "HEAD":
            # Copie de scope : le dictionnaire d'origine appartient au serveur.
            scope = dict(scope, method="GET")
        await self.app(scope, receive, send)


def data_version_etag(version: Optional[str]) -> Optional[bytes]:
    """
    ETag faible des réponses : W/"<DATA_VERSION>" ; None si DATA_VERSION est
    absent ou vide (pas d'ETag). Une même URL avec la même version des données
    et du code donne la même réponse : la version suffit, l'ETag valant pour
    une URL. Faible (W/) : nginx sert la même réponse compressée ou non.
    """
    if not version:
        return None
    # Caractères permis dans un ETag (RFC 9110 etagc) : pas de guillemet,
    # d'espace ni de caractère de contrôle.
    if not all(0x21 <= ord(char) <= 0x7E and char != '"' for char in version):
        raise RuntimeError(f"DATA_VERSION invalide pour un ETag : {version!r}")
    return f'W/"{version}"'.encode("ascii")


DATA_VERSION_ETAG = data_version_etag(os.environ.get("DATA_VERSION"))


class DataVersionEtagMiddleware:
    """
    Middleware ASGI pur : ajoute l'ETag DATA_VERSION_ETAG aux réponses 200
    (sauf /health, qui reflète l'état de l'API).

    Les réponses 304 sont faites par nginx (NGINX.md) : il garde l'ETag avec
    la réponse en cache et compare lui-même If-None-Match, en cache comme hors
    cache (il ne transmet pas If-None-Match à l'API quand le cache est actif).
    L'API ne répond donc jamais 304 : appelée directement (uvicorn sans
    nginx), elle renvoie toujours 200 avec la réponse entière.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if (
            DATA_VERSION_ETAG is None
            or scope["type"] != "http"
            or scope["method"] != "GET"
            or scope["path"] == "/health"
        ):
            await self.app(scope, receive, send)
            return

        async def send_with_etag(message):
            if message["type"] == "http.response.start" and message["status"] == 200:
                headers = [
                    (name, value)
                    for name, value in message.get("headers", [])
                    if name.lower() != b"etag"
                ]
                headers.append((b"etag", DATA_VERSION_ETAG))
                message = dict(message, headers=headers)
            await send(message)

        await self.app(scope, receive, send_with_etag)


app = FastAPI(**app_params)
# Ajouté en premier, donc le plus à l'intérieur : GZip et CORS gardent l'ETag ;
# HeadAsGetMiddleware (le plus à l'extérieur) a déjà changé HEAD en GET.
app.add_middleware(DataVersionEtagMiddleware)
app.add_middleware(SplitCommaListParamsMiddleware)
# Compression gzip des réponses (clients qui envoient Accept-Encoding: gzip).
# Niveau 1 : mesuré sur du GeoJSON, 2,5x plus petit contre 2,6x au niveau 9
# (défaut de Starlette), mais 15 fois plus rapide (86 Mo/s contre 6 : la
# réponse de 727 Mo prendrait 2 min au niveau 9). Au-delà de 128 Ko, Starlette
# compresse dans un thread. nginx (nginx/templates) met en cache la version
# compressée et la décompresse pour les clients sans gzip.
GZIP_COMPRESS_LEVEL = 1
app.add_middleware(GZipMiddleware, minimum_size=1000, compresslevel=GZIP_COMPRESS_LEVEL)
# CORS : API publique, sans cookies ni authentification, donc toute origine
# ("*", constant : ne fragmente pas le cache). Ces en-têtes ne sont envoyés que
# si la requête porte un Origin ; derrière nginx, c'est nginx qui les ajoute à
# toutes les réponses, cache compris (HEAD-PREFLY.md, nginx/templates).
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET", "HEAD", "OPTIONS"],
    allow_headers=["*"],
    expose_headers=["X-Cache-Status"],
    max_age=86400,
)

if SQLALCHEMY_MONITOR_GLOBAL:
    # Import ici : outil de diagnostic, absent de requirements-api.txt (image
    # de l'API) ; l'installer (requirements.txt) pour activer cette option.
    try:
        from fastapi_sqlalchemy_monitor import SQLAlchemyMonitor
        from fastapi_sqlalchemy_monitor.action import (
            PrintStatistics,
            WarnMaxTotalInvocation,
        )
    except ImportError as exc:
        raise RuntimeError(
            "SQLALCHEMY_MONITOR_GLOBAL est activé mais fastapi-sqlalchemy-monitor "
            "n'est pas installé : option de diagnostic, absente de l'image de "
            "l'API (requirements-api.txt) ; l'installer avec requirements.txt "
            "ou désactiver l'option."
        ) from exc

    app.add_middleware(
        SQLAlchemyMonitor,
        engine=engine,
        actions=[
            WarnMaxTotalInvocation(max_invocations=10),  # Warn if too many queries
            PrintStatistics(),  # Print statistics after each request
        ],
    )

# Ajouté en dernier, donc le plus à l'extérieur : les autres middlewares et le
# routage voient un GET.
app.add_middleware(HeadAsGetMiddleware)


def error_reference() -> str:
    """Référence courte d'une erreur, donnée au client et écrite dans le journal."""
    return secrets.token_hex(4)


def server_error(e: Exception) -> HTTPException:
    """
    Erreur inattendue d'un endpoint : 503 si la requête SQL a dépassé
    SQLITE_QUERY_TIMEOUT (app/database.py), sinon 500.

    Le détail de l'exception (requête SQL, noms de tables, messages SQLite) est
    écrit dans le journal avec la trace, jamais envoyé au client : il reçoit un
    message générique et une référence pour retrouver l'erreur dans le journal.
    """
    reference = error_reference()
    if is_query_timeout(e):
        logger.warning("Requête interrompue (délai dépassé) [ref %s]: %s", reference, e)
        return HTTPException(
            status_code=503,
            detail="La requête a dépassé le temps maximal autorisé "
            f"(référence : {reference}).",
        )
    logger.error("Erreur serveur [ref %s]", reference, exc_info=e)
    return HTTPException(
        status_code=500,
        detail=f"Erreur interne du serveur (référence : {reference}).",
    )


def json_text_response(content: str) -> Response:
    """JSON déjà construit par SQLite : renvoyé tel quel, sans validation
    Pydantic (response_model ne sert qu'à la documentation OpenAPI)."""
    return Response(content=content, media_type="application/json")


@app.get("/", tags=["Root"])
async def root():
    """Root endpoint with API information"""
    return {
        "name": "API Découpage Administratif",
        "version": "1.0.0",
        "description": "API pour accéder aux structures administratives territoriales françaises",
        "endpoints": {
            "commune_par_code": "/communes/{code}",
            "commune_associee_deleguee_par_code": "/communes_associees_deleguees/{code}",
            "communes_par_departement": "/communes?codeDepartement={dep}",
            "departement_par_code": "/departements/{code}",
            "departement_communes": "/departements/{code}/communes",
            "departements_recherche": "/departements?nom={nom}",
            "region_par_code": "/regions/{code}",
            "region_departements": "/regions/{code}/departements",
            "region_communes": "/regions/{code}/communes",
            "regions_recherche": "/regions?nom={nom}",
            "epci_par_code": "/epcis/{code}",
            "epci_communes": "/epcis/{code}/communes",
            "epcis": "/epcis",
            "groupement_collectivites_territoriales_par_code": "/groupement_collectivites_territoriales/{code}",
            "groupement_collectivites_territoriales_communes": "/groupement_collectivites_territoriales/{code}/communes",
            "groupements_collectivites_territoriales": "/groupement_collectivites_territoriales",
            "aom_par_code": "/aom/{code}",
            "aom_communes": "/aom/{code}/communes",
            "aom": "/aom",
            "communes_associees_deleguees": "/communes_associees_deleguees",
            "communes_par_region": "/communes?region={reg}",
            "recherche": "/communes?nom={nom}",
            "historique_communes": "/historique_communes",
            "health": "/health",
        },
    }


# Endpoints en « def » (pas « async def ») : leurs requêtes SQLite sont
# synchrones. En « async def », elles s'exécuteraient dans la boucle
# d'événements, qui ne traiterait plus aucune autre requête pendant ce temps
# (une requête lourde bloquait tout le worker). En « def », FastAPI les exécute
# dans son pool de threads (40 par défaut) et sqlite3 libère le GIL pendant les
# requêtes : elles tournent en parallèle. Voir DB_POOL_SIZE (app/database.py).


@app.get("/health", tags=["Health"])
def health_check(db: Session = Depends(get_db)):
    """Health check endpoint"""
    try:
        # Test database connection
        db.execute(text("SELECT 1"))
        return {"status": "healthy", "database": "connected"}
    except Exception as e:
        # Détail dans le journal seulement (voir server_error).
        reference = error_reference()
        logger.error("Health check en échec [ref %s]", reference, exc_info=e)
        return JSONResponse(
            status_code=503,
            content={
                "status": "unhealthy",
                "database": "disconnected",
                "reference": reference,
            },
        )


@app.get(
    "/communes/{code}",
    response_model=Union[CommuneResponseSchema, CommuneGeoJSONResponseFeature],
    response_model_exclude_unset=True,
    responses={
        404: {"model": ErrorResponse, "description": "Commune non trouvée"},
        200: {"description": "Commune trouvée"},
    },
    tags=["Communes"],
    summary="Récupérer les informations concernant une commune",
)
def get_commune_by_code(
    code: CodePath,
    fields: Optional[list[CommuneField]] = Depends(get_commune_fields),
    geometry: CommuneGeometryOrCentre = CommuneGeometry.centre,
    format: JsonOrGeojson = "json",
    db: Session = Depends(get_db),
):
    """
    Récupérer une commune par son code INSEE (type **COM** uniquement).

    Champ **aom** (`fields=aom`) : AOM associée `{code, nom}` (uniquement sur cet endpoint).
    """
    try:
        content = get_commune_entity_by_code(
            code,
            normalize_commune_fields(fields),
            format,
            geometry,
            db,
            COMMUNES_CONFIG,
            allow_aom=True,
        )
        return json_text_response(content)
    except HTTPException:
        raise
    except Exception as e:
        raise server_error(e)


@app.get(
    "/communes",
    response_model=Union[
        CommuneResponseSchema,
        List[CommuneResponseSchema],
        CommuneGeoJSONResponseFeatureCollection,
    ],
    response_model_exclude_unset=True,
    tags=["Communes"],
    summary="Recherche des communes",
)
def list_communes(
    nom: Optional[str] = COMMUNE_LIST_PARAMS["nom"],
    lat: Optional[float] = COMMUNE_LIST_PARAMS["lat"],
    lon: Optional[float] = COMMUNE_LIST_PARAMS["lon"],
    codePostal: Optional[str] = COMMUNE_LIST_PARAMS["codePostal"],
    codeDepartement: Optional[str] = COMMUNE_LIST_PARAMS["codeDepartement"],
    codeRegion: Optional[str] = COMMUNE_LIST_PARAMS["codeRegion"],
    fields: Optional[list[CommuneField]] = Depends(get_commune_fields),
    zone: Optional[list[str]] = COMMUNE_LIST_PARAMS["zone"],
    boost: Optional[str] = COMMUNE_LIST_PARAMS["boost"],
    limit: Optional[int] = COMMUNE_LIST_PARAMS["limit"],
    offset: int = COMMUNE_LIST_PARAMS["offset"],
    code: Optional[str] = COMMUNE_LIST_PARAMS["code"],
    siren: Optional[str] = COMMUNE_LIST_PARAMS["siren"],
    codeEpci: Optional[str] = COMMUNE_LIST_PARAMS["codeEpci"],
    codeParent: Optional[str] = COMMUNE_LIST_PARAMS["codeParent"],
    ancienCode: Optional[str] = COMMUNE_LIST_PARAMS["ancienCode"],
    format: FormatOrJson = Format.json,
    geometry: CommuneGeometryOrCentre = CommuneGeometry.centre,
    type: Optional[
        list[Literal["arrondissement-municipal", "commune-actuelle"]]
    ] = COMMUNE_LIST_PARAMS["type"],
    db: Session = Depends(get_db),
):
    """
    Lister les communes (type **COM**).

    Recherche **nom** : nom exact en tête puis tri par pertinence, champ
    `_score` (score de l'API historique).
    """
    try:
        dep_code = resolve_code_departement_filter(codeDepartement)
        content = list_commune_entities(
            db,
            COMMUNES_CONFIG,
            nom=nom,
            lat=lat,
            lon=lon,
            code_postal=codePostal,
            code_departement=dep_code,
            region=codeRegion,
            code=code,
            siren=siren,
            code_epci=codeEpci,
            code_parent=codeParent,
            ancien_code=ancienCode,
            zone=zone,
            fields=normalize_commune_fields(fields),
            boost=boost,
            limit=limit,
            offset=offset,
            format=format,
            geometry=geometry,
            type=type,
        )
        return json_text_response(content)
    except HTTPException:
        raise
    except Exception as e:
        raise server_error(e)


@app.get(
    "/communes_associees_deleguees/{code}",
    response_model=Union[
        CommuneAssocieeDelegueeResponseSchema,
        CommuneAssocieeDelegueeGeoJSONResponseFeature,
    ],
    response_model_exclude_unset=True,
    responses={
        404: {"model": ErrorResponse, "description": "Entité non trouvée"},
        200: {"description": "Entité trouvée"},
    },
    tags=["Communes associées et déléguées"],
    summary="Récupérer les informations concernant une commune associée ou déléguée",
)
def get_commune_associee_deleguee_by_code(
    code: CodePath,
    fields: CommuneAssocieeDelegueeFields = None,
    geometry: CommuneAssocieeDelegueeGeometryOrCentre = CommuneAssocieeDelegueeGeometry.centre,
    format: JsonOrGeojson = "json",
    db: Session = Depends(get_db),
):
    """
    Récupérer une commune associée (**COMA**) ou déléguée (**COMD**) par code INSEE.
    """
    try:
        content = get_commune_entity_by_code(
            code,
            normalize_commune_associees_deleguees_fields(fields),
            format,
            geometry,
            db,
            COMMUNES_ASSOCIEES_CONFIG,
        )
        return json_text_response(content)
    except HTTPException:
        raise
    except Exception as e:
        raise server_error(e)


@app.get(
    "/communes_associees_deleguees",
    response_model=Union[
        CommuneAssocieeDelegueeResponseSchema,
        List[CommuneAssocieeDelegueeResponseSchema],
        CommuneAssocieeDelegueeGeoJSONResponseFeatureCollection,
    ],
    response_model_exclude_unset=True,
    tags=["Communes associées et déléguées"],
    summary="Recherche des communes associées et/ou déléguées",
)
def list_communes_associees_deleguees(
    nom: Optional[str] = COMMUNE_LIST_PARAMS["nom"],
    lat: Optional[float] = COMMUNE_LIST_PARAMS["lat"],
    lon: Optional[float] = COMMUNE_LIST_PARAMS["lon"],
    chefLieu: Optional[str] = Query(
        None,
        description="Code INSEE de la commune chef-lieu (COMD/COMA)",
        max_length=CODE_MAX_LENGTH,
    ),
    codeDepartement: Optional[str] = COMMUNE_LIST_PARAMS["codeDepartement"],
    codeRegion: Optional[str] = COMMUNE_LIST_PARAMS["codeRegion"],
    fields: CommuneAssocieeDelegueeFields = COMMUNES_ASSOCIEES_DEFAULT_FIELDS,
    boost: Optional[str] = COMMUNE_LIST_PARAMS["boost"],
    limit: Optional[int] = COMMUNE_LIST_PARAMS["limit"],
    offset: int = COMMUNE_LIST_PARAMS["offset"],
    format: FormatOrJson = Format.json,
    geometry: CommuneAssocieeDelegueeGeometryOrCentre = CommuneAssocieeDelegueeGeometry.centre,
    db: Session = Depends(get_db),
):
    """
    Lister les communes associées (**COMA**) et déléguées (**COMD**).

    Champs ignorés dans `fields` : siren, population, codesPostaux, zone.
    Recherche **nom** : nom exact en tête puis tri par pertinence, champ
    `_score` (score de l'API historique).
    """
    try:
        dep_code = resolve_code_departement_filter(codeDepartement)
        content = list_commune_entities(
            db,
            COMMUNES_ASSOCIEES_CONFIG,
            nom=nom,
            lat=lat,
            lon=lon,
            code_departement=dep_code,
            code_parent=chefLieu,
            region=codeRegion,
            fields=normalize_commune_associees_deleguees_fields(fields),
            boost=boost,
            limit=limit,
            offset=offset,
            format=format,
            geometry=geometry,
        )
        return json_text_response(content)
    except HTTPException:
        raise
    except Exception as e:
        raise server_error(e)


@app.get(
    "/departements",
    response_model=Union[
        List[DepartementResponseSchema],
        DepartementGeoJSONResponseFeatureCollection,
    ],
    response_model_exclude_unset=True,
    tags=["Départements"],
    summary="Recherche des départements",
)
def list_departements(
    nom: Optional[str] = DEPARTEMENT_LIST_PARAMS["nom"],
    zone: Optional[list[str]] = DEPARTEMENT_LIST_PARAMS["zone"],
    code: Optional[str] = DEPARTEMENT_LIST_PARAMS["code"],
    codeRegion: Optional[str] = DEPARTEMENT_LIST_PARAMS["codeRegion"],
    fields: Optional[list[str]] = DEPARTEMENT_LIST_PARAMS["fields"],
    format: FormatOrJson = Format.json,
    geometry: DepartementGeometryOrCentre = DepartementGeometry.centre,
    limit: Optional[int] = DEPARTEMENT_LIST_PARAMS["limit"],
    offset: int = DEPARTEMENT_LIST_PARAMS["offset"],
    db: Session = Depends(get_db),
):
    """
    Lister les départements.

    Par défaut : **nom**, **code**, **codeRegion**.
    Recherche **nom** : nom exact en tête puis tri par pertinence, champ
    `_score` (score de l'API historique).
    """
    try:
        content = list_departement_entities(
            db,
            nom=nom,
            zone=zone,
            code=code,
            region=codeRegion,
            fields=fields,
            format=format,
            geometry=geometry,
            limit=limit,
            offset=offset,
        )
        return json_text_response(content)
    except HTTPException:
        raise
    except Exception as e:
        raise server_error(e)


@app.get(
    "/departements/{code}/communes",
    response_model=Union[
        CommuneResponseSchema,
        List[CommuneResponseSchema],
        CommuneGeoJSONResponseFeatureCollection,
    ],
    response_model_exclude_unset=True,
    tags=["Départements", "Communes"],
    summary="Renvoie les communes d'un département",
)
def list_departement_communes(
    code: CodePath,
    codePostal: Optional[str] = COMMUNE_LIST_PARAMS["codePostal"],
    codeRegion: Optional[str] = COMMUNE_LIST_PARAMS["codeRegion"],
    fields: Optional[list[CommuneField]] = Depends(get_commune_fields),
    limit: Optional[int] = COMMUNE_LIST_PARAMS["limit"],
    offset: int = COMMUNE_LIST_PARAMS["offset"],
    format: FormatOrJson = Format.json,
    geometry: CommuneGeometryOrCentre = CommuneGeometry.centre,
    db: Session = Depends(get_db),
):
    """
    Communes du département (type **COM**), mêmes propriétés et filtres que `GET /communes`,
    sans recherche par nom : `nom` et `boost` sont ignorés (comme sur les listes
    imbriquées de l'API historique).
    """
    try:
        if not departement_exists(db, code):
            raise HTTPException(
                status_code=404,
                detail=f"Département avec le code {code} non trouvé",
            )
        content = list_commune_entities(
            db,
            COMMUNES_CONFIG,
            code_postal=codePostal,
            code_departement=code,
            region=codeRegion,
            fields=normalize_commune_fields(fields),
            limit=limit,
            offset=offset,
            format=format,
            geometry=geometry,
        )
        return json_text_response(content)
    except HTTPException:
        raise
    except Exception as e:
        raise server_error(e)


@app.get(
    "/departements/{code}",
    response_model=Union[DepartementResponseSchema, DepartementGeoJSONResponse],
    response_model_exclude_unset=True,
    responses={
        404: {"model": ErrorResponse, "description": "Département non trouvé"},
        200: {"description": "Département trouvé"},
    },
    tags=["Départements"],
    summary="Récupérer les informations concernant un département",
)
def get_departement_by_code(
    code: CodePath,
    fields: Optional[list[str]] = Query(
        None,
        description="Champs à inclure, séparés par des virgules (json et geojson)",
        max_length=LIST_MAX_VALUES,
    ),
    format: JsonOrGeojson = "json",
    geometry: DepartementGeometryOrCentre = DepartementGeometry.centre,
    db: Session = Depends(get_db),
):
    """
    Récupérer un département par son code (ex: **75**, **2A**).

    Par défaut : **nom**, **code**, **codeRegion**.
    """
    try:
        content = get_departement_entity_by_code(code, fields, format, db, geometry)
        return json_text_response(content)
    except HTTPException:
        raise
    except Exception as e:
        raise server_error(e)


@app.get(
    "/regions",
    response_model=Union[
        List[RegionResponseSchema],
        RegionGeoJSONResponseFeatureCollection,
    ],
    response_model_exclude_unset=True,
    tags=["Régions"],
    summary="Recherche des régions",
)
def list_regions(
    nom: Optional[str] = REGION_LIST_PARAMS["nom"],
    zone: Optional[list[str]] = REGION_LIST_PARAMS["zone"],
    code: Optional[str] = REGION_LIST_PARAMS["code"],
    fields: Optional[list[str]] = REGION_LIST_PARAMS["fields"],
    format: FormatOrJson = Format.json,
    geometry: RegionGeometryOrCentre = RegionGeometry.centre,
    limit: Optional[int] = REGION_LIST_PARAMS["limit"],
    offset: int = REGION_LIST_PARAMS["offset"],
    db: Session = Depends(get_db),
):
    """
    Lister les régions.

    Par défaut : **nom**, **code**.
    Recherche **nom** : nom exact en tête puis tri par pertinence, champ
    `_score` (score de l'API historique).
    """
    try:
        content = list_region_entities(
            db,
            nom=nom,
            zone=zone,
            code=code,
            fields=fields,
            format=format,
            geometry=geometry,
            limit=limit,
            offset=offset,
        )
        return json_text_response(content)
    except HTTPException:
        raise
    except Exception as e:
        raise server_error(e)


@app.get(
    "/regions/{code}/departements",
    response_model=Union[
        List[DepartementResponseSchema],
        DepartementGeoJSONResponseFeatureCollection,
    ],
    response_model_exclude_unset=True,
    tags=["Régions", "Départements"],
    summary="Renvoie les départements d'une région",
)
def list_region_departements(
    code: CodePath,
    fields: Optional[list[str]] = DEPARTEMENT_LIST_PARAMS["fields"],
    limit: Optional[int] = DEPARTEMENT_LIST_PARAMS["limit"],
    offset: int = DEPARTEMENT_LIST_PARAMS["offset"],
    format: FormatOrJson = Format.json,
    geometry: DepartementGeometryOrCentre = DepartementGeometry.centre,
    db: Session = Depends(get_db),
):
    """
    Départements de la région. Par défaut : **nom**, **code**, **codeRegion**.
    Sans recherche par nom : `nom` est ignoré (comme l'API historique).
    """
    try:
        if not region_exists(db, code):
            raise HTTPException(
                status_code=404,
                detail=f"Région avec le code {code} non trouvée",
            )
        content = list_departement_entities(
            db,
            region=code,
            fields=fields,
            limit=limit,
            offset=offset,
            format=format,
            geometry=geometry,
        )
        return json_text_response(content)
    except HTTPException:
        raise
    except Exception as e:
        raise server_error(e)


@app.get(
    "/regions/{code}/communes",
    response_model=Union[
        CommuneResponseSchema,
        List[CommuneResponseSchema],
        CommuneGeoJSONResponseFeatureCollection,
    ],
    response_model_exclude_unset=True,
    tags=["Régions", "Communes"],
    summary="Renvoie les communes d'une région",
)
def list_region_communes(
    code: CodePath,
    codePostal: Optional[str] = COMMUNE_LIST_PARAMS["codePostal"],
    codeDepartement: Optional[str] = COMMUNE_LIST_PARAMS["codeDepartement"],
    fields: Optional[list[CommuneField]] = Depends(get_commune_fields),
    limit: Optional[int] = COMMUNE_LIST_PARAMS["limit"],
    offset: int = COMMUNE_LIST_PARAMS["offset"],
    format: FormatOrJson = Format.json,
    geometry: CommuneGeometryOrCentre = CommuneGeometry.centre,
    db: Session = Depends(get_db),
):
    """
    Communes de la région (type **COM**), mêmes propriétés et filtres que `GET /communes`,
    sans recherche par nom : `nom` et `boost` sont ignorés (comme sur les listes
    imbriquées de l'API historique).
    """
    try:
        if not region_exists(db, code):
            raise HTTPException(
                status_code=404,
                detail=f"Région avec le code {code} non trouvée",
            )
        dep_code = resolve_code_departement_filter(codeDepartement)
        content = list_commune_entities(
            db,
            COMMUNES_CONFIG,
            code_postal=codePostal,
            code_departement=dep_code,
            region=code,
            fields=normalize_commune_fields(fields),
            limit=limit,
            offset=offset,
            format=format,
            geometry=geometry,
        )
        return json_text_response(content)
    except HTTPException:
        raise
    except Exception as e:
        raise server_error(e)


@app.get(
    "/regions/{code}",
    response_model=Union[RegionResponseSchema, RegionGeoJSONResponse],
    response_model_exclude_unset=True,
    responses={
        404: {"model": ErrorResponse, "description": "Région non trouvée"},
        200: {"description": "Région trouvée"},
    },
    tags=["Régions"],
    summary="Récupérer les informations concernant une région",
)
def get_region_by_code(
    code: CodePath,
    fields: Optional[list[str]] = Query(
        None,
        description="Champs à inclure, séparés par des virgules (json et geojson)",
        max_length=LIST_MAX_VALUES,
    ),
    format: JsonOrGeojson = "json",
    geometry: RegionGeometryOrCentre = RegionGeometry.centre,
    db: Session = Depends(get_db),
):
    """
    Récupérer une région par son code (ex: **11**, **84**).

    Par défaut : **nom**, **code**.
    """
    try:
        content = get_region_entity_by_code(code, fields, format, db, geometry)
        return json_text_response(content)
    except HTTPException:
        raise
    except Exception as e:
        raise server_error(e)


@app.get(
    "/epcis",
    response_model=Union[
        List[EpciResponseSchema],
        EpciGeoJSONResponseFeatureCollection,
    ],
    response_model_exclude_unset=True,
    tags=["EPCI"],
    summary="Recherche des EPCI",
)
def list_epcis(
    nom: Optional[str] = EPCI_LIST_PARAMS["nom"],
    code: Optional[str] = EPCI_LIST_PARAMS["code"],
    type: Optional[list[EpciNature]] = EPCI_LIST_PARAMS["type"],
    fields: Optional[list[str]] = EPCI_LIST_PARAMS["fields"],
    codeDepartement: Optional[str] = EPCI_LIST_PARAMS["codeDepartement"],
    codeRegion: Optional[str] = EPCI_LIST_PARAMS["codeRegion"],
    boost: Optional[str] = EPCI_LIST_PARAMS["boost"],
    limit: Optional[int] = EPCI_LIST_PARAMS["limit"],
    offset: int = EPCI_LIST_PARAMS["offset"],
    format: FormatOrJson = Format.json,
    geometry: IntercommunaliteGeometryOrCentre = IntercommunaliteGeometry.centre,
    db: Session = Depends(get_db),
):
    """
    Lister les EPCI (CA, CU, CC, METRO, MET69).

    Filtre **type** : une ou plusieurs natures juridiques parmi CA, CU, CC,
    MET69, METRO (ex. `type=CA,CU`).
    Par défaut : **nom**, **code**, **codesDepartements**, **codesRegions**, **population**.
    Recherche **nom** : nom exact en tête puis tri par pertinence, champ
    `_score` (score de l'API historique).
    """
    try:
        content = list_epci_entities(
            db,
            nom=nom,
            code=code,
            natures=[t.value for t in type] if type else None,
            fields=fields,
            code_departement=codeDepartement,
            code_region=codeRegion,
            format=format,
            geometry=geometry,
            limit=limit,
            offset=offset,
            boost=boost,
        )
        return json_text_response(content)
    except HTTPException:
        raise
    except Exception as e:
        raise server_error(e)


@app.get(
    "/epcis/{code}/communes",
    response_model=Union[
        CommuneResponseSchema,
        List[CommuneResponseSchema],
        CommuneGeoJSONResponseFeatureCollection,
    ],
    response_model_exclude_unset=True,
    tags=["EPCI", "Communes"],
    summary="Renvoie les communes d'un EPCI",
)
def list_epci_communes(
    code: CodePath,
    codePostal: Optional[str] = COMMUNE_LIST_PARAMS["codePostal"],
    fields: Optional[list[CommuneField]] = Depends(get_commune_fields),
    limit: Optional[int] = COMMUNE_LIST_PARAMS["limit"],
    offset: int = COMMUNE_LIST_PARAMS["offset"],
    format: FormatOrJson = Format.json,
    geometry: CommuneGeometryOrCentre = CommuneGeometry.centre,
    db: Session = Depends(get_db),
):
    """
    Communes membres de l'EPCI (type **COM**), mêmes propriétés et filtres que `GET /communes`,
    sans recherche par nom : `nom` et `boost` sont ignorés (comme sur les listes
    imbriquées de l'API historique).
    Champ **competences** (`fields=competences`) : compétences OUI depuis **interco_commune**.
    """
    try:
        commune_codes = get_epci_commune_codes(db, code)
        content = list_commune_entities(
            db,
            COMMUNES_CONFIG,
            code_postal=codePostal,
            commune_codes=commune_codes,
            interco_code=code,
            fields=normalize_commune_fields(fields),
            limit=limit,
            offset=offset,
            format=format,
            geometry=geometry,
        )
        return json_text_response(content)
    except HTTPException:
        raise
    except Exception as e:
        raise server_error(e)


@app.get(
    "/epcis/{code}",
    response_model=Union[
        EpciResponseSchema,
        EpciGeoJSONResponseFeature,
        EpciGeoJSONResponseFeatureCollection,
    ],
    response_model_exclude_unset=True,
    responses={
        404: {"model": ErrorResponse, "description": "EPCI non trouvé"},
        200: {"description": "EPCI trouvé"},
    },
    tags=["EPCI"],
    summary="Récupérer les informations concernant un EPCI",
)
def get_epci_by_code(
    code: CodePath,
    fields: Optional[list[str]] = Query(
        None,
        description="Champs à inclure, séparés par des virgules (json et geojson)",
        max_length=LIST_MAX_VALUES,
    ),
    format: JsonOrGeojson = "json",
    geometry: IntercommunaliteGeometryOrCentre = IntercommunaliteGeometry.centre,
    db: Session = Depends(get_db),
):
    """
    Récupérer un EPCI par son code SIREN.

    Par défaut : **nom**, **code**, **codesDepartements**, **codesRegions**, **population**.
    """
    try:
        content = get_epci_entity_by_code(code, fields, format, db, geometry)
        return json_text_response(content)
    except HTTPException:
        raise
    except Exception as e:
        raise server_error(e)


@app.get(
    "/groupement_collectivites_territoriales",
    response_model=Union[
        List[IntercommunaliteResponseSchema],
        IntercommunaliteGeoJSONResponseFeatureCollection,
    ],
    response_model_exclude_unset=True,
    tags=["Intercommunalités"],
)
def list_intercommunalites(
    nom: Optional[str] = INTERCOMMUNALITE_LIST_PARAMS["nom"],
    type: Optional[list[str]] = INTERCOMMUNALITE_LIST_PARAMS["type"],
    codeDepartement: Optional[str] = INTERCOMMUNALITE_LIST_PARAMS["codeDepartement"],
    codeRegion: Optional[str] = INTERCOMMUNALITE_LIST_PARAMS["codeRegion"],
    fields: Optional[list[str]] = INTERCOMMUNALITE_LIST_PARAMS["fields"],
    limit: Optional[int] = INTERCOMMUNALITE_LIST_PARAMS["limit"],
    offset: int = INTERCOMMUNALITE_LIST_PARAMS["offset"],
    format: FormatOrJson = Format.json,
    geometry: IntercommunaliteGeometryOrCentre = IntercommunaliteGeometry.centre,
    db: Session = Depends(get_db),
):
    """
    Lister toutes les intercommunalités (sans filtre EPCI).

    Par défaut : **nom**, **code**.
    Filtre **type** : une ou plusieurs natures juridiques (CC, CA, CU, METRO,
    SIVOM, etc. ; ex. `type=SIVU,SIVOM`).
    Recherche **nom** : nom exact en tête puis tri par pertinence, champ
    `_score` (score de l'API historique).
    """
    try:
        content = list_intercommunalite_entities(
            db,
            nom=nom,
            natures=type,
            fields=fields,
            code_departement=codeDepartement,
            code_region=codeRegion,
            limit=limit,
            offset=offset,
            format=format,
            geometry=geometry,
        )
        return json_text_response(content)
    except HTTPException:
        raise
    except Exception as e:
        raise server_error(e)


@app.get(
    "/groupement_collectivites_territoriales/{code}/communes",
    response_model=Union[
        CommuneResponseSchema,
        List[CommuneResponseSchema],
        CommuneGeoJSONResponseFeatureCollection,
    ],
    response_model_exclude_unset=True,
    tags=["Intercommunalités", "Communes"],
)
def list_groupement_communes(
    code: CodePath,
    codePostal: Optional[str] = COMMUNE_LIST_PARAMS["codePostal"],
    fields: Optional[list[CommuneField]] = Depends(get_commune_fields),
    limit: Optional[int] = COMMUNE_LIST_PARAMS["limit"],
    offset: int = COMMUNE_LIST_PARAMS["offset"],
    format: FormatOrJson = Format.json,
    geometry: CommuneGeometryOrCentre = CommuneGeometry.centre,
    db: Session = Depends(get_db),
):
    """
    Communes liées au groupement via **interco_commune** (type **COM**),
    mêmes propriétés et filtres que `GET /communes`,
    sans recherche par nom : `nom` et `boost` sont ignorés (comme sur les listes
    imbriquées de l'API historique).
    Champ **competences** (`fields=competences`) : compétences OUI depuis **interco_commune**.
    """
    try:
        commune_codes = get_groupement_commune_codes(db, code)
        content = list_commune_entities(
            db,
            COMMUNES_CONFIG,
            code_postal=codePostal,
            commune_codes=commune_codes,
            interco_code=code,
            fields=normalize_commune_fields(fields),
            limit=limit,
            offset=offset,
            format=format,
            geometry=geometry,
        )
        return json_text_response(content)
    except HTTPException:
        raise
    except Exception as e:
        raise server_error(e)


@app.get(
    "/groupement_collectivites_territoriales/{code}",
    response_model=Union[
        IntercommunaliteResponseSchema,
        IntercommunaliteGeoJSONResponse,
    ],
    response_model_exclude_unset=True,
    responses={
        404: {"model": ErrorResponse, "description": "Intercommunalité non trouvée"},
        200: {"description": "Intercommunalité trouvée"},
    },
    tags=["Intercommunalités"],
)
def get_intercommunalite_by_code(
    code: CodePath,
    fields: Optional[list[str]] = Query(
        None,
        description="Champs à inclure, séparés par des virgules (json et geojson)",
        max_length=LIST_MAX_VALUES,
    ),
    format: JsonOrGeojson = "json",
    geometry: IntercommunaliteGeometryOrCentre = IntercommunaliteGeometry.centre,
    db: Session = Depends(get_db),
):
    """
    Récupérer une intercommunalité par son code SIREN.

    Par défaut : **nom**, **code**.
    """
    try:
        content = get_intercommunalite_entity_by_code(
            code,
            fields,
            format,
            db=db,
            geometry=geometry,
        )
        return json_text_response(content)
    except HTTPException:
        raise
    except Exception as e:
        raise server_error(e)


@app.get(
    "/aom",
    response_model=Union[
        List[AomResponseSchema],
        AomGeoJSONResponseFeatureCollection,
    ],
    response_model_exclude_unset=True,
    tags=["AOM"],
)
def list_aom(
    nom: Optional[str] = AOM_LIST_PARAMS["nom"],
    fields: Optional[list[str]] = AOM_LIST_PARAMS["fields"],
    format: FormatOrJson = Format.json,
    geometry: AomGeometryOrCentre = AomGeometry.centre,
    limit: Optional[int] = AOM_LIST_PARAMS["limit"],
    offset: int = AOM_LIST_PARAMS["offset"],
    db: Session = Depends(get_db),
):
    """
    Lister les AOM (Autorités Organisatrices de Mobilité).

    Par défaut : **nom**, **code**, **nbCommunes**, **codesDepartements**, **codesRegions**.
    Recherche **nom** : nom exact en tête puis tri par pertinence, champ
    `_score` (score de l'API historique).
    """
    try:
        content = list_aom_entities(
            db,
            nom=nom,
            fields=fields,
            format=format,
            geometry=geometry,
            limit=limit,
            offset=offset,
        )
        return json_text_response(content)
    except HTTPException:
        raise
    except Exception as e:
        raise server_error(e)


@app.get(
    "/aom/{code}/communes",
    response_model=Union[
        CommuneResponseSchema,
        List[CommuneResponseSchema],
        CommuneGeoJSONResponseFeatureCollection,
    ],
    response_model_exclude_unset=True,
    tags=["AOM", "Communes"],
)
def list_aom_communes(
    code: CodePath,
    codePostal: Optional[str] = COMMUNE_LIST_PARAMS["codePostal"],
    codeDepartement: Optional[str] = COMMUNE_LIST_PARAMS["codeDepartement"],
    codeRegion: Optional[str] = COMMUNE_LIST_PARAMS["codeRegion"],
    fields: Optional[list[CommuneField]] = Depends(get_commune_fields),
    limit: Optional[int] = COMMUNE_LIST_PARAMS["limit"],
    offset: int = COMMUNE_LIST_PARAMS["offset"],
    format: FormatOrJson = Format.json,
    geometry: CommuneGeometryOrCentre = CommuneGeometry.centre,
    db: Session = Depends(get_db),
):
    """
    Communes membres de l'AOM (type **COM**), mêmes propriétés et filtres que `GET /communes`,
    sans recherche par nom : `nom` et `boost` sont ignorés (comme sur les listes
    imbriquées de l'API historique).
    """
    try:
        commune_codes = get_aom_commune_codes(db, code)
        dep_code = resolve_code_departement_filter(codeDepartement)
        content = list_commune_entities(
            db,
            COMMUNES_CONFIG,
            code_postal=codePostal,
            code_departement=dep_code,
            region=codeRegion,
            commune_codes=commune_codes,
            fields=normalize_commune_fields(fields),
            limit=limit,
            offset=offset,
            format=format,
            geometry=geometry,
        )
        return json_text_response(content)
    except HTTPException:
        raise
    except Exception as e:
        raise server_error(e)


@app.get(
    "/aom/{code}",
    response_model=Union[AomResponseSchema, AomGeoJSONResponse],
    response_model_exclude_unset=True,
    responses={
        404: {"model": ErrorResponse, "description": "AOM non trouvée"},
        200: {"description": "AOM trouvée"},
    },
    tags=["AOM"],
)
def get_aom_by_code(
    code: CodePath,
    fields: Optional[list[str]] = Query(
        None,
        description="Champs à inclure, séparés par des virgules (json et geojson)",
        max_length=LIST_MAX_VALUES,
    ),
    format: JsonOrGeojson = "json",
    geometry: AomGeometryOrCentre = AomGeometry.centre,
    db: Session = Depends(get_db),
):
    """
    Récupérer une AOM par son code SIREN.

    Par défaut : **nom**, **code**, **nbCommunes**, **codesDepartements**, **codesRegions**.
    """
    try:
        content = get_aom_entity_by_code(code, fields, format, db, geometry)
        return json_text_response(content)
    except HTTPException:
        raise
    except Exception as e:
        raise server_error(e)


@app.get(
    "/historique_communes",
    dependencies=[Depends(reject_unknown_history_params)],
    response_model=List[CommuneHistorySchema],
    response_model_exclude_unset=True,
    tags=["Historique des communes"],
    summary="Historique des communes depuis 1943",
)
def list_history_communes(
    nom: Optional[str] = COMMUNES_HISTORY_PARAMS["nom"],
    code: Optional[str] = COMMUNES_HISTORY_PARAMS["code"],
    codeDepartement: Optional[str] = COMMUNES_HISTORY_PARAMS["codeDepartement"],
    date_debut: Optional[str] = COMMUNES_HISTORY_PARAMS["date_debut"],
    date_fin: Optional[str] = COMMUNES_HISTORY_PARAMS["date_fin"],
    limit: Optional[int] = COMMUNES_HISTORY_PARAMS["limit"],
    offset: int = COMMUNES_HISTORY_PARAMS["offset"],
    db: Session = Depends(get_db),
):
    """
    Historique des communes et arrondissements municipaux depuis 1943
    (fichier INSEE v_commune_depuis_1943.csv, colonnes en minuscules).

    Période **date_debut** / **date_fin** (AAAA-MM-JJ, l'une ou l'autre
    facultative) : lignes qui existaient au moins un jour de la période.
    date_fin null dans la réponse : la commune existe encore.
    Recherche **nom** (sur libelle) : nom exact en tête puis tri par
    pertinence, champ `_score`. **code** : code INSEE contenant ce texte
    (casse ignorée) ; **codeDepartement** : code département exact.
    Les paramètres se cumulent. Un paramètre inconnu donne une erreur 400.
    """
    try:
        content = list_communes_history(
            db,
            nom=nom,
            code=code,
            code_departement=codeDepartement,
            date_debut=date_debut,
            date_fin=date_fin,
            limit=limit,
            offset=offset,
        )
        return json_text_response(content)
    except HTTPException:
        raise
    except Exception as e:
        raise server_error(e)


@app.get("/stats", tags=["Statistics"])
def get_statistics(db: Session = Depends(get_db)):
    """
    Obtenir des statistiques sur les données
    """
    try:
        stats_query = text("""
            SELECT
                COUNT(*) as total_entities,
                COUNT(DISTINCT code_departement) as total_departements,
                COUNT(DISTINCT code_region) as total_regions,
                COUNT(CASE WHEN geometry_geojson IS NOT NULL THEN 1 END) as entities_avec_geometrie,
                SUM(population) as population_totale,
                SUM(superficie) as superficie_totale
            FROM communes
        """)

        result = db.execute(stats_query).fetchone()

        # Count by type
        type_query = text("""
            SELECT type_commune, COUNT(*) as count
            FROM communes
            GROUP BY type_commune
            ORDER BY count DESC
        """)
        type_results = db.execute(type_query).fetchall()

        types_breakdown = {row[0]: row[1] for row in type_results}

        return {
            "total_entities": result[0],
            "total_departements": result[1],
            "total_regions": result[2],
            "entities_avec_geometrie": result[3],
            "population_totale": int(result[4]) if result[4] else None,
            "superficie_totale_km2": float(result[5]) if result[5] else None,
            "breakdown_by_type": types_breakdown,
            "type_labels": {
                "COM": "Communes",
                "ARM": "Arrondissements municipaux",
                "COMD": "Communes déléguées",
                "COMA": "Communes associées",
            },
        }

    except Exception as e:
        raise server_error(e)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8000)
