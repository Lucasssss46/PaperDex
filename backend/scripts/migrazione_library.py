"""Migrazione del database per la rinomina Research -> Library (voce 140 del registro).

    collezione researches -> libraries

e dei campi che la referenziano:

    participations.research    -> participations.library
    queries.research           -> queries.library
    invites.research           -> invites.library
    duplicate_groups.research  -> duplicate_groups.library
    seen_articles.research     -> seen_articles.library

I Link di Beanie sono salvati come DBRef, che contengono anche il nome della
collezione: vanno aggiornati insieme al nome del campo. Gli id delle Raccolte
non cambiano, quindi users.api_key_shared_with resta valido così com'è.

Uso (dalla root del progetto, con il venv attivo):

    python -m backend.scripts.migrazione_library           # solo anteprima
    python -m backend.scripts.migrazione_library --apply   # esegue

Il database è quello indicato da MONGODB_DB in backend/.env (predefinito
"PaperDex"), lo stesso usato dall'applicazione. Prima di modificare qualcosa,
--apply salva una copia JSON delle collezioni coinvolte in
backend/scripts/backup_migrazione/. Lo script è idempotente: se la migrazione
è già stata fatta, non modifica nulla.
"""

import argparse
import os
import sys
from datetime import datetime
from pathlib import Path

from bson import DBRef, json_util
from dotenv import load_dotenv
from pymongo import MongoClient

# (collezione, campo vecchio, campo nuovo)
FIELD_RENAMES = [
    ("participations", "research", "library"),
    ("queries", "research", "library"),
    ("invites", "research", "library"),
    ("duplicate_groups", "research", "library"),
    ("seen_articles", "research", "library"),
]

BACKUP_COLLECTIONS = ["researches", "libraries", "participations", "queries", "invites", "duplicate_groups", "seen_articles"]


def detect_state(db) -> str:
    names = set(db.list_collection_names())
    if "researches" in names:
        return "da-migrare"
    if "libraries" in names:
        return "collezione-gia-rinominata"
    return "sconosciuto"


def backup(db, folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"backup_library_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    names = set(db.list_collection_names())
    dump = {name: list(db[name].find()) for name in BACKUP_COLLECTIONS if name in names}
    path.write_text(json_util.dumps(dump, indent=2), encoding="utf-8")
    return path


def rename_collection(db, apply: bool) -> None:
    state = detect_state(db)
    print(f"Stato: {state}")
    if state == "collezione-gia-rinominata":
        print("  collezione già rinominata, salto questo passo")
        return
    if state != "da-migrare":
        sys.exit("Né 'researches' né 'libraries' trovate: database inatteso, mi fermo.")
    if "libraries" in set(db.list_collection_names()):
        if db.libraries.count_documents({}) > 0:
            sys.exit("Esistono sia 'researches' sia una 'libraries' non vuota: stato misto, mi fermo.")
        print("  rimuovo la collezione 'libraries' vuota creata dal nuovo codice")
        if apply:
            db.libraries.drop()
    print(f"  researches -> libraries ({db.researches.count_documents({})} documenti)")
    if apply:
        db.researches.rename("libraries")


def rename_fields(db, apply: bool) -> None:
    for coll, old, new in FIELD_RENAMES:
        docs = list(db[coll].find({old: {"$exists": True}}))
        print(f"  {coll}.{old} -> {coll}.{new}: {len(docs)} documenti")
        if not apply:
            continue
        for doc in docs:
            value = doc[old]
            ref_id = value.id if isinstance(value, DBRef) else value
            db[coll].update_one(
                {"_id": doc["_id"]},
                {"$set": {new: DBRef("libraries", ref_id)}, "$unset": {old: ""}},
            )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--apply", action="store_true", help="esegue la migrazione (senza: solo anteprima)")
    args = parser.parse_args()

    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
    url = os.getenv("MONGODB_URL")
    if not url:
        sys.exit("MONGODB_URL non trovato in backend/.env")
    db_name = os.getenv("MONGODB_DB", "PaperDex")

    db = MongoClient(url)[db_name]
    print(f"Database: {db_name}")

    if args.apply:
        path = backup(db, Path(__file__).resolve().parent / "backup_migrazione")
        print(f"Backup salvato in {path}")
    else:
        print("ANTEPRIMA: nessuna modifica. Rilancia con --apply per eseguire.")

    rename_collection(db, args.apply)
    print("Campi:")
    rename_fields(db, args.apply)
    print("Fatto." if args.apply else "Fine anteprima.")


if __name__ == "__main__":
    main()
