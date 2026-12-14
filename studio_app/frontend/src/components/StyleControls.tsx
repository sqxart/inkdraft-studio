import { useEffect, useRef, useState } from 'react'
import { Dices, LibraryBig, PenLine, Waves } from 'lucide-react'
import { api, messageOf, saveBlob } from '../api/client'
import { defaultGlyphStyle, defaults, type ExportDpi, type FontItem, type FontList, type FreeformLayout, type GlyphPatchSummary, type ImagingKind, type Options, type PaperKind, type PaperRealism, type SavedStylePreset, type StudioMode } from '../types/studio'
import { bodyControls, mathControls, rhythmControls, gestures, cleanPreset, loadPresets, parseImportedPresets, exportPresetsJson } from '../utils/stylePresets'

function Slider({label,hint,value,min,max,step,change,inherited}: {inherited?:boolean;label:string;hint?:string;value:number;min:number;max:number;step:number;change:(v:number)=>void}) {
  return <label className="slider"><span>{label}<b>{value.toFixed(step===.001 ? 3 : step===1 ? 0 : 2)}{inherited && ' 默认'}</b></span>
    {hint && <small>{hint}</small>}<input type="range" min={min} max={max} step={step} value={value} onChange={e=>change(e.target.valueAsNumber)}/></label>
}
interface Props { mode:StudioMode; options:Options; setOptions:(o:Options)=>void; exportDpi:ExportDpi; setExportDpi:(dpi:ExportDpi)=>void
  fonts:FontList; body:string; math:string; setBody:(id:string)=>void; setMath:(id:string)=>void; manage:()=>void
  glyphPatches?:GlyphPatchSummary[]; onOpenGlyphPatches?:()=>void
  templateRealism?:PaperRealism; setTemplateRealism?:(r:PaperRealism)=>void
  freeformLayout?:FreeformLayout; setFreeformLayout?:(layout:FreeformLayout)=>void
  freeformRealism?:PaperRealism; setFreeformRealism?:(r:PaperRealism)=>void }
function PresetLibrary(p: Props) {
  const [list,setList] = useState<SavedStylePreset[]>([])
  const [busy,setBusy] = useState(true)
  const [selected,select] = useState(''), [name,setName] = useState(''), [feedback,report] = useState('')
  const file = useRef<HTMLInputElement>(null)
  const available = list.filter(row => !row.mode || row.mode === p.mode)
  const chosen = available.find(row => row.id === selected)

  useEffect(() => {
    let active = true
    void loadPresets().then(rows => { if (active) setList(rows) })
      .catch(error => { if (active) report(messageOf(error)) })
      .finally(() => { if (active) setBusy(false) })
    return () => { active = false }
  }, [])

  /** 以服务器返回的列表更新界面，失败时保留已显示的预设。 */
  async function commit(work: () => Promise<{presets: SavedStylePreset[]}>, message: string) {
    setBusy(true)
    try {
      const result = await work()
      setList(result.presets.map(cleanPreset))
      report(message)
      return true
    }
    catch (error) { report(messageOf(error)); return false }
    finally { setBusy(false) }
  }
  /** 保存当前风格，继续选中本次写入的预设。 */
  async function save(update?: SavedStylePreset) {
    const row = {
      id: update?.id ?? crypto.randomUUID(), name: update?.name ?? (name.trim() || `自定义风格 ${list.length + 1}`),
      updated_at: new Date().toISOString(), options: p.options, body_font_id: p.body || undefined, math_font_id: p.math,
      mode: p.mode, layout: p.freeformLayout, realism: p.templateRealism ?? p.freeformRealism,
    }
    if (await commit(() => api.savePresets([row]), `已${update ? '更新' : '保存'}「${row.name}」。`)) {
      select(row.id)
      if (!update) setName('')
    }
  }
  /** 将共享预设应用到当前编辑模式支持的样式控件。 */
  function apply(row: SavedStylePreset) {
    select(row.id)
    p.setOptions(row.options)
    const keepPaper = p.mode === 'freeform' && p.freeformRealism?.paper === 'custom'
    if (p.mode === 'freeform' && !keepPaper) {
      if (row.layout) p.setFreeformLayout?.(row.layout)
      if (row.realism) p.setFreeformRealism?.(row.realism)
    } else if (p.mode === 'template' && row.mode === 'template' && row.realism) {
      p.setTemplateRealism?.(row.realism)
    }
    const missing: string[] = []
    const installed = (id: string) => p.fonts.installed.some(font => font.id === id)
    if (row.body_font_id) {
      if (installed(row.body_font_id)) p.setBody(row.body_font_id)
      else missing.push('正文字体')
    }
    if (row.math_font_id !== undefined) {
      if (!row.math_font_id || installed(row.math_font_id)) p.setMath(row.math_font_id)
      else missing.push('数学字体')
    }
    report((keepPaper ? `已应用「${row.name}」字风（保留当前自定义纸张与版式）。` : `已应用「${row.name}」。`) + (p.mode === 'template' && !row.mode && row.realism ? '旧版预设沿用当前模板纸底与成像设置。' : '')
      + (missing.length ? missing.join('和') + '尚未安装，已沿用当前字体。' : ''))
  }
  async function importFile(source: File) {
    try {
      const incoming = parseImportedPresets(await source.text())
      await commit(() => api.savePresets(incoming), `已合并 ${incoming.length} 套风格预设。`)
    } catch (error) { report(messageOf(error)) }
  }
  /** 删除成功后清除当前选择。 */
  async function remove() {
    if (chosen && await commit(() => api.deletePreset(chosen.id), '预设已删除。')) select('')
  }
  async function exportLibrary() {
    setBusy(true)
    report('')
    try {
      const saved = await saveBlob(new Blob([exportPresetsJson(list)], {type:'application/json'}), 'inkdraft-style-presets.json')
      if (saved === 'saved') report('风格预设已导出。')
    } catch (error) { report(messageOf(error)) }
    finally { setBusy(false) }
  }
  return <section className="ins-section preset-library">
    <h3><LibraryBig/>我的风格预设库</h3>
    {!!available.length && <div className="preset-list" aria-label="当前模式可用的风格">{available.map(row =>
      <button key={row.id} disabled={busy} aria-pressed={selected === row.id} onClick={() => apply(row)}>{row.name}</button>
    )}</div>}
    <label>预设名称<input value={name} maxLength={120} onChange={e => setName(e.target.value)} placeholder="例如：课堂笔记"/></label>
    <div className="preset-actions">
      <button className="outlined" disabled={busy} onClick={() => void save()}>保存当前风格</button>
      <button disabled={busy || !chosen} onClick={() => void save(chosen)}>更新</button>
      <button disabled={busy || !chosen} onClick={() => void remove()}>删除</button>
    </div>
    <div className="preset-actions">
      <button disabled={busy || !list.length} onClick={() => void exportLibrary()}>导出 JSON</button>
      <button disabled={busy} onClick={() => file.current?.click()}>导入 JSON</button>
      <input hidden ref={file} type="file" accept=".json,application/json" aria-label="导入风格预设文件" onChange={e => {
        const source = e.target.files?.[0]
        e.target.value = ''
        if (source) void importFile(source)
      }}/>
    </div>
    <small role="status">{feedback}</small>
  </section>
}

function GlyphControls({options, setOptions, body, math}: Pick<Props, 'options'|'setOptions'> & {body?: FontItem; math?: FontItem}) {
  const glyph = options.glyph_style
  const modified = [...bodyControls,...mathControls].filter(([key]) => glyph[key] !== defaultGlyphStyle[key]).length
  const fallback: Record<string, number> = {reference_height_em:.90, internal_em:.011, tilt_deg:.35}
  return <section className="ins-section"><details className="ins-fold">
    <summary>字形与笔重精调{modified > 0 && <small>已微调 {modified} 项</small>}</summary>
    <button className="outlined" onClick={() => setOptions({...options, glyph_style:{...defaultGlyphStyle}})}>恢复字形默认</button>
    {([['正文字形',body,bodyControls], ['数学与公式字形',math,mathControls]] as const).map(([label,font,controls]) =>
      <fieldset key={label}><legend>{label}</legend>{controls.map(([key,title,min,max,step,hint]) => {
        const profileKey = key.replace(/^(body|math)_/, '')
        const value = glyph[key] ?? font?.default_profile?.[profileKey] ?? fallback[profileKey]
        return <Slider key={key} label={title} inherited={glyph[key] === null} {...{value,min,max,step,hint}}
          change={v => setOptions({...options, glyph_style:{...glyph,[key]:v}})}/>
      })}</fieldset>
    )}
  </details></section>
}

export function StyleControls(p: Props) {
  const catalogOrder = new Map(p.fonts.catalog.map((f, i) => [f.id, i]))
  const catalogById = new Map(p.fonts.catalog.map(f => [f.id, f]))
  const installed = [...p.fonts.installed].sort((a, b) => (catalogOrder.get(a.id) ?? 999) - (catalogOrder.get(b.id) ?? 999))
  const body = installed.find(f => f.id === p.body)
  const math = installed.find(f => f.id === p.math) ?? body
  const mathOnly = (f: FontItem) => f.role === 'math' || (f.recommended_for_math !== false && f.recommended_for_body === false)
  const option = (f: FontItem) => {
    const meta = catalogById.get(f.id)
    const label = f.display_name || meta?.display_name || meta?.family || f.family
    const tag = f.style_tag || meta?.style_tag || f.role_label || (mathOnly(f) ? '数学/英数' : '中文正文')
    return <option key={f.id} value={f.id}>{label} · {tag}</option>
  }
  const o = p.options
  const [seedText,setSeedText] = useState(String(o.seed))
  useEffect(() => setSeedText(String(o.seed)), [o.seed])
  const seedValid = /^-?\d+$/.test(seedText) && Number.isSafeInteger(Number(seedText))
  const presetStyles = [
    {name:'工整提交', naturalness:.55, rhythm:{...defaults.rhythm,lean_deg:.35,arc_amp_pt:.8,word_cluster:.3}, correction:false},
    {name:'日常自然', naturalness:1, rhythm:defaults.rhythm, correction:false},
    {name:'随性手记', naturalness:1.3, rhythm:{...defaults.rhythm,lean_deg:1.35,arc_amp_pt:3.3,word_cluster:.85}, correction:true},
  ]
  function seed(text:string) {
    setSeedText(text)
    if (/^-?\d+$/.test(text) && Number.isSafeInteger(Number(text))) p.setOptions({...o,seed:Number(text)})
  }
  return <div className="style-controls">
    <section className="ins-section"><h3><PenLine/>书写手感</h3><div className="segmented">
      {presetStyles.map(s=><button key={s.name} aria-pressed={o.naturalness===s.naturalness && JSON.stringify(o.rhythm)===JSON.stringify(s.rhythm) && o.strikethrough.enabled===s.correction}
        onClick={()=>p.setOptions({...o,naturalness:s.naturalness,rhythm:{...s.rhythm},strikethrough:{...defaults.strikethrough,enabled:s.correction,style:s.correction ? o.strikethrough.style : defaults.strikethrough.style}})}>{s.name}</button>)}</div>
      <label>正文字体<select value={p.body} onChange={e=>p.setBody(e.target.value)}>{!p.fonts.installed.length && <option value="">尚无已安装字体</option>}
        <optgroup label="推荐中文正文（0 缺字）">{installed.filter(f => f.recommended_for_body !== false).map(option)}</optgroup>
        <optgroup label="数学 / 纯英数（作正文会缺汉字）">{installed.filter(f => f.recommended_for_body === false).map(option)}</optgroup></select></label>
      {body?.recommended_for_body === false && <small className="field-warn" role="status">当前所选为数学/英数字体，用于中文正文可能出现缺字，建议选择“推荐中文正文”组字体。</small>}
      <label>数学与英数字体<select value={p.math} onChange={e=>p.setMath(e.target.value)}><option value="">沿用正文字体</option>
        <optgroup label="推荐数学 / 英数">{installed.filter(mathOnly).sort((a,b) => Number(b.id==='chenyuluoyan') - Number(a.id==='chenyuluoyan')).map(option)}</optgroup>
        <optgroup label="中文正文字体（兼含英数）">{installed.filter(f => !mathOnly(f)).map(option)}</optgroup></select></label>
      {!p.fonts.installed.length && <button className="text-button" onClick={p.manage}><LibraryBig/>打开字体管理</button>}
      {p.onOpenGlyphPatches && (
        <label>个人笔迹补丁
          <span className="input-action">
            <select
              value={o.glyph_patch_id ?? ''}
              onChange={e => {
                const nextId = e.target.value || undefined
                const next: Options = { ...o }
                if (nextId) next.glyph_patch_id = nextId
                else delete next.glyph_patch_id
                p.setOptions(next)
              }}
            >
              <option value="">不使用（默认字体）</option>
              {(p.glyphPatches ?? []).map(row => (
                <option key={row.patch_id} value={row.patch_id}>{row.name}（{row.char_count} 类 / {row.glyph_count} 变体）</option>
              ))}
            </select>
            <button type="button" className="outlined nowrap-btn" onClick={p.onOpenGlyphPatches}>采集/管理</button>
          </span>
        </label>
      )}
      <div className="field-grid"><label>输出预设<select value={o.preset} onChange={e=>p.setOptions({...o,preset:e.target.value as Options['preset']})}><option value="screen">屏幕</option><option value="print">打印</option></select></label>
        <label>墨色<select value={o.ink_color} onChange={e=>p.setOptions({...o,ink_color:e.target.value as Options['ink_color']})}><option value="ink-black">经典黑</option><option value="ink-blue-black">钢笔蓝黑</option><option value="ink-navy">深海蓝</option></select></label></div>
      <label>导出分辨率（纸墨 PDF 与 PNG 包）<select value={p.exportDpi} onChange={e=>p.setExportDpi(Number(e.target.value) as ExportDpi)}>
        <option value={144}>144 DPI（长文档推荐）</option><option value={150}>150 DPI</option><option value={180}>180 DPI</option>
        <option value={200}>200 DPI（标准高清）</option><option value={240}>240 DPI</option><option value={300}>300 DPI（打印级）</option>
      </select></label>
      <label>随机种子<span className="input-action"><input aria-invalid={!seedValid} aria-describedby={!seedValid ? 'seed-error' : undefined} inputMode="numeric" value={seedText} onChange={e=>seed(e.target.value)} onBlur={()=>{if(!seedValid)setSeedText(String(o.seed))}}/>
        <button className="icon-button outlined" type="button" aria-label="随机生成种子" onClick={()=>seed(String(crypto.getRandomValues(new Uint32Array(1))[0]))}><Dices/></button></span></label>
      {!seedValid && <small id="seed-error" className="error">请输入有效整数。</small>}
      <Slider label="总自然度" value={o.naturalness} min={0} max={2} step={.01} change={naturalness=>p.setOptions({...o,naturalness})}/>
    </section>
    {p.templateRealism && p.setTemplateRealism && <section className="ins-section"><h3>拍照 / 扫描仿真融合</h3>
      <label className="toggle"><span>启用真实纸墨与拍照成像</span>
        <input type="checkbox" checked={p.templateRealism.paper !== 'none' || p.templateRealism.imaging !== 'none'}
          onChange={e => p.setTemplateRealism?.(e.target.checked ? { paper: 'white-paper', imaging: 'desk-photo' } : { paper: 'none', imaging: 'none' })}/>
      </label>
      <fieldset className="field-grid" disabled={p.templateRealism.paper === 'none' && p.templateRealism.imaging === 'none'}>
        <label>纸底纹理<select value={p.templateRealism.paper} onChange={e => p.setTemplateRealism?.({ ...p.templateRealism!, paper: e.target.value as PaperKind })}>
          <option value="none">保留原底图</option><option value="white-paper">纯白微纤维</option>
          <option value="lined-paper">横线信纸</option><option value="grid-paper">5mm 方格</option>
        </select></label>
        <label>光学成像<select value={p.templateRealism.imaging} onChange={e => p.setTemplateRealism?.({ ...p.templateRealism!, imaging: e.target.value as ImagingKind })}>
          <option value="none">关闭扫拍（仅纸纹）</option><option value="clean-scan">清爽扫描件</option><option value="desk-photo">桌面自然俯拍</option>
        </select></label>
      </fieldset>
    </section>}
    <PresetLibrary {...p}/>
    <GlyphControls options={o} setOptions={p.setOptions} body={body} math={math}/>
    <section className="ins-section"><h3><Waves/>整篇节律</h3>
      <label className="toggle"><span>启用 page-flow-v2</span><input type="checkbox" checked={o.rhythm.enabled} onChange={e=>p.setOptions({...o,rhythm:{...o.rhythm,enabled:e.target.checked}})}/></label>
      <fieldset disabled={!o.rhythm.enabled}>{rhythmControls.map(([key,label,min,max,step,hint])=><Slider key={key} {...{label,hint,min,max,step}} value={o.rhythm[key]} change={v=>p.setOptions({...o,rhythm:{...o.rhythm,[key]:v}})}/>)}</fieldset>
    </section>
    <section className="ins-section"><h3>自然涂改</h3><label className="toggle"><span>模拟划掉重写</span><input type="checkbox" checked={o.strikethrough.enabled} onChange={e=>p.setOptions({...o,strikethrough:{...o.strikethrough,enabled:e.target.checked}})}/></label>
      <fieldset disabled={!o.strikethrough.enabled}><Slider label="涂改频率" min={0} max={.25} step={.01} value={o.strikethrough.rate} change={rate=>p.setOptions({...o,strikethrough:{...o.strikethrough,rate}})}/>
        <Slider label="每区 / 每题上限" min={0} max={8} step={1} value={o.strikethrough.max_per_region} change={max_per_region=>p.setOptions({...o,strikethrough:{...o.strikethrough,max_per_region}})}/>
        <label>划改样式<select value={o.strikethrough.style === 'diagonal' ? 'single_slash' : o.strikethrough.style} onChange={e=>p.setOptions({...o,strikethrough:{...o.strikethrough,style:e.target.value as keyof typeof gestures}})}>{Object.entries(gestures).map(([key,label]) => <option key={key} value={key}>{label}</option>)}</select></label>
      </fieldset></section>
  </div>
}
export type StyleProps = Props
