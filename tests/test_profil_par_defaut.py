"""L'application n'embarque que le profil photovoltaïque : c'est le profil par défaut de chaque connecteur."""
import json
import unittest
from pathlib import Path

from . import PROFILS_PAR_DEFAUT

RACINE = Path(__file__).resolve().parents[1]


class TestProfilParDefaut(unittest.TestCase):
    def test_un_seul_profil_dans_l_application(self):
        self.assertEqual([p.name for p in (RACINE / "profils" / "metiers").glob("*.json")], ["photovoltaique-solaire.json"])

    def test_connecteurs_sur_le_profil_solaire(self):
        attendu = (RACINE / "profils" / "metiers" / "photovoltaique-solaire.json").resolve()
        for module, chemin in PROFILS_PAR_DEFAUT.items():
            self.assertEqual(Path(chemin).resolve(), attendu, module)

    def test_copie_de_test_identique(self):
        reel = json.loads((RACINE / "profils" / "metiers" / "photovoltaique-solaire.json").read_text(encoding="utf-8"))
        copie = json.loads((RACINE / "tests" / "fixtures" / "profils" / "photovoltaique-solaire.json").read_text(encoding="utf-8"))
        self.assertEqual(reel, copie)


if __name__ == "__main__":
    unittest.main()
