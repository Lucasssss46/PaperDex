import { useEffect, useState } from 'react'
import { BrowserRouter, Navigate, Route, Routes, useLocation } from 'react-router-dom'
import { TOKEN_KEY, setSessionExpiredHandler } from './api/client'
import AuthForm from './components/AuthForm'
import AppLayout from './components/AppLayout'
import LibraryLayout from './components/LibraryLayout'
import ApiKeysPage from './pages/ApiKeysPage'
import ConfermaEmailPage from './pages/ConfermaEmailPage'
import DeduplicationPage from './pages/DeduplicationPage'
import EnrichAllResultsPage from './pages/EnrichAllResultsPage'
import HistoryPage from './pages/HistoryPage'
import HomePage from './pages/HomePage'
import InvitePage from './pages/InvitePage'
import MyInvitesPage from './pages/MyInvitesPage'
import ProfilePage from './pages/ProfilePage'
import OverviewPage from './pages/OverviewPage'
import PublicSearchPage from './pages/PublicSearchPage'
import QuickSearchPage from './pages/QuickSearchPage'
import LibrariesPage from './pages/LibrariesPage'
import LibrarySearchPage from './pages/LibrarySearchPage'
import ResetPasswordPage from './pages/ResetPasswordPage'
import SavedQueriesPage from './pages/SavedQueriesPage'
import SessionDuplicatesPage from './pages/SessionDuplicatesPage'
import SessionEnrichPage from './pages/SessionEnrichPage'
import TeamPage from './pages/TeamPage'
import UpdateAllResultsPage from './pages/UpdateAllResultsPage'

// Scadenza letta dal payload del JWT (senza verificarne la firma: la verifica
// resta al backend). Serve solo a non mostrare l'app "collegata" con un token
// già scaduto, che farebbe fallire ogni chiamata.
function isTokenExpired(token) {
  try {
    const payload = JSON.parse(atob(token.split('.')[1].replace(/-/g, '+').replace(/_/g, '/')))
    return typeof payload.exp === 'number' && payload.exp * 1000 <= Date.now()
  } catch {
    return false
  }
}

// Letto una volta all'avvio: un token scaduto viene tolto subito, e si parte
// dal login con il messaggio di sessione scaduta (stesso esito della voce 57).
const initialToken = localStorage.getItem(TOKEN_KEY)
const startedExpired = Boolean(initialToken) && isTokenExpired(initialToken)
if (startedExpired) localStorage.removeItem(TOKEN_KEY)

function App() {
  const [token, setToken] = useState(() => (startedExpired ? null : localStorage.getItem(TOKEN_KEY)))
  const [showAuth, setShowAuth] = useState(startedExpired)
  const [sessionExpiredNotice, setSessionExpiredNotice] = useState(
    startedExpired ? 'Sessione scaduta: accedi di nuovo.' : '',
  )

  useEffect(() => {
    setSessionExpiredHandler(() => {
      localStorage.removeItem(TOKEN_KEY)
      setToken(null)
      setShowAuth(true)
      setSessionExpiredNotice('Sessione scaduta: accedi di nuovo.')
    })
  }, [])

  function handleAuthenticated(newToken) {
    localStorage.setItem(TOKEN_KEY, newToken)
    setToken(newToken)
  }

  function handleLogout() {
    localStorage.removeItem(TOKEN_KEY)
    setToken(null)
    setShowAuth(false)
    setSessionExpiredNotice('')
  }

  function goToLogin() {
    setSessionExpiredNotice('')
    setShowAuth(true)
  }

  return (
    <BrowserRouter>
      <Routes>
        {/* Raggiungibile da chiunque apra il link ricevuto via email, anche
            senza sessione attiva (o con una sessione attiva in un'altra
            scheda): per questo sta fuori dal ramo autenticato sotto. */}
        <Route path="/reset-password" element={<ResetPasswordPage />} />
        <Route path="/conferma-email" element={<ConfermaEmailPage />} />
        <Route path="/inviti/accetta" element={<InvitePage />} />

        {!token ? (
          <>
            {/* Alternativa alla pagina di accesso: consultabile senza login,
                come la ricerca rapida da autenticati ma senza possibilità di
                salvare (nessuna Raccolta a cui appartenere). */}
            <Route path="ricerca/articoli" element={<PublicSearchPage onLoginClick={goToLogin} />} />
            {/* Indirizzo precedente, per i collegamenti già salvati. */}
            <Route path="ricerca/paper" element={<Navigate to="/ricerca/articoli" replace />} />
            <Route
              index
              element={
                showAuth ? (
                  <AuthForm onAuthenticated={handleAuthenticated} initialNotice={sessionExpiredNotice} />
                ) : (
                  <HomePage onLoginClick={goToLogin} />
                )
              }
            />
            {/* Ogni altro indirizzo porta a "/": la Home (o l'accesso) si vede
                sempre all'indirizzo giusto, anche dopo "Esci" o con la sessione
                scaduta, invece di restare per esempio su /raccolte. */}
            <Route path="*" element={<Navigate to="/" replace />} />
          </>
        ) : (
          <Route element={<AppLayout onLogout={handleLogout} />}>
            <Route index element={<Navigate to="/raccolte" replace />} />
            <Route path="raccolte" element={<LibrariesPage />} />
            <Route path="raccolte/:id" element={<LibraryLayout />}>
              <Route index element={<Navigate to="overview" replace />} />
              <Route path="overview" element={<OverviewPage />} />
              <Route path="cerca" element={<LibrarySearchPage />} />
              <Route path="query-salvate" element={<SavedQueriesPage />} />
              <Route path="cronologia" element={<HistoryPage />} />
              <Route path="deduplicazione" element={<DeduplicationPage />} />
              <Route path="team" element={<TeamPage />} />
              <Route path="sessione/duplicati" element={<SessionDuplicatesPage />} />
              <Route path="sessione/arricchisci" element={<SessionEnrichPage />} />
              <Route path="manutenzione/arricchisci-tutti" element={<EnrichAllResultsPage />} />
              <Route path="manutenzione/aggiorna-tutti" element={<UpdateAllResultsPage />} />
            </Route>
            {/* Le Ricerche sono diventate Raccolte (voce 140): i vecchi collegamenti restano validi. */}
            <Route path="ricerche/*" element={<OldRicercheRedirect />} />
            <Route path="profilo" element={<ProfilePage />} />
            <Route path="profilo/api-keys" element={<ApiKeysPage />} />
            <Route path="profilo/inviti" element={<MyInvitesPage />} />
            <Route path="ricerca" element={<Navigate to="/ricerca/articoli" replace />} />
            <Route path="ricerca/articoli" element={<QuickSearchPage />} />
            {/* Indirizzo precedente, per i collegamenti già salvati. */}
            <Route path="ricerca/paper" element={<Navigate to="/ricerca/articoli" replace />} />
            <Route path="*" element={<Navigate to="/raccolte" replace />} />
          </Route>
        )}
      </Routes>
    </BrowserRouter>
  )
}

export default App

function OldRicercheRedirect() {
  const { pathname, search } = useLocation()
  return <Navigate to={pathname.replace(/^\/ricerche/, '/raccolte') + search} replace />
}
