import { useEffect, useLayoutEffect, useRef, useState, type CSSProperties } from 'react'
import { ArrowLeftRight, BookOpen, ChevronLeft, ChevronRight, Columns2, Eye, FileText, FileUp, Focus, GalleryHorizontalEnd, LoaderCircle, MousePointer2, PencilRuler, ScanLine, Shield, SlidersHorizontal, Type } from 'lucide-react'
import { api } from '../api/client'
import { handles, useCanvasInteraction } from '../hooks/useCanvasInteraction'
import { allRegions, isFill, issueText, type Page, type Preflight, type Project, type Rect, type Region, type RenderResult, type Tool, type View } from '../types/studio'

interface Props {
  project: Project | null; page: number; setPage: (n: number) => void; tool: Tool; view: View
  setView: (v: View) => void; selected: string | null; select: (id: string | null) => void
  create: (rect: Rect) => void; move: (id: string, rect: Rect) => void
  report: Preflight | null; render: RenderResult | null; stale: boolean; busy: string; loadingDoc: boolean
  sample: () => void; upload: () => void; manage: () => void; noFonts: boolean
  onDropFile?: (file: File) => void
}
function boxStyle(r: Rect, p: Page): CSSProperties {
  return { left: r[0]/p.width_pt*100+'%', top: r[1]/p.height_pt*100+'%',
    width: (r[2]-r[0])/p.width_pt*100+'%', height: (r[3]-r[1])/p.height_pt*100+'%' }
}
function SheetImage({url, label, style}: {url: string; label: string; style?: CSSProperties}) {
  const [ready, setReady] = useState('')
  const [failed, setFailed] = useState(false)
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    let active = true
    const img = new Image()
    setFailed(false)
    img.onload = () => { if (active) setReady(img.src) }
    img.onerror = () => { if (active) setFailed(true) }
    img.src = url + (attempt ? '&retry=' + attempt : '')
    return () => { active = false }
  }, [url, attempt])
  return <div className="image-layer" style={style}>
    {ready && <img src={ready} alt={label} draggable={false}/>}
    {failed ? <button className="image-retry outlined" onClick={() => setAttempt(v => v+1)}>页图加载失败，重试</button> :
      !ready.endsWith(url + (attempt ? '&retry=' + attempt : '')) && <span className="image-loading"><LoaderCircle className="spin"/>正在加载页图</span>}
  </div>
}
function Startup(p: Props) {
  return <div className="start-card">
    <div className="sample-art" aria-hidden="true"><div className="sheet-shadow"/><div className="sample-thumb"><img src="/sample-sheet.png" alt=""/></div>
      <svg className="pendulum" viewBox="0 0 105 130" fill="none" stroke="currentColor" aria-hidden="true">
        <path d="M34 18h43m-38 0 6-7m3 7 6-7m3 7 6-7m3 7 6-7" strokeWidth="1.5"/>
        <path d="M54 21v91M18 102q36 20 73-1" strokeDasharray="3 4"/>
        <path d="m54 21 31 78M54 52a31 31 0 0 0 12-2" strokeWidth="1.7"/>
        <circle cx="54" cy="21" r="2.5" fill="currentColor"/><circle cx="86" cy="102" r="5.5" fill="#d3e2f1" strokeWidth="1.6"/>
        <circle cx="54" cy="109" r="5.5" strokeDasharray="2 2"/>
        <text x="60" y="66" fill="currentColor" stroke="none" fontSize="13">θ</text>
      </svg>
      <i className="registration tl"/><i className="registration tr"/><i className="registration bl"/><i className="registration br"/>
    </div>
    <div className="start-body"><h2>打开实验报告或题目原图</h2><p>从单摆实验示例开始，或直接拖入 PDF / JPG / PNG 题目原图自动探框贴答。</p>
      <button className="primary" disabled={!!p.busy} onClick={p.sample}><BookOpen/>载入 3 秒示例实验报告<ChevronRight/></button>
      <button className="outlined" disabled={!!p.busy} onClick={p.upload}><FileUp/>上传 PDF / JPG / PNG 原图</button>
      {p.noFonts && <button className="text-button font-shortcut" onClick={p.manage}><Type/>添加手写字体<ChevronRight/></button>}
    </div>
  </div>
}
function Paper({p, pageInfo, width, underlay, errors}: {p: Props; pageInfo: Page; width: number; underlay: boolean; errors: boolean}) {
  const rows = allRegions(p.project!.template).filter(r => r.page === p.page)
  const {surface, draft, events} = useCanvasInteraction({page:pageInfo, tool:p.tool, regions:rows, enabled:p.view==='design' && !p.loadingDoc,
    select:p.select, create:p.create, move:p.move})
  const [split, setSplit] = useState(50)
  const original = api.pageUrl(p.project!.doc.doc_id, p.page)
  const ink = p.render && api.renderPageUrl(p.render.render_id, p.page)
  const overlays = (r: Region) => {
    const report = p.report?.regions.find(i => i.id === r.id && i.status !== 'OK')
    if (p.view !== 'design' && (!report || !errors)) return null
    const selected = r.id === p.selected && p.view === 'design'
    const rect = draft?.id === r.id ? draft.rect : r.rect
    return <div key={r.id} className="overlay-group">
      <div data-region={r.id} className={['area', isFill(r) ? 'fill' : 'protect', selected ? 'selected' : '', report ? 'invalid' : ''].join(' ')} style={{...boxStyle(rect,pageInfo),zIndex:selected ? 4 : report ? 3 : 2}}>
        <span className="area-id">{isFill(r) ? <ScanLine/> : <Shield/>}{r.id}</span>
        {selected && <><span className="measure">{rect[0].toFixed(1)}, {rect[1].toFixed(1)} · {(rect[2]-rect[0]).toFixed(1)} × {(rect[3]-rect[1]).toFixed(1)} pt</span>
          {handles.map(h => <i key={h} data-handle={h} className={'handle '+h}/>)}</>}
        {report && <span className="area-error">{issueText(report)}</span>}
      </div>
      {report?.ink_bounds_pt && <div className="ink-bounds" style={boxStyle(report.ink_bounds_pt,pageInfo)}/>}
    </div>
  }
  return <div className="paper" style={{width,aspectRatio:pageInfo.width_pt+'/'+pageInfo.height_pt}}>
    <SheetImage url={original} label={'原稿第 '+p.page+' 页'}/>
    {ink && (p.view !== 'design' || underlay) && <SheetImage url={ink} label={'手写稿第 '+p.page+' 页'}
      style={{opacity:p.view==='design' ? 0.46 : 1, clipPath:p.view==='compare' ? `inset(0 0 0 ${split}%)` : undefined}}/>}
    <div ref={surface} className={'surface '+(p.view==='design' ? p.tool : 'read-only')} {...events}>
      {rows.map(overlays)}{draft?.operation === 'new' && <div className={'area drawing '+(p.tool==='protect' ? 'protect' : 'fill')} style={boxStyle(draft.rect,pageInfo)}/>}
    </div>
    {p.view==='compare' && ink && <div className="comparison"><span className="original-label">空白原稿</span><span className="ink-label">手写成品</span>
      <i className="split-line" style={{left:split+'%'}}><b><ArrowLeftRight/></b></i>
      <input type="range" aria-label="卷帘分屏位置" aria-valuetext={'空白原稿 '+split+'%'} min="0" max="100" value={split} onChange={e => setSplit(e.target.valueAsNumber)}/>
    </div>}
  </div>
}
export function TemplateCanvas(p: Props) {
  const [zoom,setZoom] = useState('fit'), [underlay,setUnderlay] = useState(false), [errors,setErrors] = useState(true)
  const [dragOverFile, setDragOverFile] = useState(false)
  const viewport = useRef<HTMLDivElement>(null)
  const [available,setAvailable] = useState(600)
  const info = p.project?.doc.pages.find(row => row.page===p.page)
  useLayoutEffect(() => {
    const node = viewport.current!
    const measure = () => { const css = getComputedStyle(node); setAvailable(Math.max(1,node.clientWidth - parseFloat(css.paddingLeft) - parseFloat(css.paddingRight))) }
    const observer = new ResizeObserver(measure)
    observer.observe(node)
    measure()
    return () => observer.disconnect()
  }, [])
  useEffect(() => { viewport.current?.scrollTo(0,0) }, [p.project?.doc.doc_id,p.page])
  const width = info && (zoom==='fit' ? available : info.width_pt*96/72*Number(zoom))
  return <main className="canvas-panel">
    <div className="canvas-heading"><div><PencilRuler/><h2>模板画布</h2></div>
      <span className="doc-name" title={p.project?.doc.filename}>{p.project ? (p.project.doc.filename==='sample_pendulum_lab_report.pdf' ? '单摆实验示例.pdf' : p.project.doc.filename) : '未载入文档'}</span>
    </div>
    <div className="canvas-toolbar"><div className="page-tools">
      <button className="icon-button" aria-label="上一页" disabled={!info || p.page===1} onClick={() => p.setPage(p.page-1)}><ChevronLeft/></button>
      <span className="page-number">{p.project ? p.page+' / '+p.project.doc.page_count : '— / —'}</span>
      <button className="icon-button" aria-label="下一页" disabled={!p.project || p.page===p.project.doc.page_count} onClick={() => p.setPage(p.page+1)}><ChevronRight/></button>
      <i className="separator"/><label className="zoom"><Focus/><select aria-label="缩放倍率" value={zoom} onChange={e=>setZoom(e.target.value)}>
        <option value="fit">适应宽度</option>{[.75,1,1.25,1.5].map(z=><option key={z} value={z}>{z*100}%</option>)}</select></label>
    </div><div className="segmented view-modes">{([{v:'design',name:'设计模式',Icon:PencilRuler},{v:'preview',name:'手写预览',Icon:Eye},{v:'compare',name:'卷帘对比',Icon:Columns2}] as const)
      .map(({v,name,Icon}) => <button key={v} aria-pressed={p.view===v} disabled={!p.project} title={name} onClick={()=>p.setView(v)}><Icon/>{name}</button>)}</div></div>
    <div className={'canvas-field' + (dragOverFile ? ' drag-file' : '')}
      onDragOver={e => {
        if (e.dataTransfer.types.includes('Files')) {
          e.preventDefault()
          setDragOverFile(true)
        }
      }}
      onDragLeave={() => setDragOverFile(false)}
      onDrop={e => {
        setDragOverFile(false)
        const file = e.dataTransfer.files?.[0]
        if (file && /\.(pdf|png|jpe?g|webp|bmp)$/i.test(file.name)) {
          e.preventDefault()
          p.onDropFile?.(file)
        }
      }}>
      <div className="ruler-x" aria-hidden="true"/><div className="ruler-y" aria-hidden="true"/>
      <div ref={viewport} className={'viewport'+(!p.project ? ' vacant' : '')}>
        {info && width ? <Paper key={p.project!.doc.doc_id+'-'+p.page+'-'+p.tool+'-'+p.view} p={p} pageInfo={info} width={width} underlay={underlay} errors={errors}/> : !p.project && <Startup {...p}/>}
      </div>{p.busy && <div className="working"><LoaderCircle className="spin"/>{p.busy}</div>}
    </div>
    <div className="canvas-foot"><span><MousePointer2/>{p.view==='design' ? ({select:'选择编辑', fill:'拖动画出填写区',protect:'拖动画出保护区'})[p.tool] : p.view==='preview' ? '手写预览' : '拖动或用方向键调整分屏'}</span>
      {p.render && <>{p.stale && <span className="warning">预览待刷新</span>}
        {p.view!=='compare' && <label><input type="checkbox" checked={p.view==='design' ? underlay : errors} onChange={e=>p.view==='design' ? setUnderlay(e.target.checked) : setErrors(e.target.checked)}/>{p.view==='design' ? '叠加上次预览' : '显示报错'}</label>}</>}
      <span className="unit">单位 · pt</span>
    </div>
  </main>
}
