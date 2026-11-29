"""Integrazione con Zotero senza rete: arricchimento (solo campi vuoti), date in
testo libero, scelta della voce bibliografica, ripiego dell'export e messaggio
per l'utente quando il translation-server non risponde. Il server è simulato
con httpx.MockTransport: nessuna chiamata reale."""
from datetime import date

import httpx
import mongomock_motor
import pytest
from beanie import init_beanie

from backend.app.routes import ricerche
from backend.app.routes.ricerche import export_ricerca_articles
from backend.app.schemas.models import AddedArticle, Article, Participation, Research, User
from backend.app.services.utils import zotero
from backend.app.services.utils.zotero import (
    UNREACHABLE_MESSAGE,
    EnrichmentError,
    _parse_date,
    apply_enrichment,
    export_via_translation_server,
    fetch_zotero_metadata,
)

ZOTERO_ITEM = {
    "itemType": "journalArticle",
    "title": "Attention Is All You Need",
    "abstractNote": "Testo da Zotero",
    "publicationTitle": "NeurIPS",
    "DOI": "10.5555/3295222",
    "creators": [{"creatorType": "author", "firstName": "Ashish", "lastName": "Vaswani"}],
    "date": "2017-12-04",
}


REAL_ASYNC_CLIENT = httpx.AsyncClient


def mock_server(monkeypatch, handler):
    """Ogni AsyncClient creato in zotero.py usa il server simulato."""
    def client(**kwargs):
        return REAL_ASYNC_CLIENT(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(zotero.httpx, "AsyncClient", client)


def unreachable(request):
    raise httpx.ConnectError("connessione rifiutata", request=request)


# --- apply_enrichment ---------------------------------------------------------

def test_arricchimento_completa_solo_i_campi_vuoti():
    article = Article(id="http://arxiv.org/abs/1706.03762", title="Attention Is All You Need", abstract="Abstract della sorgente")
    filled = apply_enrichment(article, ZOTERO_ITEM)

    assert filled == ["venue", "doi", "authors", "publication_date"]
    assert article.abstract == "Abstract della sorgente"  # già presente: non sovrascritto
    assert article.venue == "NeurIPS"
    assert article.doi == "10.5555/3295222"
    assert article.authors == ["Ashish Vaswani"]
    assert article.publication_date == date(2017, 12, 4)


def test_arricchimento_ripetuto_non_cambia_nulla():
    article = Article(id="x", title="Attention Is All You Need")
    apply_enrichment(article, ZOTERO_ITEM)
    before = article.model_dump()

    assert apply_enrichment(article, {**ZOTERO_ITEM, "abstractNote": "Altro testo", "DOI": "10.1/altro"}) == []
    assert article.model_dump() == before


# --- _parse_date --------------------------------------------------------------

@pytest.mark.parametrize(
    "raw, expected",
    [
        ("2023-08-15", date(2023, 8, 15)),
        ("2023-08-15T10:00:00Z", date(2023, 8, 15)),
        ("August 2023", date(2023, 1, 1)),
        ("pubblicato nel 1998, ristampa", date(1998, 1, 1)),
        ("", None),
        (None, None),
        ("senza anno", None),
    ],
)
def test_date_in_testo_libero(raw, expected):
    assert _parse_date(raw) == expected


# --- fetch_zotero_metadata ----------------------------------------------------

async def test_prima_voce_bibliografica_vera_e_identificativo_giusto(monkeypatch):
    calls = []

    def handler(request):
        calls.append((request.url.path, request.content.decode()))
        note = {"itemType": "note", "note": "15 pagine, 5 figure"}
        attachment = {"itemType": "attachment", "title": "PDF"}
        return httpx.Response(200, json=[note, attachment, ZOTERO_ITEM])

    mock_server(monkeypatch, handler)
    with_doi = Article(id="x", title="T", doi="10.5555/3295222")
    assert (await fetch_zotero_metadata(with_doi))["title"] == ZOTERO_ITEM["title"]
    url_only = Article(id="https://arxiv.org/abs/1706.03762", title="T")
    await fetch_zotero_metadata(url_only)

    assert calls == [("/search", "10.5555/3295222"), ("/web", "https://arxiv.org/abs/1706.03762")]


async def test_senza_identificativo_errore_esplicito():
    with pytest.raises(EnrichmentError, match="Nessun identificativo"):
        await fetch_zotero_metadata(Article(id="non-un-url", title="T"))


async def test_server_non_raggiungibile_messaggio_pulito(monkeypatch):
    mock_server(monkeypatch, unreachable)
    with pytest.raises(EnrichmentError) as exc_info:
        await fetch_zotero_metadata(Article(id="x", title="T", doi="10.1/x"))

    message = str(exc_info.value)
    assert message == UNREACHABLE_MESSAGE
    assert "http" not in message and "rifiutata" not in message  # né indirizzo né eccezione


# --- export: Zotero o formattatore interno ------------------------------------

async def test_export_via_zotero_restituisce_il_testo_o_none(monkeypatch):
    articles = [Article(id="x", title="T", venue="NeurIPS")]

    mock_server(monkeypatch, lambda request: httpx.Response(200, text="@article{zotero2017,"))
    assert await export_via_translation_server(articles, "bibtex") == "@article{zotero2017,"

    mock_server(monkeypatch, unreachable)
    assert await export_via_translation_server(articles, "bibtex") is None

    mock_server(monkeypatch, lambda request: httpx.Response(500))
    assert await export_via_translation_server(articles, "ris") is None


@pytest.fixture
async def research_with_article():
    client = mongomock_motor.AsyncMongoMockClient()
    await init_beanie(database=client.db_name, document_models=[User, Research, Participation, AddedArticle, Article])
    owner = await User(email="luca@example.com", password="x").insert()
    research = await Research(name="Tesi GNN", description="", creation_date=date.today(), owner=owner).insert()
    participation = await Participation(user=owner, research=research, date=date.today()).insert()
    article = await Article(id="http://arxiv.org/abs/1706.03762", title="Attention Is All You Need", authors=["Ashish Vaswani"], publication_date=date(2017, 6, 12)).insert()
    await AddedArticle(participation=participation, article=article).insert()
    return research, owner


@pytest.mark.parametrize("export_format, internal_marker", [("bibtex", "@misc{vaswani2017"), ("ris", "TY  - GEN")])
async def test_export_ripiega_sul_formattatore_interno(monkeypatch, research_with_article, export_format, internal_marker):
    research, owner = research_with_article
    mock_server(monkeypatch, unreachable)

    response = await export_ricerca_articles(str(research.id), export_format, owner)
    assert response.status_code == 200
    assert internal_marker in response.body.decode()


async def test_export_usa_il_testo_di_zotero_se_risponde(monkeypatch, research_with_article):
    research, owner = research_with_article
    mock_server(monkeypatch, lambda request: httpx.Response(200, text="TESTO DI ZOTERO"))

    response = await export_ricerca_articles(str(research.id), "bibtex", owner)
    assert response.body.decode() == "TESTO DI ZOTERO"
    assert ricerche.export_via_translation_server is export_via_translation_server  # nessun finto export sostituito
