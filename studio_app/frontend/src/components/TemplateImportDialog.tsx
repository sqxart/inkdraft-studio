import { useEffect, useRef, useState } from 'react'
import { FileJson, FileUp } from 'lucide-react'
import { api, messageOf } from '../api/client'
import type { Project, Template } from '../types/studio'
import { Dialog } from './Dialog'

interface Validated { version:number; template:Template; contents?:Project['contents'] }
export function TemplateImportDialog({project,close,apply}:{project:Project;close:()=>void;apply:(value:Validated)=>void}) {
  const file = useRef<HTMLInputElement>(null)
  const inputVersion=useRef(0)
  const [input,setInput]=useState({version:0,source:''})
  const [error,setError]=useState(''), [checked,setChecked]=useState<Validated|null>(null)
  const [composing,setComposing]=useState(false)
  const {version,source}=input
  function replaceInput(text:string) {
    const next=++inputVersion.current
    setChecked(null);setError('');setInput({version:next,source:text})
    return next
  }
  async function readFile(f:File) {
    const selected=replaceInput('')
    try {
      const text=await f.text()
      if(inputVersion.current===selected)setInput({version:selected,source:text})
    } catch {if(inputVersion.current===selected)setError('无法读取所选文件。')}
  }
  useEffect(()=>{
    if(!source.trim() || composing)return
    const ctrl=new AbortController()
    const timer=window.setTimeout(async()=>{
      try {
        let value
        try {value=JSON.parse(source.replace(/^\uFEFF/,''))} catch {throw new Error('JSON 语法有误，请检查括号、逗号和引号。')}
        if(!value || typeof value!=='object' || Array.isArray(value))throw new Error('模板须为 JSON 对象。')
        const contents:unknown=value.contents
        if(contents!==undefined && (!contents || typeof contents!=='object' || Array.isArray(contents) || Object.values(contents).some(v=>typeof v!=='string')))throw new Error('填写内容须按区域 ID 对应到文本。')
        const result=await api.validateTemplate(value.template ?? value,project.doc.doc_id,ctrl.signal)
        if(ctrl.signal.aborted || version!==inputVersion.current)return
        if(result.normalized_template && result.valid)setChecked({version,template:result.normalized_template,contents:contents as Project['contents']})
        else setError(result.errors.map(e=>e.message).join('；'))
      } catch(e){if(!ctrl.signal.aborted && version===inputVersion.current)setError(messageOf(e))}
    },280)
    return ()=>{ctrl.abort();clearTimeout(timer)}
  },[source,version,project.doc.doc_id,composing])
  const valid=checked && checked.version===version && !composing
  return <Dialog title="导入模板 JSON" onClose={close}><div className="dialog-scroll">
    <p>将区域应用到「{project.doc.filename}」。未附带内容时沿用相同 ID 的现有文本。</p>
    <input hidden ref={file} type="file" accept=".json,application/json" aria-label="选择模板文件" onChange={e=>{const f=e.target.files?.[0];e.target.value='';if(f)void readFile(f)}}/>
    <button className="outlined" onClick={()=>file.current?.click()}><FileUp/>选择本地 JSON 文件</button>
    <label>模板 JSON<textarea autoFocus spellCheck={false} placeholder="粘贴 template.json 内容…" value={source} onChange={e=>replaceInput(e.target.value)}
      onCompositionStart={()=>setComposing(true)} onCompositionEnd={()=>setComposing(false)} aria-invalid={!!error} aria-describedby={error?'import-error':undefined}/></label>
    {error ? <p className="error" id="import-error">{error}</p> : valid ? <p className="good">校验通过 · {checked.template.regions.length} 个填写区，{checked.template.protected_regions.length} 个保护区</p> : source && <p>等待校验…</p>}
  </div><footer className="dialog-actions"><button onClick={close}>取消</button><button className="primary" disabled={!valid}
    onClick={()=>{if(valid && checked.version===inputVersion.current)apply(checked)}}><FileJson/>应用到画布</button></footer></Dialog>
}
