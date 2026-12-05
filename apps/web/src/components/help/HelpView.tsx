/** The Help guide: chapter navigation on the left, every chapter on one scrolling page on the right.
 * Used full-screen over the workspace (`?help=<chapter>`, the workspace stays mounted underneath) and by the
 * standalone /help route. Esc or the Back button calls onClose. */
import { clsx } from 'clsx'
import { ArrowLeft, BookOpen } from 'lucide-react'
import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { ChapterBody } from './HelpContent'
import { HELP_CHAPTERS, type HelpChapterId } from './chapters'

export function HelpView({ chapter, onChapter, onClose, closeLabel }: {
  chapter: HelpChapterId
  onChapter: (id: HelpChapterId) => void
  onClose: () => void
  closeLabel: string
}) {
  const scroller = useRef<HTMLDivElement>(null)
  const [inView, setInView] = useState<HelpChapterId>(chapter)

  // Esc closes the guide; it is a dialog, so the workspace shortcuts stay quiet while it is open
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape' && !e.defaultPrevented) { e.preventDefault(); onClose() } }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])

  // the chapter in the URL is scrolled to (on open, nav clicks, Back / Forward); the scroll event updates the nav
  useLayoutEffect(() => scrollToChapter(scroller.current, chapter), [chapter])

  const onScroll = () => {
    const box = scroller.current
    if (!box) return
    let cur: HelpChapterId = HELP_CHAPTERS[0].id
    for (const c of HELP_CHAPTERS) {
      const el = box.querySelector<HTMLElement>(`#${c.id}`)
      if (el && el.offsetTop - 80 <= box.scrollTop) cur = c.id
    }
    // a short last chapter never reaches the top: at the bottom, the chapter asked for (or the last) is the one in view
    const at = (id: HelpChapterId) => HELP_CHAPTERS.findIndex((c) => c.id === id)
    if (box.scrollTop + box.clientHeight >= box.scrollHeight - 2 && at(chapter) > at(cur)) cur = chapter
    setInView(cur)
  }

  return (
    <div role="dialog" aria-modal="true" aria-label="mesh0 Help" data-testid="help-view" className="fixed inset-0 z-40 flex flex-col bg-bg-1">
      <header className="h-12 shrink-0 flex items-center gap-3 px-3 border-b border-line-1 bg-bg-2/80 backdrop-blur">
        <button className="btn-ghost btn-sm" onClick={onClose} data-testid="help-close" title="Close the guide (Esc)"><ArrowLeft size={14} /> {closeLabel}</button>
        <div className="w-px h-5 bg-line-2" />
        <BookOpen size={15} className="text-accent" />
        <span className="font-semibold tracking-tight text-[13.5px]">mesh0 Help &amp; User Guide</span>
        <div className="flex-1" />
        <span className="text-[11.5px] text-fg-4 hidden md:inline">Press <span className="kbd">Esc</span> to close</span>
      </header>
      <div className="flex-1 min-h-0 flex">
        <nav aria-label="Chapters" className="w-64 shrink-0 border-r border-line-1 bg-bg-2 overflow-y-auto p-3 flex flex-col gap-0.5">
          <div className="section-title px-2 mb-1.5">Chapters</div>
          {HELP_CHAPTERS.map((c) => (
            <a key={c.id} href={`#${c.id}`} data-testid={`help-nav-${c.id}`} aria-current={inView === c.id ? 'location' : undefined}
              className={clsx('flex items-start gap-2 rounded-md px-2 py-1.5 text-[12.5px] transition-colors', inView === c.id ? 'bg-accent-soft text-fg-1' : 'text-fg-2 hover:bg-bg-4 hover:text-fg-1')}
              onClick={(e) => { e.preventDefault(); setInView(c.id); if (c.id === chapter) scrollToChapter(scroller.current, c.id); else onChapter(c.id) }}>
              <span className={clsx('mono text-[11px] mt-px w-4 shrink-0', inView === c.id ? 'text-accent' : 'text-fg-4')}>{c.n}</span>
              <span>{c.title}</span>
            </a>
          ))}
        </nav>
        <div ref={scroller} onScroll={onScroll} className="flex-1 min-w-0 overflow-y-auto relative" data-testid="help-content">
          <div className="max-w-[880px] mx-auto px-8 pb-24">
            {HELP_CHAPTERS.map((c) => (
              <section key={c.id} id={c.id} data-testid={`help-chapter-${c.id}`} className="pt-8 border-b border-line-1 last:border-0 pb-6">
                <div className="text-[11px] uppercase tracking-[0.1em] text-accent font-semibold">Chapter {c.n}</div>
                <h2 className="text-[22px] font-semibold tracking-tight mt-1">{c.title}</h2>
                <p className="text-[13px] text-fg-3 mt-1">{c.summary}</p>
                <ChapterBody id={c.id} />
              </section>
            ))}
          </div>
        </div>
      </div>
    </div>
  )
}

function scrollToChapter(box: HTMLElement | null, id: HelpChapterId) {
  const el = box?.querySelector<HTMLElement>(`#${id}`)
  if (box && el) box.scrollTop = el.offsetTop - 16
}
