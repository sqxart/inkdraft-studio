import { useState } from 'react'
import { Check, Copy, FileStack, Layers3, ListFilter, MousePointer2, Plus, Scan, ScanSearch, Shield, ShieldPlus, SquareDashed, Trash2 } from 'lucide-react'
import { isFill, issueText, type Project, type Preflight, type Region, type Tool } from '../types/studio'

interface Props {
  project: Project | null; page: number; selected: string | null; tool: Tool; report: Preflight | null
  onTool: (t: Tool) => void; onSelect: (r: Region) => void; onCopy: (r: Region) => void
  onDelete: (r: Region) => void; onAdd: (protect: boolean) => void; onAutoDetect?: () => void
}
export function RegionListPanel(p: Props) {
  const [scope, setScope] = useState('当前页')
  const template = p.project?.template
  return <aside className="regions panel">
    <div className="panel-head"><Layers3/><h2>区域管理</h2></div>
    <section className="panel-section"><h3>绘制工具</h3>
      <div className="tools" role="group" aria-label="绘制工具">
        {([{key:'select', label:'选择编辑', Icon:MousePointer2}, {key:'fill', label:'画填写区', Icon:SquareDashed},
          {key:'protect', label:'画保护区', Icon:ShieldPlus}] as const).map(({key,label,Icon}) =>
          <button key={key} className={'tool ' + key} disabled={!p.project && key !== 'select'} aria-pressed={p.tool === key} onClick={() => p.onTool(key)}>
            <Icon/><span>{label}</span>{p.tool === key && <Check className="end-icon"/>}
          </button>)}
        {p.onAutoDetect && <button className="tool" disabled={!p.project} onClick={p.onAutoDetect} title="自动探测当前页空白答题框"><ScanSearch/><span>一键自动探框</span></button>}
      </div>
    </section>
    <section className="panel-section region-index"><div className="section-title"><h3>区域清单</h3><ListFilter/></div>
      <div className="segmented" aria-label="清单范围">{['当前页','全文档'].map(s => <button key={s} aria-pressed={s === scope} onClick={() => setScope(s)}>{s}</button>)}</div>
      {[false, true].map(protect => {
        const rows = (protect ? template?.protected_regions : template?.regions)?.filter(r => scope === '全文档' || p.page === r.page) || []
        const title = protect ? '保护区' : '填写区'
        return <div className="region-group" key={title}><div className={'group-head ' + (protect ? 'guard' : 'writable')}>
          {protect ? <Shield/> : <Scan/>}<strong>{title}</strong><span className="count">{rows.length}</span>
          <button className="icon-button end-icon" disabled={!p.project} onClick={() => p.onAdd(protect)} title={'新建' + title} aria-label={'新建' + title}><Plus/></button>
        </div>
        {rows.length === 0 ? <p className="empty-list">暂无{title}</p> : rows.map(r => {
          const report = p.report?.regions.find(item => item.id === r.id)
          const state = report ? issueText(report) : protect ? '原稿保护' : '待预检'
          return <div key={r.id} className={'region-row' + (p.selected === r.id ? ' active' : '')}>
            <button className="region-link" aria-pressed={p.selected === r.id} onClick={() => p.onSelect(r)} title={r.id + ' · ' + state}>
              <strong>{r.id}</strong><small><i className={'dot ' + (report ? report.status === 'OK' ? 'ok' : 'bad' : '')}/>第 {r.page} 页 · {isFill(r) ? (r.kind === 'text' ? '文本' : '公式') + ' · ' + r.size_pt + ' pt' : '保护'}<span className="sr">{state}</span></small>
            </button>
            <button className="icon-button" aria-label={'复制 ' + r.id} title="复制区域" onClick={() => p.onCopy(r)}><Copy/></button>
            <button className="icon-button delete" aria-label={'删除 ' + r.id} title="删除区域" onClick={() => p.onDelete(r)}><Trash2/></button>
          </div>
        })}</div>
      })}
    </section>
    <div className="panel-foot"><FileStack/><span>{p.project ? p.project.doc.page_count + ' 页文档' : '尚未打开文档'}</span></div>
  </aside>
}
