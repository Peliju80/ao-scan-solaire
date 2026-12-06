"""Orchestrateur de campagnes : une campagne = les connecteurs exécutés **séquentiellement** (ordre configurable),
chacun enregistré par le suivi existant, avec progression persistée, arrêt propre et diagnostic structuré.

- Même point d'entrée pour l'interface (bouton), la CLI et un futur planificateur : :meth:`Orchestrateur.lancer`.
- Une seule campagne à la fois (verrou + vérification en base).
- **Arrêt propre** : :meth:`demander_arret` positionne un drapeau ; la plateforme en cours termine son travail (collecte
  + écriture SQLite), les suivantes sont marquées ``non_lance``. Aucune interruption brutale.
- Progression : état par plateforme dans ``campagnes.progression_json`` (survit à un rafraîchissement / redémarrage
  du navigateur) + compteur de requêtes lu en direct sur le client injecté + dernière ligne du journal ``logging`` du
  connecteur (``ao_collecte.*``). Les compteurs « examinés / retenus / nouveaux… » n'existent qu'à la fin du scan d'une
  plateforme : rien n'est inventé avant.
- Diagnostic : ``res.erreurs`` (chaînes) parsées + journal capturé → table ``evenements``, tout passé par ``nettoyer()`` ;
  journal ``examens`` = chaque consultation vue par le connecteur (retenue ou rejetée, raison).
- Aucun LLM, aucune requête hors connecteurs.
- Deux modes de lancement (20/09/2026, ``AO_APP_LANCEUR``) : **thread** (local : :meth:`lancer` exécute la campagne dans un thread du
  processus Web) ; **cron** (o2switch / Passenger : :meth:`demander` enregistre seulement une campagne ``demandee`` ; le lanceur
  ``appli.py lanceur`` — processus indépendant sous verrou — la prend par :meth:`executer_prochaine`, reconstruit le contexte de
  connexion depuis l'entreprise et le coffre, et exécute :meth:`_executer` **synchroniquement**). Toute la progression est en base :
  l'interface n'a besoin d'aucune mémoire du processus Web ; l'arrêt est relu en base entre deux plateformes.
- Identifiants des plateformes (19/09/2026) : :class:`~ao_app.services.contexte_connexion.ContexteConnexion` passé à
  :meth:`lancer` — ``None`` = comportement historique (``.env`` lu par les connecteurs). En mode explicite, les fermetures
  fournies sont les **seules** sources ; leurs valeurs sont enregistrées dans ``redaction`` au moment de leur usage (masquage
  des diagnostics) et oubliées à la fin de chaque plateforme. ``os.environ`` n'est jamais modifié.
- Multi-entreprise (22/09/2026, étape 2) : chaque campagne appartient à UNE base métier (``db`` = espace de l'entreprise,
  :mod:`ao_app.services.espaces` ; défaut = base historique ``Config.db``). Les identifiants de campagne ne sont uniques que dans
  leur base. La règle « une seule campagne à la fois » est **globale** (toutes les bases : session EMP partagée, quotas, politesse) :
  :meth:`occupee` ; le lanceur cron prend la plus ancienne campagne ``demandee`` toutes bases confondues.
"""
from __future__ import annotations

import dataclasses
import json
import logging
import threading
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

from ao_collecte.mpe.collecte import ResultatCollecte
from ao_collecte.mpe.modele import Consultation
from ao_collecte.profil_metier import ProfilMetier
from ao_collecte.suivi import Suivi

from ..config import Config
from ..persistance import ouvrir_app, rattacher_scans_orphelins
from . import profils as svc_profils
from .connecteurs import DESCRIPTEURS, Descripteur
from .contexte_connexion import ContexteConnexion
from .espaces import bases_metier, sorties_pour
from .normalisation import additionner_stats, maintenant_iso, parser_erreur, stats_scan
from .rapprochement import lier_rectificatifs
from .redaction import enregistrer_valeurs, nettoyer, oublier_valeurs

log = logging.getLogger(__name__)

ETATS_PLATEFORME = ("en_attente", "en_cours", "termine", "erreur", "non_lance")
PLATEFORMES_A_COMPTE = ("aws", "emp")
LIBELLES_COMPTE = {"coffre": "coffre entreprise", "env_historique": "environnement / .env (mode historique)",
                   "absent": "compte absent", "public": "public (sans compte)"}


def libelle_compte(contexte: ContexteConnexion, pf: str) -> str:
    """Origine des identifiants d'une plateforme pour la progression — jamais une valeur."""
    if pf not in PLATEFORMES_A_COMPTE:
        return "aucun compte nécessaire"
    if not contexte.explicite:
        return LIBELLES_COMPTE["env_historique"]
    return LIBELLES_COMPTE.get(contexte.origines.get(pf, ""), "compte absent" if pf == "aws" else "public (sans compte)")


def etat_connexion(pf: str, stats: dict | None) -> str | None:
    """État de connexion lu dans les statistiques existantes du connecteur (AWS ``authentification``, EMP ``compte.etat``)."""
    st = stats or {}
    if pf == "aws":
        return {"OK": "connecté", "KO": "échec d'authentification"}.get(st.get("authentification"))
    if pf == "emp":
        compte = st.get("compte") or {}
        return {"connecte": "connecté", "desactive": "public", "desactive_client_simule": "public", "identifiants_absents": "public (compte absent)",
                "erreur_connexion": "échec de connexion → public"}.get(compte.get("etat"))
    return None
MAX_JOURNAL_PAR_SCAN = 300


def _j(v) -> str:
    return json.dumps(v, ensure_ascii=False, sort_keys=True, default=str)


class CaptureJournal(logging.Handler):
    """Capte le journal ``ao_collecte.*`` pendant le scan d'une plateforme : dernière étape (INFO) + tampon nettoyé."""

    def __init__(self):
        super().__init__(level=logging.INFO)
        self.derniere_etape: Optional[str] = None
        self.tampon: list[dict] = []
        self._verrou = threading.Lock()

    def emit(self, record: logging.LogRecord) -> None:
        if not record.name.startswith("ao_collecte"):
            return
        try:
            message = nettoyer(record.getMessage())
        except Exception:                          # jamais faire échouer un scan à cause du journal
            message = nettoyer(str(record.msg))
        type_erreur = record.exc_info[0].__name__ if record.exc_info and record.exc_info[0] else None
        with self._verrou:
            if record.levelno == logging.INFO:
                self.derniere_etape = message[:200]
            if len(self.tampon) < MAX_JOURNAL_PAR_SCAN:
                self.tampon.append({"niveau": {logging.INFO: "info", logging.WARNING: "avertissement"}.get(record.levelno, "erreur"),
                                    "etape": record.name.rsplit(".", 1)[-1], "message": message[:2000], "type_erreur": type_erreur,
                                    "horodatage": datetime.fromtimestamp(record.created).astimezone().isoformat(timespec="seconds")})


class CampagneEnCours(RuntimeError):
    pass


class Orchestrateur:
    def __init__(self, config: Config, descripteurs: dict[str, Descripteur] | None = None,
                 bases: Callable[[], list[Path]] | None = None):
        """``bases`` = fonction renvoyant toutes les bases métier connues (défaut : :func:`ao_app.services.espaces.bases_metier`,
        base historique + bases des entreprises de la base centrale) — utilisée par les traitements globaux."""
        self.config = config
        self.descripteurs = descripteurs or DESCRIPTEURS
        self._bases = bases or (lambda: bases_metier(config))
        self._verrou = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._arret = threading.Event()
        self._campagne_id: Optional[int] = None
        self._db: Optional[Path] = None             # base métier de la campagne du thread
        self._live: dict[str, dict] = {}            # plateforme en cours → {"client": …, "journal": CaptureJournal}
        logging.getLogger("ao_collecte").setLevel(logging.INFO)

    # ---- état -----------------------------------------------------------------------------------------------
    @property
    def active(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _db_de(self, db: "str | Path | None") -> Path:
        return Path(db) if db is not None else Path(self.config.db)

    def bases(self) -> list[Path]:
        return [Path(b) for b in self._bases()]

    def campagne_en_cours(self, db: "str | Path | None" = None) -> Optional[int]:
        """Campagne active **dans la base ``db``** (défaut : base historique) : celle du thread de ce processus si elle y appartient,
        sinon (mode cron, ou autre processus) celle que la base déclare ``en_cours`` ou ``demandee`` — l'interface ne dépend pas de
        la mémoire du processus Web."""
        db = self._db_de(db)
        if self.active:
            return self._campagne_id if self._db == db else None
        cnx = ouvrir_app(db)
        try:
            c = cnx.execute("SELECT id FROM campagnes WHERE etat IN ('en_cours', 'demandee') ORDER BY id LIMIT 1").fetchone()
            return c["id"] if c else None
        finally:
            cnx.close()

    def occupee(self) -> Optional[dict]:
        """Campagne ``en_cours`` / ``demandee`` dans N'IMPORTE QUELLE base métier (règle globale « une seule campagne à la fois ») :
        ``{"db": Path, "id": int, "etat": str}`` ou ``None``. Le thread de ce processus d'abord, puis chaque base."""
        if self.active:
            return {"db": self._db, "id": self._campagne_id, "etat": "en_cours"}
        for db in self.bases():
            if not Path(db).is_file():
                continue                            # base d'une entreprise jamais ouverte : rien à y lire (et rien à créer ici)
            cnx = ouvrir_app(db)
            try:
                c = cnx.execute("SELECT id, etat FROM campagnes WHERE etat IN ('en_cours', 'demandee') ORDER BY id LIMIT 1").fetchone()
            finally:
                cnx.close()
            if c:
                return {"db": Path(db), "id": c["id"], "etat": c["etat"]}
        return None

    def reprendre_interrompues(self, role: str = "web", db: "str | Path | None" = None) -> list[int]:
        """Au démarrage : rattachement des scans CLI, liens rectificatifs, puis — selon le rôle — les campagnes restées ``en_cours``
        passent ``interrompue``. **Mode cron + rôle ``web``** : le processus Web (Passenger, redémarré à tout moment) ne juge jamais une
        campagne du lanceur ; seul le lanceur (sous verrou, donc seul à exécuter) marque comme interrompue une campagne ``en_cours``
        orpheline avant d'en prendre une nouvelle. ``db=None`` → toutes les bases métier connues (historique + bases existantes)."""
        if db is None:
            ids: list[int] = []
            for base in self.bases():
                if Path(base) == Path(self.config.db) or Path(base).is_file():
                    ids += self.reprendre_interrompues(role, base)
            return ids
        db = self._db_de(db)
        cnx = ouvrir_app(db)
        try:
            ids = []
            n = rattacher_scans_orphelins(cnx)          # scans de scripts/collecter.py lancés entre deux démarrages
            if n:
                log.info("%d scan(s) CLI rattaché(s) à des campagnes rétro-créées", n)
            lier_rectificatifs(cnx)                     # liens rectificatif → origine (correspondance exacte seulement)
            if self.config.lanceur == "cron" and role == "web":
                cnx.commit()
                return []
            for c in cnx.execute("SELECT id, progression_json FROM campagnes WHERE etat='en_cours'").fetchall():
                if self.active and c["id"] == self._campagne_id and self._db == db:      # campagne réellement en cours dans ce processus
                    continue
                prog = json.loads(c["progression_json"] or "{}")
                for pf, p in prog.items():
                    if p.get("etat") == "en_cours":
                        p["etat"], p["message"] = "erreur", "processus interrompu pendant la collecte"
                    elif p.get("etat") == "en_attente":
                        p["etat"] = "non_lance"
                cnx.execute("UPDATE campagnes SET etat='interrompue', termine_le=?, progression_json=?, message=? WHERE id=?",
                            (maintenant_iso(), _j(prog), "campagne interrompue (arrêt du processus)", c["id"]))
                ids.append(c["id"])
            cnx.commit()
            return ids
        finally:
            cnx.close()

    # ---- lancement ------------------------------------------------------------------------------------------
    def _preparer(self, profil_code: str, plateformes: list[str] | None):
        fiche = svc_profils.trouver(self.config, profil_code)
        if fiche is None:
            raise ValueError(f"profil inconnu : {profil_code}")
        ordre = list(plateformes or self.config.ordre_plateformes)
        inconnues = [p for p in ordre if p not in self.descripteurs]
        if inconnues:
            raise ValueError(f"plateforme(s) inconnue(s) : {', '.join(inconnues)}")
        return fiche, ordre

    def _inserer_campagne(self, cnx, fiche, ordre: list[str], etat: str, declencheur: str, utilisateur_id, entreprise_id, message=None,
                          db: "Path | None" = None) -> int:
        """Une seule campagne globale à la fois : refus si une campagne est ``en_cours`` ou ``demandee`` dans cette base **ou dans une
        autre base métier** (toutes les entreprises partagent les plateformes)."""
        occupee = cnx.execute("SELECT id, etat FROM campagnes WHERE etat IN ('en_cours', 'demandee') ORDER BY id LIMIT 1").fetchone()
        if occupee:
            raise CampagneEnCours(f"campagne #{occupee['id']} déjà {'en cours' if occupee['etat'] == 'en_cours' else 'demandée (en attente du lanceur)'}")
        ailleurs = self.occupee()
        if ailleurs and (db is None or Path(ailleurs["db"]) != Path(db)):
            raise CampagneEnCours("une campagne d'une autre entreprise est déjà "
                                  + ("en cours" if ailleurs["etat"] == "en_cours" else "demandée (en attente du lanceur)"))
        progression = {pf: {"etat": "en_attente"} for pf in ordre}
        cur = cnx.execute(
            "INSERT INTO campagnes(profil, declencheur, plateformes_json, etat, demarre_le, progression_json, utilisateur_id, entreprise_id, message) "
            "VALUES (?,?,?,?,?,?,?,?,?)", (fiche.code, declencheur, _j(ordre), etat, maintenant_iso(), _j(progression), utilisateur_id, entreprise_id, message))
        cnx.commit()
        return cur.lastrowid

    def demander(self, profil_code: str, plateformes: list[str] | None = None, declencheur: str = "manuel",
                 utilisateur_id: int | None = None, entreprise_id: int | None = None, db: "str | Path | None" = None) -> int:
        """Mode **cron** : enregistre une campagne ``demandee`` (aucun thread, aucun scan) dans la base ``db`` ; le lanceur l'exécutera."""
        fiche, ordre = self._preparer(profil_code, plateformes)
        db = self._db_de(db)
        with self._verrou:
            if self.active:
                raise CampagneEnCours(f"campagne #{self._campagne_id} en cours")
            cnx = ouvrir_app(db)
            try:
                return self._inserer_campagne(cnx, fiche, ordre, "demandee", declencheur, utilisateur_id, entreprise_id,
                                              "en attente du lanceur (tâche planifiée du serveur)", db=db)
            finally:
                cnx.close()

    def lancer(self, profil_code: str, plateformes: list[str] | None = None, declencheur: str = "manuel",
               utilisateur_id: int | None = None, attendre: bool = False, contexte: ContexteConnexion | None = None,
               entreprise_id: int | None = None, db: "str | Path | None" = None) -> int:
        """Mode **thread** (local) : la campagne s'exécute dans un thread de ce processus, dans la base ``db`` (défaut : historique)."""
        contexte = contexte or ContexteConnexion.par_defaut()
        fiche, ordre = self._preparer(profil_code, plateformes)
        db = self._db_de(db)
        with self._verrou:
            if self.active:
                raise CampagneEnCours(f"campagne #{self._campagne_id} en cours")
            cnx = ouvrir_app(db)
            try:
                campagne_id = self._inserer_campagne(cnx, fiche, ordre, "en_cours", declencheur, utilisateur_id, entreprise_id, db=db)
            finally:
                cnx.close()
            self._arret.clear()
            self._campagne_id, self._db = campagne_id, db
            self._thread = threading.Thread(target=self._executer, args=(db, campagne_id, fiche.charger(), ordre, contexte),
                                            name=f"campagne-{campagne_id}", daemon=True)
            self._thread.start()
        if attendre:
            self._thread.join()
        return campagne_id

    def attendre(self, timeout: float | None = None) -> None:
        if self._thread is not None:
            self._thread.join(timeout)

    def demander_arret(self, campagne_id: int, db: "str | Path | None" = None) -> bool:
        """Arrêt propre, **persisté en base** (``arret_demande = 1``, relu par le lanceur entre deux plateformes) ; une campagne encore
        ``demandee`` est simplement annulée. L'événement mémoire n'est qu'un raccourci pour le thread de ce processus."""
        db = self._db_de(db)
        cnx = ouvrir_app(db)
        try:
            cur = cnx.execute("UPDATE campagnes SET arret_demande=1 WHERE id=? AND etat='en_cours'", (campagne_id,))
            if not cur.rowcount:
                cur = cnx.execute("UPDATE campagnes SET etat='annulee', termine_le=?, message=? WHERE id=? AND etat='demandee'",
                                  (maintenant_iso(), "annulée avant lancement (demande retirée)", campagne_id))
            cnx.commit()
            if cur.rowcount and self._campagne_id == campagne_id and self._db == db:
                self._arret.set()
            return bool(cur.rowcount)
        finally:
            cnx.close()

    @staticmethod
    def _arret_demande_en_base(cnx, campagne_id: int) -> bool:
        c = cnx.execute("SELECT arret_demande FROM campagnes WHERE id=?", (campagne_id,)).fetchone()
        return bool(c and c["arret_demande"])

    # ---- lanceur indépendant (mode cron) ---------------------------------------------------------------------------
    def prochaine_demandee(self, db: "str | Path | None" = None) -> Optional[dict]:
        """Plus ancienne campagne ``demandee`` : de la base ``db``, ou de TOUTES les bases (``db=None``, par ``demarre_le`` puis chemin) —
        le dict porte alors ``"db"``."""
        if db is None:
            candidates = []
            for base in self.bases():
                if not Path(base).is_file():
                    continue
                c = self.prochaine_demandee(base)
                if c:
                    candidates.append(c)
            return min(candidates, key=lambda c: (c["demarre_le"] or "", str(c["db"]))) if candidates else None
        db = self._db_de(db)
        cnx = ouvrir_app(db)
        try:
            c = cnx.execute("SELECT * FROM campagnes WHERE etat='demandee' ORDER BY id LIMIT 1").fetchone()
            return {**dict(c), "db": db} if c else None
        finally:
            cnx.close()

    def _en_cours_quelque_part(self) -> bool:
        for base in self.bases():
            if not Path(base).is_file():
                continue
            cnx = ouvrir_app(base)
            try:
                if cnx.execute("SELECT 1 FROM campagnes WHERE etat='en_cours'").fetchone():
                    return True
            finally:
                cnx.close()
        return False

    def executer_prochaine(self, fabrique_contexte=None) -> Optional[int]:
        """Prend la plus ancienne campagne ``demandee``, reconstruit le contexte de connexion de **son** entreprise (coffre de la
        configuration serveur ; ``fabrique_contexte(entreprise_id)`` injectable pour les tests), l'exécute **synchroniquement** et renvoie
        son id (``None`` si rien à faire). Refuse d'agir si une campagne est ``en_cours`` (un autre lanceur / à marquer interrompue d'abord).
        À appeler sous le verrou fichier du lanceur."""
        from .contexte_entreprise import contexte_depuis_config
        fabrique = fabrique_contexte or (lambda entreprise_id: contexte_depuis_config(entreprise_id, self.config))
        with self._verrou:
            if self.active:
                raise CampagneEnCours(f"campagne #{self._campagne_id} en cours dans ce processus")
            if self._en_cours_quelque_part():
                raise CampagneEnCours("une campagne est déjà en cours (base) : lanceur concurrent ou campagne interrompue à traiter")
            c = self.prochaine_demandee()                    # toutes les bases : la plus ancienne demande
            if c is None:
                return None
            db = Path(c.pop("db"))
            cnx = ouvrir_app(db)
            try:
                ordre = json.loads(c["plateformes_json"])
                fiche = svc_profils.trouver(self.config, c["profil"])
                try:
                    if fiche is None:
                        raise ValueError(f"profil inconnu : {c['profil']}")
                    if c.get("entreprise_id") is None:
                        raise ValueError("campagne sans entreprise : impossible de déterminer les comptes plateformes")
                    contexte = fabrique(int(c["entreprise_id"]))
                except Exception as exc:                 # coffre indisponible, entreprise inconnue, profil absent… : campagne échouée, sans secret
                    cnx.execute("UPDATE campagnes SET etat='echouee', termine_le=?, message=? WHERE id=?",
                                (maintenant_iso(), nettoyer(f"lanceur : {type(exc).__name__}: {exc}")[:500], c["id"]))
                    cnx.commit()
                    log.error("campagne %s : refusée par le lanceur — %s", c["id"], nettoyer(f"{type(exc).__name__}: {exc}"))
                    return c["id"]
                cnx.execute("UPDATE campagnes SET etat='en_cours', demarre_le=?, message=NULL WHERE id=?", (maintenant_iso(), c["id"]))
                cnx.commit()
            finally:
                cnx.close()
            self._arret.clear()
            self._campagne_id, self._db = c["id"], db
        try:
            self._executer(db, c["id"], fiche.charger(), ordre, contexte)
        finally:
            self._campagne_id, self._db = None, None
        return c["id"]

    # ---- exécution (thread) -----------------------------------------------------------------------------------
    def _executer(self, db: Path, campagne_id: int, profil: ProfilMetier, ordre: list[str], contexte: ContexteConnexion) -> None:
        cnx = ouvrir_app(db)
        suivi = Suivi(db)
        progression = {pf: {"etat": "en_attente"} for pf in ordre}
        stats_par_pf: list[dict] = []
        # les valeurs renvoyées par les fermetures sont masquées dans tout diagnostic dès leur premier usage
        contexte = contexte.avec_enregistrement(enregistrer_valeurs)
        try:
            self._evenement(cnx, campagne_id, None, None, "info", "orchestrateur", None, None,
                            "identifiants des plateformes : " + contexte.description(), "orchestrateur")
            for i, pf in enumerate(ordre):
                if self._arret.is_set() or self._arret_demande_en_base(cnx, campagne_id):
                    for reste in ordre[i:]:
                        progression[reste] = {"etat": "non_lance", "message": "arrêt demandé"}
                    self._sauver_progression(cnx, campagne_id, progression)
                    break
                self._executer_plateforme(cnx, suivi, campagne_id, profil, pf, progression, stats_par_pf, contexte, sorties_pour(self.config, db))
            self._terminer(cnx, campagne_id, progression, stats_par_pf)
        except Exception as exc:                    # défaillance de l'orchestrateur lui-même
            log.error("campagne %s : échec de l'orchestrateur — %s", campagne_id, nettoyer(traceback.format_exc()))
            self._evenement(cnx, campagne_id, None, None, "erreur", "orchestrateur", None, type(exc).__name__, nettoyer(str(exc)), "orchestrateur")
            cnx.execute("UPDATE campagnes SET etat='echouee', termine_le=?, message=?, progression_json=? WHERE id=?",
                        (maintenant_iso(), nettoyer(str(exc))[:500], _j(progression), campagne_id))
            cnx.commit()
        finally:
            oublier_valeurs()
            suivi.fermer()
            cnx.close()
            self._live.clear()

    @staticmethod
    def _fermer_client(client) -> None:
        """Ferme le client de la plateforme (AWS : oubli des jetons en mémoire ; sessions HTTP) — jamais bloquant."""
        fermer = getattr(client, "fermer", None)
        if callable(fermer):
            try:
                fermer()
            except Exception:                       # la fermeture ne doit jamais faire échouer la campagne
                pass

    def _executer_plateforme(self, cnx, suivi: Suivi, campagne_id: int, profil: ProfilMetier, pf: str,
                             progression: dict, stats_par_pf: list[dict], contexte: ContexteConnexion, sorties: "Path | None" = None) -> None:
        desc = self.descripteurs[pf]
        debut = maintenant_iso()
        compte = libelle_compte(contexte, pf)
        progression[pf] = {"etat": "en_cours", "debut": debut, "compte": compte}
        self._sauver_progression(cnx, campagne_id, progression)
        journal = CaptureJournal()
        logging.getLogger("ao_collecte").addHandler(journal)
        client = None
        try:
            client = desc.construire_client(contexte)
            self._live[pf] = {"client": client, "journal": journal}
            execution = desc.executer(profil, client, suivi, contexte)
        except Exception as exc:
            log.error("campagne %s : plateforme %s en erreur — %s", campagne_id, pf, nettoyer(traceback.format_exc()))
            logging.getLogger("ao_collecte").removeHandler(journal)
            self._evenement(cnx, campagne_id, None, pf, "erreur", "connecteur", None, type(exc).__name__,
                            nettoyer(str(exc) or repr(exc)), "orchestrateur")
            self._journal_vers_evenements(cnx, campagne_id, None, pf, journal)
            progression[pf] = {"etat": "erreur", "debut": debut, "fin": maintenant_iso(), "message": nettoyer(f"{type(exc).__name__}: {exc}")[:300],
                               "stats": stats_scan({}, [str(exc)], None, None), "requetes": getattr(client, "nb_requetes", None), "compte": compte}
            stats_par_pf.append(progression[pf]["stats"])
            self._sauver_progression(cnx, campagne_id, progression)
            self._live.pop(pf, None)
            self._fermer_client(client)
            oublier_valeurs()
            return
        finally:
            logging.getLogger("ao_collecte").removeHandler(journal)

        res = execution.resultat
        try:
            # 1. filtre du connecteur (PLACE : retenues + clés vérifiées) ; 2. mémoire d'exclusion : un AO clôturé supprimé
            # volontairement par l'utilisateur n'est jamais réenregistré pour la même clé (table ``suppressions``).
            garder = execution.cles_pour_suivi
            supprimees = {r[0] for r in cnx.execute("SELECT cle FROM suppressions WHERE plateforme=?", (pf,))}
            exclues = [c.cle for c in res.consultations if c.cle in supprimees and (garder is None or c.cle in garder)]
            res_suivi = res
            if garder is not None or exclues:
                res_suivi = dataclasses.replace(res, consultations=[c for c in res.consultations
                                                                     if (garder is None or c.cle in garder) and c.cle not in supprimees])
            fichier = self._ecrire_sorties(pf, profil, res_suivi, res, sorties)
            suivi.declarer_plateforme(desc.plateforme)
            bilan = suivi.enregistrer_scan(res_suivi, profil.code)
            fin = maintenant_iso()
            cnx.execute("UPDATE scans SET campagne_id=?, etat='termine', fichier_sortie=?, demarre_le=?, termine_le=? WHERE id=?",
                        (campagne_id, fichier, debut, fin, bilan.scan_id))
            self._ecrire_examens(cnx, campagne_id, bilan.scan_id, pf, res.consultations, fin)
            if exclues:
                self._evenement(cnx, campagne_id, bilan.scan_id, pf, "info", "exclusion", None, None,
                                f"{len(exclues)} consultation(s) supprimée(s) manuellement ignorée(s) : " + ", ".join(exclues[:20]), "orchestrateur")
            lier_rectificatifs(cnx, pf)
            for texte in res.erreurs:
                e = parser_erreur(texte)
                self._evenement(cnx, campagne_id, bilan.scan_id, pf, "erreur", e["etape"], e["cle"], e["type_erreur"],
                                nettoyer(e["message"]), "erreurs", url=nettoyer(e["url"]) if e["url"] else None, code_http=e["code_http"])
            self._journal_vers_evenements(cnx, campagne_id, bilan.scan_id, pf, journal)
            st = stats_scan(res.stats, res.erreurs, {"nouveaux": len(bilan.nouveaux), "modifies": len(bilan.modifies), "identiques": len(bilan.identiques),
                                                     "reapparus": len(bilan.reapparus), "clotures": len(bilan.clotures), "disparus": len(bilan.disparus)},
                            retenus=len(res.retenues))
            progression[pf] = {"etat": "termine", "debut": debut, "fin": fin, "scan_id": bilan.scan_id, "stats": st,
                               "liste_complete": bilan.liste_complete, "requetes": getattr(client, "nb_requetes", None),
                               "exclues": len(exclues), "compte": compte, "connexion": etat_connexion(pf, res.stats),
                               **({"message": f"{len(exclues)} supprimée(s) ignorée(s)"} if exclues else {})}
            stats_par_pf.append(st)
            cnx.commit()
        except Exception as exc:
            log.error("campagne %s : enregistrement %s en erreur — %s", campagne_id, pf, nettoyer(traceback.format_exc()))
            self._evenement(cnx, campagne_id, None, pf, "erreur", "enregistrement", None, type(exc).__name__, nettoyer(str(exc)), "orchestrateur")
            progression[pf] = {"etat": "erreur", "debut": debut, "fin": maintenant_iso(), "message": nettoyer(f"enregistrement : {type(exc).__name__}: {exc}")[:300],
                               "stats": stats_scan(res.stats, res.erreurs + [str(exc)], None, len(res.retenues)), "compte": compte,
                               "connexion": etat_connexion(pf, res.stats)}
            stats_par_pf.append(progression[pf]["stats"])
        finally:
            self._sauver_progression(cnx, campagne_id, progression)
            self._live.pop(pf, None)
            self._fermer_client(client)
            oublier_valeurs()               # les identifiants injectés ne restent pas en mémoire de masquage après la plateforme

    def _terminer(self, cnx, campagne_id: int, progression: dict, stats_par_pf: list[dict]) -> None:
        etats = [p.get("etat") for p in progression.values()]
        bilan = additionner_stats(stats_par_pf)
        bilan["plateformes_terminees"] = etats.count("termine")
        bilan["plateformes_erreur"] = etats.count("erreur")
        bilan["plateformes_non_lancees"] = etats.count("non_lance")
        if "non_lance" in etats:                    # arrêt demandé avant la dernière plateforme
            etat = "arretee"
        elif etats and all(e == "erreur" for e in etats):
            etat = "echouee"
        elif "erreur" in etats or bilan.get("erreurs"):
            etat = "terminee_avec_erreurs"
        else:
            etat = "terminee"
        cnx.execute("UPDATE campagnes SET etat=?, termine_le=?, progression_json=?, bilan_json=? WHERE id=?",
                    (etat, maintenant_iso(), _j(progression), _j(bilan), campagne_id))
        cnx.commit()

    # ---- écritures --------------------------------------------------------------------------------------------
    def _sauver_progression(self, cnx, campagne_id: int, progression: dict) -> None:
        cnx.execute("UPDATE campagnes SET progression_json=? WHERE id=?", (_j(progression), campagne_id))
        cnx.commit()

    def _ecrire_sorties(self, pf: str, profil: ProfilMetier, res_suivi: ResultatCollecte, res: ResultatCollecte,
                        sorties: "Path | None" = None) -> str:
        """Mêmes fichiers que ``scripts/collecter.py`` : <sorties>/<pf>/<horodatage>_<pf>.json (+ _retenues.json) — ``sorties`` =
        dossier de l'espace de l'entreprise (défaut : ``Config.sorties``)."""
        dossier = Path(sorties if sorties is not None else self.config.sorties) / pf
        dossier.mkdir(parents=True, exist_ok=True)
        horodatage = datetime.now().strftime("%Y-%m-%d_%H%M%S")
        entete = {"plateforme": res.plateforme, "collecte_le": res.collecte_le, "rss_genere_le": res.rss_genere_le,
                  "profil": profil.code, "stats": res.stats, "erreurs": res.erreurs}
        principal = dossier / f"{horodatage}_{pf}.json"
        principal.write_text(json.dumps({**entete, "consultations": [c.to_dict() for c in res_suivi.consultations]}, ensure_ascii=False, indent=1), encoding="utf-8")
        (dossier / f"{horodatage}_{pf}_retenues.json").write_text(
            json.dumps({**entete, "consultations": [c.to_dict() for c in res.retenues]}, ensure_ascii=False, indent=1), encoding="utf-8")
        try:
            return str(principal.relative_to(self.config.racine))
        except ValueError:
            return str(principal)

    @staticmethod
    def _source_serveur(c: Consultation) -> str:
        comp = c.complement or {}
        if comp.get("decouverte"):
            return f"recherche_{comp['decouverte']}"                       # AWS : mots / cpv / les_deux
        if comp.get("mots_serveur"):
            return "recherche_mots"                                        # EMP
        if "recherche_serveur" in (c.profil or {}).get("criteres", []):
            return "recherche_serveur"                                     # PLACE
        return "+".join(c.sources) if c.sources else "inconnue"

    def _ecrire_examens(self, cnx, campagne_id: int, scan_id: int, pf: str, consultations: list[Consultation], quand: str) -> None:
        lignes = []
        for c in consultations:
            p = c.profil or {}
            lignes.append((campagne_id, scan_id, pf, c.cle, c.intitule, c.categorie, c.statut, _j(c.lieux_execution), _j(c.sources),
                           self._source_serveur(c), int(bool(p.get("correspond"))), _j(p.get("criteres", [])), p.get("niveau"), p.get("zone"),
                           _j(p.get("raisons_rejet", [])), _j(p.get("mots_trouves", [])), _j(p.get("cpv_trouves", [])),
                           _j(p.get("lots_correspondants", [])), int(bool(p.get("detail_lots_connu"))) if p else None, c.nb_lots, c.date_limite, quand))
        cnx.executemany(
            "INSERT INTO examens(campagne_id, scan_id, plateforme, cle, intitule, categorie, statut_collecte, lieux_json, sources_json, source_serveur, "
            "correspond, criteres_json, niveau, zone, raisons_rejet_json, mots_trouves_json, cpv_trouves_json, lots_correspondants_json, detail_lots_connu, "
            "nb_lots, date_limite, observe_le) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", lignes)

    def _evenement(self, cnx, campagne_id, scan_id, pf, niveau, etape, cle, type_erreur, message, source, url=None, code_http=None, horodatage=None) -> None:
        cnx.execute("INSERT INTO evenements(campagne_id, scan_id, plateforme, horodatage, niveau, etape, cle, url, code_http, type_erreur, message, source) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (campagne_id, scan_id, pf, horodatage or maintenant_iso(), niveau, etape, cle, url, code_http, type_erreur, nettoyer(message)[:4000], source))
        cnx.commit()

    def _journal_vers_evenements(self, cnx, campagne_id, scan_id, pf, journal: CaptureJournal) -> None:
        for r in journal.tampon:
            e = parser_erreur(r["message"]) if r["niveau"] != "info" else {"code_http": None, "url": None, "cle": None}
            self._evenement(cnx, campagne_id, scan_id, pf, r["niveau"], r["etape"], e.get("cle"), r["type_erreur"] or e.get("type_erreur"),
                            r["message"], "journal", url=e.get("url"), code_http=e.get("code_http"), horodatage=r["horodatage"])

    # ---- lecture ------------------------------------------------------------------------------------------------
    def etat(self, campagne_id: int, db: "str | Path | None" = None) -> Optional[dict]:
        db = self._db_de(db)
        cnx = ouvrir_app(db)
        try:
            c = cnx.execute("SELECT * FROM campagnes WHERE id=?", (campagne_id,)).fetchone()
            if not c:
                return None
            c = dict(c)
        finally:
            cnx.close()
        progression = json.loads(c.get("progression_json") or "{}")
        ordre = json.loads(c["plateformes_json"])
        plateformes = []
        for pf in ordre:
            p = dict(progression.get(pf, {"etat": "en_attente"}))
            live = self._live.get(pf) if (self.active and self._campagne_id == campagne_id and self._db == db) else None
            if live:
                p["requetes"] = getattr(live["client"], "nb_requetes", None)
                p["derniere_etape"] = live["journal"].derniere_etape
                auth = getattr(live["client"], "auth", None)                  # AWS : jeton obtenu (jamais sa valeur)
                if auth is not None and getattr(auth, "connecte", None):
                    p["connexion"] = "connecté"
            p.update({"code": pf, "nom": self.descripteurs[pf].nom if pf in self.descripteurs else pf})
            plateformes.append(p)
        bilan = json.loads(c["bilan_json"]) if c.get("bilan_json") else None
        return {"id": c["id"], "etat": c["etat"], "profil": c["profil"], "declencheur": c["declencheur"], "demarre_le": c["demarre_le"],
                "termine_le": c.get("termine_le"), "arret_demande": bool(c.get("arret_demande")), "message": c.get("message"),
                "plateformes": plateformes, "bilan": bilan, "en_cours": c["etat"] in ("en_cours", "demandee"),
                "demandee": c["etat"] == "demandee", "entreprise_id": c.get("entreprise_id"),
                "nb_terminees": sum(1 for p in plateformes if p["etat"] == "termine"), "nb_total": len(plateformes)}
