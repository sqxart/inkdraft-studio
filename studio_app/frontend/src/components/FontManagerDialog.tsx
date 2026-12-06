import { useEffect, useRef, useState } from 'react'
import { Check, Download, ExternalLink, FileUp, LoaderCircle, Stethoscope, Trash2 } from 'lucide-react'
import { api, messageOf } from '../api/client'
import type { Doctor, FontAuditReport, FontItem, FontList } from '../types/studio'
import { Dialog } from './Dialog'

const EXTERNAL_FONT_SOURCES: [string, string, string][] = [
  ['Google Fonts 简体手写专区', 'https://fonts.google.com/?subset=chinese-simplified&category=Handwriting', '纯开源 SIL OFL 1.1'],
  ['猫啃网 · 免费商用中文字体库', 'https://www.maoken.com/all-fonts', '丰富硬笔/手写体，请按单字说明核对授权'],
  ['ZeoSeven 开源中文字库', 'https://fonts.zeoseven.com/', '开源手写与硬笔中文字体聚合'],
  ['GitHub Free-Font 免费字库索引', 'https://github.com/jaywcjlove/free-font', '社区维护的免费商用中文字体清单'],
]

interface Props {
  fonts:FontList; refresh:()=>Promise<void>; close:()=>void
  busy:string; feedback:string; setFeedback:(text:string)=>void
  action:(label:string,work:()=>Promise<unknown>,changesFonts?:boolean)=>Promise<void>
}
export function FontManagerDialog({fonts,refresh,close,busy,feedback,setFeedback,action}:Props) {
  const file = useRef<HTMLInputElement>(null)
  const [drag,setDrag] = useState(false), [probe,setProbe] = useState('')
  const [diagnosis,setDiagnosis] = useState<{probe_text:string; report:Doctor}|null>(null)
  const [auditReport,setAuditReport] = useState<FontAuditReport|null>(null)
  const report=diagnosis?.probe_text===probe ? diagnosis.report : null
  const [remove,setRemove] = useState<FontItem|null>(null)
  useEffect(()=>{refresh().catch(e=>setFeedback(messageOf(e)))},[refresh,setFeedback])
  function mutate(label:string, work:()=>Promise<unknown>) {
    if(busy) return
    setDiagnosis(null)
    void action(label,work)
  }
  function upload(f?:File) {
    if(!f) return
    if(!/\.(ttf|otf)$/i.test(f.name)){setFeedback('请选择 TTF 或 OTF 字体文件。');return}
    mutate('上传字体',()=>api.uploadFont(f))
  }
  return <Dialog title="字体管理" wide onClose={close}><div className="dialog-scroll">
    <input hidden type="file" ref={file} disabled={!!busy} accept=".ttf,.otf" aria-label="上传字体文件" onChange={e=>{upload(e.target.files?.[0]);e.target.value=''}}/>
    <button className={'dropzone'+(drag?' drag':'')} disabled={!!busy} onDragOver={e=>{e.preventDefault();setDrag(true)}} onDragLeave={()=>setDrag(false)}
      onDrop={e=>{e.preventDefault();setDrag(false);upload(e.dataTransfer.files[0])}} onClick={()=>file.current?.click()}><FileUp/><strong>点击或拖入自有字体</strong><small>TTF / OTF · 单个文件最大 50 MB · 保存至 {fonts.fonts_dir_label}</small></button>
    <div className="dialog-section-title"><h3>字体清单</h3><small>{fonts.installed.length} 款已安装 · 内置 {fonts.catalog.filter(f=>f.source==='catalog').length} 款 SIL OFL 1.1</small></div>
    <div className="table-scroll"><table><thead><tr>{['字体','协议 / 定位','体积','SHA-256','状态','操作'].map(h=><th key={h}>{h}</th>)}</tr></thead>
      <tbody>{fonts.catalog.map(f=><tr key={f.id}><td>{f.display_name || f.family}{f.style_tag && <small>{f.style_tag}</small>}</td><td>{f.license || '自有字体'}<small>{f.role_label || ({zh:'中文正文',math:'数学与英数',zh_and_math:'中文与数学'} as Record<string,string>)[f.role??''] || '自选用途'}</small></td>
        <td>{((f.bytes || f.size_bytes)/1048576).toFixed(2)} MB</td><td><abbr title={f.sha256}>{f.sha256.slice(0,8)}…</abbr></td>
        <td>{f.filename_conflict ? <>同名冲突<small>不会覆盖已有自定义字体</small></> : f.installed ? f.verified_hash ? '已校验' : '已安装' : '待下载'}</td><td>{f.installed ? <>
          <button className="text-button" disabled={!!busy} title="检测 3755 国标汉字覆盖率与参数标定" onClick={()=>action('字体覆盖率标定',async()=>setAuditReport((await api.auditFont(f.id)).report),false)}>体检</button>
          <button className="icon-button delete" disabled={!!busy} aria-label={'删除 '+(f.display_name || f.family)} onClick={()=>setRemove(f)}><Trash2/></button>
        </> : <button className="text-button" disabled={!!busy || f.filename_conflict} onClick={()=>mutate('下载并校验 '+(f.display_name || f.family),()=>api.downloadFont(f.id))}><Download/>下载</button>}</td></tr>)}</tbody></table></div>
    {auditReport && <section className="doctor"><strong>{auditReport.metadata.family || auditReport.file_name} · {auditReport.recommendations.stroke_class}</strong>
      <p>国标一级 3755 字 {(auditReport.coverage.gb2312_level1_3755.coverage_ratio*100).toFixed(1)}% · 学术核心 {(auditReport.coverage.academic_core.coverage_ratio*100).toFixed(1)}% · ASCII 数学 {(auditReport.coverage.ascii_math.coverage_ratio*100).toFixed(1)}%</p>
      <small>标定参数：pen_em={auditReport.calibrated_profile.pen_em} · reference_height_em={auditReport.calibrated_profile.reference_height_em} · 同源数学潜力={auditReport.recommendations.native_math_potential ? '是' : '否'}</small>
    </section>}
    {remove && <div className="confirm-inline"><p>从工作室字体目录删除「{remove.display_name || remove.family}」？</p><button onClick={()=>setRemove(null)}>取消</button>
      <button className="outlined delete" disabled={!!busy} onClick={()=>{mutate('删除字体',()=>api.deleteFont(remove.id));setRemove(null)}}>确认删除</button></div>}
    <div className="dialog-section-title"><h3>寻找并导入更多外部手写字体</h3></div>
    <section className="external-fonts-guide">
      <p>如需更多个人喜好的免费商用手写字体，可前往以下公开站点自行核对授权后下载 <code>.ttf</code> / <code>.otf</code>，再点击上方「点击或拖入自有字体」导入，即可搭配右侧 14 项字形精调保存为专属预设：</p>
      <ul>{EXTERNAL_FONT_SOURCES.map(([label, href, note]) => (
        <li key={href}><a href={href} target="_blank" rel="noreferrer">{label}<ExternalLink size={13}/></a><small>{note}</small></li>
      ))}</ul>
    </section>
    <div className="dialog-section-title"><h3><Stethoscope/>字体诊断</h3><button className="outlined" disabled={!!busy}
      onClick={()=>action('字体诊断',async()=>setDiagnosis({probe_text:probe,report:await api.doctor(probe)}),false)}>运行诊断</button></div>
    <label>缺字探测文本<input value={probe} onChange={e=>setProbe(e.target.value)} placeholder="可选，输入报告中使用的文字或符号"/></label>
    {diagnosis && !report && <p className="feedback">探测文本已更改，请重新运行诊断。</p>}
    {report && <section className="doctor"><p>{Object.entries(report.dependencies).map(([name,ok])=><span key={name} className={ok?'good':'error'}>{name} · {ok?'可用':'缺失'}</span>)}</p>
      {report.fonts.length===0 && <p>尚无已安装字体。</p>}
      {report.fonts.map(f=><div key={f.filename}><strong>{f.healthy?f.family:f.filename}</strong>{f.healthy ? <>
        <p>中文 {f.chinese.covered}/{f.chinese.total} · ASCII {f.ascii.covered}/{f.ascii.total} · 数学 {f.math.covered}/{f.math.total}</p>
        <small>{f.codepoint_count} 个码位 · {f.missing_chars.length?'探测缺字 '+f.missing_chars.join(''):'探测文本无缺字'}</small>
      </> : <p className="error">{f.error}</p>}</div>)}</section>}
    {(busy || feedback) && <p className="feedback">{busy && <LoaderCircle className="spin"/>}{busy || feedback}</p>}
  </div></Dialog>
}
