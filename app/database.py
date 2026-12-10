"""
Database connection and session management
"""

import logging
import os
import sqlite3
import time
from typing import Any, Optional

from sqlalchemy import create_engine, event
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker

from app.utils import getenv_bool

# Database file path
DB_FILE = os.getenv("DB_FILE", "data/apigeo.db")
DATABASE_URL = f"sqlite:///{DB_FILE}"

# SpatiaLite (paquet Debian libsqlite3-mod-spatialite), obligatoire :
# ST_Within, KNN2 et ST_Distance pour /communes et
# /communes_associees_deleguees ?lat=&lon=. La base doit avoir la colonne
# communes_geometries.geom (build_data/7_load_into_spatialite.py).
SPATIALITE_EXTENSION = os.getenv("SPATIALITE_EXTENSION", "mod_spatialite")


SQLALCHEMY_MONITOR_EACH = getenv_bool("SQLALCHEMY_MONITOR_EACH", False)

# Une connexion par thread du pool de FastAPI (40 threads par défaut, anyio),
# qui exécute les endpoints « def » : sinon des requêtes attendent une
# connexion (pool_timeout), et les connexions en surplus (max_overflow) sont
# ouvertes puis fermées à chaque requête (~30 ms : SpatiaLite, schéma).
DB_POOL_SIZE = 40

engine_args: dict[str, Any] = {
    "connect_args": {"check_same_thread": False},
    "pool_size": DB_POOL_SIZE,
    "max_overflow": 10,
    "pool_timeout": 30,
    # Pas de pool_pre_ping : il ajoute un SELECT 1 à chaque requête, inutile
    # pour un fichier SQLite local (pas de connexion réseau qui expire).
}
engine_args["echo"] = SQLALCHEMY_MONITOR_EACH

engine = create_engine(DATABASE_URL, **engine_args)


logger = logging.getLogger(__name__)

# 64 Mo si la taille du fichier est inconnue (base absente au démarrage).
DEFAULT_MMAP_SIZE = 64 * 1024 * 1024


def mmap_size_for(db_file: str) -> int:
    """Taille à mapper en mémoire : celle du fichier de la base."""
    try:
        return max(os.path.getsize(db_file), DEFAULT_MMAP_SIZE)
    except OSError:
        return DEFAULT_MMAP_SIZE


_mmap_cap_warned = False


def warn_if_mmap_capped(requested: int, granted: int) -> None:
    """Avertit une seule fois si SQLite mappe moins que le fichier entier."""
    global _mmap_cap_warned
    if granted < requested and not _mmap_cap_warned:
        _mmap_cap_warned = True
        logger.warning(
            "mmap_size plafonné par SQLite : %d Mo mappés sur %d Mo de base "
            "(limite SQLITE_MAX_MMAP_SIZE de la libsqlite3 ; voir "
            "build_sqlite_mmap.sh)",
            granted // 2**20,
            requested // 2**20,
        )


# Durée maximale d'une requête SQL, exécution et lecture des lignes comprises,
# en secondes (0 : sans limite). Au-delà, SQLite l'interrompt : le thread est
# libéré et l'endpoint répond 503 (voir is_query_timeout). Les réponses
# complètes ne doivent pas être coupées : les plus lourdes mesurées
# (format=geojson&geometry=contour, sur un montage sshfs de dev) sont
# /groupement_collectivites_territoriales (727 Mo : 37 s à froid, 7 s à chaud)
# et /communes (353 Mo : 23 s à froid, 3,3 s à chaud) ; 10 s les coupait.
SQLITE_QUERY_TIMEOUT = float(os.getenv("SQLITE_QUERY_TIMEOUT", "60"))
# Le gestionnaire de progression est appelé toutes les N instructions de la
# machine virtuelle SQLite. Coût mesuré négligeable à 100 (liste des 35 000
# communes : 159 ms contre 153 ms sans). Limite : il n'est appelé qu'entre deux
# instructions ; une requête de peu de lignes très coûteuses (contours des 18
# régions : ~100 instructions, chacune analysant des Mo de GeoJSON) peut finir
# avant le premier appel. Son coût reste borné par la taille de la table
# (< 1 s) ; les requêtes qui peuvent s'emballer (grandes listes, recherche par
# nom, cache froid) passent par beaucoup d'instructions et sont interrompues.
PROGRESS_HANDLER_INSTRUCTIONS = 100


class QueryDeadline:
    """Échéance de la requête en cours sur une connexion (time.monotonic)."""

    __slots__ = ("at",)

    def __init__(self) -> None:
        self.at: Optional[float] = None


def install_query_timeout(dbapi_connection, connection_record) -> None:
    """
    Gestionnaire de progression SQLite : interrompt la requête en cours (erreur
    « interrupted ») une fois son échéance passée. L'échéance est fixée avant
    chaque requête par start_query_timer.
    """
    if SQLITE_QUERY_TIMEOUT <= 0:
        return
    deadline = QueryDeadline()
    connection_record.info["query_deadline"] = deadline

    def interrupt_if_late() -> int:
        return int(deadline.at is not None and time.monotonic() > deadline.at)

    dbapi_connection.set_progress_handler(
        interrupt_if_late, PROGRESS_HANDLER_INSTRUCTIONS
    )


def is_query_timeout(exc: BaseException) -> bool:
    """True si exc (ou l'erreur SQLite qu'elle enveloppe) est une requête
    interrompue par install_query_timeout."""
    while exc is not None:
        if isinstance(exc, sqlite3.OperationalError) and str(exc) == "interrupted":
            return True
        exc = getattr(exc, "orig", None) or exc.__cause__
    return False


@event.listens_for(engine, "connect")
def configure_sqlite(dbapi_connection, connection_record):
    try:
        dbapi_connection.enable_load_extension(True)
        dbapi_connection.load_extension(SPATIALITE_EXTENSION)
        dbapi_connection.enable_load_extension(False)
    except (sqlite3.OperationalError, AttributeError) as e:
        raise RuntimeError(
            f"SpatiaLite introuvable ({SPATIALITE_EXTENSION}) : installer "
            "libsqlite3-mod-spatialite ou définir SPATIALITE_EXTENSION"
        ) from e

    cursor = dbapi_connection.cursor()

    # Optimize query execution
    cursor.execute("PRAGMA query_only = ON")

    # Keep frequently accessed pages in memory
    cursor.execute("PRAGMA cache_size = -64000")

    # Memory-mapped I/O sur tout le fichier : les connexions lisent les pages
    # directement dans le cache du système (partagé), sans copie dans le cache
    # propre à chaque connexion. SQLite plafonne la valeur à sa limite de
    # compilation, SQLITE_MAX_MMAP_SIZE : 2 Go pour la libsqlite3 de Debian
    # (seul le début du fichier est alors mappé), 1 Tio pour celle recompilée
    # dans les images Docker (build_sqlite_mmap.sh) : base entière.
    requested = mmap_size_for(DB_FILE)
    cursor.execute(f"PRAGMA mmap_size = {requested}")
    warn_if_mmap_capped(requested, cursor.execute("PRAGMA mmap_size").fetchone()[0])

    cursor.close()

    install_query_timeout(dbapi_connection, connection_record)


@event.listens_for(engine, "before_cursor_execute")
def start_query_timer(conn, cursor, statement, parameters, context, executemany):
    """Fixe l'échéance de la requête qui démarre (voir install_query_timeout)."""
    deadline = conn.connection.info.get("query_deadline")
    if deadline is not None:
        deadline.at = time.monotonic() + SQLITE_QUERY_TIMEOUT


SessionLocal = sessionmaker(
    autocommit=False,
    autoflush=False,
    bind=engine,
)

Base = declarative_base()


def get_db():
    """Dependency to get database session"""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
