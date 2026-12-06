import { useEffect, useId, useRef, type ReactNode } from 'react'
import { X } from 'lucide-react'

export function Dialog({ title, children, onClose, wide = false }: { title: string; children: ReactNode; onClose: () => void; wide?: boolean }) {
  const ref = useRef<HTMLDialogElement>(null)
  const label = useId()
  useEffect(() => {
    const el = ref.current!
    el.showModal()
    return () => el.close()
  }, [])
  return <dialog ref={ref} aria-labelledby={label} className={wide ? 'dialog wide' : 'dialog'}
    onCancel={e => { e.preventDefault(); onClose() }}>
    <header className="dialog-head"><h2 id={label}>{title}</h2><button className="icon-button" onClick={onClose} aria-label="关闭弹窗"><X /></button></header>
    {children}
  </dialog>
}
