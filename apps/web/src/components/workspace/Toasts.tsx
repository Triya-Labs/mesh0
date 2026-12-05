import { clsx } from 'clsx'
import { AlertCircle, CheckCircle2, Info, X, AlertTriangle } from 'lucide-react'
import { useWorkspace } from '../../store/workspace'

export function Toasts() {
  const toasts = useWorkspace((s) => s.toasts)
  const dismiss = useWorkspace((s) => s.dismissToast)
  return (
    <div className="fixed top-14 right-4 z-50 flex flex-col gap-2 w-80 pointer-events-none">
      {toasts.map((t) => (
        <div key={t.id} data-testid="toast" className={clsx('pointer-events-auto glass border rounded-lg p-3 flex gap-2.5 fade-up shadow-lg', t.kind === 'error' ? 'border-danger/40' : t.kind === 'success' ? 'border-success/40' : t.kind === 'warning' ? 'border-warning/40' : 'border-line-2')}>
          <span className={clsx('mt-0.5 shrink-0', t.kind === 'error' ? 'text-danger' : t.kind === 'success' ? 'text-success' : t.kind === 'warning' ? 'text-warning' : 'text-accent')}>
            {t.kind === 'error' ? <AlertCircle size={15} /> : t.kind === 'success' ? <CheckCircle2 size={15} /> : t.kind === 'warning' ? <AlertTriangle size={15} /> : <Info size={15} />}
          </span>
          <div className="flex-1 min-w-0"><div className="text-[12.5px] font-medium">{t.title}</div>{t.detail && <div className="text-[11.5px] text-fg-3 break-words">{t.detail}</div>}</div>
          <button className="icon-btn size-5 shrink-0" aria-label="Dismiss" data-testid="toast-dismiss" onClick={() => dismiss(t.id)}><X size={12} /></button>
        </div>
      ))}
    </div>
  )
}
