"""Migrazione Research -> Library su un database finto in memoria (voce 140)."""
import mongomock
from bson import DBRef, ObjectId

from backend.scripts.migrazione_library import detect_state, rename_collection, rename_fields


def old_database():
    db = mongomock.MongoClient().db
    library_id = ObjectId()
    db.researches.insert_one({"_id": library_id, "name": "Tesi"})
    for coll in ("participations", "queries", "invites", "duplicate_groups", "seen_articles"):
        db[coll].insert_one({"research": DBRef("researches", library_id)})
    db.users.insert_one({"api_key_shared_with": {"openalex": [str(library_id)]}})
    return db, library_id


def test_anteprima_non_modifica_nulla():
    db, _ = old_database()
    rename_collection(db, apply=False)
    rename_fields(db, apply=False)
    assert detect_state(db) == "da-migrare"
    assert db.participations.find_one()["research"].collection == "researches"


def test_migrazione_rinomina_collezione_e_riferimenti():
    db, library_id = old_database()
    rename_collection(db, apply=True)
    rename_fields(db, apply=True)

    assert detect_state(db) == "collezione-gia-rinominata"
    assert db.libraries.find_one()["_id"] == library_id
    for coll in ("participations", "queries", "invites", "duplicate_groups", "seen_articles"):
        doc = db[coll].find_one()
        assert "research" not in doc
        assert doc["library"] == DBRef("libraries", library_id)
    # Gli id non cambiano: le condivisioni delle chiavi restano valide.
    assert db.users.find_one()["api_key_shared_with"]["openalex"] == [str(library_id)]


def test_seconda_esecuzione_non_cambia_nulla():
    db, _ = old_database()
    for _ in range(2):
        rename_collection(db, apply=True)
        rename_fields(db, apply=True)
    assert db.libraries.count_documents({}) == 1
    assert db.participations.count_documents({"library": {"$exists": True}}) == 1
