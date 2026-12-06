import { useEffect, useId, useRef, useState } from 'react'
import { ArrowDownToLine, BookOpen, ChevronDown, FileInput, FileOutput, FileText, FileUp, FolderArchive, FolderKanban, LayoutTemplate, PenTool, Play, Redo2, ScanSearch, Sparkles, Type, Undo2, Wrench } from 'lucide-react'
import type { FreeformLayer, StudioMode } from '../types/studio'

interface Props {
  mode: StudioMode; setMode: (m: StudioMode) => void
  freeformLayer: FreeformLayer
  loaded: boolean; busy: boolean; fonts: number
  canUndo: boolean; canRedo: boolean; onUndo: () => void; onRedo: () => void
  onOpenProjects: () => void; onOpenAi: () => void
  sample: () => void; upload: () => void; detectRegions?: () => void; importJson: () => void; exportJson: () => void
  freeformSample: () => void; exportMarkdown: () => void
  manage: () => void; render: () => void; pdf: () => void; zip: () => void
}

export function TopBar(p: Props) {
  const suffix = p.mode === 'freeform' ? (p.freeformLayer === 'vector' ? '（纯矢量）' : '（纸墨）') : ''
  const pdfLabel = '导出 PDF' + suffix
  const zipLabel = '导出 PNG 包' + suffix
  const menuId = useId()
  const triggerId = useId()
  const triggerRef = useRef<HTMLButtonElement>(null)
  const popoverRef = useRef<HTMLDivElement>(null)
  const menuGroupRef = useRef<HTMLDivElement>(null)
  const enterOnOpenRef = useRef(false)
  const [menuOpen, setMenuOpen] = useState(false)

  useEffect(() => {
    const popover = popoverRef.current
    const menuGroup = menuGroupRef.current
    if (!popover || !menuGroup) return

    const syncFallbackPosition = () => {
      if (CSS.supports('position-area', 'block-end')) return
      const trigger = triggerRef.current
      if (!trigger) return
      const rect = trigger.getBoundingClientRect()
      const menuRect = popover.getBoundingClientRect()
      const below = rect.bottom + menuRect.height + 8 <= window.innerHeight
      popover.style.top = `${Math.max(8, below ? rect.bottom + 6 : rect.top - menuRect.height - 6)}px`
      popover.style.left = `${Math.max(8, Math.min(rect.right - menuRect.width, window.innerWidth - menuRect.width - 8))}px`
    }

    const onToggle = (event: Event) => {
      const nextOpen = (event as Event & { newState?: string }).newState === 'open' || popover.matches(':popover-open')
      setMenuOpen(nextOpen)
      if (!nextOpen) {
        enterOnOpenRef.current = false
        return
      }
      syncFallbackPosition()
      if (enterOnOpenRef.current) {
        enterOnOpenRef.current = false
        const firstEnabled = menuGroup.querySelector<HTMLButtonElement>('button:not(:disabled)')
        firstEnabled?.focus({ preventScroll: true })
      }
    }

    popover.addEventListener('toggle', onToggle)

    const hasFocusGroup = 'focusGroup' in HTMLElement.prototype
    let cleanupFallback = () => {}
    if (!hasFocusGroup) {
      menuGroup.setAttribute('role', 'menu')
      const items = [...menuGroup.querySelectorAll<HTMLButtonElement>('button')]
      items.forEach(item => item.setAttribute('role', 'menuitem'))
      const onKeyDown = (event: KeyboardEvent) => {
        if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) return
        const enabled = items.filter(item => !item.disabled && item.getAttribute('aria-disabled') !== 'true')
        if (!enabled.length) return
        const current = enabled.indexOf(document.activeElement as HTMLButtonElement)
        const next = event.key === 'Home' ? 0
          : event.key === 'End' ? enabled.length - 1
          : current < 0 ? 0
          : (current + (event.key === 'ArrowUp' ? -1 : 1) + enabled.length) % enabled.length
        event.preventDefault()
        event.stopImmediatePropagation()
        enabled[next].focus({ preventScroll: true })
      }
      menuGroup.addEventListener('keydown', onKeyDown, true)
      cleanupFallback = () => {
        menuGroup.removeEventListener('keydown', onKeyDown, true)
        menuGroup.removeAttribute('role')
        items.forEach(item => item.removeAttribute('role'))
      }
    }

    const onMenuKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Tab') {
        popover.hidePopover?.()
      }
    }
    menuGroup.addEventListener('keydown', onMenuKeyDown)

    return () => {
      popover.removeEventListener('toggle', onToggle)
      menuGroup.removeEventListener('keydown', onMenuKeyDown)
      cleanupFallback()
    }
  }, [p.mode])

  useEffect(() => {
    if (p.mode !== 'template' && popoverRef.current?.matches(':popover-open')) {
      popoverRef.current.hidePopover?.()
    }
  }, [p.mode])

  const runMenuAction = (action?: () => void) => {
    popoverRef.current?.hidePopover?.()
    action?.()
  }

  return <header className="topbar">
    <div className="brand"><span className="brand-mark"><PenTool size={23} /></span><h1>InkDraft <span>Studio</span></h1></div>
    <div className="segmented mode-switch" role="group" aria-label="工作模式">
      <button type="button" aria-pressed={p.mode==='template'} onClick={()=>p.setMode('template')}>
        <LayoutTemplate size={15}/><span>模板填空 / 贴答</span>
      </button>
      <button type="button" aria-pressed={p.mode==='freeform'} onClick={()=>p.setMode('freeform')}>
        <FileText size={15}/><span>自由整页作业</span>
      </button>
    </div>
    <div className="top-actions" aria-label="文档操作">
      <button type="button" className="icon-button" onClick={p.onUndo} disabled={!p.canUndo || p.busy} title="撤销 (Ctrl+Z)" aria-label="撤销"><Undo2/></button>
      <button type="button" className="icon-button" onClick={p.onRedo} disabled={!p.canRedo || p.busy} title="重做 (Ctrl+Y)" aria-label="重做"><Redo2/></button>
      <button type="button" onClick={p.onOpenProjects} disabled={p.busy} title="工程保存与管理 (.inkdraft.json)"><FolderKanban/><span>工程</span></button>
      <button type="button" onClick={p.onOpenAi} disabled={p.busy} title="PromptEnvelope 复制与可选 BYOK AI 助手"><Sparkles/><span>AI 助手</span></button>
      <i className="separator"/>
      {p.mode === 'template' ? <>
        <button type="button" onClick={p.upload} disabled={p.busy} title="上传 PDF 或 JPG/PNG 题目原图"><FileUp/><span>上传 PDF/原图</span></button>
        <button
          id={triggerId}
          ref={triggerRef}
          type="button"
          className="menu-trigger"
          aria-haspopup="menu"
          aria-expanded={menuOpen}
          disabled={p.busy}
          title="示例模板、自动探框与模板 JSON 导入导出"
          onKeyDown={event => {
            if (event.key === 'ArrowDown' || event.key === 'Enter' || event.key === ' ') {
              enterOnOpenRef.current = true
            }
            if (event.key === 'ArrowDown' && !popoverRef.current?.matches(':popover-open')) {
              event.preventDefault()
              triggerRef.current?.click()
            } else if (event.key === 'ArrowDown' && popoverRef.current?.matches(':popover-open')) {
              event.preventDefault()
              menuGroupRef.current?.querySelector<HTMLButtonElement>('button:not(:disabled)')?.focus({ preventScroll: true })
            }
          }}
          {...({ popovertarget: menuId } as Record<string, unknown>)}
        >
          <Wrench/><span>模板工具</span><ChevronDown size={14} className="menu-chevron"/>
        </button>
        <div
          id={menuId}
          ref={popoverRef}
          className="topbar-menu-popover"
          {...({ popover: 'auto' } as Record<string, unknown>)}
        >
          <div
            ref={menuGroupRef}
            className="topbar-menu"
            aria-labelledby={triggerId}
            {...({ focusgroup: 'menu nomemory' } as Record<string, unknown>)}
          >
            <button type="button" onClick={() => runMenuAction(p.sample)} disabled={p.busy}><BookOpen/><span>载入 3 秒示例</span></button>
            {p.detectRegions && <button type="button" onClick={() => runMenuAction(p.detectRegions)} disabled={!p.loaded || p.busy}><ScanSearch/><span>自动探框</span></button>}
            <hr />
            <button type="button" onClick={() => runMenuAction(p.importJson)} disabled={!p.loaded || p.busy}><FileInput/><span>导入模板</span></button>
            <button type="button" onClick={() => runMenuAction(p.exportJson)} disabled={!p.loaded || p.busy}><FileOutput/><span>导出模板</span></button>
          </div>
        </div>
      </> : <>
        <button type="button" onClick={p.freeformSample} disabled={p.busy} title="载入概率论自由作业示例"><BookOpen/><span>载入概率论示例</span></button>
        <button type="button" onClick={p.exportMarkdown} disabled={!p.loaded || p.busy} title="保存 Markdown 源码"><FileOutput/><span>导出源码 .md</span></button>
      </>}
    </div>
    <div className="top-actions output-actions" aria-label="预览和导出">
      <button type="button" onClick={p.manage} title="字体管理"><Type/><span>字体管理</span><b className="count">{p.fonts}</b></button>
      <i className="separator"/>
      <button type="button" className="primary" onClick={p.render} disabled={!p.loaded || p.busy} title="渲染预览"><Play/><span>渲染预览</span></button>
      <button type="button" className="outlined" onClick={p.pdf} disabled={!p.loaded || p.busy} title={pdfLabel} aria-label={pdfLabel}><ArrowDownToLine/><span>{pdfLabel}</span></button>
      <button type="button" className="outlined" onClick={p.zip} disabled={!p.loaded || p.busy} title={zipLabel} aria-label={zipLabel}><FolderArchive/><span>{zipLabel}</span></button>
    </div>
  </header>
}
