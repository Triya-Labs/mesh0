/** Standalone Help route (/help, /help?help=<chapter> or /help#<chapter>) for direct links and the projects page. */
import { useCallback } from 'react'
import { useLocation, useNavigate, useSearchParams } from 'react-router'
import { HelpView } from '../components/help/HelpView'
import { chapterOf, type HelpChapterId } from '../components/help/chapters'

export function Help() {
  const [params, setParams] = useSearchParams()
  const { hash } = useLocation()
  const navigate = useNavigate()
  const chapter = chapterOf(params.get('help') ?? hash)
  const onChapter = useCallback((id: HelpChapterId) => setParams({ help: id }, { replace: true }), [setParams])
  const onClose = useCallback(() => navigate('/'), [navigate])
  return <HelpView chapter={chapter} onChapter={onChapter} onClose={onClose} closeLabel="Projects" />
}
