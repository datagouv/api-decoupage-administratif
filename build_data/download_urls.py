# URLs des sources et nom de leur copie dans raw/ (voir raw_sources.py).
# 2026 link
COG_URL = (
    "https://www.data.gouv.fr/api/1/datasets/r/c5800591-813b-4ce2-9a3f-739a9c5d9558"
)
MOUVEMENTS_URL = (
    "https://www.data.gouv.fr/api/1/datasets/r/1b96750d-08df-433b-a2d1-a8ea7545ece3"
)
# Correspondance code commune INSEE - SIREN : document « Tables de
# correspondance Code Siren - Code Insee - Années 2015 à 2026 » de BANATIC,
# listé sur https://www.banatic.interieur.gouv.fr/ressources/document
# (Banatic_SirenInsee 2015_2026.zip, un fichier Banatic_SirenInsee<année>.xlsx
# par année). Le lien est l'identifiant du document : chaque année, prendre
# celui du nouveau zip sur cette page et changer BANATIC_SIREN_YEAR.
BANATIC_SIREN_URL = "https://www.banatic.interieur.gouv.fr/consultation/api/lien/telecharger/0563cd01-bc04-4241-892e-28ad6e91c6e0"
BANATIC_SIREN_YEAR = "2026"
# EPCI à fiscalité propre (DGCL), page « Liste et composition des EPCI à
# fiscalité propre » :
# https://www.collectivites-locales.gouv.fr/etudes-et-statistiques/acces-aux-statistiques-par-thematique/perimetre-des-intercommunalites/liste-et-composition-des-epci-fiscalite-propre
# - epcicom<année>.xlsx : une ligne par commune membre (mêmes colonnes que
#   perimetre-epci-a-fp.csv de BANATIC sur data.gouv.fr, resté en 2025) ;
# - epcisanscom<année>.xlsx : une ligne par EPCI (liste des EPCI de l'API ; les
#   autres groupements viennent de l'export BANATIC, INTERCO_MEMBERS_URL).
# Les fichiers des années passées ne restent pas à la même adresse : chaque
# année, prendre les deux liens de cette page et changer DGCL_EPCI_YEAR (les
# onglets lus sont Epcicom<année> et Epcisanscom<année>).
DGCL_EPCI_YEAR = "2026"
BANATIC_INTERCO_URL = "https://www.collectivites-locales.gouv.fr/files/files/Etudes-et-statistiques/DESL/2026/EPCI/epcicom2026.xlsx"
DGCL_EPCI_LIST_URL = "https://www.collectivites-locales.gouv.fr/files/files/Etudes-et-statistiques/DESL/2026/EPCI/epcisanscom2026.xlsx"
LAPOSTE_URL = "https://data.laposte.fr/data-fair/api/v1/datasets/laposte-hexasmal/data-files/019HexaSmal.csv"
# Problème = export à date donc pas moyen par défaut d'être consistant...
INTERCO_MEMBERS_URL = "https://www.banatic.interieur.gouv.fr/consultation/api/export/pregenere/telecharger/France"

# Ressource « Liste et composition des AOM au 1/1/26 (tableur) » du jeu
# liste-et-composition-des-autorites-organisatrices-de-la-mobilite-aom : le
# lien par identifiant suit les nouvelles versions du fichier (base-rt-2026.ods
# a été remplacé par base-rt-2026-v2.ods le 2026-12-14, et son URL
# static.data.gouv.fr ne répond plus). À changer chaque année (nouvelle
# ressource pour le 1/1 suivant).
AOM_SOURCE_URL = (
    "https://www.data.gouv.fr/api/1/datasets/r/73d0cdbb-cd5e-48df-8159-386a93d1ceae"
)

# Code officiel géographique, « Millésime 2026 : Liste des départements au
# 01/01/2026 » (v_departement_2026.csv)
DEPARTEMENTS_URL = (
    "https://www.data.gouv.fr/api/1/datasets/r/e5f32177-5841-4a46-9c17-f8ff94bd38fc"
)

# Code officiel géographique, « Millésime 2026 : Liste des régions au
# 01/01/2026 » (v_region_2026.csv)
REGIONS_URL = (
    "https://www.data.gouv.fr/api/1/datasets/r/f7057d4e-0078-45de-95b7-2a0ce6594807"
)

ADMIN_EXPRESS_URL = "https://data.geopf.fr/telechargement/download/ADMIN-EXPRESS/ADMIN-EXPRESS_4-0__GPKG_WGS84G_FRA_2026-01-19/ADMIN-EXPRESS_4-0__GPKG_WGS84G_FRA_2026-01-19.7z"
OSM_COMMUNES_COM_COMMUNES_NOT_IN_ADMIN_EXPRESS_URL = "https://contours-administratifs.s3.rbx.io.cloud.ovh.net/2026/shp/osm-communes-com-without-admin-express.zip"

# Nœud OpenStreetMap (XML de l'API 0.6) des communes « mortes pour la France ».
OSM_NODE_URL = "https://www.openstreetmap.org/api/0.6/node/{osm_id}"

# Communes « mortes pour la France » : (code INSEE, nom, nœud OSM du mémorial).
COMMUNES_MORTES = [
    ("55039", "Beaumont-en-Verdunois", 4735299808),
    ("55050", "Bezonvaux", 1300835620),
    ("55139", "Cumières-le-Mort-Homme", 1708015706),
    ("55189", "Fleury-devant-Douaumont", 915457748),
    ("55239", "Haumont-près-Samogneux", 1300745684),
    ("55307", "Louvemont-Côte-du-Poivre", 1300745706),
]

# Sources, par nom : (URL, fichier dans raw/, ancien emplacement éventuel).
# Le fichier dans raw/ est l'original tel que téléchargé. L'ancien
# emplacement est celui où les versions précédentes du build gardaient ce
# fichier : quand il y est encore, raw_sources propose de le déplacer au
# lieu de le télécharger de nouveau.
SOURCES = {
    "cog_communes": (COG_URL, "cog_communes.csv", None),
    "cog_mouvements": (MOUVEMENTS_URL, "cog_mouvements.csv", None),
    "cog_departements": (DEPARTEMENTS_URL, "cog_departements.csv", None),
    "cog_regions": (REGIONS_URL, "cog_regions.csv", None),
    # Le zip BANATIC (toutes les années) ; son nom dans raw/ suit
    # BANATIC_SIREN_YEAR, pour qu'un changement d'année le télécharge de nouveau.
    "banatic_siren": (
        BANATIC_SIREN_URL,
        f"banatic_siren_insee_{BANATIC_SIREN_YEAR}.zip",
        None,
    ),
    # Noms dans raw/ selon DGCL_EPCI_YEAR : un changement d'année les
    # télécharge de nouveau.
    "banatic_perimetre_epci": (
        BANATIC_INTERCO_URL,
        f"dgcl_epcicom_{DGCL_EPCI_YEAR}.xlsx",
        None,
    ),
    "dgcl_epci_list": (
        DGCL_EPCI_LIST_URL,
        f"dgcl_epcisanscom_{DGCL_EPCI_YEAR}.xlsx",
        None,
    ),
    "banatic_membres": (
        INTERCO_MEMBERS_URL,
        "banatic_membres.xlsx",
        "data/intercos_membres.xlsx",
    ),
    "laposte_codes_postaux": (LAPOSTE_URL, "laposte_hexasmal.csv", None),
    "aom": (AOM_SOURCE_URL, "aom_base_rt.ods", "data/base-rt-aom.ods"),
    "admin_express": (
        ADMIN_EXPRESS_URL,
        ADMIN_EXPRESS_URL.split("/")[-1],
        "sources/" + ADMIN_EXPRESS_URL.split("/")[-1],
    ),
    "osm_communes_com": (
        OSM_COMMUNES_COM_COMMUNES_NOT_IN_ADMIN_EXPRESS_URL,
        OSM_COMMUNES_COM_COMMUNES_NOT_IN_ADMIN_EXPRESS_URL.split("/")[-1],
        "sources/" + OSM_COMMUNES_COM_COMMUNES_NOT_IN_ADMIN_EXPRESS_URL.split("/")[-1],
    ),
    **{
        f"osm_node_{osm_id}": (
            OSM_NODE_URL.format(osm_id=osm_id),
            f"osm_node_{osm_id}.xml",
            None,
        )
        for _, _, osm_id in COMMUNES_MORTES
    },
}
