"""
Database connection and session management
"""

import logging
import os
import sqlite3
from typing import Any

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

engine_args: dict[str, Any] = {
    "connect_args": {"check_same_thread": False},
    "pool_size": 10,
    "max_overflow": 20,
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
            "(limite SQLITE_MAX_MMAP_SIZE de la libsqlite3)",
            granted // 2**20,
            requested // 2**20,
        )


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
    # compilation (SQLITE_MAX_MMAP_SIZE, 2 Go pour la libsqlite3 de Debian) :
    # au-delà, seul le début du fichier est mappé.
    requested = mmap_size_for(DB_FILE)
    cursor.execute(f"PRAGMA mmap_size = {requested}")
    warn_if_mmap_capped(requested, cursor.execute("PRAGMA mmap_size").fetchone()[0])

    cursor.close()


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
