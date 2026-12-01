"""Contatore VISTI: articoli trovati nelle ricerche di una Raccolta e passati
alla deduplicazione, contati una volta sola per tutto il team."""
from datetime import date

import mongomock_motor
import pytest
from beanie import init_beanie

from backend.app.routes.raccolte import (
    AddArticleIn,
    SeenGroupsIn,
    add_article_to_raccolta,
    delete_raccolta,
    get_seen_count,
    record_seen,
)
from backend.app.schemas.models import (
    AddedArticle,
    Article,
    DuplicateGroup,
    Invite,
    Participation,
    Query,
    Library,
    SeenArticle,
    User,
)

ARXIV = {"title": "Selective Inference for Clustering", "doi": "10.48550/arXiv.2610.17458", "authors": ["Anna Bianchi"], "publication_date": "2024-01-01"}
CROSSREF = {"title": "Selective inference for clustering", "doi": "10.1/altra", "authors": ["A. Bianchi"], "publication_date": "2024-03-01"}
OTHER = {"title": "Graph Neural Networks", "authors": ["Mario Rossi"], "publication_date": "2023-01-01"}


@pytest.fixture
async def team():
    client = mongomock_motor.AsyncMongoMockClient()
    await init_beanie(
        database=client.db_name,
        document_models=[User, Library, Participation, AddedArticle, Article, DuplicateGroup, SeenArticle, Query, Invite],
    )
    owner = await User(email="luca@example.com", password="x").insert()
    member = await User(email="amico@example.com", password="x").insert()
    library = await Library(name="Prova", description="", creation_date=date.today(), owner=owner).insert()
    for user in (owner, member):
        await Participation(user=user, library=library, date=date.today()).insert()
    return library, owner, member


def groups(*gs):
    return SeenGroupsIn(groups=[list(g) for g in gs])


async def test_un_gruppo_di_versioni_conta_uno(team):
    library, owner, _ = team
    result = await record_seen(str(library.id), groups([ARXIV, CROSSREF], [OTHER]), owner)
    assert result["count"] == 2
    assert len(await SeenArticle.find_all().to_list()) == 2


async def test_rivisto_da_un_altro_membro_non_conta_di_nuovo(team):
    library, owner, member = team
    await record_seen(str(library.id), groups([ARXIV]), owner)
    # Stessa voce ritrovata da un'altra sorgente, in un'altra ricerca, da un altro membro.
    result = await record_seen(str(library.id), groups([CROSSREF], [ARXIV]), member)
    assert result["count"] == 1


async def test_i_salvati_sono_anche_visti(team):
    library, owner, _ = team
    # Salvato prima che esistesse il contatore: conta comunque come visto.
    await add_article_to_raccolta(str(library.id), AddArticleIn(article={"id": "x1", "source": "ArXiv", **OTHER}), owner)
    assert (await get_seen_count(str(library.id), owner))["count"] == 1
    # Visto dopo: non si conta due volte.
    result = await record_seen(str(library.id), groups([OTHER], [ARXIV]), owner)
    assert result["count"] == 2


async def test_eliminare_la_raccolta_toglie_i_visti(team):
    library, owner, _ = team
    await record_seen(str(library.id), groups([ARXIV], [OTHER]), owner)
    await delete_raccolta(str(library.id), owner)
    assert await SeenArticle.find_all().to_list() == []
