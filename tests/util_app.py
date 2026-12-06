"""Outils des tests de l'application : configuration temporaire, connecteurs simulés (aucun accès réseau)."""
from __future__ import annotations

import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

from ao_app.config import Config
from ao_app.services.connecteurs import Descripteur, Execution
from ao_collecte.connecteurs.ain import charger_profil_pilote
from ao_collecte.mpe.collecte import ResultatCollecte
from ao_collecte.mpe.modele import Consultation, Lot


def limite_dans(jours: int) -> str:
    """Date limite située à ``jours`` jours de la date d'exécution du test, au format ISO, offset local réel.

    Les échéances des jeux d'essai ne doivent **jamais** être écrites en dur : une date absolue finit par être
    dépassée et le suivi classe alors la consultation CLOTURE au lieu du statut attendu (trois tests cassés ainsi,
    constaté le 08/10/2026).

    L'heure se situe autour de midi (11h ou 13h si le décalage horaire change entre aujourd'hui et l'échéance) :
    jamais près de minuit, donc la date du jour reste la même après conversion de fuseau. ``jours_restants`` compare
    des dates de calendrier : un scénario doit garder une marge de quelques jours autour du seuil qu'il teste, pour
    absorber le cas limite d'un test démarré juste avant minuit et évalué juste après.
    """
    base = datetime.now().astimezone().replace(hour=12, minute=0, second=0, microsecond=0)
    return (base + timedelta(days=jours)).astimezone().isoformat()


JOURS_LOIN = 60                              # échéance « lointaine » par défaut
JOURS_PASSEE = -30                           # échéance dépassée (consultation clôturée)
LIMITE_LOIN = limite_dans(JOURS_LOIN)
LIMITE_PASSEE = limite_dans(JOURS_PASSEE)

# Horodatage du scan simulé : « maintenant », donc toujours APRÈS LIMITE_PASSEE et AVANT LIMITE_LOIN. Un horodatage
# figé ici suffirait à casser les scénarios : le suivi distingue « absente et déjà échue » (CLOTUREE) de « absente
# alors qu'elle courait encore » (DISPARUE) en comparant la date limite à la date du scan — deux horloges qui
# dérivent l'une de l'autre finissent par inverser ce verdict.
T1 = datetime.now().astimezone().isoformat(timespec="seconds")


def config_temporaire(racine: Path | None = None) -> Config:
    racine = racine or Path(tempfile.mkdtemp(prefix="ao_app_test_"))
    cfg = Config.charger(env={"AO_APP_SECRET": "secret-de-test-suffisamment-long"}, racine=racine)
    cfg.db = racine / "donnees" / "test.sqlite"
    cfg.central = racine / "donnees" / "central_test.sqlite"    # base centrale TEMPORAIRE (authentification des tests Web)
    cfg.sorties = racine / "sorties"
    cfg.profils = Path(__file__).resolve().parent / "fixtures" / "profils"   # profils de test (pilote carrelage + solaire), lecture seule
    return cfg


def compte_test(cfg: Config, email: str = "test@exemple.fr", mot_de_passe: str = "motdepasse-test", role: str = "admin_site",
                entreprise: str = "Entreprise test") -> tuple[int, int]:
    """Entreprise + utilisateur dans la base centrale temporaire → ``(entreprise_id, utilisateur_id)``."""
    from ao_app.services.entreprises import Central
    central = Central(cfg.central)
    ent = next((e["id"] for e in central.entreprises() if e["nom"] == entreprise), None) or central.creer_entreprise(entreprise)
    return ent, central.creer_utilisateur(ent, email, mot_de_passe, role)


class ClientSimule:
    def __init__(self):
        self.nb_requetes = 0
        self.octets_recus = 0


def consultation(code: str, id_: int, intitule: str, lots: list[str] | None = None, cpv: list[str] | None = None,
                 lieux: list[str] | None = None, date_limite: str = LIMITE_LOIN, statut: str = "en_ligne", org: str = "org",
                 categorie: str = "Travaux", organisme: str = "Commune test") -> Consultation:
    c = Consultation(plateforme=code, id=id_, org=org, intitule=intitule, objet=intitule, categorie=categorie, organisme=organisme,
                     lieux_execution=list(lieux if lieux is not None else ["01"]), date_limite=date_limite, statut=statut,
                     date_publication="2026-09-10T08:00:00+02:00", sources=["liste"] if statut == "en_ligne" else ["rss"],
                     lots=[Lot(numero=i + 1, intitule=l, cpv=list(cpv or [])) for i, l in enumerate(lots or [])], cpv=list(cpv or []),
                     url_fiche=f"https://exemple.invalid/{code}/{id_}")
    c.nb_lots = len(c.lots)
    return c


def resultat(code: str, consultations: list[Consultation], profil=None, erreurs: list[str] | None = None,
             stats: dict | None = None, quand: str = T1) -> ResultatCollecte:
    profil = profil or charger_profil_pilote()
    for c in consultations:
        profil.appliquer(c)
        c.collecte_le = quand
        c.calculer_empreintes()
    st = {"liste_lignes": sum(1 for c in consultations if c.statut == "en_ligne"), "examinees": len(consultations),
          "retenues": sum(1 for c in consultations if c.profil.get("correspond")), "requetes_http": 3, "duree_s": 0.2}
    st.update(stats or {})
    return ResultatCollecte(plateforme=code, collecte_le=quand, consultations=consultations, stats=st, erreurs=list(erreurs or []))


def descripteur_simule(code: str, fabrique: Callable[[object, object, object], Execution | ResultatCollecte], nom: str | None = None) -> Descripteur:
    """``fabrique(profil, client, suivi)`` renvoie un ResultatCollecte (ou une Execution). Le contexte de connexion reçu par le
    descripteur est ignoré (plateformes simulées sans compte)."""
    def executer(profil, client, suivi, contexte):
        client.nb_requetes += 3
        r = fabrique(profil, client, suivi)
        return r if isinstance(r, Execution) else Execution(r)
    return Descripteur(code, nom or code.upper(), {"code": code, "nom": nom or code, "base_url": "https://exemple.invalid"},
                       lambda contexte: ClientSimule(), executer)


def jeu_standard() -> dict[str, list[Consultation]]:
    """Trois plateformes simulées : consultations retenues / rejetées / clôturée."""
    return {
        "ain": [consultation("ain", 1, "Construction école — lot carrelage", lots=["Gros œuvre", "Carrelage faïence"], cpv=["45431000"]),
                consultation("ain", 2, "Voirie et réseaux", lots=["Enrobés"], cpv=["45233140"]),
                consultation("ain", 3, "Réfection des sols de la mairie", lots=["Chape et carrelage"], date_limite=LIMITE_PASSEE, statut="rss_seulement")],
        "place": [consultation("place", 10, "Rénovation gymnase", lots=["Charpente", "Carrelage"], org="x7c"),
                  consultation("place", 11, "Marché hors zone", lots=["Carrelage"], lieux=["75"], org="x7c")],
        "emp": [consultation("emp", 100, "Logements — faïence et chapes", lots=["Faïence", "Chapes"])],
    }
