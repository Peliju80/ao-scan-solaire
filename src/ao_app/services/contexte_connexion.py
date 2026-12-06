"""Contexte de connexion d'une campagne : d'où viennent les identifiants des plateformes à compte (AWS Solutions, e-marchespublics).

Préparation multi-entreprise (19/09/2026). Deux modes, et rien d'autre :

- **par défaut** (``ContexteConnexion.par_defaut()``, ou ``None`` partout) : comportement historique — chaque connecteur lit
  lui-même ``AWS_SOLUTIONS_*`` / ``EMP_*`` dans l'environnement ou ``.env`` au moment de la connexion. Mode de ``scripts/collecter.py``
  et de ``appli.py campagne`` (CLI) ; l'interface Web utilise le mode explicite (coffre de l'entreprise) depuis le 19/09/2026 ;
- **explicite** (``ContexteConnexion.explicite_avec(aws=fn, emp=fn)``) : les identifiants viennent **uniquement** des fermetures
  fournies, appelées au moment de la connexion par le client concerné. Une plateforme sans fermeture = **aucun compte** :
  AWS → erreur d'authentification explicite (le connecteur la consigne, la campagne continue), EMP → mode public seul.
  ``.env`` et ``os.environ`` ne sont **jamais** consultés dans ce mode, et jamais modifiés dans aucun mode.

Les fermetures ne sont jamais appelées ici ; le contexte ne connaît aucune valeur. ``repr`` ne montre que les plateformes.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Iterable, Optional

from ao_collecte.aws.auth import ErreurAuthentification

IdentifiantsFn = Callable[[], tuple[str, str]]
PLATEFORMES_A_COMPTE = ("aws", "emp")


class CompteAbsent(ErreurAuthentification):
    """Aucun identifiant fourni pour cette plateforme dans un contexte explicite (le ``.env`` n'est pas consulté).
    Sous-classe de ``ErreurAuthentification`` : le connecteur AWS la consigne (``authentification = KO``) sans interrompre la campagne."""


@dataclass(frozen=True)
class ContexteConnexion:
    explicite: bool = False
    _fermetures: dict[str, IdentifiantsFn] = field(default_factory=dict, repr=False, compare=False)
    origines: dict[str, str] = field(default_factory=dict, compare=False)     # diagnostic sans secret : plateforme → coffre | env_historique | absent | public

    @classmethod
    def par_defaut(cls) -> "ContexteConnexion":
        return cls(explicite=False)

    @classmethod
    def explicite_avec(cls, origines: Optional[dict[str, str]] = None, **fermetures: Optional[IdentifiantsFn]) -> "ContexteConnexion":
        """``ContexteConnexion.explicite_avec(aws=fn_a, emp=fn_b)`` ; une valeur ``None`` = pas de compte pour la plateforme.
        ``origines`` (facultatif) : provenance de chaque fermeture pour les diagnostics (jamais une valeur)."""
        inconnues = sorted(set(fermetures) - set(PLATEFORMES_A_COMPTE))
        if inconnues:
            raise ValueError(f"plateforme(s) sans compte possible : {', '.join(inconnues)} (attendu : {', '.join(PLATEFORMES_A_COMPTE)})")
        return cls(explicite=True, _fermetures={pf: fn for pf, fn in fermetures.items() if fn is not None}, origines=dict(origines or {}))

    def fermeture(self, plateforme: str) -> Optional[IdentifiantsFn]:
        """Fermeture d'identifiants de la plateforme en mode explicite ; ``None`` en mode défaut ou sans compte."""
        return self._fermetures.get(plateforme) if self.explicite else None

    def a_compte(self, plateforme: str) -> bool:
        return self.explicite and plateforme in self._fermetures

    @property
    def plateformes_avec_compte(self) -> list[str]:
        return sorted(self._fermetures) if self.explicite else []

    def avec_enregistrement(self, enregistrer: Callable[[Iterable[str]], None]) -> "ContexteConnexion":
        """Même contexte, dont chaque fermeture enregistre les valeurs qu'elle renvoie (masquage des diagnostics) **au moment
        où elle est appelée** — les valeurs ne transitent nulle part ailleurs."""
        if not self.explicite:
            return self

        def envelopper(fn: IdentifiantsFn) -> IdentifiantsFn:
            def fermeture() -> tuple[str, str]:
                login, mdp = fn()
                enregistrer((login, mdp))
                return login, mdp
            return fermeture

        return ContexteConnexion(explicite=True, _fermetures={pf: envelopper(fn) for pf, fn in self._fermetures.items()}, origines=dict(self.origines))

    def description(self) -> str:
        """Phrase de diagnostic (événement de campagne) : mode et provenance, jamais une valeur."""
        if not self.explicite:
            return "mode par défaut (environnement / .env lus par les connecteurs)"
        comptes = [f"{pf} ({self.origines[pf]})" if pf in self.origines else pf for pf in self.plateformes_avec_compte]
        sans = [f"{pf} ({o})" for pf, o in sorted(self.origines.items()) if pf not in self._fermetures]
        texte = "contexte explicite, comptes fournis : " + (", ".join(comptes) or "aucun")
        return texte + (" ; sans compte : " + ", ".join(sans) if sans else "")

    def __repr__(self) -> str:      # jamais de valeur : les fermetures ne sont pas appelées
        return f"<ContexteConnexion {'explicite' if self.explicite else 'defaut'} comptes={self.plateformes_avec_compte} origines={self.origines}>"


def refus_compte_absent(plateforme: str) -> IdentifiantsFn:
    """Fermeture qui refuse : utilisée pour AWS en mode explicite sans compte, afin que le connecteur n'atteigne jamais ``.env``."""
    def fermeture() -> tuple[str, str]:
        raise CompteAbsent(f"Compte {plateforme} non configuré pour cette entreprise (aucun fallback autorisé : .env non consulté) — "
                           f"à renseigner dans Mon compte → Mes plateformes")
    return fermeture
