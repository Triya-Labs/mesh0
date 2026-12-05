/** Open, close and turn chapters of the Help shown over the workspace (`?help=<chapter>`). */
import { useCallback } from 'react'
import { useLocation, useNavigate, useSearchParams } from 'react-router'
import type { HelpChapterId } from './chapters'

interface HelpState { helpFromApp?: boolean }

/** Open, close and turn chapters of the workspace Help. Opening pushes a history entry, so browser Back closes it;
 * chapter changes replace it. */
export function useHelpParam() {
  const [params, setParams] = useSearchParams()
  const location = useLocation()
  const navigate = useNavigate()
  const help = params.get('help')
  const open = useCallback((chapter: HelpChapterId = 'quickstart') => {
    setParams((p) => { p.set('help', chapter); return p }, { state: { helpFromApp: true } satisfies HelpState })
  }, [setParams])
  const close = useCallback(() => {
    if ((location.state as HelpState | null)?.helpFromApp) navigate(-1)
    else setParams((p) => { p.delete('help'); return p }, { replace: true })
  }, [location.state, navigate, setParams])
  const setChapter = useCallback((id: HelpChapterId) => {
    setParams((p) => { p.set('help', id); return p }, { replace: true, state: location.state })
  }, [location.state, setParams])
  return { help, open, close, setChapter }
}
