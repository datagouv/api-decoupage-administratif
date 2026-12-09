"""Fragments SQL construits avec des paramètres liés (SECURITY.md, point 6).

Une valeur venue de la requête n'est jamais collée dans le texte SQL : elle
passe par params (paramètre lié). Seuls des noms de colonnes et des
fragments écrits dans le code sont collés.
"""

from typing import Iterable

LIKE_WILDCARDS = ("%", "_", "\\")


def sql_in(column: str, values: Iterable[object], params: dict, prefix: str) -> str:
    """« AND column IN (:prefix_0, …) », chaque valeur en paramètre lié.

    column est un nom de colonne écrit dans le code, jamais une valeur de la
    requête. Liste vide : aucune ligne (« AND 0 »).
    """
    names = []
    for i, value in enumerate(values):
        params[f"{prefix}_{i}"] = value
        names.append(f":{prefix}_{i}")
    if not names:
        return " AND 0"
    return f" AND {column} IN ({', '.join(names)})"


def like_contains(value: str) -> str:
    """Motif LIKE « contient value » pour « LIKE :param ».

    value doit être sans joker : la normalisation de la recherche par nom
    retire déjà %, _ et \\. Plutôt qu'échapper (ESCAPE, jusqu'à +40 % sur la
    recherche par nom), cette fonction le vérifie : une valeur avec un joker
    est une erreur dans le code (ValueError), pas un motif silencieusement
    trop large.
    """
    if any(char in value for char in LIKE_WILDCARDS):
        raise ValueError(f"Joker LIKE dans une valeur normalisée : {value!r}")
    return f"%{value}%"


def code_postal_sql(params: dict, code_postal: str) -> str:
    """Communes dont la liste codes_postaux (« 75001,75002 ») contient
    exactement ce code postal. instr() compare le texte tel quel : pas de
    joker ; une valeur contenant une virgule ne correspond à rien."""
    code_postal = code_postal.strip()
    if "," in code_postal:
        return " AND 0"
    params["code_postal"] = f",{code_postal},"
    return " AND instr(',' || codes_postaux || ',', :code_postal) > 0"


def json_code_list_sql(params: dict, column: str, name: str, code: str) -> str:
    """Lignes dont la liste JSON column (« ["44","49"] ») contient exactement
    ce code. instr() compare le texte tel quel : pas de joker ; une valeur
    contenant un guillemet ou une virgule ne correspond à rien."""
    code = code.strip()
    if '"' in code or "," in code:
        return " AND 0"
    params[name] = f'"{code}"'
    return f" AND instr({column}, :{name}) > 0"
