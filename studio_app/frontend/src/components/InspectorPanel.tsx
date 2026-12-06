import { Fragment, useEffect, useRef, useState } from 'react'
import { AlignLeft, Braces, CheckCheck, ChevronDown, Crosshair, ListChecks, PenLine, RefreshCw, Scan, Shield, SlidersHorizontal, SquareMousePointer, Trash2 } from 'lucide-react'
import { api, messageOf } from '../api/client'
import { allRegions, isFill, type Fill, type Kind, type LatexResult, type Page, type Rect, type Region, type Template } from '../types/studio'
import { StyleControls, type StyleProps } from './StyleControls'

const formulas = [
  ['分式','a/b','\\frac{a}{b}'], ['根号','√x','\\sqrt{x}'], ['高次根','ⁿ√x','\\sqrt[3]{x}'], ['向量','x⃗','\\vec{v}'],
  ['极限','lim','\\lim_{x\\to 0}'], ['求和','∑','\\sum_{i=1}^{n} x_i'], ['积分','∫','\\int_{0}^{1} f(x)\\,dx'],
  ['分段','{','\\begin{cases} x, & x\\ge 0 \\\\ -x, & x<0 \\end{cases}'],
  ['对齐','&=','\\begin{aligned} a &= b \\\\ &= c \\end{aligned}'],
  ['矩阵','[⋮]','\\begin{pmatrix} 1 & 0 \\\\ 0 & 1 \\end{pmatrix}'],
]
const symbols = [...'αβΔθλμπσφΩ±×≤≥≈']
type Tab = 'content'|'style'
interface Props {
  tab:Tab; setTab:(tab:Tab)=>void; region:Region|null; template:Template|null; page?:Page; raw:string
  edit:(r:Region)=>void; setRaw:(s:string)=>void; remove:()=>void; preflight:()=>void; render:()=>void
  loaded:boolean; busy:boolean; style:StyleProps; setInvalid:(v:boolean)=>void; announce:(s:string)=>void
  templateRevision:number; composing:boolean; setComposing:(value:boolean)=>void
}
function Geometry({region:r, template, page, edit, setInvalid}: Pick<Props,'region'|'template'|'page'|'edit'|'setInvalid'>) {
  const fill = r && isFill(r) ? r : null
  const [name,setName] = useState(r?.id ?? '')
  const [coords,setCoords] = useState<string[]>(r?.rect.map(String) ?? ['','','',''])
  const [size,setSize] = useState(String(fill?.size_pt ?? ''))
  const [leading,setLeading] = useState(String(fill?.leading_pt ?? ''))
  const geometry = r?.rect.join(',')
  useEffect(()=>{setCoords(geometry?.split(',') ?? ['','','',''])},[geometry])
  const id = name.trim()
  const duplicate = template && allRegions(template).some(row=>row.id===id && row.id!==r?.id)
  const nameError = !r ? '' : !id ? '请输入区域 ID。' : duplicate ? '此 ID 已被其他区域使用。' : ''
  const rect = coords.map(Number) as Rect
  const [x0,y0,x1,y1] = rect
  const coordError = !r || !page ? '' : coords.some(v=>!v.trim() || !Number.isFinite(Number(v))) ? '四个坐标均须为有限数值。' :
    x0 < 0 || y0 < 0 || x1 > page.width_pt || y1 > page.height_pt ? '区域超出当前页面边界。' :
    x0 >= x1 || y0 >= y1 ? '右下角坐标须大于左上角。' : ''
  const badSize = !!fill && (!Number.isFinite(Number(size)) || Number(size)<=0)
  const badLeading = !!fill && (!Number.isFinite(Number(leading)) || Number(leading)<=0)
  const invalid = !!(nameError || coordError || badSize || badLeading)
  useEffect(()=>{setInvalid(invalid);return ()=>setInvalid(false)},[invalid,setInvalid])
  return <>
    <section className="ins-section"><h3><Scan/>区域属性</h3>
      <fieldset disabled={!r}>
        <label>区域 ID<input id="region-id" placeholder="选择画布中的区域" value={name} onChange={e=>setName(e.target.value)}
          aria-invalid={!!nameError} aria-describedby={nameError ? 'name-error' : undefined}
          onBlur={()=>{if(r && !nameError && id!==r.id)edit({...r,id})}}/></label>
        {nameError && <small id="name-error" className="error">{nameError}</small>}
        {(!r || fill) && <><label>区域类型<select value={fill?.kind ?? 'text'} onChange={e=>{if(fill)edit({...fill,kind:e.target.value as Kind} as Fill)}}>
          <option value="text">自然文本 + 行内/行间 LaTeX</option><option value="math">纯数学公式框</option></select></label>
          <div className="field-grid">{([{label:'字号',key:'size_pt',v:size,set:setSize,bad:badSize},{label:'行距',key:'leading_pt',v:leading,set:setLeading,bad:badLeading}] as const).map(f=>
            <label key={f.key}>{f.label}<span className="unit-field"><input inputMode="decimal" placeholder="—" value={f.v} aria-invalid={f.bad} aria-describedby={f.bad?'type-error':undefined}
              onChange={e=>f.set(e.target.value)} onBlur={()=>{if(fill && !f.bad && fill[f.key]!==Number(f.v))edit({...fill,[f.key]:Number(f.v)})}}/><span>pt</span></span></label>)}</div>
          {(badSize || badLeading) && <small className="error" id="type-error">字号和行距须为正数。</small>}</>}
      </fieldset>
      {r && !fill && <p className="hint"><Shield/>保护区内保留原稿内容。</p>}
    </section>
    <section className="ins-section"><h3><Crosshair/>精确位置<span className="section-unit">pt</span></h3>
      <fieldset className="coords" disabled={!r}>{['x0','y0','x1','y1'].map((key,i)=>
        <label key={key}>{key}<input aria-label={key} aria-invalid={!!coordError} aria-describedby={coordError?'coord-error':undefined} placeholder="—" inputMode="decimal" value={coords[i]}
          onChange={e=>setCoords(coords.map((v,j)=>j===i?e.target.value:v))} onBlur={()=>{if(r && !coordError && rect.some((v,j)=>v!==r.rect[j]))edit({...r,rect})}}/></label>)}</fieldset>
      {coordError && <small id="coord-error" className="error">{coordError}</small>}
    </section>
  </>
}
function Editor({region,raw,setRaw,announce,composing,setComposing}:Pick<Props,'region'|'raw'|'setRaw'|'announce'|'composing'|'setComposing'>) {
  const fill = region && isFill(region) ? region : null
  const editor = useRef<HTMLTextAreaElement>(null)
  useEffect(()=>()=>setComposing(false),[setComposing])
  const [result,setResult] = useState<LatexResult|null>(null)
  const [failure,setFailure] = useState('')
  const selection = useRef<[number,number]>([0,0])
  const kind = fill?.kind
  useEffect(()=>{
    setResult(null);setFailure('')
    if (!kind || composing) return
    const controller = new AbortController()
    const timer = window.setTimeout(async()=>{
      try {
        const checked = await api.validateLatex(raw,kind,controller.signal)
        if (!controller.signal.aborted) { setResult(checked); if(!checked.valid)announce(checked.errors[0]?.message || '公式有误') }
      } catch(e) { if(!controller.signal.aborted)setFailure(messageOf(e)) }
    },320)
    return ()=>{clearTimeout(timer);controller.abort()}
  },[kind,raw,composing,announce])
  function insert(token:string,formula:boolean) {
    const el = editor.current
    if(!el || !kind || composing) return
    const [start,end] = selection.current
    // 文本区内沿用光标所在的公式环境，正文中的新公式自动加定界符。
    const prefix = raw.slice(0,start)
    let delimiter = ''
    for(const match of prefix.matchAll(/(\\+)?(\$\$?)/g)) {
      if((match[1]?.length ?? 0)%2) continue
      if(!delimiter) delimiter = match[2]
      else if(delimiter===match[2]) delimiter=''
    }
    const text = formula && kind==='text' && !delimiter ? '$'+token+'$' : token
    setRaw(prefix+text+raw.slice(end))
    const next = start+text.length
    requestAnimationFrame(()=>{el.focus();el.setSelectionRange(next,next);selection.current=[next,next]})
  }
  return <section className="ins-section"><h3><Braces/>内容与 LaTeX</h3>
    <fieldset disabled={!fill}><div className="formula-bar" aria-label="快捷公式">
      {formulas.map(([name,label,code])=><button key={name} onClick={()=>insert(code,true)} aria-label={'插入'+name} title={name+' · '+code}>{label}</button>)}</div>
      <details className="symbols"><summary>希腊字母与运算符<ChevronDown/></summary><div>{symbols.map(s=><button key={s} onClick={()=>insert(s,false)}>{s}</button>)}</div></details>
      <label className="editor-label"><span>区域内容</span><textarea id="region-content" ref={editor} value={raw} spellCheck={false}
        placeholder={fill?'输入正文或 LaTeX 公式…':'选择填写区后编辑内容…'} onChange={e=>setRaw(e.target.value)}
        onSelect={e=>{selection.current=[e.currentTarget.selectionStart,e.currentTarget.selectionEnd]}}
        onCompositionStart={()=>setComposing(true)} onCompositionEnd={()=>setComposing(false)}
        aria-invalid={result?.valid===false} aria-describedby={result?.valid===false?'latex-errors':undefined}/></label>
    </fieldset>
    {fill && <div className={result?.valid===false || failure ? 'validation error' : 'validation'}>
      {result?.valid===false ? <div id="latex-errors">{result.errors.map((e,i)=><div key={i}>第 {e.line} 行，第 {e.column} 列 · {e.message}<pre>{e.snippet}</pre></div>)}</div>
       : failure || (result ? <><CheckCheck/>语法校验通过</> : '等待语法校验…')}
    </div>}
  </section>
}
export function InspectorPanel(p:Props) {
  const regionKey=JSON.stringify([p.templateRevision,p.region?.id])
  return <aside className="inspector panel"><div className="panel-head"><SlidersHorizontal/><h2>属性检查器</h2></div>
    <div className="ins-tabs"><button aria-pressed={p.tab==='content'} onClick={()=>p.setTab('content')}><AlignLeft/>内容与公式</button>
      <button aria-pressed={p.tab==='style'} onClick={()=>p.setTab('style')}><PenLine/>字风与节律</button></div>
    <div className="ins-scroll">{p.tab==='style' ? <StyleControls {...p.style}/> : <Fragment key={regionKey}>
      <Geometry {...p}/>
      {p.region && !isFill(p.region) ? <section className="ins-section"><button className="outlined delete" onClick={p.remove}><Trash2/>删除保护区</button></section>
        : <Editor {...p}/>}
    </Fragment>}</div>
    <div className="ins-actions"><button className="outlined" disabled={!p.loaded||p.busy} onClick={p.preflight}><ListChecks/>执行预检</button>
      <button className="soft" disabled={!p.loaded||p.busy} onClick={p.render}><RefreshCw/>刷新手写预览</button></div>
  </aside>
}
