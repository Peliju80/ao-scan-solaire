"""Affiche l'historique d'une consultation ou l'état de la base de suivi.

    python scripts/historique.py                       # scans enregistrés + consultations retenues par état
    python scripts/historique.py ain:509921:ad_374     # historique complet d'une consultation
    python scripts/historique.py --db autre.sqlite …
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

RACINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RACINE / "src"))
from ao_collecte.suivi import Suivi  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cle", nargs="?")
    ap.add_argument("--db", default=str(RACINE / "donnees" / "ao.sqlite"))
    ap.add_argument("--json", action="store_true", help="sortie JSON brute")
    a = ap.parse_args(argv)
    s = Suivi(a.db)
    if not a.cle:
        print("Scans :")
        for sc in s.scans():
            print(f"  #{sc['id']} {sc['plateforme']} collecté {sc['collecte_le']} | profil {sc['profil']} | "
                  f"nouveau {sc['nb_nouveau']} identique {sc['nb_identique']} modifié {sc['nb_modifie']} "
                  f"réapparu {sc['nb_reapparu']} clôturé {sc['nb_cloture']} disparu {sc['nb_disparu']}"
                  + ("" if sc['liste_complete'] else " | LISTE INCOMPLÈTE"))
        for etat in ("active", "disparue", "cloturee"):
            rows = s.lister(etat=etat, correspond=True)
            print(f"\nConsultations retenues — {etat} ({len(rows)}) :")
            for f in rows:
                print(f"  {f['cle']} | limite {f['date_limite']} | v{f['version_courante']} | 1re détection {f['premiere_detection_le'][:10]} | {(f['intitule'] or '')[:60]}")
        return 0
    h = s.historique(a.cle)
    if not h:
        print("clé inconnue :", a.cle); return 1
    if a.json:
        print(json.dumps(h, ensure_ascii=False, indent=1)); return 0
    f = h["consultation"]
    print(f"{f['cle']} — {f['intitule']}\n  organisme : {f['organisme']}\n  état : {f['etat']} (depuis {f['etat_depuis']})"
          f"\n  date limite : {f['date_limite']}\n  première détection : {f['premiere_detection_le']} | dernière observation : {f['derniere_observation_le']}"
          f"\n  version courante : {f['version_courante']} | sources : {f['sources_json']} | profil : {f['profil_code']} (correspond={f['profil_correspond']})")
    print("\nVersions :")
    for v in h["versions"]:
        print(f"  v{v['version']} — scan #{v['scan_id']} — {v['observe_le']} — empreinte {v['empreinte'][:12]}… — sources {v['sources_json']}")
    print("\nChangements :")
    for c in h["changements"] or []:
        det = json.loads(c["detail_json"] or "{}")
        print(f"  v{c['version_avant']}→v{c['version_apres']} [{c['champ']}] {c['avant_json']} → {c['apres_json']}" + (f" | {det}" if det else ""))
    if not h["changements"]:
        print("  (aucun)")
    print("\nObservations :")
    for o in h["observations"]:
        print(f"  scan #{o['scan_id']} {o['collecte_le']} : {o['statut']}" + (f" — {o['detail']}" if o['detail'] else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
