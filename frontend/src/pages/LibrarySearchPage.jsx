import { useOutletContext } from 'react-router-dom'
import SearchArticlesPage from './SearchArticlesPage'

export default function LibrarySearchPage() {
  const { libraryId, libraryName, sessionArticles, addToSession } = useOutletContext()
  return (
    <SearchArticlesPage
      library={{ id: libraryId, name: libraryName }}
      sessionArticles={sessionArticles}
      onSessionAdd={addToSession}
    />
  )
}
