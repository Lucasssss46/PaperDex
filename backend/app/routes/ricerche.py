import logging
import asyncio
import re
from datetime import date
from typing import Any, Dict, List, Optional

from beanie.operators import Or
from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, EmailStr

from backend.app.routes.utenti import create_action_token, get_current_user
from backend.app.schemas.models import AddedArticle, Article, DuplicateGroup, Invite, Research, Query, Participation, SeenArticle, User
from backend.app.services.utils.dedup import DEFAULT_SOURCE_PRIORITY, are_duplicates, pick_preferred, seen_keys
from backend.app.services.utils.email import EmailSendError, FRONTEND_URL, build_invite_email, send_email
from backend.app.services.utils.export import EXPORT_FORMATS, EXPORTERS
from backend.app.services.utils.versioning import check_for_new_version
from backend.app.services.utils.zotero import (
    EnrichmentError,
    apply_enrichment,
    export_via_translation_server,
    fetch_zotero_metadata,
)

router = APIRouter()


class RicercaCreate(BaseModel):
    name: str
    description: str = ""


def serialize_research(research: Research) -> dict:
    return {
        "id": str(research.id),
        "name": research.name,
        "description": research.description,
        "creation_date": str(research.creation_date),
    }


# `fetch_links=True` sulle query qui sotto va in errore con la combinazione
# beanie/pymongo installata (TypeError su un cursore di aggregate() non
# awaitabile). Confrontiamo quindi gli id tramite `link.ref.id`, disponibile
# senza risolvere il link (una query in meno, oltretutto).
def linked_id(link) -> str:
    return str(link.ref.id)


async def find_my_participation(research_id: str, user_id: str) -> Optional[Participation]:
    """Participation (partecipazione) dell'utente in un progetto, o None se non ne
    fa parte (o l'ha lasciata). Fattorizzato perché usato da più endpoint del
    flusso di deduplicazione, oltre che qui sotto."""
    all_participations = await Participation.find_all().to_list()
    return next(
        (
            r
            for r in all_participations
            if linked_id(r.research) == research_id and linked_id(r.user) == user_id and r.active
        ),
        None,
    )


async def find_cross_session_duplicate(
    research_id: str, candidates: List[Article], exclude_ids: set[str]
) -> Optional[tuple[Article, AddedArticle]]:
    """Cerca, tra gli articoli GIÀ salvati in questa Ricerca (research-wide: a
    prescindere da quale membro li abbia aggiunti o in quale sessione di
    ricerca), uno che risulti duplicato (are_duplicates) di uno dei
    `candidates` appena aggiunti. Il dedup "normale" raggruppa solo i
    risultati di un'unica ricerca (services/utils/dedup.group_articles): due
    versioni dello stesso articolo trovate in ricerche diverse, mai confrontate
    tra loro, finirebbero salvate come voci distinte senza questo controllo.
    Confronto O(n) contro i soli articoli già salvati (non O(n²) su tutta la
    storia, che servirebbe solo per riraggruppare tutto da capo): economico
    anche per Ricerche con molti salvati, eseguibile ad ogni aggiunta."""
    all_participations = await Participation.find_all().to_list()
    related_participation_ids = {str(r.id) for r in all_participations if linked_id(r.research) == research_id}

    all_added = await AddedArticle.find_all().to_list()
    research_added = [a for a in all_added if linked_id(a.participation) in related_participation_ids]

    seen_ids: set[str] = set()
    for added in research_added:
        article_id = linked_id(added.article)
        if article_id in seen_ids or article_id in exclude_ids:
            continue
        seen_ids.add(article_id)

        saved_article = await Article.get(article_id)
        if saved_article is None:
            continue
        if any(are_duplicates(candidate, saved_article) for candidate in candidates):
            return saved_article, added

    return None


async def find_saved_in_research(research_id: str, article_ids: set[str]) -> Optional[AddedArticle]:
    """L'AddedArticle con cui uno di questi articoli (stesso id) è già salvato
    nella Ricerca, da qualunque membro. find_cross_session_duplicate esclude
    di proposito gli stessi id, e il controllo per partecipazione vede solo le
    aggiunte di chi sta aggiungendo: senza questo, due membri che aggiungono
    lo stesso articolo creavano due voci (doppione nell'Overview e nell'export)."""
    all_participations = await Participation.find_all().to_list()
    related_participation_ids = {str(r.id) for r in all_participations if linked_id(r.research) == research_id}
    all_added = await AddedArticle.find_all().to_list()
    return next(
        (
            a
            for a in all_added
            if linked_id(a.participation) in related_participation_ids and linked_id(a.article) in article_ids
        ),
        None,
    )


ALREADY_PRESENT_MESSAGE = "Articolo già presente nella Ricerca"


async def attach_as_duplicate_alternatives(
    research: Research, anchor_added: AddedArticle, anchor_article_id: str, new_alternative_ids: List[str]
) -> None:
    """Aggiunge `new_alternative_ids` come alternative del DuplicateGroup
    ancorato a `anchor_added` (lo crea se non esiste ancora), consultabili in
    seguito nella tab Deduplicazione. Fattorizzata da add_article_group_to_ricerca
    perché la stessa logica di "estendi o crea il gruppo" serve anche quando
    il duplicato viene scoperto tra ricerche diverse, non solo tra i membri
    di uno stesso gruppo appena calcolato.

    `anchor_article_id` va passato esplicitamente dal chiamante (che lo
    conosce già) invece di essere derivato da `anchor_added.article`: per un
    AddedArticle appena creato in questa stessa richiesta (non ancora
    ricaricato dal database), quel campo è ancora l'oggetto Article passato al
    costruttore, non un Link risolvibile con `.ref.id` come `linked_id` si
    aspetta."""
    new_alternative_ids = [aid for aid in new_alternative_ids if aid != anchor_article_id]
    if not new_alternative_ids:
        return

    all_groups = await DuplicateGroup.find_all().to_list()
    existing_group = next(
        (
            g
            for g in all_groups
            if linked_id(g.research) == str(research.id) and linked_id(g.added_article) == str(anchor_added.id)
        ),
        None,
    )
    if existing_group is not None:
        existing_group.alternative_ids = list(dict.fromkeys(existing_group.alternative_ids + new_alternative_ids))
        await existing_group.save()
    else:
        await DuplicateGroup(research=research, added_article=anchor_added, alternative_ids=new_alternative_ids).insert()


@router.post("/ricerche")
async def create_ricerca(data: RicercaCreate, current_user: User = Depends(get_current_user)):
    research = Research(
        name=data.name,
        description=data.description,
        creation_date=date.today(),
        owner=current_user,
    )
    await research.insert()

    # Il creatore partecipa automaticamente alla propria ricerca.
    participation = Participation(user=current_user, research=research, date=date.today())
    await participation.insert()

    return serialize_research(research)


@router.get("/ricerche")
async def list_ricerche(current_user: User = Depends(get_current_user)):
    my_id = str(current_user.id)

    all_researches = await Research.find_all().to_list()
    mine = [p for p in all_researches if linked_id(p.owner) == my_id]

    all_participations = await Participation.find_all().to_list()
    my_research_ids = {linked_id(r.research) for r in all_participations if linked_id(r.user) == my_id and r.active}
    participating = [p for p in all_researches if str(p.id) in my_research_ids and linked_id(p.owner) != my_id]

    return {
        "mine": [serialize_research(p) for p in mine],
        "participating": [serialize_research(p) for p in participating],
    }


async def require_access(research: Research, current_user: User) -> None:
    if linked_id(research.owner) == str(current_user.id):
        return
    all_participations = await Participation.find_all().to_list()
    participates = any(
        linked_id(r.research) == str(research.id) and linked_id(r.user) == str(current_user.id) and r.active
        for r in all_participations
    )
    if not participates:
        raise HTTPException(status_code=403, detail="Non partecipi a questa ricerca")


@router.get("/ricerche/{ricerca_id}")
async def get_ricerca(ricerca_id: str, current_user: User = Depends(get_current_user)):
    research = await Research.get(ricerca_id)
    if research is None:
        raise HTTPException(status_code=404, detail="Ricerca non trovata")

    await require_access(research, current_user)

    return serialize_research(research)


# Limite di pagina fisso: una ricerca bibliografica realisticamente raccoglie
# decine o al più qualche centinaio di articoli, non decine di migliaia — 20 per
# pagina restano scorribili a colpo d'occhio senza appesantire risposta/resa.
DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 50


@router.get("/ricerche/{ricerca_id}/articoli")
async def list_ricerca_articles(
    ricerca_id: str,
    current_user: User = Depends(get_current_user),
    page: int = 1,
    page_size: int = DEFAULT_PAGE_SIZE,
):
    research = await Research.get(ricerca_id)
    if research is None:
        raise HTTPException(status_code=404, detail="Ricerca non trovata")

    await require_access(research, current_user)

    page = max(page, 1)
    page_size = min(max(page_size, 1), MAX_PAGE_SIZE)

    all_participations = await Participation.find_all().to_list()
    related_participation_ids = {str(r.id) for r in all_participations if linked_id(r.research) == str(research.id)}

    all_added = await AddedArticle.find_all().to_list()
    my_added = [a for a in all_added if linked_id(a.participation) in related_participation_ids]
    # Gli ObjectId di Mongo sono monotonicamente crescenti nel tempo: bastano
    # per ordinare dal più recente senza un campo timestamp dedicato.
    my_added.sort(key=lambda a: str(a.id), reverse=True)

    total = len(my_added)
    start = (page - 1) * page_size
    page_items = my_added[start : start + page_size]

    articles = []
    for added in page_items:
        article = await Article.get(added.article.ref.id)
        if article is not None:
            articles.append(article)

    return {
        "count": total,
        "page": page,
        "page_size": page_size,
        "total_pages": max((total + page_size - 1) // page_size, 1),
        "articles": [a.model_dump() for a in articles],
    }


@router.get("/ricerche/{ricerca_id}/export")
async def export_ricerca_articles(
    ricerca_id: str, format: str, current_user: User = Depends(get_current_user)
):
    if format not in EXPORT_FORMATS:
        raise HTTPException(
            status_code=422, detail="Formato di esportazione non riconosciuto."
        )

    research = await Research.get(ricerca_id)
    if research is None:
        raise HTTPException(status_code=404, detail="Ricerca non trovata")

    await require_access(research, current_user)

    all_participations = await Participation.find_all().to_list()
    related_participation_ids = {str(r.id) for r in all_participations if linked_id(r.research) == str(research.id)}

    all_added = await AddedArticle.find_all().to_list()
    my_added = [a for a in all_added if linked_id(a.participation) in related_participation_ids]

    # Un articolo per id anche se salvato da più membri (dati salvati prima del
    # controllo in find_saved_in_research), altrimenti esce due volte nel file.
    articles = []
    for article_id in dict.fromkeys(added.article.ref.id for added in my_added):
        article = await Article.get(article_id)
        if article is not None:
            articles.append(article)

    content_type, extension = EXPORT_FORMATS[format]

    # BibTeX/RIS: prova prima gli export translator di Zotero (più maturi
    # dei nostri sui casi limite), con il nostro formattatore come fallback
    # se il translation-server è irraggiungibile o in errore — mai far
    # dipendere l'export, sempre disponibile finora, da un servizio Docker
    # opzionale che potrebbe essere giù.
    content = None
    if format in ("bibtex", "ris"):
        content = await export_via_translation_server(articles, format)
    if content is None:
        content = EXPORTERS[format](articles)

    # Slug dal nome della Ricerca per un nome file leggibile, invece del solo
    # id Mongo: non deve contenere caratteri che rompano l'header o il
    # filesystem di chi lo scarica.
    slug = re.sub(r"[^a-z0-9]+", "-", research.name.lower()).strip("-") or "ricerca"
    filename = f"{slug}.{extension}"

    return Response(
        content=content,
        media_type=content_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/ricerche/{ricerca_id}/cronologia")
async def list_ricerca_cronologia(
    ricerca_id: str,
    current_user: User = Depends(get_current_user),
    page: int = 1,
    page_size: int = DEFAULT_PAGE_SIZE,
):
    research = await Research.get(ricerca_id)
    if research is None:
        raise HTTPException(status_code=404, detail="Ricerca non trovata")

    await require_access(research, current_user)

    page = max(page, 1)
    page_size = min(max(page_size, 1), MAX_PAGE_SIZE)

    all_participations = await Participation.find_all().to_list()
    related_participations = {str(r.id): r for r in all_participations if linked_id(r.research) == str(research.id)}

    all_added = await AddedArticle.find_all().to_list()
    my_added = [a for a in all_added if linked_id(a.participation) in related_participations]
    # Stesso trucco di /articoli: gli ObjectId sono monotonicamente crescenti nel
    # tempo, quindi bastano sia per ordinare dal più recente sia per ricavare
    # un timestamp reale (`generation_time`) senza un campo dedicato — e "chi"
    # ha aggiunto l'articolo è già ricavabile da `participation.user`, la Participation
    # con cui è stato inserito (una Participation è la partecipazione di un
    # singolo utente a una Ricerca), senza bisogno di un campo separato.
    my_added.sort(key=lambda a: str(a.id), reverse=True)

    total = len(my_added)
    start = (page - 1) * page_size
    page_items = my_added[start : start + page_size]

    entries = []
    for added in page_items:
        article = await Article.get(added.article.ref.id)
        participation = related_participations.get(linked_id(added.participation))
        added_by = await User.get(participation.user.ref.id) if participation is not None else None
        entries.append(
            {
                "id": str(added.id),
                "article_title": article.title if article is not None else None,
                "added_by": added_by.name if added_by is not None else "Utente rimosso",
                "added_at": added.id.generation_time.isoformat(),
            }
        )

    return {
        "count": total,
        "page": page,
        "page_size": page_size,
        "total_pages": max((total + page_size - 1) // page_size, 1),
        "entries": entries,
    }


def serialize_query(query: Query) -> dict:
    return {
        "id": str(query.id),
        "name": query.name,
        "keyword_include": query.keyword_include,
        "keyword_exclude": query.keyword_exclude,
        "author": query.author,
        "year_start": query.year_start,
        "year_end": query.year_end,
        "journal": query.journal,
        "depth": query.depth,
        "sources": query.sources,
    }


@router.get("/ricerche/{ricerca_id}/query")
async def list_ricerca_queries(ricerca_id: str, current_user: User = Depends(get_current_user)):
    research = await Research.get(ricerca_id)
    if research is None:
        raise HTTPException(status_code=404, detail="Ricerca non trovata")

    await require_access(research, current_user)

    all_queries = await Query.find_all().to_list()
    my_queries = [q for q in all_queries if linked_id(q.research) == str(research.id)]
    # Più recenti prima, stesso trucco ObjectId usato altrove in questo file.
    my_queries.sort(key=lambda q: str(q.id), reverse=True)

    return {"queries": [serialize_query(q) for q in my_queries]}


class QueryCreate(BaseModel):
    name: str
    keyword_include: Optional[List[List[str]]] = None
    keyword_exclude: Optional[List[str]] = None
    author: Optional[List[str]] = None
    year_start: Optional[int] = None
    year_end: Optional[int] = None
    journal: Optional[List[str]] = None
    depth: str = "media"
    sources: Optional[List[str]] = None


def _query_criteria(obj) -> tuple:
    """Solo i campi che definiscono la ricerca vera e propria (non `name`,
    autogenerato dagli stessi criteri e quindi ridondante come chiave di
    confronto): due query con questi campi identici rappresentano la stessa
    ricerca ripetuta."""
    return (
        obj.keyword_include,
        obj.keyword_exclude,
        obj.author,
        obj.year_start,
        obj.year_end,
        obj.journal,
        obj.depth,
        obj.sources,
    )


@router.post("/ricerche/{ricerca_id}/query")
async def create_ricerca_query(
    ricerca_id: str, data: QueryCreate, current_user: User = Depends(get_current_user)
):
    research = await Research.get(ricerca_id)
    if research is None:
        raise HTTPException(status_code=404, detail="Ricerca non trovata")

    # Chiunque partecipi (non solo il proprietario) può salvare una query: è
    # condivisa con tutta la Ricerca, coerente con Team/Cronologia.
    await require_access(research, current_user)

    name = data.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Il nome della query è obbligatorio")

    # Ripetere la stessa ricerca (es. il salvataggio automatico alla prima
    # aggiunta di un articolo, in routes/ricerca.py lato frontend) non deve
    # accumulare doppioni identici in "Query salvate": se una query con
    # esattamente questi criteri esiste già per la Ricerca, si riusa quella
    # invece di crearne una nuova.
    all_queries = await Query.find_all().to_list()
    existing = next(
        (
            q
            for q in all_queries
            if linked_id(q.research) == str(research.id) and _query_criteria(q) == _query_criteria(data)
        ),
        None,
    )
    if existing is not None:
        return serialize_query(existing)

    query = Query(
        research=research,
        name=name,
        keyword_include=data.keyword_include,
        keyword_exclude=data.keyword_exclude,
        author=data.author,
        year_start=data.year_start,
        year_end=data.year_end,
        journal=data.journal,
        depth=data.depth,
        sources=data.sources,
    )
    await query.insert()

    return serialize_query(query)


@router.get("/ricerche/{ricerca_id}/team")
async def list_ricerca_team(ricerca_id: str, current_user: User = Depends(get_current_user)):
    research = await Research.get(ricerca_id)
    if research is None:
        raise HTTPException(status_code=404, detail="Ricerca non trovata")

    await require_access(research, current_user)

    # Il proprietario fa sempre parte del team, anche se per qualche motivo
    # non avesse (più) una Participation propria collegata alla Ricerca.
    members = {}
    owner = await User.get(research.owner.ref.id)
    if owner is not None:
        members[str(owner.id)] = {
            "id": str(owner.id),
            "name": owner.name,
            "email": owner.email,
            "is_owner": True,
        }

    all_participations = await Participation.find_all().to_list()
    for r in all_participations:
        if linked_id(r.research) != str(research.id) or not r.active:
            continue
        user_id = linked_id(r.user)
        if user_id in members:
            continue
        user = await User.get(user_id)
        if user is not None:
            members[user_id] = {"id": str(user.id), "name": user.name, "email": user.email, "is_owner": False}

    return {
        "members": list(members.values()),
        # Così il frontend sa se mostrare il form di invito senza dover
        # ricavarlo confrontando la propria identità con la lista dei membri.
        "is_owner": linked_id(research.owner) == str(current_user.id),
    }


@router.delete("/ricerche/{ricerca_id}/team/{user_id}")
async def remove_team_member(ricerca_id: str, user_id: str, current_user: User = Depends(get_current_user)):
    research = await Research.get(ricerca_id)
    if research is None:
        raise HTTPException(status_code=404, detail="Ricerca non trovata")
    if linked_id(research.owner) != str(current_user.id):
        raise HTTPException(status_code=403, detail="Solo il proprietario può rimuovere membri")
    if user_id == linked_id(research.owner):
        raise HTTPException(status_code=400, detail="Il proprietario non può rimuovere se stesso")

    all_participations = await Participation.find_all().to_list()
    to_remove = [
        r
        for r in all_participations
        if linked_id(r.research) == str(research.id) and linked_id(r.user) == user_id and r.active
    ]
    if not to_remove:
        raise HTTPException(status_code=404, detail="Utente non nel team di questa ricerca")

    # Gli articoli già aggiunti da questo membro restano nella Ricerca (sono un
    # contributo condiviso, non suoi personalmente, coerente con "Query
    # salvate"). La partecipazione non si cancella ma si chiude con la data di
    # uscita: gli AddedArticle continuano a puntare a una Participation
    # esistente (niente riferimenti orfani) e la Cronologia sa ancora chi li
    # ha aggiunti. Prima la si cancellava, e i suoi articoli sparivano dalla
    # Ricerca perché nessuna partecipazione li collegava più (voce 126).
    for r in to_remove:
        r.left_on = date.today()
        await r.save()

    return {"message": "Membro rimosso dal team"}


@router.post("/ricerche/{ricerca_id}/leave")
async def leave_ricerca(ricerca_id: str, current_user: User = Depends(get_current_user)):
    """Azione self-service simmetrica a remove_team_member: un membro (non il
    proprietario) può abbandonare una Ricerca di propria iniziativa, senza
    passare dal proprietario."""
    research = await Research.get(ricerca_id)
    if research is None:
        raise HTTPException(status_code=404, detail="Ricerca non trovata")
    if linked_id(research.owner) == str(current_user.id):
        raise HTTPException(status_code=400, detail="Il proprietario non può abbandonare la propria Ricerca")

    all_participations = await Participation.find_all().to_list()
    my_participations = [
        r
        for r in all_participations
        if linked_id(r.research) == str(research.id) and linked_id(r.user) == str(current_user.id) and r.active
    ]
    if not my_participations:
        raise HTTPException(status_code=403, detail="Non partecipi a questa ricerca")

    # Stessa scelta di remove_team_member: gli articoli già aggiunti restano nella
    # Ricerca come contributo condiviso, la partecipazione si chiude con la
    # data di uscita invece di essere cancellata.
    for r in my_participations:
        r.left_on = date.today()
        await r.save()

    return {"message": "Hai abbandonato la Ricerca"}


class InviteCreate(BaseModel):
    email: EmailStr


@router.post("/ricerche/{ricerca_id}/invite")
async def invite_to_ricerca(ricerca_id: str, data: InviteCreate, current_user: User = Depends(get_current_user)):
    research = await Research.get(ricerca_id)
    if research is None:
        raise HTTPException(status_code=404, detail="Ricerca non trovata")
    if linked_id(research.owner) != str(current_user.id):
        raise HTTPException(status_code=403, detail="Solo il proprietario può invitare nuovi membri")

    email = data.email.strip()
    if email == current_user.email:
        raise HTTPException(status_code=400, detail="Non puoi invitare te stesso")

    existing_user = await User.find_one(Or(User.email == email, User.additional_emails == email))
    if existing_user is not None:
        if linked_id(research.owner) == str(existing_user.id):
            raise HTTPException(status_code=400, detail="È già il proprietario di questa ricerca")
        all_participations = await Participation.find_all().to_list()
        already_participant = any(
            linked_id(r.research) == str(research.id) and linked_id(r.user) == str(existing_user.id) and r.active
            for r in all_participations
        )
        if already_participant:
            raise HTTPException(status_code=400, detail="È già nel team di questa ricerca")

    # Un invito pendente esistente per la stessa combinazione viene riusato
    # (rimandando l'email con un token fresco) invece di accumularne uno
    # nuovo ad ogni click su "Invita".
    all_invites = await Invite.find_all().to_list()
    invite = next(
        (
            i
            for i in all_invites
            if linked_id(i.research) == str(research.id) and i.receiver_email == email and i.state == "pending"
        ),
        None,
    )
    if invite is None:
        invite = Invite(sender=current_user, receiver_email=email, research=research, state="pending", date_sent=date.today())
        await invite.insert()

    token = create_action_token(email, "invite", expires_hours=24 * 7, invite_id=str(invite.id))
    accept_url = f"{FRONTEND_URL}/inviti/accetta?token={token}"
    subject, html = build_invite_email(current_user.name, research.name, accept_url)
    # A differenza delle notifiche di cambio password, qui l'invio è l'intera
    # azione richiesta: se fallisce, chi invita deve saperlo con un errore
    # leggibile (non un log silenzioso, ma nemmeno un 500 grezzo).
    try:
        await asyncio.to_thread(send_email, email, subject, html)
    except EmailSendError as e:
        # Il motivo tecnico (SMTP) resta nei log, l'utente riceve una frase chiara.
        logging.error(f"Invio dell'invito a {email} fallito: {e}")
        raise HTTPException(status_code=502, detail="Non è stato possibile inviare l'email di invito. Riprova tra qualche minuto.")

    return {"message": "Invito inviato"}


@router.get("/ricerche/{ricerca_id}/invites")
async def list_ricerca_invites(ricerca_id: str, current_user: User = Depends(get_current_user)):
    research = await Research.get(ricerca_id)
    if research is None:
        raise HTTPException(status_code=404, detail="Ricerca non trovata")
    if linked_id(research.owner) != str(current_user.id):
        raise HTTPException(status_code=403, detail="Solo il proprietario può vedere gli inviti mandati")

    all_invites = await Invite.find_all().to_list()
    related = [i for i in all_invites if linked_id(i.research) == str(research.id)]
    # Più recenti prima, stesso trucco ObjectId usato altrove in questo file.
    related.sort(key=lambda i: str(i.id), reverse=True)

    return {
        "invites": [
            {
                "id": str(i.id),
                "receiver_email": i.receiver_email,
                "state": i.state,
                "date_sent": i.date_sent.isoformat(),
            }
            for i in related
        ]
    }


@router.delete("/ricerche/{ricerca_id}")
async def delete_ricerca(ricerca_id: str, current_user: User = Depends(get_current_user)):
    research = await Research.get(ricerca_id)
    if research is None:
        raise HTTPException(status_code=404, detail="Ricerca non trovata")
    if linked_id(research.owner) != str(current_user.id):
        raise HTTPException(status_code=403, detail="Solo il proprietario può eliminare questa ricerca")

    all_participations = await Participation.find_all().to_list()
    related_participations = [r for r in all_participations if linked_id(r.research) == str(research.id)]

    if related_participations:
        related_ids = {str(r.id) for r in related_participations}
        all_added = await AddedArticle.find_all().to_list()
        for added in all_added:
            if linked_id(added.participation) in related_ids:
                await added.delete()
        for participation in related_participations:
            await participation.delete()

    all_queries = await Query.find_all().to_list()
    for query in all_queries:
        if linked_id(query.research) == str(research.id):
            await query.delete()

    all_invites = await Invite.find_all().to_list()
    for invite in all_invites:
        if linked_id(invite.research) == str(research.id):
            await invite.delete()

    all_groups = await DuplicateGroup.find_all().to_list()
    for group in all_groups:
        if linked_id(group.research) == str(research.id):
            await group.delete()

    for seen in await SeenArticle.find_all().to_list():
        if linked_id(seen.research) == str(research.id):
            await seen.delete()

    # Condivisioni delle chiavi API verso questa Ricerca (dizionario
    # source_id -> lista di id di Research): senza questa pulizia resterebbero
    # id di una Ricerca che non esiste più.
    research_id = str(research.id)
    all_users = await User.find_all().to_list()
    for user in all_users:
        if not any(research_id in ids for ids in user.api_key_shared_with.values()):
            continue
        user.api_key_shared_with = {
            source: [i for i in ids if i != research_id] for source, ids in user.api_key_shared_with.items()
        }
        await user.save()

    await research.delete()
    return {"message": "Ricerca eliminata"}


class AddArticleIn(BaseModel):
    article: Dict[str, Any]


@router.post("/ricerche/{ricerca_id}/articoli")
async def add_article_to_ricerca(
    ricerca_id: str, data: AddArticleIn, current_user: User = Depends(get_current_user)
):
    research = await Research.get(ricerca_id)
    if research is None:
        raise HTTPException(status_code=404, detail="Ricerca non trovata")

    all_participations = await Participation.find_all().to_list()
    my_participation = next(
        (
            r
            for r in all_participations
            if linked_id(r.research) == str(research.id) and linked_id(r.user) == str(current_user.id) and r.active
        ),
        None,
    )
    if my_participation is None:
        raise HTTPException(status_code=403, detail="Non partecipi a questa ricerca")

    article = await Article.get(data.article.get("id"))
    if article is None:
        article = Article(**data.article)
        await article.insert()

    if await find_saved_in_research(str(research.id), {article.id}) is not None:
        return {"message": ALREADY_PRESENT_MESSAGE, "already_present": True}

    cross_match = await find_cross_session_duplicate(str(research.id), [article], exclude_ids={article.id})
    if cross_match is None:
        await AddedArticle(participation=my_participation, article=article).insert()
        return {"message": "Articolo aggiunto alla ricerca"}

    # Un articolo equivalente (sorgente diversa, stesso articolo) risulta già
    # salvato da una ricerca precedente: non diventa una seconda voce
    # "primaria" tra i salvati, ma un'alternativa nel suo DuplicateGroup —
    # stessa scelta già fatta per i duplicati trovati dentro un'unica ricerca.
    duplicate_of, duplicate_added = cross_match
    await attach_as_duplicate_alternatives(research, duplicate_added, duplicate_of.id, [article.id])

    return {
        "message": "Un articolo equivalente era già salvato in questa Ricerca: aggiunto come alternativa nella tab Deduplicazione",
        "duplicate_of": duplicate_of.id,
    }


# `:path` per accettare l'id articolo così com'è: per molte sorgenti è una URL
# intera (es. "http://arxiv.org/abs/..."), con "/" che altrimenti verrebbe
# spezzata su più segmenti di path (stesso motivo di remove_article_from_ricerca).
@router.post("/ricerche/{ricerca_id}/articoli/{article_id:path}/enrich")
async def enrich_article(ricerca_id: str, article_id: str, current_user: User = Depends(get_current_user)):
    research = await Research.get(ricerca_id)
    if research is None:
        raise HTTPException(status_code=404, detail="Ricerca non trovata")

    # Non distruttiva (riempie solo campi vuoti, non sovrascrive nulla):
    # aperta a chiunque partecipi, non solo al proprietario — stessa apertura
    # di add_article_to_ricerca.
    await require_access(research, current_user)

    article = await Article.get(article_id)
    if article is None:
        raise HTTPException(status_code=404, detail="Articolo non trovato")

    try:
        item = await fetch_zotero_metadata(article)
    except EnrichmentError as e:
        raise HTTPException(status_code=502, detail=str(e))

    filled_fields = apply_enrichment(article, item)
    if filled_fields:
        await article.save()

    return {"article": article.model_dump(), "filled_fields": filled_fields}


class ArticleSelectionIn(BaseModel):
    # Articoli spuntati nell'Overview: None (o body assente) = tutti quelli della Ricerca.
    article_ids: Optional[List[str]] = None


def only_selected(added_list: list, selection: Optional[ArticleSelectionIn]) -> list:
    if selection is None or selection.article_ids is None:
        return added_list
    wanted = set(selection.article_ids)
    return [a for a in added_list if linked_id(a.article) in wanted]


@router.post("/ricerche/{ricerca_id}/articoli/enrich-all")
async def enrich_all_articles(
    ricerca_id: str,
    selection: Optional[ArticleSelectionIn] = None,
    current_user: User = Depends(get_current_user),
):
    """Come enrich_article, ma per tutti gli articoli salvati della Ricerca
    in un colpo solo — non solo la pagina corrente di /articoli (che è
    paginata): stessa query "tutti gli AddedArticle della Ricerca" già usata
    da export_ricerca_articles. Un articolo che fallisce (nessun
    identificativo, dato non trovato...) non deve bloccare gli altri, stessa
    filosofia resiliente di search_all_sources — l'errore viene raccolto e
    restituito, non propagato."""
    research = await Research.get(ricerca_id)
    if research is None:
        raise HTTPException(status_code=404, detail="Ricerca non trovata")

    await require_access(research, current_user)

    all_participations = await Participation.find_all().to_list()
    related_participation_ids = {str(r.id) for r in all_participations if linked_id(r.research) == str(research.id)}
    all_added = await AddedArticle.find_all().to_list()
    my_added = [a for a in all_added if linked_id(a.participation) in related_participation_ids]

    my_added = only_selected(my_added, selection)

    enriched = []
    errors = []
    seen_article_ids = set()
    for added in my_added:
        article_id = linked_id(added.article)
        if article_id in seen_article_ids:
            # Stesso articolo aggiunto da più membri separatamente (un
            # AddedArticle a testa, come già gestito da remove_article_from_ricerca):
            # arricchirlo due volte nello stesso giro non serve a nulla.
            continue
        seen_article_ids.add(article_id)

        article = await Article.get(article_id)
        if article is None:
            continue
        try:
            item = await fetch_zotero_metadata(article)
        except EnrichmentError as e:
            errors.append({"article_id": article.id, "title": article.title, "detail": str(e)})
            continue

        filled_fields = apply_enrichment(article, item)
        if filled_fields:
            await article.save()
            enriched.append({"article": article.model_dump(), "filled_fields": filled_fields})

    return {
        "total": len(seen_article_ids),
        "enriched": enriched,
        "errors": errors,
    }


@router.post("/ricerche/{ricerca_id}/articoli/{article_id:path}/check-version")
async def check_article_version(ricerca_id: str, article_id: str, current_user: User = Depends(get_current_user)):
    """Controllo manuale (non ancora automatico/periodico — richiesto così
    per ora, vedi docs/monitoraggio-versioni-e-query.md) di una nuova
    versione per un singolo articolo già salvato: prima una revisione della
    stessa fonte (es. un aggiornamento arXiv), poi — solo se l'articolo non
    ha ancora un DOI di editore — una ricerca mirata su un'altra fonte.
    Una versione trovata su un'altra fonte diventa un'alternativa nel
    DuplicateGroup dell'articolo, da rivedere nella tab Deduplicazione come
    un duplicato qualunque; una revisione della stessa fonte viene invece
    applicata sul posto (stessa politica non distruttiva di apply_enrichment:
    riempie solo i campi vuoti, non sovrascrive mai)."""
    research = await Research.get(ricerca_id)
    if research is None:
        raise HTTPException(status_code=404, detail="Ricerca non trovata")

    await require_access(research, current_user)

    article = await Article.get(article_id)
    if article is None:
        raise HTTPException(status_code=404, detail="Articolo non trovato")

    result = await check_for_new_version(article)
    if result is None:
        return {"found": False}

    if result["kind"] == "unavailable":
        # Non completato, non "cercato e non trovato nulla": un 502, non un
        # 200 con found=False, altrimenti un rate limit momentaneo
        # sembrerebbe un esito negativo legittimo.
        raise HTTPException(status_code=502, detail=result["message"])

    if result["kind"] == "revision":
        filled_fields = apply_enrichment(article, result["item"])
        if filled_fields:
            await article.save()
        return {
            "found": True,
            "kind": "revision",
            "message": result["message"],
            "filled_fields": filled_fields,
        }

    # kind == "new_source": upsert dell'articolo candidato nella cache
    # globale (stesso pattern di add_article_to_ricerca) e aggancio come
    # alternativa al gruppo di quello già salvato — individuato tra tutti gli
    # AddedArticle della Ricerca, non solo quelli dell'utente corrente: un
    # membro qualunque può avere salvato l'originale.
    candidate = result["candidate"]
    existing_candidate = await Article.get(candidate.id)
    if existing_candidate is None:
        await candidate.insert()
    else:
        candidate = existing_candidate

    all_participations = await Participation.find_all().to_list()
    related_participation_ids = {str(r.id) for r in all_participations if linked_id(r.research) == str(research.id)}
    all_added = await AddedArticle.find_all().to_list()
    anchor_added = next(
        (
            a
            for a in all_added
            if linked_id(a.participation) in related_participation_ids and linked_id(a.article) == article.id
        ),
        None,
    )
    if anchor_added is not None:
        await attach_as_duplicate_alternatives(research, anchor_added, article.id, [candidate.id])

    return {
        "found": True,
        "kind": "new_source",
        "message": result["message"],
        "candidate_id": candidate.id,
    }


@router.post("/ricerche/{ricerca_id}/articoli/check-version-all")
async def check_all_articles_version(
    ricerca_id: str,
    selection: Optional[ArticleSelectionIn] = None,
    current_user: User = Depends(get_current_user),
):
    """Come check_article_version, ma per tutti gli articoli salvati della
    Ricerca in un colpo solo — stessa query research-wide già usata da
    enrich_all_articles ed export_ricerca_articles. Un articolo che non trova
    nulla, o per cui la fonte non è raggiungibile, non blocca gli altri,
    stessa filosofia resiliente di search_all_sources/enrich_all_articles:
    l'errore viene raccolto e restituito, non propagato."""
    research = await Research.get(ricerca_id)
    if research is None:
        raise HTTPException(status_code=404, detail="Ricerca non trovata")

    await require_access(research, current_user)

    all_participations = await Participation.find_all().to_list()
    related_participation_ids = {str(r.id) for r in all_participations if linked_id(r.research) == str(research.id)}
    all_added = await AddedArticle.find_all().to_list()
    my_added = [a for a in all_added if linked_id(a.participation) in related_participation_ids]

    my_added = only_selected(my_added, selection)

    revised = []
    new_sources = []
    errors = []
    seen_article_ids = set()
    for added in my_added:
        article_id = linked_id(added.article)
        if article_id in seen_article_ids:
            # Stesso articolo aggiunto da più membri separatamente (un
            # AddedArticle a testa, come già gestito da enrich_all_articles):
            # controllarlo due volte nello stesso giro non serve a nulla.
            continue
        seen_article_ids.add(article_id)

        article = await Article.get(article_id)
        if article is None:
            continue

        result = await check_for_new_version(article)
        if result is None:
            continue

        if result["kind"] == "unavailable":
            errors.append({"article_id": article.id, "title": article.title, "detail": result["message"]})
            continue

        if result["kind"] == "revision":
            filled_fields = apply_enrichment(article, result["item"])
            if filled_fields:
                await article.save()
            revised.append(
                {
                    "article": article.model_dump(),
                    "message": result["message"],
                    "filled_fields": filled_fields,
                }
            )
            continue

        # kind == "new_source": stesso upsert + aggancio come alternativa già
        # usato da check_article_version per il singolo articolo.
        candidate = result["candidate"]
        existing_candidate = await Article.get(candidate.id)
        if existing_candidate is None:
            await candidate.insert()
        else:
            candidate = existing_candidate

        await attach_as_duplicate_alternatives(research, added, article.id, [candidate.id])
        new_sources.append(
            {
                "article_id": article.id,
                "title": article.title,
                "message": result["message"],
                "candidate_id": candidate.id,
            }
        )

    return {
        "total": len(seen_article_ids),
        "revised": revised,
        "new_sources": new_sources,
        "errors": errors,
    }


class AddArticleGroupIn(BaseModel):
    # Stessa forma di AddArticleIn.article, ma un gruppo intero: tutti i
    # membri considerati duplicati tra loro nei risultati di ricerca (vedi
    # group_key in services/utils/dedup.py).
    articles: List[Dict[str, Any]]


@router.post("/ricerche/{ricerca_id}/articoli/group")
async def add_article_group_to_ricerca(
    ricerca_id: str, data: AddArticleGroupIn, current_user: User = Depends(get_current_user)
):
    if not data.articles:
        raise HTTPException(status_code=400, detail="Nessun articolo nel gruppo")

    research = await Research.get(ricerca_id)
    if research is None:
        raise HTTPException(status_code=404, detail="Ricerca non trovata")

    my_participation = await find_my_participation(str(research.id), str(current_user.id))
    if my_participation is None:
        raise HTTPException(status_code=403, detail="Non partecipi a questa ricerca")

    # Upsert di ogni articolo del gruppo nella cache globale (stesso pattern
    # di add_article_to_ricerca), non solo di quello scelto: le alternative
    # scartate devono comunque esistere come Article per poter essere
    # mostrate più tardi nella tab Deduplicazione.
    articles = []
    for raw in data.articles:
        article = await Article.get(raw.get("id"))
        if article is None:
            article = Article(**raw)
            await article.insert()
        articles.append(article)

    group_ids = {a.id for a in articles}

    # Uno degli articoli del gruppo è già salvato così com'è (stesso id), da
    # qualunque membro: il gruppo diventa alternativa di quella voce, senza
    # crearne una seconda.
    saved = await find_saved_in_research(str(research.id), group_ids)
    if saved is not None:
        saved_id = linked_id(saved.article)
        others = [a.id for a in articles if a.id != saved_id]
        if others:
            await attach_as_duplicate_alternatives(research, saved, saved_id, others)
        return {"message": ALREADY_PRESENT_MESSAGE, "already_present": True, "chosen_article_id": saved_id}

    # Duplicato incrociato: uno di questi articoli corrisponde a un articolo
    # già salvato da una ricerca/sessione precedente (mai confrontato con
    # questo gruppo, dato che il dedup normale gira solo sui risultati della
    # ricerca corrente). In quel caso l'intero gruppo diventa alternativa
    # dell'articolo già salvato, invece di creare una seconda voce
    # "primaria" per lo stesso articolo tra i salvati.
    cross_match = await find_cross_session_duplicate(str(research.id), articles, exclude_ids=group_ids)
    if cross_match is not None:
        anchor_article, anchor_added = cross_match
        await attach_as_duplicate_alternatives(research, anchor_added, anchor_article.id, [a.id for a in articles])
        return {
            "message": "Gruppo aggiunto come alternativa a un articolo già salvato in questa Ricerca",
            "chosen_article_id": anchor_article.id,
        }

    chosen = pick_preferred(articles, research.source_priority)
    alternative_ids = [a.id for a in articles if a.id != chosen.id]

    added = AddedArticle(participation=my_participation, article=chosen)
    await added.insert()

    # Se questo stesso articolo scelto ha già un gruppo in questa Ricerca
    # (es. lo stesso gruppo aggiunto due volte, o due gruppi diversi che
    # condividono la preferenza), estende le alternative invece di crearne
    # uno nuovo — niente doppioni nella tab Deduplicazione.
    if alternative_ids:
        await attach_as_duplicate_alternatives(research, added, chosen.id, alternative_ids)

    return {"message": "Gruppo aggiunto alla ricerca", "chosen_article_id": chosen.id}


@router.get("/ricerche/{ricerca_id}/duplicate-groups")
async def list_duplicate_groups(ricerca_id: str, current_user: User = Depends(get_current_user)):
    research = await Research.get(ricerca_id)
    if research is None:
        raise HTTPException(status_code=404, detail="Ricerca non trovata")

    await require_access(research, current_user)

    all_groups = await DuplicateGroup.find_all().to_list()
    my_groups = [g for g in all_groups if linked_id(g.research) == str(research.id)]

    groups = []
    for g in my_groups:
        added = await AddedArticle.get(g.added_article.ref.id)
        if added is None:
            # L'articolo scelto è stato rimosso dai salvati (es. con
            # "Rimuovi" in Overview): il gruppo non ha più senso da mostrare.
            continue
        chosen_article = await Article.get(added.article.ref.id)
        if chosen_article is None:
            continue

        alternatives = []
        for alt_id in g.alternative_ids:
            alt = await Article.get(alt_id)
            if alt is not None:
                alternatives.append(alt)
        if not alternatives:
            continue

        groups.append(
            {
                "id": str(g.id),
                "chosen": chosen_article.model_dump(),
                "alternatives": [a.model_dump() for a in alternatives],
            }
        )

    return {"groups": groups}


class ChooseDuplicateIn(BaseModel):
    article_id: str


@router.post("/ricerche/{ricerca_id}/duplicate-groups/{group_id}/choose")
async def choose_duplicate(
    ricerca_id: str, group_id: str, data: ChooseDuplicateIn, current_user: User = Depends(get_current_user)
):
    research = await Research.get(ricerca_id)
    if research is None:
        raise HTTPException(status_code=404, detail="Ricerca non trovata")

    await require_access(research, current_user)

    my_participation = await find_my_participation(str(research.id), str(current_user.id))
    if my_participation is None:
        raise HTTPException(status_code=403, detail="Non partecipi a questa ricerca")

    group = await DuplicateGroup.get(group_id)
    if group is None or linked_id(group.research) != str(research.id):
        raise HTTPException(status_code=404, detail="Gruppo non trovato")

    current_added = await AddedArticle.get(group.added_article.ref.id)
    if current_added is None:
        raise HTTPException(status_code=404, detail="Articolo attualmente salvato non trovato")
    current_article_id = linked_id(current_added.article)

    if data.article_id == current_article_id:
        return {"message": "Nessuna modifica", "chosen_article_id": current_article_id}

    if data.article_id not in group.alternative_ids:
        raise HTTPException(status_code=400, detail="L'articolo scelto non fa parte di questo gruppo")

    new_article = await Article.get(data.article_id)
    if new_article is None:
        raise HTTPException(status_code=404, detail="Articolo non trovato")

    # Lo scambio è un'azione di chi la effettua ora, non di chi aveva
    # originariamente aggiunto il gruppo: stessa logica di attribuzione già
    # in uso altrove (es. remove_team_member).
    await current_added.delete()
    new_added = await AddedArticle(participation=my_participation, article=new_article).insert()

    group.added_article = new_added
    group.alternative_ids = [aid for aid in group.alternative_ids if aid != data.article_id] + [current_article_id]
    await group.save()

    return {"message": "Scelta aggiornata", "chosen_article_id": new_article.id}


@router.get("/ricerche/{ricerca_id}/source-priority")
async def get_source_priority(ricerca_id: str, current_user: User = Depends(get_current_user)):
    research = await Research.get(ricerca_id)
    if research is None:
        raise HTTPException(status_code=404, detail="Ricerca non trovata")

    await require_access(research, current_user)

    return {
        "sources": research.source_priority or DEFAULT_SOURCE_PRIORITY,
        # Così il frontend sa distinguere "non ancora personalizzata" (mostra
        # comunque l'ordine di default, pronto per essere trascinato) da
        # "personalizzata esplicitamente", senza doverlo indovinare.
        "is_custom": research.source_priority is not None,
    }


class SourcePriorityIn(BaseModel):
    sources: List[str]


@router.put("/ricerche/{ricerca_id}/source-priority")
async def set_source_priority(
    ricerca_id: str, data: SourcePriorityIn, current_user: User = Depends(get_current_user)
):
    research = await Research.get(ricerca_id)
    if research is None:
        raise HTTPException(status_code=404, detail="Ricerca non trovata")
    if linked_id(research.owner) != str(current_user.id):
        raise HTTPException(status_code=403, detail="Solo il proprietario può modificare la classifica delle sorgenti")

    if set(data.sources) != set(DEFAULT_SOURCE_PRIORITY) or len(data.sources) != len(DEFAULT_SOURCE_PRIORITY):
        raise HTTPException(
            status_code=422, detail=f"La classifica deve contenere esattamente: {DEFAULT_SOURCE_PRIORITY}"
        )

    research.source_priority = data.sources
    await research.save()

    return {"sources": research.source_priority, "is_custom": True}


# `:path` per accettare l'id articolo così com'è: per molte sorgenti è una URL
# intera (es. "http://arxiv.org/abs/..."), con "/" che altrimenti verrebbe
# spezzata su più segmenti di path.
@router.delete("/ricerche/{ricerca_id}/articoli/{article_id:path}")
async def remove_article_from_ricerca(
    ricerca_id: str, article_id: str, current_user: User = Depends(get_current_user)
):
    research = await Research.get(ricerca_id)
    if research is None:
        raise HTTPException(status_code=404, detail="Ricerca non trovata")
    if linked_id(research.owner) != str(current_user.id):
        raise HTTPException(status_code=403, detail="Solo il proprietario può rimuovere articoli salvati")

    all_participations = await Participation.find_all().to_list()
    related_participation_ids = {str(r.id) for r in all_participations if linked_id(r.research) == str(research.id)}

    all_added = await AddedArticle.find_all().to_list()
    # Rimuove tutte le istanze salvate di questo articolo nella Ricerca, anche
    # se più membri lo avessero aggiunto separatamente (un AddedArticle a
    # testa): dal punto di vista dell'utente è un solo articolo da togliere
    # dalla collezione condivisa, non una per partecipante.
    to_remove = [
        a
        for a in all_added
        if linked_id(a.participation) in related_participation_ids and linked_id(a.article) == article_id
    ]
    if not to_remove:
        raise HTTPException(status_code=404, detail="Articolo non trovato tra quelli salvati")

    removed_ids = {str(a.id) for a in to_remove}
    for a in to_remove:
        await a.delete()

    # Pulizia: un DuplicateGroup il cui added_article è appena sparito non ha
    # più senso (list_duplicate_groups lo salterebbe comunque in silenzio, ma
    # non c'è motivo di lasciarlo in giro indefinitamente nel database).
    all_groups = await DuplicateGroup.find_all().to_list()
    for g in all_groups:
        if linked_id(g.research) == str(research.id) and linked_id(g.added_article) in removed_ids:
            await g.delete()

    return {"message": "Articolo rimosso dalla ricerca"}


class SeenArticleIn(BaseModel):
    # Solo i campi che servono alle chiavi di confronto (seen_keys).
    title: str = ""
    doi: Optional[str] = None
    authors: Optional[List[str]] = None
    publication_date: Optional[date] = None


class SeenGroupsIn(BaseModel):
    # Un gruppo = le versioni dello stesso articolo trovate da sorgenti diverse.
    groups: List[List[SeenArticleIn]]


async def research_seen_count(research_id: str) -> int:
    """Articoli visti nella Ricerca. I salvati sono anche visti: quelli che non
    hanno una voce tra i visti (per esempio salvati prima che il contatore
    esistesse) si aggiungono, così VISTI >= SALVATI."""
    seen = [s for s in await SeenArticle.find_all().to_list() if linked_id(s.research) == research_id]
    known = {key for s in seen for key in s.keys}
    count = len(seen)

    all_participations = await Participation.find_all().to_list()
    related_participation_ids = {str(p.id) for p in all_participations if linked_id(p.research) == research_id}
    for added in await AddedArticle.find_all().to_list():
        if linked_id(added.participation) not in related_participation_ids:
            continue
        article = await Article.get(linked_id(added.article))
        if article is None:
            continue
        keys = seen_keys(article)
        if not keys & known:
            count += 1
        known |= keys
    return count


@router.get("/ricerche/{ricerca_id}/visti")
async def get_seen_count(ricerca_id: str, current_user: User = Depends(get_current_user)):
    research = await Research.get(ricerca_id)
    if research is None:
        raise HTTPException(status_code=404, detail="Ricerca non trovata")
    await require_access(research, current_user)
    return {"count": await research_seen_count(str(research.id))}


@router.post("/ricerche/{ricerca_id}/visti")
async def record_seen(ricerca_id: str, data: SeenGroupsIn, current_user: User = Depends(get_current_user)):
    """Registra come visti i risultati delle ricerche fatte prima di passare
    alla deduplicazione. Un gruppo che condivide una chiave con un articolo già
    visto (da chiunque) non conta di nuovo: ne arricchisce le chiavi."""
    research = await Research.get(ricerca_id)
    if research is None:
        raise HTTPException(status_code=404, detail="Ricerca non trovata")
    await require_access(research, current_user)

    research_id = str(research.id)
    seen = [s for s in await SeenArticle.find_all().to_list() if linked_id(s.research) == research_id]
    for group in data.groups:
        keys = set()
        for item in group:
            keys |= seen_keys(Article(id="-", **item.model_dump()))
        if not keys:
            continue
        match = next((s for s in seen if keys & set(s.keys)), None)
        if match is None:
            new = SeenArticle(research=research, keys=sorted(keys), seen_by=current_user, seen_on=date.today())
            await new.insert()
            seen.append(new)
        elif not keys <= set(match.keys):
            match.keys = sorted(set(match.keys) | keys)
            await match.save()
    return {"count": await research_seen_count(research_id)}
