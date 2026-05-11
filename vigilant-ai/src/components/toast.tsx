import { useCallback, useState } from 'react'
import { CheckCircle2, AlertTriangle, Info, X } from 'lucide-react'
import { ToastContext, type ToastVariant } from './use-toast'

interface Toast {
  id: number
  message: string
  variant: ToastVariant
}

const VARIANT_STYLE: Record<ToastVariant, { ring: string; bg: string; icon: React.ReactNode }> = {
  success: { ring: 'ring-emerald-200', bg: 'bg-emerald-50 text-emerald-800', icon: <CheckCircle2 className="w-4 h-4 text-emerald-600" /> },
  error:   { ring: 'ring-red-200',     bg: 'bg-red-50 text-red-800',         icon: <AlertTriangle className="w-4 h-4 text-red-600" /> },
  info:    { ring: 'ring-slate-200',   bg: 'bg-white text-slate-800',         icon: <Info className="w-4 h-4 text-slate-500" /> },
}

export function ToastProvider({ children }: { children: React.ReactNode }) {
  const [toasts, setToasts] = useState<Toast[]>([])

  const dismiss = useCallback((id: number) => {
    setToasts((prev) => prev.filter((t) => t.id !== id))
  }, [])

  const toast = useCallback((message: string, variant: ToastVariant = 'info') => {
    const id = Date.now() + Math.floor(Math.random() * 1000)
    setToasts((prev) => [...prev, { id, message, variant }])
    // Auto-dismiss after 4 seconds.
    setTimeout(() => dismiss(id), 4000)
  }, [dismiss])

  return (
    <ToastContext.Provider value={{ toast }}>
      {children}
      {/* Toast container — fixed top-right. pointer-events-none on the wrapper
          so it never blocks clicks; individual toasts re-enable it. */}
      <div className="fixed top-4 right-4 z-[100] flex flex-col gap-2 pointer-events-none">
        {toasts.map((t) => {
          const v = VARIANT_STYLE[t.variant]
          return (
            <div
              key={t.id}
              className={`pointer-events-auto flex items-start gap-3 px-4 py-3 rounded-xl shadow-lg ring-1 ${v.bg} ${v.ring} animate-fade-up max-w-sm`}
              role="status"
            >
              <div className="mt-0.5 shrink-0">{v.icon}</div>
              <p className="text-sm leading-snug flex-1">{t.message}</p>
              <button
                onClick={() => dismiss(t.id)}
                className="cursor-pointer text-gray-400 hover:text-gray-700 shrink-0"
                aria-label="Dismiss"
              >
                <X className="w-4 h-4" />
              </button>
            </div>
          )
        })}
      </div>
    </ToastContext.Provider>
  )
}
