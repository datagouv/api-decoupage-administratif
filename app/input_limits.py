"""Tailles maximales des paramètres d'entrée (SECURITY.md, point 7).

Au-delà : 422, avant toute requête SQL. Les limites sont larges : elles
écartent les valeurs absurdes sans gêner un usage réel ni les URL fautives
qui répondent 200 [] comme l'API historique (ex. code=44109?fields=…).
La taille totale de l'URL est limitée par nginx (4 Ko,
large_client_header_buffers).
"""

from typing import Annotated

from fastapi import Path

# Recherche par nom : le plus long nom de la base fait 199 caractères (un
# syndicat intercommunal), 45 pour une commune.
NOM_MAX_LENGTH = 500
# Codes (INSEE, département, région, SIREN, code postal…) : 2 à 9 caractères.
CODE_MAX_LENGTH = 50
# Nombre de valeurs de fields, type ou zone (21 champs connus au plus).
LIST_MAX_VALUES = 50

CodePath = Annotated[str, Path(max_length=CODE_MAX_LENGTH)]
