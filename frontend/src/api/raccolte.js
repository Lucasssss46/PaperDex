import { API_BASE_URL, apiRequest, TOKEN_KEY } from './client'

export function listRaccolte() {
  return apiRequest('/raccolte')
}

export function getRaccolta(id) {
  return apiRequest(`/raccolte/${id}`)
}

export function createRaccolta(name, description) {
  return apiRequest('/raccolte', { method: 'POST', body: { name, description } })
}

export function deleteRaccolta(id) {
  return apiRequest(`/raccolte/${id}`, { method: 'DELETE' })
}

export function addArticleToRaccolta(id, article) {
  return apiRequest(`/raccolte/${id}/articoli`, { method: 'POST', body: { article } })
}

export function addArticleGroupToRaccolta(id, articles) {
  return apiRequest(`/raccolte/${id}/articoli/group`, { method: 'POST', body: { articles } })
}

export function enrichArticle(id, articleId) {
  return apiRequest(`/raccolte/${id}/articoli/${encodeURIComponent(articleId)}/enrich`, { method: 'POST' })
}

// `articleIds` limita l'operazione a quegli articoli; omesso = tutti quelli della Raccolta.
export function enrichAllArticles(id, articleIds) {
  return apiRequest(`/raccolte/${id}/articoli/enrich-all`, { method: 'POST', body: { article_ids: articleIds ?? null } })
}

export function checkAllArticlesVersion(id, articleIds) {
  return apiRequest(`/raccolte/${id}/articoli/check-version-all`, { method: 'POST', body: { article_ids: articleIds ?? null } })
}

export function checkArticleVersion(id, articleId) {
  return apiRequest(`/raccolte/${id}/articoli/${encodeURIComponent(articleId)}/check-version`, { method: 'POST' })
}

export function listDuplicateGroups(id) {
  return apiRequest(`/raccolte/${id}/duplicate-groups`)
}

export function chooseDuplicate(id, groupId, articleId) {
  return apiRequest(`/raccolte/${id}/duplicate-groups/${groupId}/choose`, {
    method: 'POST',
    body: { article_id: articleId },
  })
}

export function getSourcePriority(id) {
  return apiRequest(`/raccolte/${id}/source-priority`)
}

export function setSourcePriority(id, sources) {
  return apiRequest(`/raccolte/${id}/source-priority`, { method: 'PUT', body: { sources } })
}

export function listRaccoltaArticles(id, { page = 1, pageSize = 20 } = {}) {
  return apiRequest(`/raccolte/${id}/articoli?page=${page}&page_size=${pageSize}`)
}

// Contatore VISTI: articoli trovati nelle ricerche e passati alla deduplicazione.
export function getSeenCount(id) {
  return apiRequest(`/raccolte/${id}/visti`)
}

export function recordSeen(id, groups) {
  return apiRequest(`/raccolte/${id}/visti`, { method: 'POST', body: { groups } })
}

export function listRaccoltaTeam(id) {
  return apiRequest(`/raccolte/${id}/team`)
}

export function removeRaccoltaTeamMember(id, userId) {
  return apiRequest(`/raccolte/${id}/team/${userId}`, { method: 'DELETE' })
}

export function leaveRaccolta(id) {
  return apiRequest(`/raccolte/${id}/leave`, { method: 'POST' })
}

export function removeRaccoltaArticle(id, articleId) {
  return apiRequest(`/raccolte/${id}/articoli/${encodeURIComponent(articleId)}`, { method: 'DELETE' })
}

export function listRaccoltaCronologia(id, { page = 1, pageSize = 20 } = {}) {
  return apiRequest(`/raccolte/${id}/cronologia?page=${page}&page_size=${pageSize}`)
}

export function listRaccoltaQueries(id) {
  return apiRequest(`/raccolte/${id}/query`)
}

export function createRaccoltaQuery(id, data) {
  return apiRequest(`/raccolte/${id}/query`, { method: 'POST', body: data })
}

export function inviteToRaccolta(id, email) {
  return apiRequest(`/raccolte/${id}/invite`, { method: 'POST', body: { email } })
}

export function listRaccoltaInvites(id) {
  return apiRequest(`/raccolte/${id}/invites`)
}

// Non passa da apiRequest: la risposta non è JSON (file grezzo, formato a
// scelta), va letta come blob e il nome file va letto dall'header invece che
// assunto lato client.
export async function exportRaccoltaArticles(id, format) {
  const token = localStorage.getItem(TOKEN_KEY)
  const headers = token ? { Authorization: `Bearer ${token}` } : {}

  const response = await fetch(`${API_BASE_URL}/raccolte/${id}/export?format=${format}`, { headers })
  if (!response.ok) {
    const data = await response.json().catch(() => null)
    throw new Error(data?.detail || `Errore ${response.status}`)
  }

  const disposition = response.headers.get('Content-Disposition') || ''
  const match = disposition.match(/filename="?([^"]+)"?/)
  const filename = match ? match[1] : `export.${format}`

  const blob = await response.blob()
  return { blob, filename }
}
