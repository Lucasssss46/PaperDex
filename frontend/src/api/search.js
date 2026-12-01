import { apiRequest } from './client'

// Sorgenti che richiedono una chiave API per cui l'utente non ne ha una (né
// propria né condivisa dal team della Raccolta): usato per avvisare nel form.
export function getKeyStatus(raccoltaId) {
  const query = raccoltaId ? `?raccolta_id=${encodeURIComponent(raccoltaId)}` : ''
  return apiRequest(`/search/key-status${query}`)
}

export function searchArticles({
  keywordInclude,
  keywordExclude,
  author,
  journal,
  yearStart,
  yearEnd,
  depth,
  sources,
  raccoltaId,
}) {
  return apiRequest('/search', {
    method: 'POST',
    body: {
      keyword_include: keywordInclude?.length ? keywordInclude : null,
      keyword_exclude: keywordExclude?.length ? keywordExclude : null,
      author: author?.length ? author : null,
      journal: journal?.length ? journal : null,
      year_start: yearStart ?? null,
      year_end: yearEnd ?? null,
      depth,
      sources: sources?.length ? sources : null,
      // Solo per risolvere le chiavi API condivise dagli altri membri del
      // team (vedi resolve_api_keys sul backend); assente per la ricerca
      // rapida, dentro o fuori dal sito.
      raccolta_id: raccoltaId ?? null,
    },
  })
}
