"""Phase 2 (19/09/2026) — base centrale + coffre chiffré. Tests HORS LIGNE sur bases temporaires ; clés Fernet générées **en mémoire**
pour chaque test (jamais écrites, jamais issues du ``.env``) ; identifiants fictifs. La base réelle ``donnees/ao.sqlite`` et le ``.env``
ne sont ni lus ni touchés (``Config.charger(env=…)`` avec une racine temporaire)."""
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

try:
    from cryptography.fernet import Fernet
except ImportError:                       # pragma: no cover
    Fernet = None

from ao_app.config import Config
from ao_app.persistance.central import PLATEFORMES_A_COMPTE, ROLES, VERSION_CENTRAL, migrer_central, ouvrir_central, tables, version_centrale
from ao_app.services.auth import hacher
from ao_app.services.coffre import (BlobDeplace, CleAbsente, CleInvalide, Coffre, CompteInexistant, DechiffrementRefuse, cle_semble_valide,
                                    generer_cle, masquer_login)
from ao_app.services.contexte_connexion import ContexteConnexion
from ao_app.services.entreprises import Central, importer_utilisateur
from ao_app.services.redaction import nettoyer_objet

# identifiants FICTIFS (aucun compte réel)
AWS_A = ("aws-a@test.invalid", "mot-de-passe-aws-A-fictif")
EMP_A = ("emp-a@test.invalid", "mot-de-passe-emp-A-fictif")
AWS_B = ("aws-b@test.invalid", "mot-de-passe-aws-B-fictif")
SECRETS = AWS_A + EMP_A + AWS_B


def base_temporaire() -> Path:
    return Path(tempfile.mkdtemp(prefix="ao_central_test_")) / "central.sqlite"


@unittest.skipIf(Fernet is None, "cryptography non installé (pip install -r requirements-web.txt)")
class Base(unittest.TestCase):
    def setUp(self):
        self.chemin = base_temporaire()
        self.cle = generer_cle()                          # clé temporaire, en mémoire seulement
        self.central = Central(self.chemin)
        self.coffre = Coffre(self.chemin, self.cle)
        self.a = self.central.creer_entreprise("Entreprise A")
        self.b = self.central.creer_entreprise("Entreprise B")

    def brut(self) -> bytes:
        """Contenu brut du fichier (après checkpoint WAL) pour vérifier l'absence de tout clair."""
        cnx = sqlite3.connect(self.chemin)
        cnx.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        cnx.close()
        return self.chemin.read_bytes()


# =============================================================================================================
class TestSchema(unittest.TestCase):
    def test_migration_idempotente_et_tables(self):
        chemin = base_temporaire()
        cnx = ouvrir_central(chemin)
        self.assertEqual(version_centrale(cnx), VERSION_CENTRAL)
        self.assertEqual(tables(cnx), ["comptes_plateformes", "entreprises", "utilisateurs"])
        self.assertEqual(migrer_central(cnx), [])                              # réapplication = aucun effet
        cnx.close()
        cnx = ouvrir_central(chemin)                                            # réouverture : toujours à jour
        self.assertEqual(version_centrale(cnx), VERSION_CENTRAL)
        self.assertEqual(cnx.execute("PRAGMA foreign_keys").fetchone()[0], 1)
        cnx.close()
        cnx = ouvrir_central(":memory:")
        self.assertEqual(tables(cnx), ["comptes_plateformes", "entreprises", "utilisateurs"])
        cnx.close()

    def test_config_central_et_cle(self):
        racine = Path(tempfile.mkdtemp(prefix="ao_cfg_"))
        cfg = Config.charger(env={"AO_APP_SECRET": "x" * 40}, racine=racine)
        self.assertEqual(cfg.central, racine / "donnees" / "central.sqlite")
        self.assertEqual(cfg.cle_coffre, "")                                    # absente : l'application démarre quand même
        with self.assertRaises(CleAbsente):
            Coffre.depuis_config(cfg)
        cle = generer_cle()
        cfg = Config.charger(env={"AO_CREDENTIALS_KEY": cle, "AO_APP_CENTRAL": "donnees/autre.sqlite"}, racine=racine)
        self.assertEqual(cfg.cle_coffre, cle)
        self.assertEqual(cfg.central, racine / "donnees" / "autre.sqlite")
        self.assertNotIn(cle, repr(cfg))                                        # jamais dans repr
        c = Coffre.depuis_config(cfg)
        self.assertNotIn(cle, repr(c))
        (racine / ".env").write_text(f"AO_CREDENTIALS_KEY={cle}\nAO_APP_PORT=8123\n", encoding="utf-8")   # .env TEMPORAIRE de test
        cfg = Config.charger(env={}, racine=racine)
        self.assertEqual((cfg.cle_coffre, cfg.port), (cle, 8123))


# =============================================================================================================
class TestEntreprisesUtilisateurs(Base):
    def test_entreprises(self):
        self.assertEqual([e["nom"] for e in self.central.entreprises()], ["Entreprise A", "Entreprise B"])
        self.assertEqual(self.central.entreprise(self.a)["actif"], 1)
        with self.assertRaises(ValueError):
            self.central.creer_entreprise("entreprise a")                       # doublon (insensible à la casse)
        with self.assertRaises(ValueError):
            self.central.creer_entreprise(" ")
        self.assertTrue(self.central.definir_entreprise_active(self.b, False))
        self.assertEqual(self.central.entreprise(self.b)["actif"], 0)

    def test_utilisateurs_rattaches(self):
        u1 = self.central.creer_utilisateur(self.a, "Patron@Test.invalid", "motdepasse-test", "gerant")
        u2 = self.central.creer_utilisateur(self.a, "secretaire@test.invalid", "motdepasse-test")
        u3 = self.central.creer_utilisateur(self.b, "autre@test.invalid", "motdepasse-test", "admin_site")
        self.assertEqual([u["email"] for u in self.central.utilisateurs(self.a)], ["patron@test.invalid", "secretaire@test.invalid"])
        self.assertEqual([u["role"] for u in self.central.utilisateurs()], ["gerant", "membre", "admin_site"])
        self.assertEqual(self.central.utilisateur(u3)["entreprise_id"], self.b)
        for u in self.central.utilisateurs():
            self.assertNotIn("mdp_hash", u)
        with self.assertRaises(ValueError):
            self.central.creer_utilisateur(self.a, "patron@test.invalid", "motdepasse-test")      # e-mail unique (toutes entreprises)
        with self.assertRaises(ValueError):
            self.central.creer_utilisateur(self.a, "pasunemail", "motdepasse-test")
        with self.assertRaises(ValueError):
            self.central.creer_utilisateur(self.a, "court@test.invalid", "court")
        with self.assertRaises(ValueError):
            self.central.creer_utilisateur(self.a, "role@test.invalid", "motdepasse-test", "patron")
        with self.assertRaises(ValueError):
            self.central.creer_utilisateur(999, "x@test.invalid", "motdepasse-test")
        # contrainte SQL elle-même (hors service)
        cnx = ouvrir_central(self.chemin)
        with self.assertRaises(sqlite3.IntegrityError):
            cnx.execute("INSERT INTO utilisateurs(entreprise_id, email, mdp_hash, role, actif, cree_le) VALUES (999,'fk@test.invalid','h','membre',1,'t')")
        with self.assertRaises(sqlite3.IntegrityError):
            cnx.execute("INSERT INTO utilisateurs(entreprise_id, email, mdp_hash, role, actif, cree_le) VALUES (?, 'r@test.invalid','h','patron',1,'t')", (self.a,))
        cnx.close()
        self.assertEqual(sorted(ROLES), ["admin_site", "gerant", "membre"])
        # authentification (non branchée) : compte + entreprise actifs
        self.assertEqual(self.central.authentifier("patron@test.invalid", "motdepasse-test")["entreprise_id"], self.a)
        self.assertIsNone(self.central.authentifier("patron@test.invalid", "faux"))
        self.assertIsNone(self.central.authentifier("inconnu@test.invalid", "motdepasse-test"))
        self.central.definir_utilisateur_actif(u1, False)
        self.assertIsNone(self.central.authentifier("patron@test.invalid", "motdepasse-test"))
        self.central.definir_utilisateur_actif(u1, True)
        self.central.definir_entreprise_active(self.a, False)
        self.assertIsNone(self.central.authentifier("patron@test.invalid", "motdepasse-test"))
        self.central.definir_entreprise_active(self.a, True)
        self.assertTrue(self.central.changer_mot_de_passe(u2, "nouveau-mot-de-passe"))
        self.assertEqual(self.central.authentifier("secretaire@test.invalid", "nouveau-mot-de-passe")["role"], "membre")

    def test_import_depuis_base_metier_temporaire(self):
        """Reprise du compte d'une base métier : sur une base TEMPORAIRE au schéma de ``utilisateurs`` (jamais la vraie base)."""
        metier = self.chemin.parent / "ao_copie_test.sqlite"
        src = sqlite3.connect(metier)
        src.execute("CREATE TABLE utilisateurs (id INTEGER PRIMARY KEY AUTOINCREMENT, email TEXT NOT NULL UNIQUE, mdp_hash TEXT NOT NULL, "
                    "cree_le TEXT NOT NULL, actif INTEGER NOT NULL DEFAULT 1, dernier_acces_le TEXT)")
        h = hacher("mot-de-passe-metier-test")
        src.execute("INSERT INTO utilisateurs(email, mdp_hash, cree_le, actif, dernier_acces_le) VALUES (?,?,?,?,?)",
                    ("proprietaire@test.invalid", h, "2026-09-19T15:39:13+02:00", 1, "2026-09-19T16:40:27+02:00"))
        src.commit()
        src.close()
        avant = metier.read_bytes()
        uid = importer_utilisateur(metier, self.central, self.a, "Proprietaire@test.invalid", role="admin_site")
        u = self.central.utilisateur(uid)
        self.assertEqual((u["entreprise_id"], u["role"], u["cree_le"]), (self.a, "admin_site", "2026-09-19T15:39:13+02:00"))
        self.assertEqual(self.central.authentifier("proprietaire@test.invalid", "mot-de-passe-metier-test")["id"], uid)   # hachage copié tel quel
        self.assertEqual(metier.read_bytes(), avant)                                                  # source intacte
        with self.assertRaises(ValueError):
            importer_utilisateur(metier, self.central, self.a, "proprietaire@test.invalid")           # déjà importé
        with self.assertRaises(ValueError):
            importer_utilisateur(metier, self.central, self.a, "inconnu@test.invalid")


# =============================================================================================================
class TestCoffre(Base):
    def test_aller_retour_aws_et_emp(self):
        self.coffre.definir(self.a, "aws", *AWS_A, utilisateur_id=None)
        self.coffre.definir(self.a, "emp", *EMP_A)
        self.assertEqual(self.coffre.lire_pour_connexion(self.a, "aws"), AWS_A)
        self.assertEqual(self.coffre.lire_pour_connexion(self.a, "emp"), EMP_A)
        # une autre instance avec la même clé lit aussi ; une clé différente non
        self.assertEqual(Coffre(self.chemin, self.cle).lire_pour_connexion(self.a, "aws"), AWS_A)
        with self.assertRaises(DechiffrementRefuse):
            Coffre(self.chemin, generer_cle()).lire_pour_connexion(self.a, "aws")
        with self.assertRaises(CompteInexistant):
            self.coffre.lire_pour_connexion(self.b, "aws")
        with self.assertRaises(ValueError):
            self.coffre.definir(self.a, "place", "x", "y")
        with self.assertRaises(ValueError):
            self.coffre.definir(self.a, "aws", "", "y")
        with self.assertRaises(ValueError):
            self.coffre.definir(999, "aws", "x", "y")

    def test_unique_entreprise_plateforme_et_remplacement(self):
        self.coffre.definir(self.a, "aws", *AWS_A, utilisateur_id=None)
        self.coffre.noter_test(self.a, "aws", "ok")
        self.coffre.definir(self.a, "aws", *AWS_B)                       # remplace (UNIQUE), réinitialise le dernier test
        cnx = ouvrir_central(self.chemin)
        self.assertEqual(cnx.execute("SELECT count(*) FROM comptes_plateformes").fetchone()[0], 1)
        with self.assertRaises(sqlite3.IntegrityError):
            cnx.execute("INSERT INTO comptes_plateformes(entreprise_id, plateforme, login_chiffre, mdp_chiffre, login_masque, cree_le, modifie_le) "
                        "VALUES (?,?,x'00',x'00','x',' ',' ')", (self.a, "aws"))
        with self.assertRaises(sqlite3.IntegrityError):
            cnx.execute("INSERT INTO comptes_plateformes(entreprise_id, plateforme, login_chiffre, mdp_chiffre, login_masque, cree_le, modifie_le) "
                        "VALUES (?,?,x'00',x'00','x',' ',' ')", (self.a, "place"))
        cnx.close()
        self.assertEqual(self.coffre.lire_pour_connexion(self.a, "aws"), AWS_B)
        e = self.coffre.etat(self.a, "aws")
        self.assertIsNone(e["dernier_test_resultat"])

    def test_aucune_valeur_claire_dans_le_fichier(self):
        self.coffre.definir(self.a, "aws", *AWS_A)
        self.coffre.definir(self.a, "emp", *EMP_A)
        self.coffre.definir(self.b, "aws", *AWS_B)
        brut = self.brut()
        for v in SECRETS:
            self.assertNotIn(v.encode("utf-8"), brut)
        self.assertNotIn(self.cle.encode("ascii"), brut)                    # la clé n'est jamais en base
        self.assertIn(b"a***@t***.invalid", brut)                            # seul le login masqué est en clair

    def test_cle_absente_ou_invalide(self):
        with self.assertRaises(CleAbsente):
            Coffre(self.chemin, "")
        with self.assertRaises(CleAbsente):
            Coffre(self.chemin, [])
        for mauvaise in ("pas-une-cle", "x" * 44, "QUJDREVGR0hJSktMTU5PUFFSU1RVVldYWVo=", generer_cle()[:-5]):
            with self.assertRaises(CleInvalide):
                Coffre(self.chemin, mauvaise)
        with self.assertRaises(CleInvalide):
            Coffre(self.chemin, [generer_cle(), "invalide"])                # une ancienne clé invalide est refusée aussi
        self.assertTrue(cle_semble_valide(generer_cle()))
        self.assertFalse(cle_semble_valide("abc"))
        self.assertFalse(cle_semble_valide(""))

    def test_blob_deplace_entre_entreprises_refuse(self):
        self.coffre.definir(self.a, "aws", *AWS_A)
        self.coffre.definir(self.b, "aws", *AWS_B)
        cnx = ouvrir_central(self.chemin)
        la = cnx.execute("SELECT login_chiffre, mdp_chiffre FROM comptes_plateformes WHERE entreprise_id=? AND plateforme='aws'", (self.a,)).fetchone()
        cnx.execute("UPDATE comptes_plateformes SET login_chiffre=?, mdp_chiffre=? WHERE entreprise_id=? AND plateforme='aws'", (la[0], la[1], self.b))
        cnx.commit()
        cnx.close()
        with self.assertRaises(BlobDeplace) as cm:
            self.coffre.lire_pour_connexion(self.b, "aws")
        for v in AWS_A:
            self.assertNotIn(v, str(cm.exception))
        self.assertEqual(self.coffre.lire_pour_connexion(self.a, "aws"), AWS_A)     # A reste lisible

    def test_blob_emp_utilise_comme_aws_refuse(self):
        self.coffre.definir(self.a, "aws", *AWS_A)
        self.coffre.definir(self.a, "emp", *EMP_A)
        cnx = ouvrir_central(self.chemin)
        le = cnx.execute("SELECT login_chiffre, mdp_chiffre FROM comptes_plateformes WHERE entreprise_id=? AND plateforme='emp'", (self.a,)).fetchone()
        cnx.execute("UPDATE comptes_plateformes SET login_chiffre=?, mdp_chiffre=? WHERE entreprise_id=? AND plateforme='aws'", (le[0], le[1], self.a))
        cnx.commit()
        # et un blob « login » mis à la place du « mdp » (même entreprise, même plateforme, mauvais type)
        cnx.execute("UPDATE comptes_plateformes SET mdp_chiffre=login_chiffre WHERE entreprise_id=? AND plateforme='emp'", (self.a,))
        cnx.commit()
        cnx.close()
        with self.assertRaises(BlobDeplace):
            self.coffre.lire_pour_connexion(self.a, "aws")
        with self.assertRaises(BlobDeplace):
            self.coffre.lire_pour_connexion(self.a, "emp")

    def test_jeton_altere_refuse(self):
        self.coffre.definir(self.a, "aws", *AWS_A)
        cnx = ouvrir_central(self.chemin)
        j = bytes(cnx.execute("SELECT mdp_chiffre FROM comptes_plateformes WHERE entreprise_id=?", (self.a,)).fetchone()[0])
        altere = j[:-3] + bytes(b ^ 0x01 for b in j[-3:])
        cnx.execute("UPDATE comptes_plateformes SET mdp_chiffre=? WHERE entreprise_id=?", (altere, self.a))
        cnx.commit()
        cnx.close()
        with self.assertRaises(DechiffrementRefuse):
            self.coffre.lire_pour_connexion(self.a, "aws")

    def test_etat_sans_secret_et_repr(self):
        self.assertEqual(self.coffre.etat(self.a, "aws")["configure"], False)
        self.coffre.definir(self.a, "aws", *AWS_A, utilisateur_id=None)
        self.coffre.noter_test(self.a, "aws", "refuse")
        with self.assertRaises(ValueError):
            self.coffre.noter_test(self.a, "aws", "mot de passe incorrect : " + AWS_A[1])
        e = self.coffre.etat(self.a, "aws")
        self.assertEqual((e["configure"], e["login_masque"], e["version_cle"], e["dernier_test_resultat"]), (True, "a***@t***.invalid", 1, "refuse"))
        self.assertTrue(e["cree_le"] and e["modifie_le"] and e["dernier_test_le"])
        texte = repr(e) + repr(self.coffre) + repr(self.central) + str(self.coffre.etats(self.a))
        for v in AWS_A + (self.cle,):
            self.assertNotIn(v, texte)
        self.assertEqual(set(self.coffre.etats(self.a)), set(PLATEFORMES_A_COMPTE))
        self.assertEqual(nettoyer_objet(e), e)                              # aucune clé interdite (login / password) dans l'état

    def test_retirer(self):
        self.coffre.definir(self.a, "emp", *EMP_A)
        self.assertTrue(self.coffre.retirer(self.a, "emp"))
        self.assertFalse(self.coffre.retirer(self.a, "emp"))
        self.assertFalse(self.coffre.etat(self.a, "emp")["configure"])
        with self.assertRaises(CompteInexistant):
            self.coffre.lire_pour_connexion(self.a, "emp")
        self.assertNotIn(EMP_A[1].encode("utf-8"), self.brut())

    def test_fermeture_et_contexte_connexion(self):
        """Pont vers la phase 1 : la fermeture du coffre est utilisable telle quelle dans un ``ContexteConnexion`` (lecture à l'appel)."""
        fn = self.coffre.fermeture(self.a, "aws")
        with self.assertRaises(CompteInexistant):
            fn()                                                             # rien tant que le compte n'existe pas
        self.coffre.definir(self.a, "aws", *AWS_A)
        ctx = ContexteConnexion.explicite_avec(aws=self.coffre.fermeture(self.a, "aws"), emp=None)
        self.assertEqual(ctx.fermeture("aws")(), AWS_A)
        self.assertNotIn(AWS_A[1], repr(ctx))

    def test_rotation_de_cle(self):
        self.coffre.definir(self.a, "aws", *AWS_A)
        self.coffre.definir(self.b, "aws", *AWS_B)
        nouvelle = generer_cle()
        # nouveau coffre : nouvelle clé en tête (chiffre), ancienne conservée (déchiffre)
        c2 = Coffre(self.chemin, [nouvelle, self.cle], version_cle=2)
        self.assertEqual(c2.lire_pour_connexion(self.a, "aws"), AWS_A)       # lisible via l'ancienne clé
        self.assertEqual(c2.rechiffrer_tout(), 2)
        self.assertEqual(c2.etat(self.a, "aws")["version_cle"], 2)
        self.assertEqual(Coffre(self.chemin, nouvelle).lire_pour_connexion(self.b, "aws"), AWS_B)      # la nouvelle clé seule suffit
        with self.assertRaises(DechiffrementRefuse):
            Coffre(self.chemin, self.cle).lire_pour_connexion(self.a, "aws")                            # l'ancienne ne lit plus rien
        for v in AWS_A + AWS_B + (self.cle, nouvelle):
            self.assertNotIn(v.encode("utf-8"), self.brut())
        # rotation impossible si une ligne est illisible : rien n'est réécrit
        c3 = Coffre(self.chemin, [generer_cle()], version_cle=3)
        with self.assertRaises(DechiffrementRefuse):
            c3.rechiffrer_tout()
        self.assertEqual(Coffre(self.chemin, nouvelle).etat(self.a, "aws")["version_cle"], 2)


# =============================================================================================================
class TestLoginMasque(unittest.TestCase):
    def test_masquage(self):
        self.assertEqual(masquer_login("jean@example.fr"), "j***@e***.fr")
        self.assertEqual(masquer_login("jean.dupont@mail.example.co.uk"), "j***@m***.uk")
        self.assertEqual(masquer_login("jdupont"), "j***")
        self.assertEqual(masquer_login("a@b"), "a***@b***")
        self.assertEqual(masquer_login(""), "***")
        self.assertEqual(masquer_login("  Jean@Example.fr "), "J***@E***.fr")
        self.assertEqual(masquer_login("jean@example.fr"), masquer_login("jean@example.fr"))      # déterministe
        self.assertNotIn("ulien", masquer_login("jean@example.fr"))


if __name__ == "__main__":
    unittest.main()
