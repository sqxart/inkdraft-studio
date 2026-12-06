import { useState } from 'react'
import { Activity, CheckCircle2, ChevronUp, CircleDashed, Clock3, FileText, ShieldCheck, TriangleAlert } from 'lucide-react'
import { issueText, type FreeformRenderResult, type Preflight, type RenderResult, type StudioMode } from '../types/studio'

interface Props {
  mode: StudioMode
  report: Preflight | null
  render: RenderResult | null
  freeform: FreeformRenderResult | null
  freeformError: { message: string; line?: number } | null
  notice: string
  connected: boolean
  focus: (id: string) => void
}

export function PreflightBar({ mode, report, render, freeform, freeformError, notice, connected, focus }: Props) {
  const [open, setOpen] = useState(false)
  if (mode === 'freeform') {
    const pf = freeform?.preflight ?? null
    const ok = !freeformError && !!pf?.ok
    const label = freeformError ? (freeformError.line ? `第 ${freeformError.line} 行有误` : '操作失败') : pf ? (pf.ok ? '预检通过' : pf.error_count + ' 项待修') : '待渲染'
    return <footer className="statusbar">
      {open && <section className="preflight-drawer" id="preflight-details"><div className="section-title"><h3><ListIcon/>自由作业预检详情</h3><button onClick={() => setOpen(false)}>收起</button></div>
        {freeformError && <p className="error">{freeformError.message}</p>}
        {pf?.issues.map(item => <p className={item.status === 'OVERFLOW' ? 'warning' : 'error'} key={item.id}><TriangleAlert/>{item.message}</p>)}
        {pf?.ok && <p>共 {pf.page_count} 页（{pf.pages.map(p => `第 ${p.page} 页：${p.problems.join('、') || '正文'}`).join('；')}），0 缺字。</p>}
        {!pf && !freeformError && <p>点击「载入概率论示例」或「渲染预览」查看分页与预检详情。</p>}
      </section>}
      <button className={'status-toggle ' + (freeformError || (pf && !pf.ok) ? 'error' : ok ? 'good' : '')} aria-expanded={open} aria-controls={open ? 'preflight-details' : undefined} onClick={() => setOpen(!open)}>
        {freeformError || (pf && !pf.ok) ? <TriangleAlert/> : ok ? <CheckCircle2/> : <CircleDashed/>}{label}<ChevronUp className={open ? 'flipped' : ''}/>
      </button>
      {pf && pf.missing_unique.length > 0 && <span className="missing" title={pf.missing_unique.join('')}>缺字 {pf.missing_unique.join('')}</span>}
      <span className="last-render"><Clock3/>最近渲染 {freeform ? `${Math.round(freeform.render_ms)} ms` : '—'}</span>
      <span className="delta"><FileText/>自动分页 {freeform ? `${freeform.page_count} 页 · ${freeform.audit.problem_count} 题` : '—'}</span>
      <span className="notice" title={notice}>{notice}</span><span className="connection"><i className={'dot ' + (connected ? 'ok' : '')}/>{connected ? '本地服务已连接' : '正在连接服务'}</span>
    </footer>
  }

  const errors = report?.regions.filter(r => r.status !== 'OK') ?? []
  const label = report ? report.ok ? '预检通过' : report.error_count + ' 项待修' : '待预检'
  return <footer className="statusbar">
    {open && <section className="preflight-drawer" id="preflight-details"><div className="section-title"><h3><ListIcon/>预检详情</h3><button onClick={() => setOpen(false)}>收起</button></div>
      {errors.map(r => <button key={r.id} className="issue" onClick={() => { setOpen(false); focus(r.id) }}><TriangleAlert/>第 {r.page} 页 · {r.id} · {issueText(r)}</button>)}
      {report?.template_errors.filter(e => e.index === null).map((e, i) => <p className="error" key={i}>{e.message}</p>)}
      {report?.missing_unique.length ? <p>缺失字符 · {report.missing_unique.join('')}</p> : null}
      {report?.ok ? <p>全部 {report.regions.length} 个填写区通过。</p> : !report && <p>载入文档并选择正文字体后即可预检。</p>}
    </section>}
    <button className={'status-toggle ' + (report ? report.ok ? 'good' : 'error' : '')} aria-expanded={open} aria-controls={open ? 'preflight-details' : undefined} onClick={() => setOpen(!open)}>
      {report ? report.ok ? <CheckCircle2/> : <TriangleAlert/> : <CircleDashed/>}{label}<ChevronUp className={open ? 'flipped' : ''}/></button>
    {report && report.missing_unique.length > 0 && <span className="missing" title={report.missing_unique.join('')}>缺字 {report.missing_unique.join('')}</span>}
    <span className="last-render"><Clock3/>最近渲染 {render ? `${Math.round(render.render_ms)} ms` : '—'}</span>
    <span className="delta"><ShieldCheck/>框外最大像素差 {render?.audit.outside_region_max_delta ?? '—'}</span>
    <span className="notice" title={notice}>{notice}</span><span className="connection"><i className={'dot ' + (connected ? 'ok' : '')}/>{connected ? '本地服务已连接' : '正在连接服务'}</span>
  </footer>
}
const ListIcon = Activity
