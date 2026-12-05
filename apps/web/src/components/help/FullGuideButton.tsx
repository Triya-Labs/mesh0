/** "Full guide" link of the keyboard-shortcuts dialog: closes the dialog and opens Help at chapter 7. */
import { BookOpen } from 'lucide-react'
import { useHelpParam } from './useHelpParam'

export function FullGuideButton({ onOpen }: { onOpen: () => void }) {
  const { open } = useHelpParam()
  return (
    <button className="btn-ghost btn-sm shrink-0" data-testid="shortcuts-full-guide" onClick={() => { onOpen(); open('shortcuts-faq') }}>
      <BookOpen size={13} /> Full guide
    </button>
  )
}
