import os
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from contextlib import asynccontextmanager
from backend.app.database import init_db
from backend.app.services.utils.validation_messages import validation_message
from backend.app.routes.utenti import router as utenti_router
from backend.app.routes.inviti import router as inviti_router
from backend.app.routes.keywords import router as keywords_router
from backend.app.routes.ricerca import router as ricerca_router
from backend.app.routes.raccolte import router as raccolte_router

# Definisci il context manager per il ciclo di vita
@asynccontextmanager
async def lifespan(app: FastAPI):
    # avvio
    await init_db()
    print("Database connesso!")
    
    yield
    
    # chiusura
    print("App in chiusura, pulizia in corso...")

app = FastAPI(lifespan=lifespan)

# Errori di validazione (422) in italiano e come testo unico, invece della
# lista in inglese di Pydantic: il frontend mostra `detail` così com'è.
@app.exception_handler(RequestValidationError)
async def validation_error_in_italian(request: Request, exc: RequestValidationError):
    return JSONResponse(status_code=422, content={"detail": validation_message(exc.errors())})

# Origini del frontend ammesse: senza CORS il browser blocca le chiamate del
# frontend all'API (origini diverse: 5173 vs 8000 in sviluppo). In un deploy
# si impostano con CORS_ORIGINS, separate da virgole; senza la variabile
# restano quelle del server di sviluppo Vite. database.py ha già caricato il
# .env all'import.
CORS_ORIGINS = [
    origin.strip().rstrip("/")
    for origin in os.getenv("CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173").split(",")
    if origin.strip()
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    # Di default il browser nasconde a fetch() ogni header di risposta che
    # non sia nella lista "safe" del CORS: Content-Disposition non c'è, e
    # senza questa riga il frontend non potrebbe leggere il nome file
    # suggerito dal backend per un export scaricato (vedi /raccolte/{id}/export).
    expose_headers=["Content-Disposition"],
)

app.include_router(utenti_router, prefix="/api")
app.include_router(inviti_router, prefix="/api")
app.include_router(keywords_router, prefix="/api")
app.include_router(ricerca_router, prefix="/api")
app.include_router(raccolte_router, prefix="/api")

# Le Ricerche sono diventate Raccolte (voce 140): i vecchi indirizzi
# /api/ricerche/... restano validi e vengono serviti dalle nuove rotte.
# shortcut: alias temporaneo, da togliere quando nessun client usa più i vecchi indirizzi.
@app.middleware("http")
async def old_ricerche_paths(request: Request, call_next):
    path = request.scope["path"]
    if path == "/api/ricerche" or path.startswith("/api/ricerche/"):
        request.scope["path"] = "/api/raccolte" + path[len("/api/ricerche"):]
    return await call_next(request)

# File caricati dagli utenti (per ora solo le immagini profilo). Sotto /api
# per restare dietro allo stesso prefisso di tutto il resto dell'API.
STATIC_DIR = Path(__file__).resolve().parent / "static"
STATIC_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/api/static", StaticFiles(directory=STATIC_DIR), name="static")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("backend.app.main:app", host="127.0.0.1", port=8000, reload=True)