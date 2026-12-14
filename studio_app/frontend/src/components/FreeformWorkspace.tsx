import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { ArrowLeftRight, BookOpen, Check, Copy, ChevronLeft, ChevronRight, FileText, Image as ImageIcon, Move, RefreshCw, SlidersHorizontal, Sparkles, TrendingUp, TriangleAlert } from 'lucide-react'
import { api, messageOf } from '../api/client'
import { StyleControls, type StyleProps } from './StyleControls'
import { FreeformCanvasOverlay, type DragBehavior } from './FreeformCanvasOverlay'
import { FreeformTweakPanel } from './FreeformTweakPanel'
import { HandChartDialog } from './HandChartDialog'
import { defaultItemTweak, isDefaultTweak, type CustomPaperProfile, type FreeformLayout, type FreeformRenderResult, type FreeformTweaks, type FreeformView, type HeaderPlacement, type ImagingKind, type PaperKind, type PaperRealism } from '../types/studio'

import { applyPaperLayout, headerPlacementLabels, paperGeometryLabels, paperModeLabel, paperSizeModes, paperSizeTag } from '../utils/stylePresets'

const DEFAULT_PROMPT = String.raw`请读图解题，直接输出 InkDraft Studio 自由整页作业可用的 Markdown + LaTeX。
每题以「## 第1题」这样的题号开头，正文简洁，一行写一步。行内公式用 $...$，
独立推导每步单独用 $$...$$。分数用 \frac{分子}{分母}，根号用 \sqrt{内容}。
请省去代码围栏、**加粗**、### 子标题、--- 分割线、aligned 对齐环境和表格。`

async function copyPrompt(text: string) {
  try { await navigator.clipboard.writeText(text); return }
  catch {
    const field = document.createElement('textarea')
    const previous = document.activeElement
    field.className = 'sr'
    field.value = text
    document.body.append(field)
    try {
      field.select()
      if (!document.execCommand('copy')) throw new Error('复制失败，请检查浏览器的剪贴板权限。')
    } finally {
      field.remove()
      if (previous instanceof HTMLElement) previous.focus({preventScroll:true})
    }
  }
}

const SNIPPETS: [string, string, string][] = [
  ['# 身份栏', '# 姓名：示例姓名  学号：2026000000  班级：数理试验班\n\n', '插入每页居中身份栏'],
  ['## 题号', '\n## 4. 新题目\n解：', '插入新题目（自动整题分页）'],
  ['$行内$', '$X \\sim N(\\mu, \\sigma^2)$', '插入行内公式'],
  ['$$块级$$', '\n$$\\bar{X} = \\frac{1}{n}\\sum_{i=1}^{n} X_i$$\n', '插入居中独立公式'],
  ['圈注', '\\boxed{关键结论}', '手绘椭圆圈注'],
  ['双划线', '\\uunderline{重要推导}', '手绘双下划线'],
  ['下划线', '\\underline{核心要点}', '手绘单下划线'],
  ['矩阵', '\n$$A = \\begin{pmatrix} 1 & 0 \\\\ 0 & 2 \\end{pmatrix}$$\n', '插入矩阵'],
]

interface Props {
  papers: CustomPaperProfile[]
  onOpenPaperManager: () => void
  aiPrompt: string
  loadingSample: boolean
  markdown: string
  setMarkdown: (v: string) => void
  layout: FreeformLayout
  setLayout: (v: FreeformLayout) => void
  realism: PaperRealism
  setRealism: (v: PaperRealism) => void
  tweaks: FreeformTweaks
  setTweaks: (v: FreeformTweaks) => void
  view: FreeformView
  setView: (v: FreeformView) => void
  result: FreeformRenderResult | null
  stale: boolean
  busy: boolean
  error: { message: string; line?: number } | null
  noFonts: boolean
  loadSample: () => void
  renderNow: () => void
  manage: () => void
  style: StyleProps
}

export function FreeformWorkspace(p: Props) {
  const [page, setPage] = useState(1)
  const { view, setView } = p
  const [tab, setTab] = useState<'paper' | 'tweak' | 'style'>('paper')
  const [tweakMode, setTweakMode] = useState(false)
  const [dragMode, setDragMode] = useState<DragBehavior>('flow')
  const [selectedIds, setSelectedIds] = useState<string[]>([])
  const [split, setSplit] = useState(50)
  const [zoom, setZoom] = useState(100)
  const [chartDialogOpen, setChartDialogOpen] = useState(false)
  const textareaRef = useRef<HTMLTextAreaElement>(null)
  const canvasFieldRef = useRef<HTMLDivElement>(null)
  const [canvasViewport, setCanvasViewport] = useState<{ width: number; dpr: number }>(() => ({
    width: 600,
    dpr: typeof window !== 'undefined' ? (window.devicePixelRatio || 1) : 1,
  }))

  // 测量画布可用宽度与设备像素比：向后端请求贴近物理像素尺寸的预览图，消除高DPI缩图时的横线拍频。
  useLayoutEffect(() => {
    const node = canvasFieldRef.current
    if (!node) return
    let timer: number | undefined
    const readViewport = () => {
      const dpr = Math.max(1, window.devicePixelRatio || 1)
      if (node.clientWidth <= 0) {
        setCanvasViewport(prev => (prev.dpr === dpr ? prev : { ...prev, dpr }))
        return
      }
      const css = getComputedStyle(node)
      const padX = (parseFloat(css.paddingLeft) || 0) + (parseFloat(css.paddingRight) || 0)
      const width = Math.max(240, Math.round(node.clientWidth - padX))
      setCanvasViewport(prev => (prev.width === width && prev.dpr === dpr ? prev : { width, dpr }))
    }
    const scheduleMeasure = () => {
      window.clearTimeout(timer)
      timer = window.setTimeout(readViewport, 120)
    }
    readViewport()
    const observer = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(scheduleMeasure) : null
    observer?.observe(node)
    window.addEventListener('resize', scheduleMeasure)
    return () => {
      window.clearTimeout(timer)
      observer?.disconnect()
      window.removeEventListener('resize', scheduleMeasure)
    }
  }, [])

  const [autoPlainMath, setAutoPlainMath] = useState(false)
  const [normalizing, setNormalizing] = useState(false)
  const [summary, setSummary] = useState('')
  const [undoSource, setUndoSource] = useState<{before:string; after:string} | null>(null)
  const [copied, setCopied] = useState(false)
  const copyTimer = useRef<number>()
  const normalizeVersion = useRef(0)
  useLayoutEffect(() => {
    setNormalizing(false)
    if (p.loadingSample) { setUndoSource(null); setSummary('') }
    return () => { normalizeVersion.current++ }
  }, [p.markdown, p.loadingSample, autoPlainMath])
  useEffect(() => () => window.clearTimeout(copyTimer.current), [])
  function editSource(text: string) {
    normalizeVersion.current++
    setUndoSource(null)
    setSummary('')
    p.setMarkdown(text)
  }
  async function normalize() {
    const version = ++normalizeVersion.current
    const before = p.markdown
    setNormalizing(true)
    try {
      const result = await api.freeformNormalize(before, autoPlainMath)
      if (version !== normalizeVersion.current) return
      if (result.changed) {
        setUndoSource({before, after:result.markdown})
        p.setMarkdown(result.markdown)
      }
      setSummary([result.changes.join(' · ') || (result.changed ? '答案已整理' : '内容已规范，无需改动'), ...result.warnings].join(' · '))
    } catch (error) {
      if (version === normalizeVersion.current) setSummary(messageOf(error))
    } finally {
      if (version === normalizeVersion.current) setNormalizing(false)
    }
  }
  async function copy() {
    try {
      await copyPrompt(p.aiPrompt || DEFAULT_PROMPT)
      setCopied(true)
      window.clearTimeout(copyTimer.current)
      copyTimer.current = window.setTimeout(() => setCopied(false), 2000)
    } catch (error) { setSummary(messageOf(error)) }
  }

  const pageCount = p.result?.page_count ?? 0
  const safePage = pageCount > 0 ? Math.min(page, pageCount) : 1
  useEffect(() => setPage(safePage), [safePage])
  const allItems = useMemo(() => p.result?.audit.items ?? [], [p.result?.audit.items])
  const pageItems = useMemo(() => allItems.filter(it => it.page === safePage), [allItems, safePage])
  const activeTweakCount = useMemo(
    () => Object.values(p.tweaks).filter(t => !isDefaultTweak(t)).length,
    [p.tweaks],
  )
  // 切换页码或源码删行后自动清理已不存在的选区
  useEffect(() => {
    const valid = new Set(pageItems.map(it => it.id))
    setSelectedIds(prev => {
      const kept = prev.filter(id => valid.has(id))
      return kept.length === prev.length ? prev : kept
    })
  }, [pageItems])

  const selectItems = useCallback((ids: string[]) => {
    setSelectedIds(ids)
    if (ids.length > 0) setTab('tweak')
  }, [])

  const commitMove = useCallback((ids: string[], dxPt: number, dyPt: number) => {
    if (!ids.length) return
    const ordered = pageItems.filter(it => ids.includes(it.id)).map(it => it.id)
    if (!ordered.length) return
    const next: FreeformTweaks = { ...p.tweaks }
    const clamp = (v: number, lo: number, hi: number) => Math.max(lo, Math.min(hi, Math.round(v * 2) / 2))
    ordered.forEach((id, idx) => {
      const cur = next[id] ? { ...defaultItemTweak, ...next[id] } : { ...defaultItemTweak }
      cur.dx_pt = clamp(cur.dx_pt + dxPt, -480, 480)
      if (dragMode === 'flow') {
        // 联动顺移：垂直位移只加在选中区首项的段前流式间距上，同区及后续行自动顺移保持相对间距。
        if (idx === 0) cur.gap_before_pt = clamp(cur.gap_before_pt + dyPt, -60, 160)
      } else {
        cur.dy_pt = clamp(cur.dy_pt + dyPt, -720, 720)
      }
      if (isDefaultTweak(cur)) delete next[id]
      else next[id] = cur
    })
    p.setTweaks(next)
  }, [pageItems, p.tweaks, p.setTweaks, dragMode])

  const commitScale = useCallback((ids: string[], factor: number) => {
    if (!ids.length) return
    const next: FreeformTweaks = { ...p.tweaks }
    for (const id of ids) {
      const cur = next[id] ? { ...defaultItemTweak, ...next[id] } : { ...defaultItemTweak }
      cur.scale = Math.max(0.5, Math.min(2.0, Math.round(cur.scale * factor * 100) / 100))
      if (isDefaultTweak(cur)) delete next[id]
      else next[id] = cur
    }
    p.setTweaks(next)
  }, [p.tweaks, p.setTweaks])

  function toggleTweakMode() {
    if (tweakMode) setSelectedIds([])
    else {
      if (view === 'compare') setView('realism')
      setTab('tweak')
    }
    setTweakMode(!tweakMode)
  }
  const lineCount = p.markdown ? p.markdown.split(/\r\n|\r|\n/).length : 0

  function insertSnippet(snippet: string) {
    const el = textareaRef.current
    if (!el) {
      editSource(p.markdown + snippet)
      return
    }
    const start = el.selectionStart ?? p.markdown.length
    const end = el.selectionEnd ?? start
    const next = p.markdown.slice(0, start) + snippet + p.markdown.slice(end)
    editSource(next)
    requestAnimationFrame(() => {
      el.focus()
      const pos = start + snippet.length
      el.setSelectionRange(pos, pos)
    })
  }

  function setNum(key: Exclude<keyof FreeformLayout,'enable_marks'|'snap_to_lines'|'header_placement'>, val: number) {
    if (!Number.isFinite(val)) return
    p.setLayout({ ...p.layout, [key]: val })
  }

  const paper = p.realism.paper === 'custom' ? p.papers.find(row => row.paper_id === p.realism.custom_paper_id) : undefined
  const effectiveW = p.result?.audit.layout.page_width_pt ?? p.layout.page_width_pt ?? paper?.resolved_page_size_pt.width_pt ?? 595.2756
  const effectiveH = p.result?.audit.layout.page_height_pt ?? p.layout.page_height_pt ?? paper?.resolved_page_size_pt.height_pt ?? 841.8898
  const sizeTag = paperSizeTag(effectiveW, effectiveH)
  const cssPaperWidth = Math.max(240, Math.min(canvasViewport.width * (zoom / 100), 5.6 * zoom))
  const previewMaxWidth = Math.min(3000, Math.max(320, Math.ceil((cssPaperWidth * canvasViewport.dpr) / 32) * 32))
  const vectorUrl = p.result ? api.freeformPageUrl(p.result.render_id, safePage, 'vector', p.style.exportDpi, previewMaxWidth) : ''
  const realismUrl = p.result ? api.freeformPageUrl(p.result.render_id, safePage, 'realism', p.style.exportDpi, previewMaxWidth) : ''
  const previewRealism = p.result?.audit.realism
  const hasRealism = previewRealism && (previewRealism.paper !== 'none' || previewRealism.imaging !== 'none')
  const paperWidth = `min(${zoom}%, ${5.6 * zoom}px)`

  return <div className="workspace freeform-workspace">
    <aside className="panel freeform-editor" aria-label="Markdown 与 LaTeX 源码">
      <div className="panel-head"><FileText size={16}/><h2>Markdown + LaTeX 作业源码</h2></div>
      <div className="ai-assistant">
        <div className="assistant-actions">
          <button className="outlined" disabled={normalizing || p.loadingSample || !p.markdown.trim()} onClick={() => void normalize()}>
            <Sparkles/>{normalizing ? '正在整理…' : '智能整理 AI 答案'}</button>
          <button onClick={() => void copy()}>{copied ? <Check/> : <Copy/>}{copied ? '已复制提示词' : '复制 AI 答题提示词'}</button>
        </div>
        <label><input type="checkbox" checked={autoPlainMath} onChange={e => setAutoPlainMath(e.target.checked)}/>纯文本分数/根号转公式</label>
      </div>
      {summary && <div className="normalize-summary">
        <span role="status">{summary}</span>
        {undoSource && p.markdown === undoSource.after && <button onClick={() => {editSource(undoSource.before); setSummary('已撤销整理。')}}>撤销整理</button>}
      </div>}
      <div className="freeform-snippets" aria-label="快捷插入">
        {SNIPPETS.map(([label, text, tip]) => (
          <button key={label} type="button" title={!p.layout.enable_marks && ['圈注','双划线','下划线'].includes(label) ? tip + '，需在右侧开启「手写重点标注」才会绘制' : tip} onClick={() => insertSnippet(text)}>{label}</button>
        ))}
        <button
          type="button"
          className="snippet-accent"
          title="打开仿手绘坐标曲线图 / 手写实验记录表生成器，支持 CSV 拟合与 300 DPI PNG 导出"
          onClick={() => setChartDialogOpen(true)}
        >
          <TrendingUp size={13}/><span>手绘图表/实验表</span>
        </button>
      </div>
      <textarea
        ref={textareaRef}
        className="freeform-textarea"
        spellCheck={false}
        aria-label="自由作业源码编辑器"
        placeholder={'# 姓名：示例姓名  学号：2026000000  班级：数理试验班\n\n## 1. 题号\n解：正文支持 $行内公式$、$$独立公式$$ 与 \\boxed{圈注}、\\uunderline{双下划线}…'}
        value={p.markdown}
        onChange={e => editSource(e.target.value)}
      />
      {p.error && (
        <div className="freeform-error" role="alert">
          <TriangleAlert size={15}/>
          <span>{p.error.message}</span>
        </div>
      )}
      <div className="panel-foot">
        <span>{lineCount} 行 · {p.markdown.length} 字</span>
        <span className="spacer"/>
        <span>支持 `# 身份栏` · `## 自动分页`</span>
      </div>
    </aside>

    <section className="canvas-panel" aria-label="自由作业预览画布">
      <div className="canvas-heading">
        <h2>{sizeTag} 整页预览</h2>
        {p.result && <span className="muted">共 {pageCount} 页 · {p.result.audit.problem_count} 题</span>}
      </div>
      <div className="canvas-toolbar">
          <button className="icon-button" disabled={safePage <= 1} onClick={() => setPage(safePage - 1)} aria-label="上一页"><ChevronLeft/></button>
          <span className="page-readout">{pageCount ? `${safePage} / ${pageCount}` : '— / —'}</span>
          <button className="icon-button" disabled={safePage >= pageCount} onClick={() => setPage(safePage + 1)} aria-label="下一页"><ChevronRight/></button>
          <select aria-label="预览缩放" value={zoom} onChange={e => setZoom(Number(e.target.value))}>
            <option value={80}>80%</option>
            <option value={100}>适应宽度</option>
            <option value={125}>125%</option>
            <option value={150}>150%</option>
          </select>
          <button
            type="button"
            className={'tweak-mode-btn' + (tweakMode ? ' active' : '')}
            aria-pressed={tweakMode}
            disabled={!p.result}
            title="开启后可在纸面上直接点选/框选任意公式或正文行，自由拖放位置与角柄缩放大小"
            onClick={toggleTweakMode}
          >
            <Move size={14}/><span>画布微调{activeTweakCount > 0 ? ` (${activeTweakCount})` : ''}</span>
          </button>
          <div className="segmented" role="group" aria-label="视图模式">
            <button aria-pressed={view === 'realism'} onClick={() => setView('realism')}>纸墨成品</button>
            <button aria-pressed={view === 'vector'} onClick={() => setView('vector')}>纯矢量</button>
            <button aria-pressed={view === 'compare'} onClick={() => { setTweakMode(false); setSelectedIds([]); setView('compare') }}>卷帘对比</button>
          </div>
      </div>

      <div ref={canvasFieldRef} className="canvas-field freeform-canvas-field">
        {!p.result ? (
          <div className="start-card">
            <div className="start-body">
              <h3>无模板自由手写作业</h3>
              <p>无需准备空白 PDF，左侧直接写 Markdown + LaTeX，自动生成每页居中身份栏、整题原子分页、横线纸扫描与自然桌面俯拍效果。</p>
              <div className="start-actions">
                <button className="primary" onClick={p.markdown.trim() ? p.renderNow : p.loadSample} disabled={p.busy}>
                  <BookOpen size={16}/><span>{p.markdown.trim() ? '立即渲染预览' : '载入概率论 3 秒示例'}</span>
                </button>
                {p.noFonts && <button className="outlined" onClick={p.manage}>去字体管理安装字体</button>}
              </div>
            </div>
          </div>
        ) : (
          <div className="paper freeform-paper" style={{ width: paperWidth, aspectRatio: `${effectiveW} / ${effectiveH}` }}>
            {view === 'compare' ? (
              <div className="comparison">
                <img className="page-image" src={vectorUrl} alt={`第 ${safePage} 页纯矢量原稿`}/>
                <img
                  className="page-image compare-top"
                  src={realismUrl}
                  alt={`第 ${safePage} 页纸墨成品`}
                  style={{ clipPath: `inset(0 0 0 ${split}%)` }}
                />
                <div className="split-line" style={{ left: split + '%' }}>
                  <b><ArrowLeftRight size={15}/></b>
                </div>
                <span className="compare-badge left">纯矢量原稿</span>
                <span className="compare-badge right">{hasRealism ? '纸墨仿真成品' : '未开启纸墨'}</span>
                <input
                  type="range"
                  min={0}
                  max={100}
                  value={split}
                  aria-label="拖动对比纯矢量与纸墨成品"
                  onChange={e => setSplit(e.target.valueAsNumber)}
                />
              </div>
            ) : (
              <>
                <img
                  className="page-image"
                  src={view === 'vector' ? vectorUrl : realismUrl}
                  alt={`第 ${safePage} 页${view === 'vector' ? '纯矢量' : '纸墨成品'}预览`}
                />
                {tweakMode && (
                  <FreeformCanvasOverlay
                    pageWidthPt={effectiveW} pageHeightPt={effectiveH}
                    items={pageItems}
                    selectedIds={selectedIds}
                    setSelectedIds={selectItems}
                    dragMode={dragMode}
                    onCommitMove={commitMove}
                    onCommitScale={commitScale}
                  />
                )}
              </>
            )}
          </div>
        )}
      </div>

      <div className="canvas-foot">
        <span>{tweakMode
          ? (view === 'realism' && paper?.geometry_mode === 'scene_warp'
            ? '当前为保留环境透视成品，请切至「纯矢量」或「卷帘对比」精准对齐微调框'
            : selectedIds.length ? `已选 ${selectedIds.length} 项 · 拖动移位 / 拖四角缩放 / 方向键 1pt 精调` : '画布微调已开启：点选或拉框多选任意公式、正文行或身份栏')
          : view === 'compare' ? '拖动中线对比纯矢量与纸墨成品' : view === 'vector' ? '纯矢量无损预览' : '纸墨与拍照仿真预览'}</span>
        {p.stale && p.result && <span className="stale-tag">源码或参数已变动，自动刷新中…</span>}
        <span className="spacer"/>
        <span>{sizeTag} · {Math.round(effectiveW)} × {Math.round(effectiveH)} pt</span>
      </div>
    </section>

    <aside className="panel inspector" aria-label="纸墨与字风检查器">
      <div className="panel-head"><SlidersHorizontal size={16}/><h2>属性检查器</h2></div>
      <div className="ins-tabs ins-tabs-3" role="group" aria-label="检查器内容">
        <button aria-pressed={tab === 'paper'} onClick={() => setTab('paper')}>
          <ImageIcon size={15}/><span>纸墨版式</span>
        </button>
        <button aria-pressed={tab === 'tweak'} onClick={() => setTab('tweak')}>
          <Move size={15}/><span>局部微调{activeTweakCount > 0 ? `·${activeTweakCount}` : ''}</span>
        </button>
        <button aria-pressed={tab === 'style'} onClick={() => setTab('style')}>
          <Sparkles size={15}/><span>字风节律</span>
        </button>
      </div>
      <div className="ins-scroll">
        {tab === 'tweak' ? (
          <FreeformTweakPanel
            items={pageItems}
            allItems={allItems}
            selectedIds={selectedIds}
            setSelectedIds={selectItems}
            tweaks={p.tweaks}
            setTweaks={p.setTweaks}
            tweakMode={tweakMode}
            setTweakMode={v => {
              if (v && view === 'compare') setView('realism')
              setTweakMode(v)
              if (!v) setSelectedIds([])
            }}
            dragMode={dragMode}
            setDragMode={setDragMode}
          />
        ) : tab === 'paper' ? (
          <div className="style-controls">
            <section className="ins-section">
              <h3><ImageIcon size={15}/>纸张与拍照仿真</h3>
              {view === 'vector' && <small>当前为纯矢量模式，将直接导出无损矢量稿。PNG 包仍按所选分辨率生成。</small>}
              <fieldset className="freeform-paper-controls" disabled={view === 'vector'}>
              <label>纸张基底
                <select
                  value={p.realism.paper === 'custom' ? 'custom:' + p.realism.custom_paper_id : 'builtin:' + p.realism.paper}
                  onChange={e => {
                    const [group, key] = e.target.value.split(':')
                    p.setRealism({ ...p.realism, paper: group === 'custom' ? 'custom' : key as PaperKind, custom_paper_id: group === 'custom' ? key : null })
                    if (p.layout.page_width_pt != null || p.layout.page_height_pt != null) {
                      p.setLayout({ ...p.layout, page_width_pt: null, page_height_pt: null })
                    }
                  }}
                >
                  <optgroup label="内置纸张">
                  <option value="builtin:none">纯白无底纹</option>
                  <option value="builtin:white-paper">暖白微纹纸</option>
                  <option value="builtin:lined-paper">对齐行距横线作业纸（推荐）</option>
                  <option value="builtin:grid-paper">5mm 数学方格草稿纸</option>
                  </optgroup>
                  <optgroup label="我的自定义纸张">{p.papers.map(row => <option key={row.paper_id} value={'custom:' + row.paper_id}>{row.name}</option>)}</optgroup>
                </select>
              </label>
              </fieldset>
              <button className="outlined paper-manage-button" onClick={p.onOpenPaperManager}>管理 / 导入纸张</button>
              {paper && <div className="paper-summary"><span className="paper-mode-badge">{paperGeometryLabels[paper.geometry_mode ?? 'flat']}</span><small>{paperModeLabel(paper)} · {paperSizeModes[paper.size_mode]} · 明暗场{paper.match_lighting_field ? '开启' : '关闭'}</small>
                <button className="soft" onClick={() => p.setLayout(applyPaperLayout(p.layout, paper))}>套用推荐版式</button></div>}
              <fieldset className="freeform-paper-controls" disabled={view === 'vector'}>
              <span>成像模式</span>
              <div className="segmented" role="group" aria-label="成像模式">
                {([['none', '关闭扫拍（仅纸纹）'], ['clean-scan', '清爽扫描'], ['desk-photo', '桌面俯拍']] as [ImagingKind, string][]).map(([k, label]) => (
                  <button
                    key={k}
                    type="button"
                    aria-pressed={p.realism.imaging === k}
                    onClick={() => p.setRealism({ ...p.realism, imaging: k })}
                  >{label}</button>
                ))}
              </div>
              {p.realism.paper === 'none' && p.realism.imaging !== 'none' && <small>扫拍会在纯白基底上加入暖白纸纹。</small>}
              </fieldset>
            </section>

            <section className="ins-section">
              <h3>手写重点标注</h3>
              <label className="toggle"><span>启用手写重点标注（圈注 / 下划线）</span>
                <input aria-describedby="mark-help" type="checkbox" checked={p.layout.enable_marks}
                  onChange={e => p.setLayout({...p.layout, enable_marks:e.target.checked})}/></label>
              <small id="mark-help">{String.raw`默认关闭：源码中的 \boxed{}、\underline{}、\uunderline{} 会按干净正文排版；开启后才绘制手绘圈画与下划线。`}</small>
            </section>
            <section className="ins-section">
              <h3>{sizeTag} 排版与间距（pt）</h3>
              <label className="toggle"><span>启用横线基线网格吸附（Snap-to-Line）</span>
                <input type="checkbox" checked={p.layout.snap_to_lines} onChange={e => p.setLayout({...p.layout, snap_to_lines:e.target.checked})}/></label>
              <div className="field-grid">
                <label>基线落脚微调 (pt)<input type="number" min={-12} max={12} step={0.5} value={p.layout.baseline_offset_pt}
                  aria-describedby="baseline-offset-help" onChange={e => setNum('baseline_offset_pt', Math.max(-12, Math.min(12, e.target.valueAsNumber)))}/></label>
                <label># 身份栏位置<select value={p.layout.header_placement} onChange={e => p.setLayout({...p.layout, header_placement:e.target.value as HeaderPlacement})}>
                  {Object.entries(headerPlacementLabels).map(([key,label]) => <option key={key} value={key}>{label}</option>)}
                </select></label>
              </div>
              <small id="baseline-offset-help">正值上抬笔迹。</small>
              <div className="field-grid">
                <label>正文字号
                  <input type="number" min={10} max={26} step="any" value={p.layout.text_size_pt} onChange={e => setNum('text_size_pt', e.target.valueAsNumber)}/>
                </label>
                <label>行距（对齐横线）
                  <input type="number" min={14} max={50} step="any" value={p.layout.leading_pt} onChange={e => setNum('leading_pt', e.target.valueAsNumber)}/>
                </label>
                <label>左 / 默认水平边距
                  <input type="number" min={12} max={120} step="any" value={p.layout.margin_x_pt} onChange={e => setNum('margin_x_pt', e.target.valueAsNumber)}/>
                </label>
                <label>右边距<input type="number" min={12} max={120} step="any" placeholder="沿用左边距" value={p.layout.margin_right_pt ?? ''}
                  onChange={e => p.setLayout({...p.layout, margin_right_pt: e.target.value ? e.target.valueAsNumber : null})}/></label>
                <label>常规上边距
                  <input type="number" min={12} max={240} step="any" value={p.layout.margin_top_pt} onChange={e => setNum('margin_top_pt', e.target.valueAsNumber)}/>
                </label>
                <label>首页上边距<input type="number" min={12} max={320} step="any" placeholder="沿用常规上边距" value={p.layout.first_page_margin_top_pt ?? ''}
                  onChange={e => p.setLayout({...p.layout, first_page_margin_top_pt: e.target.value ? e.target.valueAsNumber : null})}/></label>
                <label>下边距<input type="number" min={12} max={180} step="any" value={p.layout.margin_bottom_pt}
                  onChange={e => setNum('margin_bottom_pt', e.target.valueAsNumber)}/></label>
                <label>段落间距
                  <input type="number" min={0} max={20} step="any" value={p.layout.paragraph_gap_pt} onChange={e => setNum('paragraph_gap_pt', e.target.valueAsNumber)}/>
                </label>
                <label>题间距
                  <input type="number" min={4} max={32} step="any" value={p.layout.problem_gap_pt} onChange={e => setNum('problem_gap_pt', e.target.valueAsNumber)}/>
                </label>
                <label>公式上间距
                  <input type="number" min={-10} max={36} step="any" value={p.layout.formula_gap_top_pt} onChange={e => setNum('formula_gap_top_pt', e.target.valueAsNumber)}/>
                </label>
                <label>公式下间距
                  <input type="number" min={-10} max={36} step="any" value={p.layout.formula_gap_bottom_pt} onChange={e => setNum('formula_gap_bottom_pt', e.target.valueAsNumber)}/>
                </label>
              </div>
            </section>
          </div>
        ) : (
          <StyleControls {...p.style}/>
        )}
      </div>
      <div className="ins-actions">
        <button className="primary full" onClick={p.renderNow} disabled={!p.markdown.trim() || p.busy}>
          <RefreshCw size={15}/><span>刷新整页预览</span>
        </button>
      </div>
    </aside>
    {chartDialogOpen && (
      <HandChartDialog
        inkColor={p.style.options.ink_color}
        seed={p.style.options.seed}
        bodyFontId={p.style.body}
        mathFontId={p.style.math}
        onInsertMarkdown={block => insertSnippet(block)}
        onClose={() => setChartDialogOpen(false)}
      />
    )}
  </div>
}
