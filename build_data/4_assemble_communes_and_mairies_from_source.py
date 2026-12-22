#!/usr/bin/env python3
"""
Script to assemble AdminExpress sources with the communes of the COM missing from
AdminExpress (sources/communes-com-without-admin-express.geojson, step 2) and to
build the mairies layer

The outputs (data/communes.geojson.gz, mairies.geojson.gz,
arrondissements.geojson.gz) are written straight to gzip by write_geojson_gz:
no uncompressed file (1.3 GB for the communes) is written to disk.
"""

import gzip
import json
import os
import sys
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import shapely

# Paths
DATA_DIR = "data"
SOURCE_DIR = "sources"
GPKG_NAME = "admin_express.gpkg"

# Built by step 2; null geometry for the TAAF, Wallis-et-Futuna and Clipperton.
COMMUNES_NOT_IN_ADMIN_EXPRESS = "communes-com-without-admin-express.geojson"

INFOS_FOR_REGIONS_DEPTS_COM = "assets/collectivites-outremer.csv"

# gzip level of the files written: level 6 gives the same size as 9 (default
# of gzip.open) in less time, as in steps 5 and 6.
GZIP_LEVEL = 6

# Features encoded at a time by write_geojson_gz: bounds the memory taken by
# the GeoJSON text of the geometries (1.3 GB for all the communes).
GEOJSON_CHUNK_SIZE = 1000

# Communes « mortes pour la France » (Meuse) : pas de chef-lieu dans ADMIN
# EXPRESS, leur point de mairie est un point intérieur de leur contour.
COMMUNES_MORTES = [
    "55039",  # Beaumont-en-Verdunois
    "55050",  # Bezonvaux
    "55139",  # Cumières-le-Mort-Homme
    "55189",  # Fleury-devant-Douaumont
    "55239",  # Haumont-près-Samogneux
    "55307",  # Louvemont-Côte-du-Poivre
]


CHEF_LIEUX = {
    "chef_lieu_de_collectivite_territoriale": """
SELECT
    replace(nom_officiel, 'Collectivité de ', '') AS nom,
    'mairie' AS type,
    code_insee_de_la_commune_siege AS code_insee,
    geometrie
FROM chef_lieu_de_collectivite_territoriale
WHERE code_insee_de_la_collectivite_territoriale IN (977,978)
""",
    "chef_lieu_d_arrondissement_municipal": """
SELECT
    nom_officiel AS nom,
    'mairie' AS type,
    code_insee_de_l_arrondissement_municipal AS code_insee,
    geometrie
FROM chef_lieu_d_arrondissement_municipal
ORDER BY code_insee_de_l_arrondissement_municipal
""",
    "chef_lieu_de_commune": """
SELECT
    nom_officiel AS nom,
    'mairie' AS type,
    code_insee_de_la_commune AS code_insee,
    geometrie
FROM chef_lieu_de_commune
""",
}


def add_arm_reg_columns(code):
    dep = code[0:2]
    dept_to_reg_arm = {"13": "93", "75": "11", "69": "84"}
    return dept_to_reg_arm[dep]


def write_geojson_gz(gdf, output_path):
    """Write gdf as a gzipped GeoJSON FeatureCollection, feature by feature,
    without an uncompressed file. Null geometries and null values are written
    as null."""
    if gdf.crs is not None and gdf.crs.to_epsg() != 4326:
        gdf = gdf.to_crs(4326)
    properties = gdf.drop(columns=gdf.geometry.name).astype(object)
    properties = properties.where(properties.notna(), None)
    geometries = gdf.geometry.values
    with gzip.open(
        output_path, "wt", encoding="utf-8", compresslevel=GZIP_LEVEL
    ) as output:
        output.write('{"type": "FeatureCollection", "features": [\n')
        for start in range(0, len(gdf), GEOJSON_CHUNK_SIZE):
            end = start + GEOJSON_CHUNK_SIZE
            records = properties.iloc[start:end].to_dict(orient="records")
            encoded = shapely.to_geojson(geometries[start:end])
            for position, (record, geometry) in enumerate(zip(records, encoded)):
                if start or position:
                    output.write(",\n")
                output.write(
                    '{"type": "Feature", "properties": '
                    + json.dumps(record, ensure_ascii=False)
                    + ', "geometry": '
                    + (geometry if geometry is not None else "null")
                    + "}"
                )
        output.write("\n]}\n")


def fix_arrondissements_columns():
    arm_path = os.path.join(DATA_DIR, "arrondissements-columns-to-change.geojson.gz")
    gdf_arm = gpd.read_file("/vsigzip/" + arm_path)
    # gdf_arm.loc[:, ["statut", "superficie_cadastrale"]] = np.nan
    gdf_arm["code_insee_du_departement"] = gdf_arm["code_insee"].str.slice(0, 2)
    gdf_arm["zone"] = "metro"
    gdf_arm["code_insee_de_la_region"] = gdf_arm["code_insee_du_departement"].apply(
        add_arm_reg_columns
    )
    gdf_arm = gdf_arm[
        [
            "nom_officiel",
            "nom_officiel_en_majuscules",
            "numero_de_l_arrondissement_municipal",
            "code_insee",
            "code_insee_de_la_commune_de_rattach",
            "code_postal",
            "population",
            "geometry",
            "code_insee_du_departement",
            "zone",
            "code_insee_de_la_region",
        ]
    ]
    write_geojson_gz(gdf_arm, os.path.join(DATA_DIR, "arrondissements.geojson.gz"))
    return True


def merge_communes():
    infos_for_regions_depts_com = pd.read_csv(
        INFOS_FOR_REGIONS_DEPTS_COM, dtype="string"
    ).map(lambda x: np.nan if x is pd.NaT else x)
    print(f"\n{'=' * 60}")
    print("Load and reformat columns for Admin Express communes")
    print(f"{'=' * 60}")
    communes_admin_express = os.path.join(DATA_DIR, "communes-admin-express.geojson.gz")
    communes_not_from_admin_express = os.path.join(
        SOURCE_DIR, COMMUNES_NOT_IN_ADMIN_EXPRESS
    )
    collectivites_territoriales_admin_express = os.path.join(
        DATA_DIR, "collectivite_territoriale.geojson.gz"
    )
    gdf_communes_admin_express = gpd.read_file("/vsigzip/" + communes_admin_express)
    gdf_communes_admin_express.loc[
        gdf_communes_admin_express["code_insee_du_departement"] == "NR",
        "code_insee_du_departement",
    ] = "975"
    gdf_communes_admin_express.loc[
        gdf_communes_admin_express["code_insee_de_la_region"] == "NR",
        "code_insee_de_la_region",
    ] = "975"
    gdf_communes_admin_express = gdf_communes_admin_express[
        [
            "code_insee",
            "nom_officiel",
            "nom_officiel_en_majuscules",
            "statut",
            "code_insee_du_departement",
            "code_insee_de_la_region",
            "population",
            "superficie_cadastrale",
            "geometry",
        ]
    ]

    print(f"\n{'=' * 60}")
    print(
        "Load and reformat columns for communes from collectivités\nterritoriales in Admin Express"
    )
    print(f"{'=' * 60}")
    gdf_collectivites_territoriales_admin_express = gpd.read_file(
        "/vsigzip/" + collectivites_territoriales_admin_express
    )
    gdf_collectivites_territoriales_admin_express_977_978 = (
        gdf_collectivites_territoriales_admin_express[
            gdf_collectivites_territoriales_admin_express["code_insee"].isin(
                ["977", "978"]
            )
        ]
    )
    gdf_collectivites_territoriales_admin_express_977_978.loc[
        :,
        [
            "code_insee_du_departement",
            "code_insee_de_la_region",
            "statut",
            "population",
            "superficie_cadastrale",
        ],
    ] = np.nan
    gdf_collectivites_territoriales_admin_express_977_978.loc[
        gdf_collectivites_territoriales_admin_express_977_978["code_insee"] == "977",
        "code_insee",
    ] = "97701"
    gdf_collectivites_territoriales_admin_express_977_978.loc[
        gdf_collectivites_territoriales_admin_express_977_978["code_insee"] == "978",
        "code_insee",
    ] = "97801"
    gdf_collectivites_territoriales_admin_express_977_978 = pd.merge(
        gdf_collectivites_territoriales_admin_express_977_978,
        infos_for_regions_depts_com,
        left_on="code_insee",
        right_on="code_commune",
    )
    gdf_collectivites_territoriales_admin_express_977_978[
        "code_insee_du_departement"
    ] = gdf_collectivites_territoriales_admin_express_977_978["code_collectivite"]
    gdf_collectivites_territoriales_admin_express_977_978["code_insee_de_la_region"] = (
        gdf_collectivites_territoriales_admin_express_977_978["code_collectivite"]
    )
    gdf_collectivites_territoriales_admin_express_977_978 = (
        gdf_collectivites_territoriales_admin_express_977_978.rename(
            columns={"population_y": "population"}
        )
    )
    gdf_collectivites_territoriales_admin_express_977_978["nom_officiel"] = (
        gdf_collectivites_territoriales_admin_express_977_978[
            "nom_officiel"
        ].str.replace("Collectivité de ", "")
    )
    gdf_collectivites_territoriales_admin_express_977_978[
        "nom_officiel_en_majuscules"
    ] = gdf_collectivites_territoriales_admin_express_977_978[
        "nom_officiel_en_majuscules"
    ].str.replace("COLLECTIVITE DE ", "")
    gdf_collectivites_territoriales_admin_express_977_978 = (
        gdf_collectivites_territoriales_admin_express_977_978[
            [
                "code_insee",
                "nom_officiel",
                "nom_officiel_en_majuscules",
                "statut",
                "code_insee_du_departement",
                "code_insee_de_la_region",
                "population",
                "superficie_cadastrale",
                "geometry",
            ]
        ]
    )

    print(f"\n{'=' * 60}")
    print("Load and reformat columns for communes COM not in\nAdmin Express")
    print(f"{'=' * 60}")
    gdf_communes_not_from_admin_express = gpd.read_file(communes_not_from_admin_express)
    gdf_communes_not_from_admin_express = gdf_communes_not_from_admin_express.rename(
        columns={"nom": "nom_officiel"}
    )
    gdf_communes_not_from_admin_express = pd.merge(
        gdf_communes_not_from_admin_express,
        infos_for_regions_depts_com,
        left_on="code_insee",
        right_on="code_commune",
    )
    gdf_communes_not_from_admin_express.loc[
        :,
        [
            "nom_officiel_en_majuscules",
            "statut",
            "code_insee_du_departement",
            "code_insee_de_la_region",
            "superficie_cadastrale",
        ],
    ] = np.nan
    gdf_communes_not_from_admin_express["code_insee_du_departement"] = (
        gdf_communes_not_from_admin_express["code_collectivite"]
    )
    gdf_communes_not_from_admin_express["code_insee_de_la_region"] = (
        gdf_communes_not_from_admin_express["code_collectivite"]
    )
    gdf_communes_not_from_admin_express["nom_officiel_en_majuscules"] = (
        gdf_communes_not_from_admin_express["nom_officiel"]
        .str.normalize("NFKD")
        .str.encode("ascii", errors="ignore")
        .str.decode("utf-8")
        .str.upper()
    )
    gdf_communes_not_from_admin_express = gdf_communes_not_from_admin_express[
        [
            "code_insee",
            "nom_officiel",
            "nom_officiel_en_majuscules",
            "statut",
            "code_insee_du_departement",
            "code_insee_de_la_region",
            "population",
            "superficie_cadastrale",
            "geometry",
        ]
    ]

    print(f"\n{'=' * 60}")
    print("Concat all communes sources and write to a compressed\ngeojson file")
    print(f"{'=' * 60}")
    gdf = pd.concat(
        [
            gdf_communes_admin_express,
            gdf_communes_not_from_admin_express,
            gdf_collectivites_territoriales_admin_express_977_978,
        ]
    )
    gdf["zone"] = np.nan
    gdf["zone"] = gdf["zone"].astype("string")
    gdf.loc[gdf["code_insee_du_departement"].str.len() == 2, "zone"] = "metro"
    gdf.loc[
        gdf["code_insee_du_departement"].isin(["971", "972", "973", "974", "976"]),
        "zone",
    ] = "drom"
    gdf.loc[gdf["zone"].isna(), "zone"] = "com"
    gdf.population = gdf.population.astype("string").replace("<NA>", "")
    write_geojson_gz(gdf, os.path.join(DATA_DIR, "communes.geojson.gz"))
    return True


def read_communes_mortes(gpkg):
    """Points of the communes « mortes pour la France »: a point inside their
    ADMIN EXPRESS polygon (representative_point, as for the COM)."""
    codes = ", ".join(f"'{code}'" for code in COMMUNES_MORTES)
    gdf = gpd.read_file(
        f"{gpkg}",
        sql=f"""SELECT nom_officiel AS nom, 'centre' AS type, code_insee, geometrie
        FROM commune WHERE code_insee IN ({codes})""",
        engine="pyogrio",
    )
    missing = set(COMMUNES_MORTES) - set(gdf["code_insee"])
    if missing:
        raise ValueError(f"Communes mortes pour la France missing: {sorted(missing)}")
    gdf.geometry = gdf.geometry.representative_point()
    return gdf


def process_mairies():
    gpkg = Path(SOURCE_DIR) / GPKG_NAME
    features = []

    concatenated = pd.concat(
        [
            gpd.read_file(f"{gpkg}", sql=sql, engine="pyogrio")
            for sql in CHEF_LIEUX.values()
        ]
    )
    # Communes of the COM: a point inside their polygon; null point for those
    # without geometry (TAAF, Wallis-et-Futuna, Clipperton).
    gdf_com = gpd.read_file(
        f"{SOURCE_DIR}/{COMMUNES_NOT_IN_ADMIN_EXPRESS}",
        columns=["nom", "code_insee"],
        engine="pyogrio",
    )
    gdf_com.insert(1, "type", "centre")
    gdf_com.geometry = gdf_com.geometry.representative_point()

    gdf_mortes_pour_la_france = read_communes_mortes(gpkg)

    result = {
        "type": "FeatureCollection",
        "features": [],
    }

    for f in features:
        result["features"].append(
            {
                "type": "Feature",
                "properties": {
                    "commune": f["properties"]["code_insee"],
                    "nom": f["properties"]["nom"],
                    "type": f["properties"]["type"],
                },
                "geometry": f["geometry"],
            }
        )
    all_mairies = (
        pd.concat([concatenated, gdf_com, gdf_mortes_pour_la_france])
        .rename(columns={"code_insee": "commune"})
        .sort_values(by=["commune"])
    )
    expected = len(concatenated) + len(gdf_com) + len(COMMUNES_MORTES)
    if len(all_mairies) != expected:
        raise ValueError(f"{len(all_mairies)} mairies instead of {expected}")
    write_geojson_gz(all_mairies, os.path.join(DATA_DIR, "mairies.geojson.gz"))
    return True
    # print(all_mairies)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(
        description="Merge communes sources and create mairies layer",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  %(prog)s                                    # Merge communes sources and create mairies assembled data
        """,
    )

    args = parser.parse_args()

    try:
        success_communes = merge_communes()
        success_mairies = process_mairies()
        success_arm = fix_arrondissements_columns()
        sys.exit(0 if (success_communes and success_mairies and success_arm) else 1)

    except KeyboardInterrupt:
        print("\n\n⚠️  Interrupted by user")
        sys.exit(1)
    except Exception as e:
        print(f"\n❌ Fatal error: {e}")
        import traceback

        traceback.print_exc()
        sys.exit(1)
