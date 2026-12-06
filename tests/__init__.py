"""Paquet de tests.

L'application n'embarque qu'un profil métier : ``profils/metiers/photovoltaique-solaire.json`` (profil par défaut des connecteurs).
La suite de tests, elle, a été écrite avec un profil « pilote » plus riche (carrelage / faïence / chape, qualification par lot v3)
qui exerce toutes les règles du moteur (hors scope, sols hors cible, « à confirmer »…). Ce profil n'est PAS dans l'application :
il vit dans ``tests/fixtures/profils/`` et n'est utilisé que pendant les tests, en remplaçant ici le profil par défaut des
connecteurs. ``PROFILS_PAR_DEFAUT`` garde la valeur réelle (contrôlée par ``test_profil_par_defaut.py``).
"""
from pathlib import Path

from ao_collecte.connecteurs import achatpublic, ain, aws, emp, place

PROFIL_PILOTE_TESTS = Path(__file__).resolve().parent / "fixtures" / "profils" / "carrelage-faiences-sols-chapes.json"
PROFILS_PAR_DEFAUT = {m.__name__: m.PROFIL_PILOTE for m in (achatpublic, ain, aws, emp, place)}
for _m in (achatpublic, ain, aws, emp, place):
    _m.PROFIL_PILOTE = PROFIL_PILOTE_TESTS
