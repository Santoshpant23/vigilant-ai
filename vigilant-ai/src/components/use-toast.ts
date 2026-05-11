import { createContext, useContext, useEffect } from 'react'

// ─── Types ──────────────────────────────────────────────────────────────────
export type ToastVariant = 'success' | 'error' | 'info'

export interface ToastContextValue {
  toast: (message: string, variant?: ToastVariant) => void
}

// Exported context so the provider component (toast.tsx) can supply a value.
export const ToastContext = createContext<ToastContextValue | null>(null)

// ─── Hook ───────────────────────────────────────────────────────────────────
export function useToast(): ToastContextValue {
  const ctx = useContext(ToastContext)
  if (!ctx) {
    // Soft-fail outside a ToastProvider — useful in tests + stories.
    return {
      toast: (msg: string) => {
        if (typeof window !== 'undefined' && console) {
          console.warn('useToast() called outside ToastProvider:', msg)
        }
      },
    }
  }
  return ctx
}

// ─── Helper: close on Escape ───────────────────────────────────────────────
export function useDismissOnEscape(onDismiss: () => void) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') onDismiss() }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onDismiss])
}
