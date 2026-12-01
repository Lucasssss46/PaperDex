import { useEffect, useState } from 'react'
import { Link, Outlet, useLocation, useNavigate, useParams } from 'react-router-dom'
import { getRaccolta, getSeenCount, listRaccoltaArticles, listRaccoltaTeam } from '../api/raccolte'
import BackLink from './BackLink'
import SessionStepper from './SessionStepper'
import { LoadError } from './LoadState'

const COUNTER_DOT = { width: 9, height: 9, flex: '0 0 9px', borderWidth: 1.5 }
const AVATAR_COLORS = ['var(--color-avatar-1)', 'var(--color-avatar-2)', 'var(--color-avatar-3)']

function initials(name) {
  return (name ?? '')
    .split(' ')
    .filter(Boolean)
    .slice(0, 2)
    .map((w) => w[0].toUpperCase())
    .join('')
}

// Ogni Raccolta ha le proprie query salvate e il proprio team: queste due
// pagine, come la ricerca vera e propria, sono raggiungibili solo dall'interno
// dell'Overview (anteprima + "Vedi tutti"), non più da una barra di tab qui.

// L'Overview è la pagina "principale" della Raccolta (nessun suffisso, resta
// il bottone "+ Inizia una nuova sessione"); le altre sono pagine secondarie:
// niente bottone (su "Cerca" linkerebbe alla pagina stessa), solo il nome
// della pagina accanto a quello della Raccolta.
const PAGE_NAMES = {
  cerca: 'Cerca',
  'query-salvate': 'Query salvate',
  cronologia: 'Cronologia',
  deduplicazione: 'Deduplicazione',
  team: 'Team',
  duplicati: 'Duplicati della sessione',
  arricchisci: 'Arricchisci con Zotero',
  'arricchisci-tutti': 'Dettagli arricchimento',
  'aggiorna-tutti': 'Dettagli aggiornamento',
}

export default function LibraryLayout() {
  const { id } = useParams()
  const location = useLocation()
  const navigate = useNavigate()
  const [name, setName] = useState(null)
  const [error, setError] = useState('')

  // Articoli aggiunti dall'ultimo "Inizia una nuova sessione" in poi (oggetti
  // Article completi, non solo id: evita di doverli rileggere dal server nelle
  // pagine di revisione della sessione). Vive qui, non nella pagina di ricerca
  // stessa, perché deve sopravvivere alla navigazione avanti e indietro tra
  // Cerca/Duplicati/Arricchisci (percorso lineare forzato, vedi PAGE_NAMES
  // sotto) — tutte sotto questo stesso layout, che non si smonta finché si
  // resta dentro questa Raccolta.
  const [sessionArticles, setSessionArticles] = useState([])

  // Selezione e risultati dell'arricchimento Zotero della sessione: vivono
  // qui (non in SessionEnrichPage) per lo stesso motivo — altrimenti
  // tornando indietro a Duplicati e poi di nuovo avanti a Arricchisci, la
  // pagina si rimonterebbe da zero perdendo sia le caselle spuntate sia gli
  // esiti già ottenuti. Tenuto come insieme degli ESCLUSI (non degli
  // inclusi): un articolo è selezionato semplicemente perché non vi
  // compare, quindi uno nuovo (aggiunto tornando a Cerca) è selezionato di
  // default senza bisogno di nessuna sincronizzazione — l'alternativa
  // (insieme dei selezionati, con "aggiungi i nuovi arrivati" ad ogni
  // mount) non riusciva a distinguere "mai visto, va aggiunto" da
  // "deselezionato apposta dall'utente", riselezionando per errore un
  // articolo appena tolto.
  const [enrichExcluded, setEnrichExcluded] = useState(new Set())
  const [enrichResults, setEnrichResults] = useState({})

  // Team e conteggio articoli: vivono qui (non in OverviewPage) perché
  // "SALVATI" e lo stack di avatar vanno accanto al nome della Raccolta,
  // che questo layout mostra — non sulla pagina sotto. `isOwner` resta
  // comunque utile anche alle sotto-pagine (es. il permesso di "Rimuovi"
  // in Overview), quindi passato giù via contesto a prescindere.
  const [team, setTeam] = useState([])
  const [isOwner, setIsOwner] = useState(false)
  const [articlesCount, setArticlesCount] = useState(0)
  const [seenCount, setSeenCount] = useState(0)

  function addToSession(articles) {
    setSessionArticles((current) => {
      const byId = new Map(current.map((a) => [a.id, a]))
      for (const article of articles) byId.set(article.id, article)
      return Array.from(byId.values())
    })
  }

  function startNewSession() {
    setSessionArticles([])
    setEnrichExcluded(new Set())
    setEnrichResults({})
    navigate(`/raccolte/${id}/cerca`)
  }

  function fetchName() {
    return getRaccolta(id)
      .then((data) => {
        setName(data.name)
        setError('')
      })
      .catch((err) => setError(err.message))
  }

  useEffect(() => {
    fetchName()
    // eslint-disable-next-line react-hooks/exhaustive-deps -- si ricarica solo cambiando Raccolta
  }, [id])

  // Senza il team non si sa se l'utente è il proprietario, e le sue azioni
  // (per esempio "Rimuovi" in Overview) sparirebbero in silenzio: un secondo
  // tentativo automatico (il backend può essere in avvio), poi un avviso.
  const [teamFailed, setTeamFailed] = useState(false)

  function fetchTeam(isRetry) {
    listRaccoltaTeam(id)
      .then((result) => {
        setTeam(result.members)
        setIsOwner(result.is_owner)
        setTeamFailed(false)
      })
      .catch(() => {
        if (isRetry) setTeamFailed(true)
        else setTimeout(() => fetchTeam(true), 1500)
      })
  }

  // Solo sull'Overview (nessun `pageName`): le altre sotto-pagine non
  // mostrano questa riga, non serve richiamarla ad ogni cambio pagina.
  // Conteggio con `pageSize:1` (non l'elenco intero, già a carico della
  // ruota in OverviewPage): qui serve solo il numero.
  useEffect(() => {
    const segment = location.pathname.split('/').pop()
    if (PAGE_NAMES[segment]) return
    fetchTeam(false)
    listRaccoltaArticles(id, { page: 1, pageSize: 1 })
      .then((result) => setArticlesCount(result.count))
      // Numero sconosciuto, non zero: "SALVATI 0" farebbe credere che non ci sia nulla.
      .catch(() => setArticlesCount(null))
    getSeenCount(id)
      .then((result) => setSeenCount(result.count))
      .catch(() => setSeenCount(null))
    // eslint-disable-next-line react-hooks/exhaustive-deps -- fetchTeam cambia a ogni render, conta solo la pagina
  }, [id, location.pathname])

  if (error) {
    return (
      <div className="mx-auto max-w-3xl px-4 py-8">
        <LoadError what="questa Raccolta" message={error} onRetry={fetchName} />
      </div>
    )
  }

  const currentSegment = location.pathname.split('/').pop()
  const pageName = PAGE_NAMES[currentSegment]

  // Percorso guidato forzato (richiesta esplicita dell'utente): una volta
  // aggiunto almeno un articolo in questa sessione, l'unica via per tornare
  // all'Overview è completare Cerca → Duplicati → Arricchisci per intero —
  // niente scorciatoia "Torna a Overview" su nessuna delle tre. Su Cerca
  // stessa la scorciatoia resta finché non si è aggiunto nulla (si può
  // sempre abbandonare una ricerca ancora vuota).
  const inForcedSessionFlow =
    currentSegment === 'duplicati' ||
    currentSegment === 'arricchisci' ||
    (currentSegment === 'cerca' && sessionArticles.length > 0)

  return (
    <div className="mx-auto max-w-6xl py-8 sm:px-4">
      <div className="mb-6 flex items-start justify-between gap-4">
        <div className="flex flex-wrap items-center gap-3.5">
          <Link to={`/raccolte/${id}/overview`} className={`head ${pageName ? 'text-xl' : 'text-4xl ml-4'} font-semibold hover:underline`} style={{ color: 'var(--color-ink-1)' }}>
            {name ?? 'Caricamento…'}
          </Link>
          {pageName && <span className="head text-xl font-semibold" style={{ color: 'var(--color-ink-5)' }}>- {pageName}</span>}

          {/* "Salvati" + team: solo sull'Overview (vedi l'effetto sopra),
              accanto al nome della Raccolta invece che su una riga propria
              più in basso. */}
          {!pageName && (
            <div
              className="head"
              style={{
                display: 'flex',
                alignItems: 'center',
                gap: 10,
                marginLeft: 10,
                border: '1.5px solid var(--color-border)',
                borderRadius: 999,
                padding: '5px 14px',
                fontSize: 12,
                color: 'var(--color-ink-4)',
              }}
            >
              {/* Come nel Pokédex: pallino pieno = catturati (salvati), vuoto = visti. */}
              <span style={{ display: 'flex', alignItems: 'center', gap: 6 }} title="Articoli salvati in questa Raccolta">
                <span className="dot-caught" style={COUNTER_DOT} aria-hidden="true" />
                SALVATI <strong style={{ color: 'var(--color-lime)', fontSize: 13 }}>{articlesCount ?? '—'}</strong>
              </span>
              <span
                style={{ display: 'flex', alignItems: 'center', gap: 6 }}
                title="Articoli trovati nelle ricerche di questa Raccolta e passati alla deduplicazione"
              >
                <span className="dot-seen" style={COUNTER_DOT} aria-hidden="true" />
                VISTI <strong style={{ color: 'var(--color-ink-1)', fontSize: 13 }}>{seenCount ?? '—'}</strong>
              </span>
            </div>
          )}
          {!pageName && team.length > 0 && (
            <button
              type="button"
              onClick={() => navigate(`/raccolte/${id}/team`)}
              style={{ display: 'flex', alignItems: 'center', background: 'none', border: 'none', padding: 0, cursor: 'pointer' }}
              title={`Team: ${team.map((m) => m.name).join(', ')} — vai alla pagina Team`}
            >
              {team.slice(0, 3).map((m, i) => (
                <div key={m.id} className="avatar" style={{ background: AVATAR_COLORS[i % AVATAR_COLORS.length], marginRight: -8, zIndex: 3 - i }}>
                  {initials(m.name)}
                </div>
              ))}
              {team.length > 3 && (
                <div className="avatar" style={{ background: 'var(--color-border)', color: 'var(--color-ink-4)' }}>
                  +{team.length - 3}
                </div>
              )}
            </button>
          )}
        </div>

        {/* Sulle sotto-pagine (Cronologia, Deduplicazione, Team, Query
            salvate) risale all'Overview di questa Raccolta; sull'Overview
            stessa risale all'elenco delle Raccolte — un salto diretto, senza
            passare dal pulsante "Raccolte" della barra di navigazione o dal
            tasto indietro del browser. Assente durante il percorso guidato
            forzato (sopra): lì si risale solo con "Indietro"/"Fine" dentro
            la pagina stessa. */}
        {name !== null &&
          !inForcedSessionFlow &&
          (pageName ? (
            <BackLink to={`/raccolte/${id}/overview`} label="Overview" />
          ) : (
            <BackLink to="/raccolte" label="Raccolte" />
          ))}
      </div>

      {name !== null && <SessionStepper libraryId={id} currentSegment={currentSegment} />}

      {teamFailed && !pageName && (
        <div role="status" className="notice-warn mb-6 flex flex-wrap items-center justify-between gap-3">
          <span>Non riesco a caricare il team: alcune azioni del proprietario potrebbero non comparire.</span>
          <button
            type="button"
            className="action-link"
            onClick={() => {
              setTeamFailed(false)
              fetchTeam(true)
            }}
          >
            Riprova
          </button>
        </div>
      )}

      {name !== null && (
        <Outlet
          context={{
            libraryId: id,
            libraryName: name,
            isOwner,
            sessionArticles,
            addToSession,
            startNewSession,
            enrichExcluded,
            setEnrichExcluded,
            enrichResults,
            setEnrichResults,
          }}
        />
      )}
    </div>
  )
}
