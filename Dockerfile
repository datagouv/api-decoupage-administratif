# trixie : SpatiaLite 5.1 (KNN2, utilisé par /communes?lat=&lon=)
FROM python:3.13-slim-trixie

# Libs runtime pour shapely/pyproj, et SpatiaLite (ST_Within / KNN2 sur
# communes_geometries.geom ; voir build_data/7_load_into_spatialite.py
# --migrate-spatialite)
RUN apt-get update && apt-get install -y --no-install-recommends \
    libgeos-c1t64 \
    libproj25 \
    libsqlite3-mod-spatialite \
    curl \
    && rm -rf /var/lib/apt/lists/*

ENV DB_FILE=/app/data/apigeo.db
ENV PYTHONUNBUFFERED=1
ENV PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

COPY requirements-api.txt .
RUN pip install --no-cache-dir -r requirements-api.txt

COPY app ./app

RUN mkdir -p /app/data && \
    curl -fsSL -o /tmp/apigeo.db \
    "https://www.data.gouv.fr/api/1/datasets/r/287ffd4b-9b48-44fc-853e-a5160d9452a7" && \
    mv /tmp/apigeo.db /app/data/apigeo.db

EXPOSE 8000

ENTRYPOINT ["uvicorn"]

CMD ["app.main:app", "--host", "0.0.0.0", "--port", "8000"]
