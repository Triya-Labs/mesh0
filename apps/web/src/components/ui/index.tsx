/** Small, dependency-free UI primitives styled with the mesh0 tokens. */
import { clsx } from 'clsx'
import { ChevronDown, Info, X } from 'lucide-react'
import { useEffect, useId, useRef, useState, type ReactNode } from 'react'

export function Spinner({ className }: { className?: string }) {
  return <span className={clsx('inline-block size-3.5 rounded-full border-2 border-fg-4 border-t-accent spin', className)} />
}

export function Kbd({ children }: { children: ReactNode }) {
  return <span className="kbd">{children}</span>
}

export function Badge({ children, tone = 'neutral', className }: { children: ReactNode; tone?: 'neutral' | 'accent' | 'success' | 'warning' | 'danger' | 'violet'; className?: string }) {
  const tones = {
    neutral: 'bg-bg-4 text-fg-2 border-line-2',
    accent: 'bg-accent-soft text-accent border-accent/30',
    success: 'bg-success-soft text-success border-success/30',
    warning: 'bg-warning-soft text-warning border-warning/30',
    danger: 'bg-danger-soft text-danger border-danger/30',
    violet: 'bg-violet/15 text-violet border-violet/30',
  }
  return <span className={clsx('inline-flex items-center gap-1 h-5 px-1.5 rounded text-[10.5px] font-semibold border whitespace-nowrap', tones[tone], className)}>{children}</span>
}

export function Toggle({ checked, onChange, label, hint, disabled }: { checked: boolean; onChange: (v: boolean) => void; label?: ReactNode; hint?: string; disabled?: boolean }) {
  return (
    <label className={clsx('flex items-center justify-between gap-3 py-1 select-none', disabled && 'opacity-50')} title={hint}>
      {label && <span className="text-[12.5px] text-fg-2">{label}</span>}
      <button type="button" role="switch" aria-checked={checked} disabled={disabled} onClick={() => onChange(!checked)}
        className={clsx('relative h-[18px] w-8 rounded-full transition-colors shrink-0', checked ? 'bg-accent' : 'bg-bg-5 border border-line-2')}>
        <span className={clsx('absolute top-[2px] size-[14px] rounded-full bg-white transition-transform shadow', checked ? 'translate-x-[16px]' : 'translate-x-[1px]')} />
      </button>
    </label>
  )
}

export function Field({ label, hint, children, inline, className }: { label: ReactNode; hint?: string; children: ReactNode; inline?: boolean; className?: string }) {
  return (
    <div className={clsx(inline ? 'grid grid-cols-[1fr_auto] items-center gap-2' : 'flex flex-col gap-1', className)}>
      <span className="field-label inline-flex items-center gap-1">
        {label}
        {hint && <span title={hint} className="text-fg-4 hover:text-fg-2 cursor-help"><Info size={11} /></span>}
      </span>
      {children}
    </div>
  )
}

export function NumberField({ value, onChange, onClear, unit, step, min, max, precision = 4, className, disabled, placeholder, width = 'w-full' }: {
  value: number | null | undefined; onChange: (v: number) => void; onClear?: () => void; unit?: string; step?: number; min?: number; max?: number; precision?: number; className?: string; disabled?: boolean; placeholder?: string; width?: string
}) {
  const [text, setText] = useState(value == null ? '' : fmt(value, precision))
  const [editing, setEditing] = useState(false)
  useEffect(() => { if (!editing) setText(value == null ? '' : fmt(value, precision)) }, [value, editing, precision])
  const commit = () => {
    setEditing(false)
    if (text.trim() === '' && onClear) { onClear(); setText(''); return }
    const v = parseFloat(text.replace(',', '.'))
    if (Number.isFinite(v) && !(min != null && min > 0 && v <= 0)) {
      const c = Math.min(max ?? Infinity, Math.max(min ?? -Infinity, v))
      if (c !== value) onChange(c)
      setText(fmt(c, precision))
    } else setText(value == null ? '' : fmt(value, precision))
  }
  const nudge = (dir: 1 | -1) => {
    const s = step ?? (value && Math.abs(value) > 0 ? Math.pow(10, Math.floor(Math.log10(Math.abs(value))) - 1) : 0.1)
    const v = Math.min(max ?? Infinity, Math.max(min ?? -Infinity, (value ?? 0) + dir * s))
    onChange(Number(v.toPrecision(6)))
  }
  return (
    <div className={clsx('relative flex items-center', width, className)}>
      <input className={clsx('input mono pr-7', unit && 'pr-12')} inputMode="decimal" value={text} disabled={disabled} placeholder={placeholder}
        onFocus={() => setEditing(true)} onChange={(e) => setText(e.target.value)} onBlur={commit}
        onKeyDown={(e) => { if (e.key === 'Enter') (e.target as HTMLInputElement).blur(); if (e.key === 'ArrowUp') { e.preventDefault(); nudge(1) } if (e.key === 'ArrowDown') { e.preventDefault(); nudge(-1) } }} />
      {unit && <span className="absolute right-6 text-[11px] text-fg-4 pointer-events-none">{unit}</span>}
      <div className="absolute right-1 flex flex-col">
        <button type="button" tabIndex={-1} disabled={disabled} className="h-3 w-4 flex items-center justify-center text-fg-4 hover:text-fg-1" onClick={() => nudge(1)}><ChevronDown size={9} className="rotate-180" /></button>
        <button type="button" tabIndex={-1} disabled={disabled} className="h-3 w-4 flex items-center justify-center text-fg-4 hover:text-fg-1" onClick={() => nudge(-1)}><ChevronDown size={9} /></button>
      </div>
    </div>
  )
}

function fmt(v: number, p: number) {
  if (!Number.isFinite(v)) return ''
  if (Number.isInteger(v)) return String(v)
  return String(Number(v.toPrecision(p)))
}

export function TextField({ value, onChange, placeholder, className, autoFocus, onEnter, onBlur }: { value: string; onChange: (v: string) => void; placeholder?: string; className?: string; autoFocus?: boolean; onEnter?: () => void; onBlur?: () => void }) {
  return <input className={clsx('input', className)} value={value} placeholder={placeholder} autoFocus={autoFocus} onChange={(e) => onChange(e.target.value)} onBlur={onBlur} onKeyDown={(e) => { if (e.key === 'Enter') { (e.target as HTMLInputElement).blur(); onEnter?.() } }} />
}

export function Select<T extends string | number>({ value, onChange, options, className, disabled, ariaLabel, testId }: { value: T; onChange: (v: T) => void; options: { value: T; label: string; hint?: string }[]; className?: string; disabled?: boolean; ariaLabel?: string; testId?: string }) {
  return (
    <div className={clsx('relative', className)}>
      <select className="input appearance-none pr-7" aria-label={ariaLabel} data-testid={testId} value={String(value)} disabled={disabled} onChange={(e) => { const o = options.find((x) => String(x.value) === e.target.value); if (o) onChange(o.value) }}>
        {options.map((o) => <option key={String(o.value)} value={String(o.value)} title={o.hint}>{o.label}</option>)}
      </select>
      <ChevronDown size={12} className="absolute right-2 top-1/2 -translate-y-1/2 text-fg-4 pointer-events-none" />
    </div>
  )
}

export function Segmented<T extends string | number>({ value, onChange, options, className, size = 'md' }: { value: T; onChange: (v: T) => void; options: { value: T; label: ReactNode; title?: string; disabled?: boolean }[]; className?: string; size?: 'sm' | 'md' }) {
  return (
    <div className={clsx('inline-flex p-0.5 rounded-md bg-bg-1 border border-line-2 gap-0.5', className)}>
      {options.map((o) => (
        <button key={String(o.value)} type="button" title={o.title} disabled={o.disabled} onClick={() => onChange(o.value)}
          className={clsx('rounded-[5px] font-medium transition-colors whitespace-nowrap flex items-center justify-center gap-1', size === 'sm' ? 'h-6 px-2 text-[11.5px]' : 'h-7 px-2.5 text-[12px]',
            value === o.value ? 'bg-bg-4 text-fg-1 shadow-sm' : 'text-fg-3 hover:text-fg-1', o.disabled && 'opacity-40')}>
          {o.label}
        </button>
      ))}
    </div>
  )
}

export function Slider({ value, onChange, min = 0, max = 1, step = 0.01, className, marks, ariaLabel, testId }: { value: number; onChange: (v: number) => void; min?: number; max?: number; step?: number; className?: string; marks?: string[]; ariaLabel?: string; testId?: string }) {
  const pct = ((value - min) / (max - min)) * 100
  return (
    <div className={clsx('flex flex-col gap-1', className)}>
      <input type="range" aria-label={ariaLabel} data-testid={testId} min={min} max={max} step={step} value={value} onChange={(e) => onChange(parseFloat(e.target.value))}
        className="w-full h-1.5 appearance-none rounded-full cursor-pointer accent-accent"
        style={{ background: `linear-gradient(90deg, var(--color-accent) ${pct}%, var(--color-bg-5) ${pct}%)` }} />
      {marks && <div className="flex justify-between text-[10px] text-fg-4">{marks.map((m) => <span key={m}>{m}</span>)}</div>}
    </div>
  )
}

export function ProgressBar({ value, indeterminate, tone = 'accent', className }: { value: number; indeterminate?: boolean; tone?: 'accent' | 'success' | 'danger'; className?: string }) {
  const color = { accent: 'bg-accent', success: 'bg-success', danger: 'bg-danger' }[tone]
  return (
    <div className={clsx('h-1.5 w-full rounded-full bg-bg-5 overflow-hidden', className)}>
      <div className={clsx('h-full rounded-full transition-[width] duration-300', color, indeterminate && 'animate-pulse')} style={{ width: `${indeterminate ? 100 : Math.max(2, Math.min(100, value))}%` }} />
    </div>
  )
}

export function Collapsible({ title, children, defaultOpen = true, right, className }: { title: ReactNode; children: ReactNode; defaultOpen?: boolean; right?: ReactNode; className?: string }) {
  const [open, setOpen] = useState(defaultOpen)
  return (
    <div className={clsx('flex flex-col', className)}>
      <div className="flex items-center h-8 gap-1">
        <button type="button" onClick={() => setOpen(!open)} className="flex items-center gap-1 flex-1 text-left section-title hover:text-fg-1">
          <ChevronDown size={12} className={clsx('transition-transform', !open && '-rotate-90')} />
          {title}
        </button>
        {right}
      </div>
      {open && <div className="flex flex-col gap-2.5 pb-3">{children}</div>}
    </div>
  )
}

export function Dialog({ open, onClose, title, children, width = 'max-w-xl', footer }: { open: boolean; onClose: () => void; title: ReactNode; children: ReactNode; width?: string; footer?: ReactNode }) {
  const id = useId()
  useEffect(() => {
    if (!open) return
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose() }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [open, onClose])
  if (!open) return null
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 backdrop-blur-sm p-6" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose() }}>
      <div role="dialog" aria-labelledby={id} className={clsx('card w-full fade-up', width)} style={{ boxShadow: 'var(--shadow-pop)' }}>
        <div className="flex items-center justify-between px-5 h-12 border-b border-line-1">
          <h2 id={id} className="text-[14px] font-semibold">{title}</h2>
          <button className="icon-btn" onClick={onClose} aria-label="Close"><X size={15} /></button>
        </div>
        <div className="px-5 py-4">{children}</div>
        {footer && <div className="flex items-center justify-end gap-2 px-5 h-14 border-t border-line-1">{footer}</div>}
      </div>
    </div>
  )
}

export function EmptyState({ icon, title, children, className }: { icon?: ReactNode; title: ReactNode; children?: ReactNode; className?: string }) {
  return (
    <div className={clsx('flex flex-col items-center justify-center text-center gap-2 py-8 px-4', className)}>
      {icon && <div className="text-fg-4 mb-1">{icon}</div>}
      <div className="text-[13px] font-medium text-fg-2">{title}</div>
      {children && <div className="text-[12px] text-fg-3 max-w-[280px]">{children}</div>}
    </div>
  )
}

export function Stat({ label, value, sub, className, mono = true }: { label: ReactNode; value: ReactNode; sub?: ReactNode; className?: string; mono?: boolean }) {
  return (
    <div className={clsx('flex flex-col gap-0.5 min-w-0', className)}>
      <span className="text-[10.5px] uppercase tracking-[0.06em] text-fg-4 font-semibold truncate">{label}</span>
      <span className={clsx('text-[15px] text-fg-1 leading-tight truncate', mono && 'mono')}>{value}</span>
      {sub && <span className="text-[11px] text-fg-3 truncate">{sub}</span>}
    </div>
  )
}

export function Row({ label, value, className, testId, dataValue }: { label: ReactNode; value: ReactNode; className?: string; testId?: string; dataValue?: string | number }) {
  return (
    <div className={clsx('flex items-baseline justify-between gap-3 py-[3px] text-[12.5px]', className)} data-testid={testId} data-value={dataValue}>
      <span className="text-fg-3 truncate">{label}</span>
      <span className="text-fg-1 mono text-right truncate">{value}</span>
    </div>
  )
}

/** Simple SVG histogram with an acceptance threshold marker. */
export function Histogram({ counts, rangeMin, rangeMax, threshold, higherIsBetter, height = 64, onHover, onPick, picked, className, metric }: {
  counts: number[]; rangeMin: number; rangeMax: number; threshold?: number; higherIsBetter?: boolean; height?: number; onHover?: (i: number | null) => void
  /** metric name, written on each bin as data-metric (stable selector for tests) */
  metric?: string
  /** click on a bin; `picked` outlines the chosen one */
  onPick?: (i: number) => void; picked?: number | null; className?: string
}) {
  const max = Math.max(1, ...counts)
  const n = counts.length
  const w = 100
  const bw = w / n
  const tx = threshold == null ? null : ((threshold - rangeMin) / (rangeMax - rangeMin)) * w
  return (
    <svg viewBox={`0 0 ${w} ${height}`} preserveAspectRatio="none" className={clsx('w-full', className)} style={{ height }}>
      {counts.map((c, i) => {
        const h = (Math.log1p(c) / Math.log1p(max)) * (height - 4)
        const x0 = rangeMin + (i / n) * (rangeMax - rangeMin)
        const bad = threshold != null && (higherIsBetter ? x0 + (rangeMax - rangeMin) / n <= threshold : x0 >= threshold)
        return <rect key={i} x={i * bw + 0.3} y={height - h} width={bw - 0.6} height={h} rx={0.4} fill={bad ? 'var(--color-danger)' : 'var(--color-accent)'} opacity={picked == null || picked === i ? (bad ? 0.85 : 0.75) : 0.25}
          data-testid="hist-bin" data-metric={metric} data-bin={i} data-count={c} data-picked={picked === i ? 'true' : undefined}
          className={onPick && c > 0 ? 'cursor-pointer' : undefined}
          onClick={onPick && c > 0 ? (e) => { e.stopPropagation(); onPick(i) } : undefined}
          onMouseEnter={() => onHover?.(i)} onMouseLeave={() => onHover?.(null)} />
      })}
      {tx != null && <line x1={tx} x2={tx} y1={0} y2={height} stroke="var(--color-warning)" strokeWidth={0.6} strokeDasharray="1.5 1.5" />}
    </svg>
  )
}

export function Tooltip({ label, children, side = 'bottom' }: { label: ReactNode; children: ReactNode; side?: 'bottom' | 'top' | 'right' | 'left' }) {
  const [show, setShow] = useState(false)
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const pos = { bottom: 'top-full mt-1.5 left-1/2 -translate-x-1/2', top: 'bottom-full mb-1.5 left-1/2 -translate-x-1/2', right: 'left-full ml-1.5 top-1/2 -translate-y-1/2', left: 'right-full mr-1.5 top-1/2 -translate-y-1/2' }[side]
  return (
    <span className="relative inline-flex" onMouseEnter={() => { timer.current = setTimeout(() => setShow(true), 350) }} onMouseLeave={() => { if (timer.current) clearTimeout(timer.current); setShow(false) }}>
      {children}
      {show && <span role="tooltip" className={clsx('absolute z-50 px-2 py-1 rounded-md text-[11px] text-fg-1 whitespace-nowrap pointer-events-none glass border border-line-2', pos)}>{label}</span>}
    </span>
  )
}
