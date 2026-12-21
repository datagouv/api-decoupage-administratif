#!/usr/bin/env python3
"""
Prépare les données de découpage administratif et assimilées.

Les fichiers originaux sont lus dans raw/ (raw_sources.raw_path), et
téléchargés dans raw/ seulement s'ils y manquent (voir 0_download_raw.py).

Sources :
- COG (communes, arrondissements, communes déléguées/associées, départements, régions)
- Banatic (SIREN, intercommunalités, membres)
- La Poste (codes postaux)
- AOM (Autorités Organisatrices de Mobilité, fichier ODS annuel data.gouv.fr)
- Mairies GeoJSON (contours administratifs)

Les fichiers Excel et ODS sont lus avec calamine (python-calamine, en Rust) :
openpyxl et odfpy mettaient une vingtaine de minutes à lire l'export des
membres BANATIC (une feuille de 1,5 Go de XML) et le fichier des AOM.
calamine retire les espaces au début et à la fin des textes.

Produit dans data/ :
- communes.csv, arrondissements.csv, communes-associees-ou-deleguees.csv
- departements.csv, regions.csv
- intercos.csv, interco_members.csv, interco_enriched.csv
- aom.csv, aom_commune.csv, base-rt-aom.ods
- mairies.geojson.gz, siren_insee_mapping.csv
"""

from __future__ import annotations

import json
import os
import re
import zipfile

import pandas as pd
from download_urls import BANATIC_SIREN_YEAR, DGCL_EPCI_YEAR
from raw_sources import raw_path

# Directories
DATA_DIR = "data"
ASSETS_DIR = "assets"
MISSING_CODES_FILE = os.path.join(ASSETS_DIR, "codes-postaux-missing.json")

# INTERCO files
INTERCO_FILE = os.path.join(DATA_DIR, "intercos.csv")
INTERCO_MEMBERS_FILE = os.path.join(DATA_DIR, "interco_members.csv")

# AOM files (URL à mettre à jour chaque année lors de la publication RT,
# AOM_SOURCE_URL dans download_urls.py ; l'original est raw/aom_base_rt.ods)
AOM_FILE = os.path.join(DATA_DIR, "aom.csv")
AOM_COMMUNE_FILE = os.path.join(DATA_DIR, "aom_commune.csv")


def read_banatic_siren(source, year: str) -> pd.DataFrame:
    """COM -> Siren from the BANATIC zip of « Correspondance code commune INSEE
    - SIREN » tables (one Banatic_SirenInsee<year>.xlsx per year)."""
    member = f"Banatic_SirenInsee{year}.xlsx"
    with zipfile.ZipFile(source) as archive:
        if member not in archive.namelist():
            raise RuntimeError(
                f"{member} is not in {source} "
                f"({', '.join(sorted(archive.namelist()))}). Check "
                "BANATIC_SIREN_URL and BANATIC_SIREN_YEAR in download_urls.py."
            )
        with archive.open(member) as handle:
            banatic_df = pd.read_excel(handle, dtype=str, engine="calamine")

    print(f"✓ {member}: {len(banatic_df)} rows")
    print(f"  Columns: {', '.join(banatic_df.columns)}")

    banatic_df.columns = banatic_df.columns.str.strip()
    missing = {"insee", "siren"} - set(banatic_df.columns)
    if missing:
        raise RuntimeError(f"{member}: missing columns {sorted(missing)}")

    banatic_df = banatic_df.rename(columns={"insee": "COM", "siren": "Siren"})
    banatic_df = banatic_df[["COM", "Siren"]].dropna()
    banatic_df["COM"] = banatic_df["COM"].str.strip()
    banatic_df["Siren"] = banatic_df["Siren"].str.strip()
    return banatic_df.drop_duplicates(subset=["COM"], keep="first")


def download_communes_siren():
    """Read the Banatic mapping between siren and cog commune (raw/)"""

    mapping_file = os.path.join(DATA_DIR, "siren_insee_mapping.csv")
    source = raw_path("banatic_siren")
    print(f"\n📥 Loading Banatic SIREN data ({BANATIC_SIREN_YEAR}) from {source}...")

    banatic_df = read_banatic_siren(source, BANATIC_SIREN_YEAR)
    print(f"✓ {len(banatic_df)} unique SIREN mappings")
    print(
        f" Saving SIREN mapping to {mapping_file}... (we will reuse it in other scripts)"
    )
    banatic_df.to_csv(mapping_file, index=False, encoding="utf-8")
    print("✓ Mapping saved")
    return banatic_df


def read_epci_communes(source, year: str) -> pd.DataFrame:
    """Siren (commune) -> siren_interco, nom_interco from the DGCL
    epcicom<year>.xlsx file (sheet Epcicom<year>, one row per commune)."""
    sheet = f"Epcicom{year}"
    with pd.ExcelFile(source, engine="calamine") as workbook:
        sheets = [str(name) for name in workbook.sheet_names]
        if sheet not in sheets:
            raise RuntimeError(
                f"Sheet {sheet} is not in {source} ({', '.join(sheets)}). Check "
                "BANATIC_INTERCO_URL and DGCL_EPCI_YEAR in download_urls.py."
            )
        interco_df = pd.read_excel(workbook, sheet_name=sheet, dtype=str)

    print(f"✓ {sheet}: {len(interco_df)} rows")
    print(f"  Columns: {', '.join(interco_df.columns)}")

    interco_df.columns = interco_df.columns.str.strip()
    required_cols = ["siren_membre", "siren", "raison_sociale"]
    missing = [col for col in required_cols if col not in interco_df.columns]
    if missing:
        raise RuntimeError(f"{sheet}: missing columns {missing}")

    interco_df = interco_df[required_cols].dropna(subset=["siren_membre"])
    interco_df = interco_df.rename(
        columns={
            "siren_membre": "Siren",  # SIREN de la commune (pour le matching)
            "siren": "siren_interco",  # SIREN de l'intercommunalité
            "raison_sociale": "nom_interco",  # Nom de l'intercommunalité
        }
    )
    for col in interco_df.columns:
        interco_df[col] = interco_df[col].str.strip()
    return interco_df.drop_duplicates(subset=["Siren"], keep="first")


def download_banatic_interco():
    """Read the communes of each EPCI à fiscalité propre (DGCL, raw/)"""
    source = raw_path("banatic_perimetre_epci")
    print(f"\n  Loading EPCI composition ({DGCL_EPCI_YEAR}) from {source}...")
    interco_df = read_epci_communes(source, DGCL_EPCI_YEAR)
    print(f"✓ {len(interco_df)} unique intercommunalité mappings")
    return interco_df


def download_codes_postaux():
    """Read and process postal codes from La Poste (raw/)"""
    print("\n📥 Loading postal codes from La Poste...")

    try:
        source = raw_path("laposte_codes_postaux")
    except Exception as e:
        print(f"❌ Error getting postal codes: {e}")
        return None

    try:
        # La Poste uses semicolon as separator. The file is latin-1, although
        # the server announces utf-8; the columns kept here are ASCII digits.
        df = pd.read_csv(source, sep=";", dtype=str, encoding="latin-1")
        print(f"✓ Loaded {len(df)} rows")

        # Rename columns to expected format
        column_mapping = {
            "Code_commune_INSEE": "codeCommune",
            "Nom_commune": "nomCommune",
            "Code_postal": "codePostal",
            "Libelle_d_acheminement": "libelleAcheminement",
        }

        # Try to find and rename columns
        for old_col in df.columns:
            for expected, new_col in column_mapping.items():
                if expected.lower() in old_col.lower():
                    df = df.rename(columns={old_col: new_col})
                    break

        # If columns still don't match, try by position
        if "codeCommune" not in df.columns and len(df.columns) >= 4:
            df.columns = [
                "codeCommune",
                "nomCommune",
                "codePostal",
                "libelleAcheminement",
            ] + list(df.columns[4:])

        # Keep only relevant columns
        required_columns = ["codeCommune", "codePostal"]
        df = df[required_columns].copy()

        # Remove rows with missing data
        df = df.dropna(subset=["codeCommune", "codePostal"])

        print(f"✓ Processed {len(df)} postal code entries")

        # Load and merge with missing postal codes
        if os.path.exists(MISSING_CODES_FILE):
            print("  Loading missing postal codes...")
            try:
                with open(MISSING_CODES_FILE, "r", encoding="utf-8") as f:
                    missing_codes = json.load(f)

                # Convert to DataFrame
                missing_df = pd.DataFrame(missing_codes)[["codeCommune", "codePostal"]]

                # Combine and deduplicate
                df = pd.concat([df, missing_df], ignore_index=True)
                df = df.drop_duplicates(subset=["codeCommune", "codePostal"])

                print(f"  ✓ Added {len(missing_df)} missing codes, total: {len(df)}")
            except Exception as e:
                print(f"  ⚠️  Warning: Could not load missing codes: {e}")

        # Group by commune to create list of postal codes
        print("  Grouping postal codes by commune...")
        commune_codes = (
            df.groupby("codeCommune")["codePostal"]
            .apply(lambda x: ",".join(sorted(set(x))))
            .reset_index()
        )
        commune_codes.columns = ["COM", "codes_postaux"]

        print(f"✓ {len(commune_codes)} communes with postal codes")
        return commune_codes

    except Exception as e:
        print(f"❌ Error processing postal codes: {e}")
        import traceback

        traceback.print_exc()
        return None


def download_and_filter_communes():
    """Read COG data (raw/), enrich with SIREN, filter and save to CSV"""

    print("=" * 60)
    print("DOWNLOADING AND ENRICHING COG DATA")
    print("=" * 60)

    # Create data directory if it doesn't exist
    os.makedirs(DATA_DIR, exist_ok=True)

    source = raw_path("cog_communes")
    print(f"\n📥 Loading COG data from {source}...")
    df = pd.read_csv(source, encoding="utf-8", dtype=str)

    print(f"✓ Total rows loaded: {len(df)}")
    print(f"  Columns: {', '.join(df.columns)}")

    banatic_df = download_communes_siren()

    if banatic_df is not None:
        print("\n  Step 1/2: Merging COG data with SIREN numbers...")
        df = df.merge(banatic_df, on="COM", how="left")
        print("✓ Merge complete")
        print(f"  {df['Siren'].notna().sum()} / {len(df)} entities have SIREN")
        print(f"  {df['Siren'].isna().sum()} entities without SIREN")
    else:
        print("\n  Skipping SIREN enrichment (Banatic data not available)")
        df["Siren"] = None

    interco_df = download_banatic_interco()

    if interco_df is not None and "Siren" in df.columns:
        print("\n🔗 Step 2/3: Merging with intercommunalité data...")
        df = df.merge(interco_df, on="Siren", how="left")
        print("✓ Merge complete")
        print(
            f"  {df['siren_interco'].notna().sum()} / {len(df)} entities have intercommunalité"
        )
        print(f"  {df['siren_interco'].isna().sum()} entities without intercommunalité")
    else:
        print(
            "\n  Skipping intercommunalité enrichment (intercommunalité data not available or no SIREN)"
        )
        df["siren_interco"] = None
        df["nom_interco"] = None

    codes_postaux_df = download_codes_postaux()

    if codes_postaux_df is not None:
        print("\n🔗 Step 3/3: Merging with postal codes...")
        df = df.merge(codes_postaux_df, on="COM", how="left")
        print("✓ Merge complete")

        codes_postaux_plm = (
            df[df["TYPECOM"] == "ARM"][["COMPARENT", "codes_postaux"]]
            .groupby("COMPARENT")
            .apply(lambda x: ",".join(sorted(set(x["codes_postaux"]))))
            .reset_index()
            .rename(columns={"COMPARENT": "COM", 0: "codes_postaux"})
        )
        df = df.merge(codes_postaux_plm, on="COM", how="left")
        df["codes_postaux"] = df["codes_postaux_y"].fillna(df["codes_postaux_x"])
        df = df.drop(["codes_postaux_x", "codes_postaux_y"], axis=1)
        print(
            f"  {df['codes_postaux'].notna().sum()} / {len(df)} entities have postal codes"
        )
        print(f"  {df['codes_postaux'].isna().sum()} entities without postal codes")
    else:
        print("\n⚠️  Skipping postal codes enrichment (postal codes data not available)")
        df["codes_postaux"] = None

    print("\n📊 Filtering and saving data...")
    communes_df = df[df["TYPECOM"] == "COM"].copy()

    coma_df = df[(df["TYPECOM"] == "COMA")].copy()
    comd_df = df[(df["TYPECOM"] == "COMD")].copy()

    coma_df = (
        coma_df[["COM", "LIBELLE", "COMPARENT"]]
        .rename(columns={"COM": "code", "LIBELLE": "nom"})
        .groupby("COMPARENT")
        .apply(lambda x: x.to_json(orient="records"))
        .reset_index()
        .rename(columns={0: "associees"})
    )
    comd_df = (
        comd_df[["COM", "LIBELLE", "COMPARENT"]]
        .rename(columns={"COM": "code", "LIBELLE": "nom"})
        .groupby("COMPARENT")
        .apply(lambda x: x.to_json(orient="records"))
        .reset_index()
        .rename(columns={0: "deleguees"})
    )

    communes_df = (
        communes_df.set_index("COM")
        .join(coma_df.set_index("COMPARENT"), rsuffix="_joined")
        .reset_index()
    )
    communes_df = (
        communes_df.set_index("COM")
        .join(comd_df.set_index("COMPARENT"), rsuffix="_joined")
        .reset_index()
    )

    communes_file = os.path.join(DATA_DIR, "communes.csv")
    print(f"\n  ✓ Communes (TYPECOM='COM'): {len(communes_df)}")
    if "Siren" in communes_df.columns:
        print(f"    - With SIREN: {communes_df['Siren'].notna().sum()}")
    if "siren_interco" in communes_df.columns:
        print(
            f"    - With intercommunalité: {communes_df['siren_interco'].notna().sum()}"
        )
    if "codes_postaux" in communes_df.columns:
        print(f"    - With postal codes: {communes_df['codes_postaux'].notna().sum()}")
    communes_df.to_csv(communes_file, index=False, encoding="utf-8")
    print(f"    - Saved to: {communes_file}")

    # Filter and save arrondissements (ARM)
    arm_df = df[df["TYPECOM"] == "ARM"].copy()
    arm_file = os.path.join(DATA_DIR, "arrondissements.csv")
    print(f"\n  ✓ Arrondissements municipaux (TYPECOM='ARM'): {len(arm_df)}")
    if "Siren" in arm_df.columns:
        print(f"    - With SIREN: {arm_df['Siren'].notna().sum()}")
    if "siren_interco" in arm_df.columns:
        print(f"    - With intercommunalité: {arm_df['siren_interco'].notna().sum()}")
    if "codes_postaux" in arm_df.columns:
        print(f"    - With postal codes: {arm_df['codes_postaux'].notna().sum()}")
    arm_df.to_csv(arm_file, index=False, encoding="utf-8")
    print(f"    - Saved to: {arm_file}")
    # Filter and save communes déléguées/associées (COMD/COMA)
    comda_df = df[(df["TYPECOM"] == "COMD") | (df["TYPECOM"] == "COMA")].copy()
    # Fix unfilled departement and reg info in original INSEE file
    comda_df = (
        comda_df.set_index("COMPARENT")
        .join(communes_df.set_index("COM"), rsuffix="_joined")
        .rename(columns={"COMPARENT": "COMPARENT_EMPTY"})
        .reset_index()[
            [
                "TYPECOM",
                "COM",
                "REG_joined",
                "DEP_joined",
                "CTCD_joined",
                "ARR_joined",
                "TNCC",
                "NCC",
                "NCCENR",
                "LIBELLE",
                "CAN_joined",
                "COMPARENT",
                "siren_interco_joined",
                "nom_interco_joined",
            ]
        ]
        .rename(
            columns={
                "REG_joined": "REG",
                "DEP_joined": "DEP",
                "siren_interco_joined": "siren_interco",
                "nom_interco_joined": "nom_interco",
                "ARR_joined": "ARR",
                "CAN_joined": "CAN",
                "CTCD_joined": "CTCD",
            }
        )
    )
    comda_file = os.path.join(DATA_DIR, "communes-associees-ou-deleguees.csv")
    print(
        f"\n  ✓ Communes déléguées/associées (TYPECOM='COMD'/'COMA'): {len(comda_df)}"
    )
    if "Siren" in comda_df.columns:
        print(f"    - With SIREN: {comda_df['Siren'].notna().sum()}")
    if "siren_interco" in comda_df.columns:
        print(f"    - With intercommunalité: {comda_df['siren_interco'].notna().sum()}")
    if "codes_postaux" in comda_df.columns:
        print(f"    - With postal codes: {comda_df['codes_postaux'].notna().sum()}")
    comda_df.to_csv(comda_file, index=False, encoding="utf-8")
    print(f"    - Saved to: {comda_file}")

    print("\n" + "=" * 60)
    print("✅ ALL DATA DOWNLOADED AND ENRICHED SUCCESSFULLY!")
    print("=" * 60)

    # Summary
    total = len(communes_df) + len(arm_df) + len(comda_df)
    print("\nSummary:")
    print(f"  Total entities: {total}")
    print(f"  - Communes (COM): {len(communes_df)}")
    print(f"  - Arrondissements (ARM): {len(arm_df)}")
    print(f"  - Communes déléguées/associées: {len(comda_df)}")
    if banatic_df is not None:
        print("\n  Enrichment:")
        print(f"  - Entities with SIREN: {df['Siren'].notna().sum()} / {len(df)}")
    if interco_df is not None:
        print(
            f"  - Entities with intercommunalité: {df['siren_interco'].notna().sum()} / {len(df)}"
        )
    if codes_postaux_df is not None:
        print(
            f"  - Entities with postal codes: {df['codes_postaux'].notna().sum()} / {len(df)}"
        )


def download_departements():
    """Read departements data from COG (raw/)"""

    print("\n" + "=" * 80)
    print("DOWNLOADING DEPARTEMENTS DATA FROM COG")
    print("=" * 80)

    OUTPUT_FILE = os.path.join(DATA_DIR, "departements.csv")

    print("\n📥 Loading departements from COG...")
    try:
        source = raw_path("cog_departements")
    except Exception as e:
        print(f"❌ Error getting file: {e}")
        return None

    print("\n🔧 Parsing departements data...")
    try:
        df = pd.read_csv(source, encoding="utf-8", dtype=str)
        print(f"✓ Loaded {len(df)} departements")
    except Exception as e:
        print(f"❌ Error parsing CSV: {e}")
        return None

    # Rename columns to lowercase
    df.columns = df.columns.str.lower()

    # Save to CSV
    print(f"\n💾 Saving to {OUTPUT_FILE}...")
    df.to_csv(OUTPUT_FILE, index=False, encoding="utf-8")
    print(f"✓ Saved {len(df)} departements")

    print("\n✅ DEPARTEMENTS DATA DOWNLOADED SUCCESSFULLY!")
    return df


def download_regions():
    """Read regions data from COG (raw/)"""

    print("\n" + "=" * 80)
    print("DOWNLOADING REGIONS DATA FROM COG")
    print("=" * 80)

    OUTPUT_FILE = os.path.join(DATA_DIR, "regions.csv")

    print("\n📥 Loading regions from COG...")
    try:
        source = raw_path("cog_regions")
    except Exception as e:
        print(f"❌ Error getting file: {e}")
        return None

    print("\n🔧 Parsing regions data...")
    try:
        df = pd.read_csv(source, encoding="utf-8", dtype=str)
        print(f"✓ Loaded {len(df)} regions")
    except Exception as e:
        print(f"❌ Error parsing CSV: {e}")
        return None

    # Rename columns to lowercase
    df.columns = df.columns.str.lower()

    # Save to CSV
    print(f"\n💾 Saving to {OUTPUT_FILE}...")
    df.to_csv(OUTPUT_FILE, index=False, encoding="utf-8")
    print(f"✓ Saved {len(df)} regions")

    print("\n✅ REGIONS DATA DOWNLOADED SUCCESSFULLY!")
    return df


# Natures juridiques des EPCI à fiscalité propre : liste DGCL (epcisanscom) ;
# les autres groupements viennent de l'export BANATIC.
EPCI_FP_NATURES = ("CA", "CC", "CU", "METRO", "MET69")

# Colonnes de intercos.csv : celles de liste-des-groupements-france-entiere
# (BANATIC), que l'export BANATIC répète sur chaque ligne de membre.
GROUPEMENT_COLUMNS = [
    "departement",
    "arrondissement_siege",
    "commune_siege",
    "nn_siren",
    "nom_du_groupement",
    "nature_juridique",
    "mode_de_financement",
    "date_de_creation",
    "date_d'effet",
    "population_totale",
    "civilite_president",
    "nom_president",
    "prenom_president",
    "nombre_de_membres",
    "nombre_de_competences_exercees",
]

# Colonnes de la liste DGCL ; les autres colonnes des EPCI viennent de
# l'export BANATIC (même SIREN). Population des EPCI : population municipale
# (pmun), comme leurs communes et l'API historique (populationMunicipale de
# @etalab/decoupage-administratif), pas la population totale (ptot) ; la
# colonne garde le nom population_totale de l'export BANATIC.
DGCL_EPCI_COLUMNS = {
    "siren_epci": "nn_siren",
    "nom_complet": "nom_du_groupement",
    "nj_epci{year}": "nature_juridique",
    "fisc_epci{year}": "mode_de_financement",
    "pmun_epci_{year}": "population_totale",
    "nb_com_{year}": "nombre_de_membres",
    "dep_epci": "dep_code",
}

# « 01 - Ain », « 012 - Bourg-en-Bresse », « 210100160 - Arbigny » dans
# l'export BANATIC ; liste-des-groupements n'avait que le nom.
CODE_PREFIX = r"^\S+ - "
PREFIXED_COLUMNS = ("departement", "arrondissement_siege", "commune_siege")


def read_epci_list(source, year: str) -> pd.DataFrame:
    """EPCI à fiscalité propre of the DGCL epcisanscom<year>.xlsx file
    (sheet Epcisanscom<year>), with the intercos.csv column names."""
    sheet = f"Epcisanscom{year}"
    with pd.ExcelFile(source, engine="calamine") as workbook:
        sheets = [str(name) for name in workbook.sheet_names]
        if sheet not in sheets:
            raise RuntimeError(
                f"Sheet {sheet} is not in {source} ({', '.join(sheets)}). Check "
                "DGCL_EPCI_LIST_URL and DGCL_EPCI_YEAR in download_urls.py."
            )
        df = pd.read_excel(workbook, sheet_name=sheet, dtype=str)

    print(f"✓ {sheet}: {len(df)} rows")
    df.columns = df.columns.str.strip()
    columns = {k.format(year=year): v for k, v in DGCL_EPCI_COLUMNS.items()}
    missing = [col for col in columns if col not in df.columns]
    if missing:
        raise RuntimeError(f"{sheet}: missing columns {missing}")

    df = df[list(columns)].rename(columns=columns)
    for col in df.columns:
        df[col] = df[col].str.strip()
    return df[df["nature_juridique"].isin(EPCI_FP_NATURES)]


def build_interco_list(
    epci_df: pd.DataFrame,
    members_df: pd.DataFrame,
    departement_names: dict[str, str] | None = None,
) -> pd.DataFrame:
    """intercos.csv: the EPCI à fiscalité propre of the DGCL list, and the other
    groupements of the BANATIC export (one row per groupement).

    departement_names (code -> COG name) names the département of an EPCI
    missing from the export."""
    groupements = members_df[GROUPEMENT_COLUMNS].drop_duplicates("nn_siren").copy()
    for col in GROUPEMENT_COLUMNS:
        groupements[col] = groupements[col].str.strip()
    groupements["dep_code"] = groupements["departement"].str.extract(
        r"^(\S+) - ", expand=False
    )
    for col in PREFIXED_COLUMNS:
        groupements[col] = groupements[col].str.replace(CODE_PREFIX, "", regex=True)

    others = groupements[~groupements["nature_juridique"].isin(EPCI_FP_NATURES)]

    # Columns the DGCL list doesn't have, from the export (same SIREN)
    from_export = [col for col in GROUPEMENT_COLUMNS if col not in epci_df.columns]
    epci = epci_df.merge(
        groupements.set_index("nn_siren")[from_export],
        left_on="nn_siren",
        right_index=True,
        how="left",
    )
    not_in_export = epci["departement"].isna().sum()
    if not_in_export:
        print(f"⚠️  {not_in_export} EPCI not in the BANATIC export: columns left empty")
        if departement_names:
            epci["departement"] = epci["departement"].fillna(
                epci["dep_code"].map(departement_names)
            )

    df = pd.concat([epci, others], ignore_index=True)
    df = df.sort_values(["dep_code", "nn_siren"], kind="stable")
    return df[GROUPEMENT_COLUMNS].reset_index(drop=True)


def download_interco_list(members_df: pd.DataFrame) -> pd.DataFrame:
    """intercos.csv from the DGCL EPCI list and the BANATIC export (raw/)"""

    print("\n" + "=" * 80)
    print("BUILDING INTERCOMMUNALITÉ LIST (DGCL EPCI + BANATIC GROUPEMENTS)")
    print("=" * 80)

    os.makedirs(DATA_DIR, exist_ok=True)
    source = raw_path("dgcl_epci_list")
    print(f"\n📥 Loading EPCI list ({DGCL_EPCI_YEAR}) from {source}...")
    epci_df = read_epci_list(source, DGCL_EPCI_YEAR)

    cog = pd.read_csv(raw_path("cog_departements"), dtype=str)
    df = build_interco_list(epci_df, members_df, dict(zip(cog["DEP"], cog["LIBELLE"])))
    counts = df["nature_juridique"].isin(EPCI_FP_NATURES).value_counts()
    print(
        f"✓ {len(df)} groupements: {counts.get(True, 0)} EPCI à fiscalité propre "
        f"(DGCL), {counts.get(False, 0)} others (BANATIC)"
    )

    print(f"\n💾 Saving to {INTERCO_FILE}...")
    df.to_csv(INTERCO_FILE, index=False, encoding="utf-8")
    print(f"✓ Saved {len(df)} intercommunalité")
    return df


def download_interco_members():
    """Read the intercommunalité members list from Banatic (Excel file in raw/)"""

    print("\n" + "=" * 80)
    print("LOADING INTERCOMMUNALITÉ MEMBERS FROM BANATIC")
    print("=" * 80)

    try:
        source = raw_path("banatic_membres")
    except Exception as e:
        print(f"❌ Error getting file: {e}")
        return None

    # About 80 s and 3.5 GB of memory with calamine: one sheet of 147,000 rows
    # and 182 columns, 1.5 GB of XML (openpyxl took about 15 minutes).
    print("\n🔧 Parsing Excel file...")
    try:
        df = pd.read_excel(source, dtype=str, engine="calamine")
        print(f"✓ Loaded {len(df)} membership records")

        # Rename columns to lowercase and clean
        df.columns = (
            df.columns.str.strip()
            .str.lower()
            .str.replace(" ", "_")
            .str.replace("°", "n")
            .str.normalize("NFKD")
            .str.encode("ascii", errors="ignore")
            .str.decode("utf-8")
        )

        # Save to CSV (read by 7_load_into_spatialite.py)
        print(f"  Saving CSV version to {INTERCO_MEMBERS_FILE}...")
        df.to_csv(INTERCO_MEMBERS_FILE, index=False, encoding="utf-8")

        return df
    except Exception as e:
        print(f"⚠️  Error reading Excel file: {e}")
        return None


# Catégories de « Catégorie des membres du groupement » (export BANATIC).
MEMBER_CATEGORIES = ("commune", "groupement", "personne morale")


def prepare_members(members_df: pd.DataFrame) -> pd.DataFrame:
    """Member rows of the BANATIC export, one per (groupement, member).

    - Rows with a blank siren_membre are dropped: the export lists the
      groupements a groupement belongs to (« Adhésion … » columns) beside its
      members, on the same rows; when it has more adhésions than members, the
      extra rows have no member.
    - A member listed twice in a groupement keeps one row, the « groupement »
      one when the categories differ (Métropole de Lyon in the SM du bassin
      versant de l'Azergues is both « groupement » and « personne morale »).
    - A category other than MEMBER_CATEGORIES stops the build.
    """
    df = members_df.copy()
    for col in ("nn_siren", "siren_membre", "categorie_des_membres_du_groupement"):
        df[col] = df[col].fillna("").astype(str).str.strip()

    blank = df["siren_membre"] == ""
    if blank.any():
        print(
            f"  {int(blank.sum())} rows without siren_membre (adhésions only) ignored"
        )
    df = df[~blank]

    categories = set(df["categorie_des_membres_du_groupement"])
    unknown = sorted(categories - set(MEMBER_CATEGORIES))
    if unknown:
        raise RuntimeError(
            f"Unknown « Catégorie des membres du groupement » {unknown} in the "
            f"BANATIC export (expected {list(MEMBER_CATEGORIES)}): check how "
            "resolve_communes_for_interco() must handle them."
        )

    priority = df["categorie_des_membres_du_groupement"].map(
        {"groupement": 0, "personne morale": 1, "commune": 2}
    )
    keep = (
        df.assign(_priority=priority)
        .groupby(["nn_siren", "siren_membre"], sort=False)["_priority"]
        .idxmin()
    )
    duplicates = len(df) - len(keep)
    if duplicates:
        print(f"  {duplicates} duplicate (groupement, member) rows ignored")
    return df.loc[sorted(keep)]


def members_by_groupement(members: pd.DataFrame) -> dict[str, list[tuple[str, str]]]:
    """Groupement SIREN -> [(member SIREN, category)], in the export's order."""
    result: dict[str, list[tuple[str, str]]] = {}
    for groupement, member, category in zip(
        members["nn_siren"],
        members["siren_membre"],
        members["categorie_des_membres_du_groupement"],
    ):
        result.setdefault(groupement, []).append((member, category))
    return result


def resolve_communes_for_interco(
    interco_siren, members, interco_sirens, depth=0, max_depth=5, visited=None
):
    """SIREN of the communes of a groupement, through its member groupements.

    members: members_by_groupement(); interco_sirens: SIREN of intercos.csv.
    By « Catégorie des membres du groupement »:
    - commune: a commune;
    - groupement: its communes, recursively;
    - personne morale: its communes when it is in intercos.csv (Métropole de
      Lyon, Institution Adour), otherwise none (département, région, chambre,
      CCAS, ASA…).
    """
    if visited is None:
        visited = set()

    if depth > max_depth or interco_siren in visited:
        return set()

    visited.add(interco_siren)

    communes = set()
    for member_siren, category in members.get(interco_siren, []):
        if category == "commune":
            communes.add(member_siren)
        elif category == "groupement" or member_siren in interco_sirens:
            communes.update(
                resolve_communes_for_interco(
                    member_siren,
                    members,
                    interco_sirens,
                    depth + 1,
                    max_depth,
                    visited,
                )
            )

    return communes


def report_missing_siren_insee_mapping(missing_mapping, members_df, interco_df):
    """List the communes (members of category « commune ») that
    siren_insee_mapping.csv doesn't map to an INSEE code, in
    data/siren_insee_missing.csv, with the intercommunalités they are in.
    The file is written, with only its header, when there are none."""
    output_file = os.path.join(DATA_DIR, "siren_insee_missing.csv")
    columns = [
        "siren",
        "nom_membre",
        "categorie_membre",
        "nb_intercos",
        "intercos_siren",
        "intercos_nom",
    ]
    if not missing_mapping:
        print("\n✓ Every commune member has an INSEE code")
        pd.DataFrame(columns=columns).to_csv(output_file, index=False)
        return

    members = members_df.drop_duplicates("siren_membre").set_index("siren_membre")
    interco_names = dict(zip(interco_df["nn_siren"], interco_df["nom_du_groupement"]))
    rows = []
    for siren, intercos in sorted(missing_mapping.items()):
        intercos = sorted(set(intercos))
        member = members.loc[siren] if siren in members.index else None
        rows.append(
            {
                "siren": siren,
                "nom_membre": None if member is None else member["nom_membre"],
                "categorie_membre": None
                if member is None
                else member["categorie_des_membres_du_groupement"],
                "nb_intercos": len(intercos),
                "intercos_siren": json.dumps(intercos),
                "intercos_nom": json.dumps(
                    [interco_names.get(s) for s in intercos], ensure_ascii=False
                ),
            }
        )
    missing_df = pd.DataFrame(rows, columns=columns)
    missing_df.to_csv(output_file, index=False, encoding="utf-8")

    nb_intercos = len({s for intercos in missing_mapping.values() for s in intercos})
    print(
        f"\n⚠️  {len(missing_df)} communes have no INSEE code in "
        f"siren_insee_mapping.csv ({nb_intercos} intercommunalités affected)"
    )
    print(f"  Full list: {output_file}")
    for row in missing_df.itertuples():
        print(
            f"    {row.siren!r}  {row.nom_membre}  ({row.categorie_membre}, "
            f"in {row.nb_intercos} intercommunalités: {row.intercos_siren})"
        )


def report_groupements_without_communes(interco_df, members_index):
    """Print the groupements none of whose members, even through their member
    groupements, is a commune (members: départements, régions, chambres…).
    They have no communes_code, hence no geometry."""
    without = interco_df[interco_df["nb_communes"].astype(int) == 0]
    if without.empty:
        return
    print(
        f"\n  {len(without)} groupements without any commune among their members "
        "(no communes_code, no geometry):"
    )
    for row in without.itertuples():
        categories = sorted(
            {category for _, category in members_index.get(row.nn_siren, [])}
        )
        print(
            f"    {row.nn_siren}  {row.nom_du_groupement}  "
            f"({row.nature_juridique}; members: {', '.join(categories) or 'none'})"
        )


def enrich_interco_with_communes(interco_df, members_df):
    """Enrich intercommunalité data with list of member communes"""

    print("\n" + "=" * 80)
    print("RESOLVING COMMUNES FOR EACH INTERCOMMUNALITÉ")
    print("=" * 80)
    print("\nThis may take a few moments as we resolve recursive memberships...")

    # Load SIREN → INSEE mapping
    mapping_file = os.path.join(DATA_DIR, "siren_insee_mapping.csv")
    siren_to_insee = {}

    if os.path.exists(mapping_file):
        print(f"\n📥 Loading SIREN → INSEE mapping from {mapping_file}...")
        try:
            mapping_df = pd.read_csv(mapping_file, encoding="utf-8", dtype=str)
            # Create dictionary: SIREN → Code INSEE
            siren_to_insee = dict(zip(mapping_df["Siren"], mapping_df["COM"]))
            print(f"✓ Loaded {len(siren_to_insee)} SIREN → INSEE mappings")
        except Exception as e:
            print(f"⚠️  Could not load mapping: {e}")
            print("  communes_code will not be populated")
    else:
        print(f"⚠️  SIREN mapping file not found: {mapping_file}")
        print("  communes_code will not be populated")

    communes_file = os.path.join(DATA_DIR, "communes.csv")
    communes_df = pd.read_csv(communes_file, encoding="utf-8", dtype=str)
    insee_to_dep = dict(zip(communes_df["COM"], communes_df["DEP"]))
    insee_to_reg = dict(zip(communes_df["COM"], communes_df["REG"]))

    interco_siren_col = "nn_siren"

    members = prepare_members(members_df)
    members_index = members_by_groupement(members)
    interco_sirens = set(interco_df[interco_siren_col].astype(str).str.strip())

    # Add columns for members
    interco_df["membres_siren"] = None
    interco_df["communes_siren"] = None
    interco_df["communes_code"] = None
    interco_df["departements_code"] = None
    interco_df["regions_code"] = None
    interco_df["nb_membres"] = 0
    interco_df["nb_communes"] = 0

    total = len(interco_df)
    processed = 0
    # Member SIREN without INSEE code -> SIREN of the intercommunalités it is in
    missing_mapping: dict[str, list[str]] = {}

    for idx, row in interco_df.iterrows():
        interco_siren = row[interco_siren_col]

        # Direct members (communes, groupements, personnes morales)
        membres_list = [member for member, _ in members_index.get(interco_siren, [])]

        # Resolve all communes recursively
        communes = resolve_communes_for_interco(
            interco_siren, members_index, interco_sirens
        )
        communes_list = sorted(list(communes))

        # Convert SIREN to Code INSEE
        communes_code_list = []
        for siren in communes_list:
            code_insee = siren_to_insee.get(siren)
            if code_insee:
                communes_code_list.append(code_insee)
            else:
                missing_mapping.setdefault(siren, []).append(interco_siren)
        communes_code_list = sorted(communes_code_list)
        departements_code_list = sorted(
            list(
                set([insee_to_dep[commune_code] for commune_code in communes_code_list])
            )
        )
        regions_code_list = sorted(
            list(
                set([insee_to_reg[commune_code] for commune_code in communes_code_list])
            )
        )
        # Store as JSON strings
        interco_df.at[idx, "membres_siren"] = (
            json.dumps(membres_list) if membres_list else None
        )
        interco_df.at[idx, "communes_siren"] = (
            json.dumps(communes_list) if communes_list else None
        )
        interco_df.at[idx, "communes_code"] = (
            json.dumps(communes_code_list) if communes_code_list else None
        )
        interco_df.at[idx, "departements_code"] = (
            json.dumps(departements_code_list) if communes_code_list else None
        )
        interco_df.at[idx, "regions_code"] = (
            json.dumps(regions_code_list) if communes_code_list else None
        )
        interco_df.at[idx, "nb_membres"] = len(membres_list)
        interco_df.at[idx, "nb_communes"] = len(communes_list)

        processed += 1
        if processed % 100 == 0:
            print(f"  {processed}/{total} intercommunalités processed...", end="\r")

    print(f"\n✓ {total} intercommunalités processed")

    # Statistics
    print("\nStatistics:")
    print(f"  Total intercommunalités: {len(interco_df)}")
    print(
        f"  intercommunalités with communes SIREN: {len(interco_df[interco_df['nb_communes'] > 0])}"
    )
    interco_with_codes = len(interco_df[interco_df["communes_code"].notna()])
    print(f"  intercommunalités with communes INSEE codes: {interco_with_codes}")
    print(
        f"  Average communes per intercommunalité: {interco_df['nb_communes'].astype(int).mean():.1f}"
    )
    print(
        f"  Max communes in an intercommunalité: {interco_df['nb_communes'].astype(int).max()}"
    )

    if interco_with_codes < len(interco_df[interco_df["nb_communes"] > 0]):
        print(
            f"\n⚠️  {len(interco_df[interco_df['nb_communes'] > 0]) - interco_with_codes} intercommunalités have communes but no INSEE codes"
        )

    report_missing_siren_insee_mapping(missing_mapping, members, interco_df)
    report_groupements_without_communes(interco_df, members_index)

    # Save enriched data
    output_file = os.path.join(DATA_DIR, "interco_enriched.csv")
    print(f"\n💾 Saving enriched data to {output_file}...")
    interco_df.to_csv(output_file, index=False, encoding="utf-8")
    print("✓ Saved enriched intercommunalités data")

    return interco_df


def normalize_siren(value) -> str | None:
    """Normalise un SIREN (9 chiffres, sans décimales Excel)."""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    text = str(value).strip()
    if not text or text.lower() in {"nan", "none", "nat"}:
        return None
    if re.fullmatch(r"\d+\.0", text):
        text = text[:-2]
    digits = re.sub(r"\D", "", text)
    if not digits:
        return None
    if len(digits) > 9:
        return None
    return digits.zfill(9)


def _normalize_col_name(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def find_aom_sheet(sheet_names: list[str]) -> str:
    for name in sheet_names:
        if name.endswith("_AOM") or re.search(r"_\d{4}_AOM$", name):
            return name
    raise ValueError(f"Onglet AOM introuvable dans {sheet_names}")


def find_composition_sheet(sheet_names: list[str]) -> str:
    for name in sheet_names:
        if "composition_communale" in name.lower():
            return name
    raise ValueError(f"Onglet composition communale introuvable dans {sheet_names}")


def find_aom_siren_column(columns: list[str]) -> str:
    for col in columns:
        norm = _normalize_col_name(col)
        if norm in {"nsirenaom", "sirenaom"}:
            return col
        if "siren" in norm and "aom" in norm and "groupement" not in norm:
            return col
    raise ValueError(f"Colonne SIREN AOM introuvable dans {columns}")


def find_aom_nom_column(columns: list[str]) -> str:
    for col in columns:
        lower = col.lower()
        if "nom de l" in lower and "aom" in lower:
            if "president" in lower or "commune principale" in lower:
                continue
            return col
    raise ValueError(f"Colonne nom AOM introuvable dans {columns}")


def find_composition_aom_nom_column(columns: list[str]) -> str:
    for col in columns:
        lower = col.lower()
        if "nom de l" in lower and "aom" in lower:
            if "groupement" in lower or "membre" in lower:
                continue
            return col
    raise ValueError(f"Colonne nom AOM (composition) introuvable dans {columns}")


def find_commune_siren_column(columns: list[str]) -> str:
    for col in columns:
        norm = _normalize_col_name(col)
        if norm in {"sirenmembre", "sirencommune"}:
            return col
        if norm == "sirenmembre":
            return col
    for col in columns:
        norm = _normalize_col_name(col)
        if "siren" in norm and "membre" in norm:
            return col
    raise ValueError(f"Colonne SIREN membre introuvable dans {columns}")


def download_aom_source(force: bool = False) -> str:
    """Chemin du fichier ODS source dans raw/ (retéléchargé si force)."""
    source = raw_path("aom", refresh=force)
    size_mb = os.path.getsize(source) / (1024 * 1024)
    print(f"✓ Fichier AOM : {source} ({size_mb:.2f} MB)")
    return str(source)


def prepare_aom_tables(
    source_path: str | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Extrait les tables aom et aom_commune depuis le fichier ODS."""
    source_path = source_path or str(raw_path("aom"))
    if not os.path.exists(source_path):
        raise FileNotFoundError(f"Fichier source introuvable : {source_path}")

    print(f"\n📄 Lecture du fichier ODS : {source_path}")
    workbook = pd.ExcelFile(source_path, engine="calamine")
    sheet_names = [str(name) for name in workbook.sheet_names]
    aom_sheet = find_aom_sheet(sheet_names)
    composition_sheet = find_composition_sheet(sheet_names)
    print(f"  Onglet AOM : {aom_sheet}")
    print(f"  Onglet composition : {composition_sheet}")

    raw_aom = pd.read_excel(workbook, sheet_name=aom_sheet, dtype=str)
    raw_composition = pd.read_excel(workbook, sheet_name=composition_sheet, dtype=str)

    aom_siren_col = find_aom_siren_column(list(raw_aom.columns))
    aom_nom_col = find_aom_nom_column(list(raw_aom.columns))
    commune_siren_col = find_commune_siren_column(list(raw_composition.columns))
    composition_aom_col = find_aom_siren_column(list(raw_composition.columns))
    composition_nom_col = find_composition_aom_nom_column(list(raw_composition.columns))

    print(f"  Colonnes AOM : {aom_siren_col!r}, {aom_nom_col!r}")
    print(
        "  Colonnes composition : "
        f"{commune_siren_col!r}, {composition_aom_col!r}, {composition_nom_col!r}"
    )

    aom_from_sheet = pd.DataFrame(
        {
            "siren": raw_aom[aom_siren_col].map(normalize_siren),
            "nom": raw_aom[aom_nom_col].astype(str).str.strip(),
        }
    )
    aom_from_sheet = aom_from_sheet[aom_from_sheet["siren"].notna()]
    aom_from_sheet = aom_from_sheet[
        aom_from_sheet["nom"].notna() & (aom_from_sheet["nom"].str.lower() != "nan")
    ]
    before = len(aom_from_sheet)
    aom_from_sheet = aom_from_sheet.drop_duplicates(subset=["siren"], keep="first")
    if len(aom_from_sheet) < before:
        print(
            f"  ⚠️  {before - len(aom_from_sheet)} doublons SIREN AOM ignorés (onglet AOM)"
        )

    composition_for_names = raw_composition.assign(
        siren=raw_composition[composition_aom_col].map(normalize_siren),
        nom=raw_composition[composition_nom_col].astype(str).str.strip(),
    )
    composition_for_names = composition_for_names[
        composition_for_names["siren"].notna()
    ]
    composition_for_names = composition_for_names[
        composition_for_names["nom"].notna()
        & (composition_for_names["nom"].str.lower() != "nan")
    ]
    composition_names = (
        composition_for_names.groupby("siren")["nom"]
        .agg(lambda values: values.mode().iloc[0])
        .reset_index()
    )

    aom_df = aom_from_sheet.merge(
        composition_names,
        on="siren",
        how="left",
        suffixes=("_sheet", "_composition"),
    )
    aom_df["nom"] = aom_df["nom_composition"].fillna(aom_df["nom_sheet"])
    aom_df = aom_df[["siren", "nom"]]
    if len(composition_names):
        print(
            f"  ✓ {len(composition_names)} noms AOM canoniques "
            "issus de la composition communale"
        )

    composition_df = pd.DataFrame(
        {
            "siren_commune": raw_composition[commune_siren_col].map(normalize_siren),
            "siren_aom": raw_composition[composition_aom_col].map(normalize_siren),
        }
    )
    composition_df = composition_df[
        composition_df["siren_commune"].notna() & composition_df["siren_aom"].notna()
    ]
    before = len(composition_df)
    composition_df = composition_df.drop_duplicates(
        subset=["siren_commune", "siren_aom"]
    )
    if len(composition_df) < before:
        print(f"  ⚠️  {before - len(composition_df)} doublons commune/AOM ignorés")

    print(f"✓ {len(aom_df)} AOM")
    print(f"✓ {len(composition_df)} liaisons commune → AOM")
    return aom_df, composition_df


def save_aom_tables(
    aom_df: pd.DataFrame,
    composition_df: pd.DataFrame,
) -> tuple[str, str]:
    """Enregistre les CSV plats dans data/."""
    os.makedirs(DATA_DIR, exist_ok=True)
    aom_df.to_csv(AOM_FILE, index=False, encoding="utf-8")
    composition_df.to_csv(AOM_COMMUNE_FILE, index=False, encoding="utf-8")
    print(f"\n💾 {AOM_FILE} ({len(aom_df)} lignes)")
    print(f"💾 {AOM_COMMUNE_FILE} ({len(composition_df)} lignes)")
    return AOM_FILE, AOM_COMMUNE_FILE


def download_and_prepare_aom(
    force_download: bool = False,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Lit la source (raw/) et produit les fichiers plats AOM."""
    print("=" * 80)
    print("PRÉPARATION DES DONNÉES AOM")
    print("=" * 80)
    source_path = download_aom_source(force=force_download)
    aom_df, composition_df = prepare_aom_tables(source_path)
    save_aom_tables(aom_df, composition_df)
    return aom_df, composition_df


def prepare_decoupage_administratif_data(force_aom_download: bool = False):
    """Exécute l'ensemble des lectures (raw/) et préparations."""
    download_and_filter_communes()
    download_departements()
    download_regions()

    members_df = download_interco_members()
    interco_df = download_interco_list(members_df)
    enrich_interco_with_communes(interco_df, members_df)

    download_and_prepare_aom(force_download=force_aom_download)


if __name__ == "__main__":
    prepare_decoupage_administratif_data()

    print("\n" + "=" * 80)
    print("✅ ALL DATA PREPARED!")
    print("=" * 80)
    print("\nData prepared:")
    print(
        "  ✓ Communes, arrondissements, communes déléguées (SIREN, intercommunalités, codes postaux)"
    )
    print("  ✓ Départements et régions")
    print("  ✓ Intercommunalités (avec communes résolues)")
    print("  ✓ AOM (aom.csv, aom_commune.csv)")
    print("\nNext steps:")
    print("  1. python3 2_extract_geometry_archives.py")
    print("  2. python3 3_convert_admin_express_into_geojson.py")
    print("  3. python3 4_assemble_communes_and_mairies_from_source.py")
    print("  4. python3 5_simplify_geojson.py")
    print("  5. python3 6_assemble_by_admin_units.py")
    print("  6. python3 7_load_into_spatialite.py")
