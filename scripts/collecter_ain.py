"""Collecte publique Marchés publics de l'Ain — raccourci de ``python scripts/collecter.py ain …``.

Usage (depuis la racine du projet) :
    python scripts/collecter_ain.py                      # profil pilote, fiches des consultations retenues
    python scripts/collecter_ain.py --sans-profil        # tout le périmètre, sans filtre métier
    python scripts/collecter_ain.py --fiche toutes       # fiche pour toutes les consultations (~50 requêtes)
    python scripts/collecter_ain.py --sortie sorties/ain # dossier de sortie (défaut)

Lecture seule, aucun identifiant, aucun retrait de DCE. Sorties : <sortie>/<horodatage>_ain.json
(toutes les consultations) et <horodatage>_ain_retenues.json (celles qui correspondent au profil).
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from collecter import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main(["ain"] + sys.argv[1:]))
