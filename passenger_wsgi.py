"""Point d'entrée Passenger (o2switch) : expose l'application FastAPI (ASGI) à Passenger (WSGI) via ``a2wsgi``.

- callable attendu par Passenger : ``application`` ;
- l'adaptateur WSGI n'exécute pas le *lifespan* ASGI : les tâches de démarrage (rattachement des scans CLI, liens rectificatifs,
  avertissements) sont appelées explicitement ici, avec le rôle ``web`` — en ``AO_APP_LANCEUR=cron`` ce processus ne marque jamais une
  campagne du lanceur comme interrompue ;
- aucun scan ne tourne dans ce processus : ``POST /campagnes`` enregistre une campagne ``demandee`` que ``python scripts/appli.py lanceur``
  (cron) exécute ;
- configuration : ``.env`` à la racine du projet (``AO_APP_SECRET``, ``AO_CREDENTIALS_KEY``, ``AO_APP_LANCEUR=cron``,
  ``AO_APP_COOKIE_SECURE=1``) — jamais versionné.

Le lancement local ``python scripts/appli.py serveur`` (uvicorn, mode thread) reste inchangé et n'utilise pas ce fichier.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

RACINE = Path(__file__).resolve().parent
SRC = RACINE / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))
os.chdir(RACINE)                                    # chemins relatifs (.env, donnees/, sorties/, logs/) résolus depuis la racine

from a2wsgi import ASGIMiddleware                   # noqa: E402  (adaptation ASGI → WSGI, pure Python)

from ao_app.config import Config                    # noqa: E402
from ao_app.web.app import creer_app                # noqa: E402


def construire_application(config: Config | None = None):
    """Construit l'application WSGI (``config`` injectable pour les tests) et exécute les tâches de démarrage (rôle ``web``)."""
    app = creer_app(config or Config.charger())
    app.state.ctx.demarrage()
    return ASGIMiddleware(app)


application = construire_application()
