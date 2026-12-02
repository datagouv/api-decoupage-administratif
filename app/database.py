"""
Database connection and session management
"""

import os
from typing import Any

from sqlalchemy import create_engine, event
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker

from app.utils import getenv_bool

# Database file path
DB_FILE = os.getenv("DB_FILE", "data/apigeo.db")
DATABASE_URL = f"sqlite:///{DB_FILE}"

SQLALCHEMY_MONITOR_EACH = getenv_bool("SQLALCHEMY_MONITOR_EACH", False)

engine_args: dict[str, Any] = {
    "connect_args": {"check_same_thread": False},
    "pool_size": 10,
    "max_overflow": 20,
    "pool_timeout": 30,
    "pool_pre_ping": True,
}
engine_args["echo"] = SQLALCHEMY_MONITOR_EACH

engine = create_engine(DATABASE_URL, **engine_args)


@event.listens_for(engine, "connect")
def configure_sqlite(dbapi_connection, connection_record):
    cursor = dbapi_connection.cursor()

    # Optimize query execution
    cursor.execute("PRAGMA query_only = ON")

    # Keep frequently accessed pages in memory
    cursor.execute("PRAGMA cache_size = -64000")

    # Memory-mapped I/O (64 MB)
    cursor.execute("PRAGMA mmap_size = 67108864")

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
