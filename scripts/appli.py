"""Point d'entrée de l'application Web (ajoute src/ au chemin puis délègue à ao_app.cli).

    python scripts/appli.py serveur                      # http://127.0.0.1:8000/
    python scripts/appli.py utilisateur creer <email>    # premier compte (mot de passe saisi au terminal)
    python scripts/appli.py migrer | campagne | rapport <id> | utilisateur lister
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
for _flux in (sys.stdout, sys.stderr):   # consoles Windows en cp1252
    if hasattr(_flux, "reconfigure"):
        _flux.reconfigure(errors="replace")

from ao_app.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
