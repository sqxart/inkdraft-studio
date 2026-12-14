import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { Layers3, PencilRuler, SlidersHorizontal, TriangleAlert } from 'lucide-react'
import { api, ApiError, messageOf, saveBlob } from './api/client'
import { TopBar } from './components/TopBar'
import { RegionListPanel } from './components/RegionListPanel'
import { TemplateCanvas } from './components/TemplateCanvas'
import { InspectorPanel } from './components/InspectorPanel'
import { PreflightBar } from './components/PreflightBar'
import { FontManagerDialog } from './components/FontManagerDialog'
import { TemplateImportDialog } from './components/TemplateImportDialog'
import { FreeformWorkspace } from './components/FreeformWorkspace'
import { ProjectManagerDialog } from './components/ProjectManagerDialog'
import { PaperManagerDialog } from './components/PaperManagerDialog'
import { GlyphPatchDialog } from './components/GlyphPatchDialog'
import type { CustomPaperProfile, GlyphPatchSummary } from './types/studio'
import { AiAssistantDialog } from './components/AiAssistantDialog'
import { Dialog } from './components/Dialog'
import { useUndoHistory } from './hooks/useUndoHistory'
import { buildInkDraftProject, loadAutosaveDraft, restoreTemplateProject, saveAutosaveDraft } from './utils/projectStorage'
import { applyPaperLayout, migratePresets } from './utils/stylePresets'
import { allRegions, defaultFreeformLayout, defaultPaperRealism, defaults, isFill, nextId, type ExportDpi, type FontList, type FreeformLayer, type FreeformLayout, type FreeformPreflight, type FreeformRenderRequest, type FreeformRenderResult, type FreeformTweaks, type FreeformView, type InkDraftProjectFile, type Options, type PaperRealism, type Preflight, type Project, type Rect, type Region, type RenderRequest, type RenderResult, type StudioMode, type Template, type Tool, type View } from './types/studio'

type Snapshot<T> = { request:RenderRequest; data:T }
type Format = 'pdf'|'zip'
type TemplateSnap = { template: Template; contents: Record<string, string> }
type FreeformSnap = { markdown: string; tweaks: FreeformTweaks }
type FreeformExportContext = { mode:StudioMode; freeformReq:FreeformRenderRequest|null; freeformLayer:FreeformLayer; exportDpi:ExportDpi }
const emptyFonts:FontList = {catalog:[],installed:[],fonts_dir_label:'fonts/'}
function makeProjectId() {
  return 'proj-' + Math.random().toString(36).slice(2, 10)
}
function replaceRegion(project:Project, old:Region, next:Region|null):Project {
  const t=project.template
  const template=isFill(old) ? {...t,regions:t.regions.flatMap(r=>r.id!==old.id?[r]:next && isFill(next)?[next]:[])}
    : {...t,protected_regions:t.protected_regions.flatMap(r=>r.id!==old.id?[r]:next?[next]:[])}
  const contents={...project.contents}
  if(isFill(old) && old.id!==next?.id) {
    const text=contents[old.id]??''
    delete contents[old.id]
    if(next)Object.defineProperty(contents,next.id,{value:text,enumerable:true,writable:true,configurable:true})
  }
  return {...project,template,contents}
}
export default function App() {
  const [mode,setMode]=useState<StudioMode>('template')
  const [projectId,setProjectId]=useState<string>(makeProjectId)
  const [projectTitle,setProjectTitle]=useState<string>('未命名作业')
  const [project,setProject]=useState<Project|null>(null)
  const [pendingTemplateRestore,setPendingTemplateRestore]=useState<NonNullable<InkDraftProjectFile['template']>|null>(null)
  const [options,setOptions]=useState<Options>(defaults), [fonts,setFonts]=useState(emptyFonts)
  const [exportDpi,setExportDpi]=useState<ExportDpi>(200)
  const [body,setBody]=useState(''), [math,setMath]=useState(''), [connected,setConnected]=useState(false)
  const [freeformMd,setFreeformMd]=useState('')
  const [aiPrompt,setAiPrompt]=useState('')
  const [freeformLayout,setFreeformLayout]=useState<FreeformLayout>(defaultFreeformLayout)
  const [freeformRealism,setFreeformRealism]=useState<PaperRealism>(defaultPaperRealism)
  const [papers,setPapers]=useState<CustomPaperProfile[]>([])
  const [papersReady,setPapersReady]=useState(false)
  const paperRequest=useRef(0)
  const [glyphPatches,setGlyphPatches]=useState<GlyphPatchSummary[]>([])
  const [glyphPatchesReady,setGlyphPatchesReady]=useState(false)
  const glyphPatchRequest=useRef(0)
  const refreshGlyphPatches=useCallback(async()=>{
    const version=++glyphPatchRequest.current
    const {patches:rows}=await api.listGlyphPatches()
    if(version===glyphPatchRequest.current){setGlyphPatches(rows);setGlyphPatchesReady(true)}
    return rows
  },[])
  const refreshPapers=useCallback(async()=>{
    const version=++paperRequest.current
    const {papers:rows}=await api.listPapers()
    if(version===paperRequest.current){setPapers(rows);setPapersReady(true)}
    return rows
  },[])
  const selectedPaper=useMemo(()=>freeformRealism.paper==='custom'
    ? papers.find(row=>row.paper_id===freeformRealism.custom_paper_id) : undefined,[papers,freeformRealism])
  useEffect(()=>{void refreshPapers().catch(e=>announce(messageOf(e)))},[refreshPapers])
  useEffect(()=>{void refreshGlyphPatches().catch(e=>announce(messageOf(e)))},[refreshGlyphPatches])
  useEffect(()=>{
    if(glyphPatchesReady && options.glyph_patch_id && !glyphPatches.some(row=>row.patch_id===options.glyph_patch_id)){
      setOptions(current=>{
        if(!current.glyph_patch_id) return current
        const next={...current}
        delete next.glyph_patch_id
        return next
      })
      announce('所选个人笔迹补丁已不存在，已回退为默认字体。')
    }
  },[glyphPatchesReady,glyphPatches,options.glyph_patch_id])
  useEffect(()=>{
    if(papersReady && freeformRealism.paper==='custom' && !selectedPaper){
      setFreeformRealism(defaultPaperRealism)
      setFreeformLayout(current=>({...current,page_width_pt:null,page_height_pt:null}))
      announce('作业引用的自定义纸张已不存在，已回退为默认横线纸。')
    }
  },[papersReady,freeformRealism,selectedPaper])
  const [templateRealism,setTemplateRealism]=useState<PaperRealism>({paper:'none',imaging:'none'})
  const [freeformTweaks,setFreeformTweaks]=useState<FreeformTweaks>({})
  const [freeformView,setFreeformView]=useState<FreeformView>('realism')
  const freeformLayer:FreeformLayer=freeformView==='vector' ? 'vector' : 'realism'
  const [freeformRendered,setFreeformRendered]=useState<{request:FreeformRenderRequest;data:FreeformRenderResult}|null>(null)
  const [freeformError,setFreeformError]=useState<{message:string;line?:number}|null>(null)
  const [previewIntent,setPreviewIntent]=useState(0)
  const [freeformRendering,setFreeformRendering]=useState(false)
  const sampleIntent=useRef(0), handledPreview=useRef(0)
  const freeformRunning=useRef(false), pendingFreeform=useRef<(()=>Promise<void>)|null>(null)
  const [page,setPage]=useState(1), [selected,setSelected]=useState<string|null>(null), [tool,setTool]=useState<Tool>('select')
  const [view,setView]=useState<View>('design'), [tab,setTab]=useState<'content'|'style'>('content')
  const [mobile,setMobile]=useState('canvas'), [modal,setModal]=useState<'fonts'|'import'|'projects'|'ai'|'papers'|'glyphPatches'|null>(null)
  const [notice,announce]=useState(''), [busy,setBusy]=useState(''), [invalid,setInvalid]=useState(false)
  const [checked,setChecked]=useState<Snapshot<Preflight>|null>(null), [rendered,setRendered]=useState<Snapshot<RenderResult>|null>(null)
  const [draft,setDraft]=useState<
    {mode:'template'; format:Format; request:RenderRequest; report:Preflight} |
    {mode:'freeform'; format:Format; context:FreeformExportContext; report:FreeformPreflight} | null
  >(null)
  const [replacement,setReplacement]=useState<{file?:File}|null>(null)
  const [dirty,setDirty]=useState(false), [loadingDoc,setLoadingDoc]=useState(false)
  const [templateRevision,setTemplateRevision]=useState(0), [composing,setComposing]=useState(false)
  const editVersion=useRef(0), viewIntent=useRef(0)
  const pdfFile=useRef<HTMLInputElement>(null), locked=useRef(false)
  const autoRunning=useRef(false), pendingAuto=useRef<(()=>Promise<void>)|null>(null)
  const fontReqId=useRef(0), fontLocked=useRef(false), mathTouched=useRef(false)
  const userTouchedRef=useRef(false)
  const [draftReady,setDraftReady]=useState(false)
  const [fontBusy,setFontBusy]=useState(''), [fontFeedback,setFontFeedback]=useState('')
  const [liveHost,setLiveHost]=useState<HTMLElement|null>(null)

  const templateHistory=useUndoHistory<TemplateSnap|null>(null)
  const freeformHistory=useUndoHistory<FreeformSnap>({markdown:'',tweaks:{}})

  useEffect(()=>{setLiveHost(document.querySelector('dialog')||document.body)},[modal,draft,replacement,pendingTemplateRestore])
  useEffect(()=>{
    if(!dirty)return
    function warn(event:BeforeUnloadEvent) {
      event.preventDefault()
      event.returnValue=true
    }
    window.addEventListener('beforeunload',warn)
    return ()=>window.removeEventListener('beforeunload',warn)
  },[dirty])
  const chooseMath=useCallback((next:string)=>{mathTouched.current=true;setMath(next)},[])
  const refreshFonts=useCallback(async()=>{
    const reqId=++fontReqId.current
    let list:FontList
    try {list=await api.fonts()} catch(e){if(reqId===fontReqId.current)throw e;return}
    if(reqId!==fontReqId.current)return
    const catalog = new Map(list.catalog.map(font => [font.id, font]))
    const installed = list.installed.map(font => {
      const entry = catalog.get(font.id)
      const roleLabel = font.role_label ?? entry?.role_label
      const role = font.role ?? entry?.role ?? (roleLabel?.startsWith('数学') ? 'math' : undefined)
      // 数学专用目录字体的中文覆盖率可能已过通用推荐阈值，仍须提示正文缺字。
      const incompleteMathFont = role === 'math' && entry?.source === 'catalog' && (font.cjk_coverage ?? entry.cjk_coverage ?? 0) < 1
      return {...entry, ...font, role, role_label: roleLabel, recommended_for_body: !incompleteMathFont && (font.recommended_for_body ?? entry?.recommended_for_body ?? role !== 'math')}
    })
    setFonts({...list, installed})
    const preferredBody = installed.find(f => f.id === 'maoken' && f.recommended_for_body)
      ?? installed.find(f => f.recommended_for_body) ?? installed[0]
    setBody(last => installed.find(f => f.id === last || f.filename === last)?.id ?? preferredBody?.id ?? '')
    setMath(last=>{
      const selectedFont = installed.find(f => f.id === last || f.filename === last)
      if(selectedFont)return selectedFont.id
      if(mathTouched.current && !last)return ''
      return (list.installed.find(f=>f.id==='chenyuluoyan')??installed.find(f=>f.role==='math'))?.id??''
    })
  },[])
  useEffect(()=>{
    api.health().then(h=>setConnected(h.status==='ok')).catch(e=>announce(messageOf(e)))
    void migratePresets().catch(e=>announce(messageOf(e)))
  },[])
  useEffect(()=>{
    if(draftReady) void refreshFonts().catch(e=>announce(messageOf(e)))
  },[draftReady,refreshFonts])

  // 优先恢复草稿字体，再由字体清单校验 ID 并补齐默认值。
  useEffect(()=>{
    let active=true
    void loadAutosaveDraft().then(async saved=>{
      if(!active || !saved || userTouchedRef.current)return
      const tpl = saved.templateProject ? {
        ...saved.templateProject,
        doc:{...saved.templateProject.doc,source_kind:saved.templateProject.doc.source_kind ?? 'pdf' as const},
        realism:saved.templateRealism,
      } : saved.pendingTemplate
      const restored = tpl ? await restoreTemplateProject(tpl) : null
      if(!active || userTouchedRef.current)return
      setProjectId(saved.projectId || makeProjectId())
      setProjectTitle(saved.title || '未命名作业')
      if(saved.bodyFontId) setBody(saved.bodyFontId)
      if(typeof saved.mathFontId === 'string') {
        mathTouched.current=true
        setMath(saved.mathFontId)
      }
      setOptions(saved.options || defaults)
      const markdown = saved.freeformMd ?? ''
      setFreeformMd(markdown)
      setFreeformLayout({...defaultFreeformLayout, ...saved.freeformLayout})
      setFreeformRealism(saved.freeformRealism || defaultPaperRealism)
      setFreeformTweaks(saved.freeformTweaks || {})
      setFreeformView(saved.freeformView ?? 'realism')
      setTemplateRealism(saved.templateRealism || {paper:'none',imaging:'none'})
      freeformHistory.reset({markdown,tweaks:saved.freeformTweaks || {}})
      setMode(saved.mode)
      if(tpl) {
        setPage(Math.max(1,Math.min(saved.templatePage ?? 1,tpl.doc.page_count)))
        setSelected(saved.selectedRegionId === undefined ? tpl.template.regions[0]?.id ?? null : saved.selectedRegionId)
      }
      if(restored) {
        setProject(restored)
        templateHistory.reset({template:restored.template,contents:restored.contents})
        setTemplateRevision(v=>v+1)
      } else if(tpl) {
        setPendingTemplateRestore(tpl)
      }
      announce('已恢复本地自动草稿')
    }).finally(()=>{if(active)setDraftReady(true)})
    return ()=>{active=false}
  },[freeformHistory.reset,templateHistory.reset])

  // 草稿只写入工程状态和附件引用，避免关窗时等待防抖计时器。
  useEffect(()=>{
    if(!draftReady || (!body && fonts.installed.length))return
    if(!project && !pendingTemplateRestore && !freeformMd.trim() && !userTouchedRef.current)return
    void saveAutosaveDraft({
        savedAt:new Date().toISOString(),
        projectId,
        title:projectTitle,
        mode,
        bodyFontId:body,
        mathFontId:math,
        options,
        freeformMd,
        freeformLayout,
        freeformRealism,
        freeformTweaks,
        freeformView,
        templateProject:project,
        templateRealism,
        pendingTemplate:pendingTemplateRestore,
        templatePage:page,
        selectedRegionId:selected,
    })
  },[draftReady,fonts.installed.length,projectId,projectTitle,mode,body,math,options,freeformMd,freeformLayout,freeformRealism,freeformTweaks,freeformView,project,templateRealism,pendingTemplateRestore,page,selected])

  async function fontAction(label:string, work:()=>Promise<unknown>, changesFonts=true) {
    if(fontLocked.current)return
    fontLocked.current=true;setFontBusy(label);setFontFeedback('')
    try {
      await work()
      if(changesFonts)await refreshFonts()
      setFontFeedback(label+'完成');announce(label+'完成')
    } catch(e){setFontFeedback(messageOf(e));announce(messageOf(e))}
    finally {fontLocked.current=false;setFontBusy('')}
  }
  // 目录字体也可能参与数学符号回退。
  const fontVersion=fonts.installed.filter(f=>f.id===body || f.id===math || f.verified_hash)
    .map(f=>f.id+'='+f.sha256).sort().join('/')
  const request=useMemo<RenderRequest|null>(()=>project && body ? {doc_id:project.doc.doc_id,template:project.template,contents:project.contents,
    body_font_id:body,math_font_id:math || undefined,options,realism:templateRealism,dpi:exportDpi,allow_draft:true}:null,[project,body,math,options,templateRealism,exportDpi,fontVersion])
  const current=useRef(request)
  useLayoutEffect(()=>{current.current=request},[request])
  const report=checked?.request===request ? checked?.data??null : null
  const render=rendered?.data.doc_id===project?.doc.doc_id ? rendered?.data??null : null
  const region=project && allRegions(project.template).find(r=>r.id===selected) || null
  const pageInfo=project?.doc.pages.find(p=>p.page===page)
  const manage=()=>setModal('fonts')
  async function task(label:string,work:()=>Promise<void>) {
    if(locked.current)return
    locked.current=true;setBusy(label)
    try {await work()} catch(e){announce(messageOf(e))}
    finally{locked.current=false;setBusy('')}
  }
  function markEdited() {
    userTouchedRef.current=true
    editVersion.current++
    setDirty(true)
  }
  function finishExport(version:number,message:string) {
    if(version===editVersion.current){setDirty(false);announce(message)}
    else announce('已导出点击时的版本，后续修改尚未保存。')
  }
  function remember(req:RenderRequest,data:RenderResult) {
    setRendered({request:req,data});setChecked({request:req,data:data.preflight})
  }
  // 每次响应只属于发出时的文档、选区内容和字风参数。
  useLayoutEffect(()=>{
    if(mode!=='template' || !request || busy || invalid || composing)return
    const preview=view!=='design'
    if(preview ? rendered?.request===request : checked?.request===request)return
    let active=true
    const run=async()=>{
      try {
        if(preview) {
          const data=await api.render(request)
          if(active && current.current===request) remember(request,data)
        } else {
          const data=await api.preflight(request)
          if(active && current.current===request)setChecked({request,data})
        }
      } catch(e){if(active)announce(messageOf(e))}
    }
    const timer=window.setTimeout(async()=>{
      pendingAuto.current=run
      if(autoRunning.current)return
      autoRunning.current=true
      try {
        while(pendingAuto.current) {
          const next=pendingAuto.current
          pendingAuto.current=null
          await next()
        }
      } finally {autoRunning.current=false}
    },650)
    return ()=>{
      active=false;clearTimeout(timer)
      if(pendingAuto.current===run)pendingAuto.current=null
    }
  },[mode,request,busy,invalid,composing,view,checked?.request,rendered?.request])

  function change(p:Project, historyOpts?:{groupKey?:string; immediate?:boolean}) {
    userTouchedRef.current=true
    editVersion.current++;setDirty(true);setProject(p)
    templateHistory.push({template:p.template,contents:p.contents}, historyOpts)
  }
  function edit(next:Region) {
    if(!project || !region)return
    change(replaceRegion(project,region,next), {groupKey:`tpl-region-${region.id}`});setSelected(next.id)
  }
  function chooseTool(next:Tool) {viewIntent.current++;setTool(next);setView('design');setMobile('canvas')}
  function pick(r:Region) {setPage(r.page);setSelected(r.id);chooseTool('select');setTab('content')}
  function turn(n:number) {setPage(n);setSelected(null)}
  function add(rect:Rect,protect:boolean,original?:Region) {
    if(!project)return
    const id=nextId(project.template,protect)
    const meta={id,page:original?.page??page,rect}
    const row=protect?meta:{kind:'text' as const,size_pt:14,leading_pt:24,...original,...meta}
    const t=project.template
    const template=isFill(row)?{...t,regions:[...t.regions,row]}:{...t,protected_regions:[...t.protected_regions,row]}
    const contents=isFill(row)?{...project.contents,[id]:original?project.contents[original.id]??'':''}:project.contents
    change({...project,template,contents}, {immediate:true});pick(row);announce('已新建 '+id)
  }
  function copy(r:Region) {
    const p=project!.doc.pages[r.page-1], [l,t,right,b]=r.rect
    const dx=Math.min(8,p.width_pt-right),dy=Math.min(8,p.height_pt-b)
    add([l+dx,t+dy,right+dx,b+dy],!isFill(r),r)
  }
  function remove(r:Region) {
    if(!project)return
    change(replaceRegion(project,r,null), {immediate:true})
    if(selected===r.id)setSelected(null)
    announce('已删除 '+r.id)
  }
  function focus(id:string) {
    const r=project && allRegions(project.template).find(item=>item.id===id)
    if(!r || loadingDoc)return
    pick(r);setMobile('inspector')
    requestAnimationFrame(()=>document.getElementById(isFill(r)?'region-content':'region-id')?.focus())
  }
  async function load(file?:File) {
    userTouchedRef.current=true
    await task(file?'正在上传并分析文档':'正在载入示例',async()=>{
      setLoadingDoc(true)
      try {
        const doc=file?await api.uploadPdf(file):await api.sample()
        // 先尝试落盘，确保新底图写入自动草稿时已有可复用的附件引用。
        const attachment = await api.persistDocument(doc.doc_id).catch(e=>{
          announce(`底图将保留在当前工作区。${messageOf(e)}`)
          return null
        })
        let data='template' in doc ? {template:doc.template,contents:doc.contents} : {template:doc.default_template,contents:{}}
        let restoredFromPending=false
        if(pendingTemplateRestore && file && doc.source_sha256===pendingTemplateRestore.doc.source_sha256) {
          data={template:pendingTemplateRestore.template,contents:pendingTemplateRestore.contents}
          setTemplateRealism(pendingTemplateRestore.realism)
          setPendingTemplateRestore(null)
          restoredFromPending=true
        }
        let detectedCount=0
        if(!restoredFromPending && file && doc.source_kind==='image' && data.template.regions.length===0) {
          try {
            const det=await api.detectRegions(doc.doc_id,1)
            if(det.regions.length>0) {
              const regions=det.regions.map(({id,page:pg,rect,kind,size_pt,leading_pt})=>({id,page:pg,rect,kind,size_pt,leading_pt}))
              data={template:{...data.template,regions},contents:Object.fromEntries(regions.map(r=>[r.id,'']))}
              detectedCount=regions.length
            }
          } catch { /* 探框失败不阻断原图载入，用户可手动绘制 */ }
        }
        editVersion.current++;setTemplateRevision(v=>v+1);setDirty(false)
        setProject({doc,...data,asset:attachment?.asset})
        templateHistory.reset({template:data.template,contents:data.contents})
        if(!restoredFromPending) {setPage(1);setSelected(data.template.regions[0]?.id??null)}
        chooseTool('select');setTab('content')
        setRendered(null);setChecked(null)
        if(attachment) {
          if(restoredFromPending) announce(`已匹配原底图并恢复工程「${projectTitle}」的框区与内容`)
          else announce(detectedCount>0 ? `已载入原图并自动探测到 ${detectedCount} 个空白答题框` : '已载入 '+doc.page_count+' 页')
        }
      } finally {setLoadingDoc(false)}
    })
  }
  async function autoDetectRegions() {
    if(!project)return
    await task('正在自动探测空白作答区',async()=>{
      const det=await api.detectRegions(project.doc.doc_id,page)
      const existingIds=new Set(allRegions(project.template).filter(r=>r.page!==page).map(r=>r.id))
      const detected=det.regions.map((r,idx)=>{
        let rid=r.id
        if(existingIds.has(rid))rid=`p${page}_region_${idx+1}`
        existingIds.add(rid)
        return {id:rid,page:r.page,rect:r.rect,kind:r.kind,size_pt:r.size_pt,leading_pt:r.leading_pt}
      })
      const keptOther=project.template.regions.filter(r=>r.page!==page)
      const nextRegions=[...keptOther,...detected]
      const nextContents={...project.contents}
      for(const r of detected){if(!(r.id in nextContents))nextContents[r.id]=''}
      change({...project,template:{...project.template,regions:nextRegions},contents:nextContents}, {immediate:true})
      setTemplateRevision(v=>v+1)
      setSelected(detected[0]?.id??null);chooseTool('select');setTab('content')
      announce(detected.length ? `第 ${page} 页自动探测到 ${detected.length} 个空白作答区` : `第 ${page} 页未检测到明显空白框，可手动拉框`)
    })
  }
  function open(file?:File) {if(dirty)setReplacement({file});else void load(file)}
  function ready() {
    if(invalid){announce('请先修正属性检查器中的输入。');setTab('content');setMobile('inspector');return false}
    if(!body){announce('请先添加正文字体。');manage();return false}
    return !!request
  }
  function preview(next:View='preview') {
    if(!ready() || !request)return
    const intent=viewIntent.current
    void task('正在渲染预览',async()=>{
      const data=await api.render(request)
      if(current.current!==request){announce('参数已更新，请按当前设置刷新。');return}
      remember(request,data)
      if(viewIntent.current===intent){setView(next);setMobile('canvas')}
      announce(data.preflight.ok?'预览已更新':'草稿预览已更新，请查看预检详情。')
    })
  }
  function changeView(next:View) {
    viewIntent.current++
    if(next==='design' || (render && rendered?.request===request)){setView(next);return}
    if(locked.current){if(ready())setView(next);return}
    preview(next)
  }
  function preflight() {
    if(!ready() || !request)return
    void task('正在执行预检',async()=>{
      const data=await api.preflight(request)
      if(current.current===request){setChecked({request,data});announce(data.ok?'全部填写区预检通过':data.error_count+' 项待修，请展开预检详情。')}
    })
  }
  function exportFile(format:Format,confirmed=false) {
    if(!ready() || !request || !project)return
    const version=editVersion.current
    const kind=format==='pdf'?'PDF':'PNG 包'
    void task('正在导出 '+kind,async()=>{
      try {
        const payload={...request,allow_draft:confirmed}
        const blob=await (format==='pdf'?api.exportPdf(payload):api.exportPages(payload))
        if(current.current!==request || version!==editVersion.current){announce('内容已更新，请重新导出。');return}
        const saved=await saveBlob(blob,project.doc.filename.replace(/\.(pdf|png|jpe?g|webp|bmp)$/i,'')+(confirmed?'_草稿':'_手写')+'.'+format)
        if(saved==='saved')finishExport(version,kind+' 已导出')
      } catch(e) {
        if(current.current!==request)return
        if(e instanceof ApiError && e.status===422 && e.preflight && 'regions' in e.preflight && !confirmed) {
          setChecked({request,data:e.preflight});setDraft({mode:'template',request,format,report:e.preflight});announce('严格导出未通过预检。')
        } else throw e
      }
    })
  }
  function exportJson() {
    if(!project || invalid){announce('请先修正区域属性。');return}
    const version=editVersion.current
    void task('正在导出模板',async()=>{
      const check=await api.validateTemplate(project.template,project.doc.doc_id)
      if(!check.valid || !check.normalized_template)throw new Error(check.errors.map(e=>e.message).join('，') || '模板校验未通过')
      const backup={...check.normalized_template,contents:project.contents}
      const saved=await saveBlob(new Blob([JSON.stringify(backup,null,2)],{type:'application/json'}),'template.json')
      if(saved==='saved')finishExport(version,'模板和填写内容已导出')
    })
  }
  const upload=()=>pdfFile.current?.click(), sample=()=>open()
  const customPaperAvailable=freeformRealism.paper!=='custom' || !!selectedPaper
  const freeformReq=useMemo<FreeformRenderRequest|null>(()=>freeformMd.trim() && body && customPaperAvailable ? {
    markdown:freeformMd, body_font_id:body, math_font_id:math || undefined,
    options, layout:freeformLayout, realism:freeformRealism, tweaks:freeformTweaks, allow_draft:true
  } : null,[freeformMd,body,math,options,freeformLayout,freeformRealism,freeformTweaks,fontVersion,customPaperAvailable,selectedPaper?.fingerprint,selectedPaper?.updated_at,selectedPaper?.name])
  const freeformOutput=useMemo<FreeformExportContext>(()=>({mode,freeformReq,freeformLayer,exportDpi}),[mode,freeformReq,freeformLayer,exportDpi])
  const exportContext=useRef(freeformOutput)
  useLayoutEffect(()=>{exportContext.current=freeformOutput},[freeformOutput])
  useLayoutEffect(()=>{setFreeformError(null)},[freeformReq,mode])
  const loadingSample=busy==='正在载入概率论示例'
  const renderedReq=freeformRendered?.request
  useLayoutEffect(()=>{
    const immediate=handledPreview.current!==previewIntent
    if(mode!=='freeform' || !freeformReq || loadingSample || (!immediate && renderedReq===freeformReq))return
    let active=true
    const run=async()=>{
      setFreeformRendering(true)
      try {
        const data=await api.freeformRender(freeformReq)
        if(!active)return
        setFreeformRendered({request:freeformReq,data});setFreeformError(null)
        if(immediate)announce(data.preflight.ok ? `已渲染 ${data.page_count} 页` : `草稿已渲染（${data.preflight.error_count} 项待修）`)
      } catch(e) {
        if(active){
          const message=messageOf(e)
          setFreeformError({message,line:e instanceof ApiError ? e.line : undefined})
          if(immediate)announce(message)
        }
      } finally {if(active)setFreeformRendering(false)}
    }
    const onlyTweaksChanged = !!renderedReq && renderedReq.markdown === freeformReq.markdown && renderedReq.tweaks !== freeformReq.tweaks
    const timer=window.setTimeout(async()=>{
      handledPreview.current=previewIntent
      pendingFreeform.current=run
      if(freeformRunning.current)return
      freeformRunning.current=true
      try {
        while(pendingFreeform.current){
          const next=pendingFreeform.current
          pendingFreeform.current=null
          await next()
        }
      } finally {freeformRunning.current=false}
    },immediate ? 0 : onlyTweaksChanged ? 240 : 750)
    return ()=>{
      active=false;clearTimeout(timer);setFreeformRendering(false)
      if(pendingFreeform.current===run)pendingFreeform.current=null
    }
  },[mode,freeformReq,renderedReq,previewIntent,loadingSample])

  function renderFreeform() {
    if(!freeformMd.trim()){announce('请先输入作业内容或载入示例。');return}
    if(!body){announce('请先添加正文字体。');manage();return}
    setPreviewIntent(v=>v+1)
  }
  function editFreeformMd(markdown:string, immediate=false) {
    markEdited()
    sampleIntent.current++
    setFreeformMd(markdown)
    freeformHistory.push({markdown,tweaks:freeformTweaks}, immediate ? {immediate:true} : {groupKey:'freeform-md'})
  }
  function editFreeformTweaks(tweaks:FreeformTweaks) {
    markEdited()
    setFreeformTweaks(tweaks)
    freeformHistory.push({markdown:freeformMd,tweaks}, {groupKey:'freeform-tweaks'})
  }
  async function loadFreeformSample() {
    userTouchedRef.current=true
    await task('正在载入概率论示例',async()=>{
      const intent=++sampleIntent.current
      try {
        const data=await api.freeformSample()
        if(intent!==sampleIntent.current)return
        markEdited()
        setAiPrompt(data.ai_prompt_template ?? '');setFreeformMd(data.markdown);setFreeformTweaks({});setFreeformError(null)
        freeformHistory.reset({markdown:data.markdown,tweaks:{}})
        setPreviewIntent(v=>v+1)
        announce('已载入概率论示例')
      } catch(e){if(intent===sampleIntent.current)throw e}
    })
  }
  function exportMarkdown() {
    if(!freeformMd.trim())return
    const version=editVersion.current
    void task('正在导出 Markdown 源码',async()=>{
      const saved=await saveBlob(new Blob([freeformMd],{type:'text/markdown;charset=utf-8'}),'inkdraft-homework.md')
      if(saved==='saved')finishExport(version,'Markdown 源码已导出')
    })
  }
  function exportFreeform(format:Format,confirmed=false) {
    if(!freeformReq){announce(body ? '请先输入作业内容。' : '请先添加正文字体。');if(!body)manage();return}
    const kind=format==='pdf'?'PDF':'PNG 包'
    const version=editVersion.current
    const context=freeformOutput
    void task('正在导出 '+kind,async()=>{
      let blob:Blob
      try {
        const payload={...freeformReq,allow_draft:confirmed,layer:freeformLayer}
        blob=await (format==='pdf' ? api.freeformExportPdf(payload,exportDpi) : api.freeformExportPages(payload,exportDpi))
      } catch(e) {
        if(exportContext.current!==context)return
        if(e instanceof ApiError && e.status===422 && e.preflight && 'issues' in e.preflight && !confirmed) {
          setDraft({mode:'freeform',context,format,report:e.preflight})
          announce('严格导出未通过预检。')
          return
        }
        const message=messageOf(e)
        setFreeformError({message,line:e instanceof ApiError ? e.line : undefined})
        announce(message)
        return
      }
      if(exportContext.current!==context){announce('作业或导出设置已更新，请重新导出。');return}
      const saved=await saveBlob(blob,`inkdraft-freeform-${freeformLayer}${confirmed ? '-draft' : ''}.${format}`)
      if(saved==='saved'){
        if(exportContext.current===context)setFreeformError(null)
        finishExport(version,kind+' 已导出')
      }
    })
  }
  function switchMode(next:StudioMode) {
    if(next===mode)return
    userTouchedRef.current=true
    sampleIntent.current++;viewIntent.current++;setMobile('canvas');announce('')
    setMode(next)
    if(next==='freeform' && !freeformMd.trim() && !busy) {
      void loadFreeformSample()
    }
  }

  const handleUndo = useCallback(() => {
    if(mode==='template') {
      if(!project)return
      const snap=templateHistory.undo()
      if(!snap)return
      editVersion.current++;setDirty(true);setTemplateRevision(v=>v+1)
      setProject(prev=>prev?{...prev,template:snap.template,contents:snap.contents}:null)
      announce('已撤销')
    } else {
      const snap=freeformHistory.undo()
      if(!snap)return
      editVersion.current++
      setDirty(true)
      setFreeformMd(snap.markdown);setFreeformTweaks(snap.tweaks)
      announce('已撤销')
    }
  }, [mode, project, templateHistory.undo, freeformHistory.undo])

  const handleRedo = useCallback(() => {
    if(mode==='template') {
      if(!project)return
      const snap=templateHistory.redo()
      if(!snap)return
      editVersion.current++;setDirty(true);setTemplateRevision(v=>v+1)
      setProject(prev=>prev?{...prev,template:snap.template,contents:snap.contents}:null)
      announce('已重做')
    } else {
      const snap=freeformHistory.redo()
      if(!snap)return
      editVersion.current++
      setDirty(true)
      setFreeformMd(snap.markdown);setFreeformTweaks(snap.tweaks)
      announce('已重做')
    }
  }, [mode, project, templateHistory.redo, freeformHistory.redo])

  // 全局 Ctrl+Z / Ctrl+Y / Ctrl+Shift+Z 绑定（弹窗打开或 IME 组词期间跳过）
  useEffect(() => {
    function onKeyDown(event: KeyboardEvent) {
      if (event.isComposing || composing || modal) return
      if (!(event.ctrlKey || event.metaKey) || event.altKey) return
      const key = event.key.toLowerCase()
      if (key === 'z' && !event.shiftKey) {
        event.preventDefault()
        handleUndo()
      } else if (key === 'y' || (key === 'z' && event.shiftKey)) {
        event.preventDefault()
        handleRedo()
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [composing, modal, handleUndo, handleRedo])

  const buildCurrentProjectFile = useCallback((): InkDraftProjectFile => buildInkDraftProject({
    projectId,
    title: projectTitle,
    mode,
    bodyFontId: body,
    mathFontId: math,
    options,
    freeformMd,
    freeformLayout,
    freeformRealism,
    freeformTweaks,
    freeformView,
    templateProject: project,
    pendingTemplate: pendingTemplateRestore,
    templateRealism,
  }), [projectId, projectTitle, mode, body, math, options, freeformMd, freeformLayout, freeformRealism, freeformTweaks, freeformView, project, templateRealism, pendingTemplateRestore])

  const applyLoadedProject = useCallback(async (file: InkDraftProjectFile, warnings: string[] = []) => {
    userTouchedRef.current=true
    editVersion.current++
    const tpl = file.template
    const ref = file.freeform?.realism
    const library = ref?.paper === 'custom' ? await refreshPapers() : []
    const missingPaper = ref?.paper === 'custom' && !library.some(row=>row.paper_id===ref.custom_paper_id)
    const restored = tpl && project?.doc.source_sha256 === tpl.doc.source_sha256
      ? {doc:project.doc, asset:tpl.asset ?? project.asset, template:tpl.template, contents:tpl.contents}
      : tpl ? await restoreTemplateProject(tpl) : null
    setProjectId(file.project_id)
    setProjectTitle(file.title)
    setOptions(file.options)
    // 工程也可能引用 CLI 接受的公开字体文件名，界面选择器使用目录 ID。
    const fontId = (id: string) => fonts.installed.find(f=>f.id===id || f.filename===id)?.id
    if(file.body_font_id) setBody(last=>fontId(file.body_font_id) ?? (fonts.installed.length ? last : file.body_font_id))
    if(file.math_font_id !== undefined) {
      mathTouched.current=true
      setMath(file.math_font_id ? fontId(file.math_font_id) ?? (fonts.installed.length ? '' : file.math_font_id) : '')
    }
    setFreeformView(file.freeform?.view ?? 'realism')
    if(file.freeform) {
      setFreeformMd(file.freeform.markdown)
      const restoredLayout = {...defaultFreeformLayout, ...file.freeform.layout}
      setFreeformLayout(missingPaper ? {...restoredLayout,page_width_pt:null,page_height_pt:null} : restoredLayout)
      setFreeformRealism(missingPaper ? defaultPaperRealism : file.freeform.realism)
      setFreeformTweaks(file.freeform.tweaks)
      freeformHistory.reset({markdown:file.freeform.markdown,tweaks:file.freeform.tweaks})
      setFreeformError(null)
      setFreeformRendered(null)
      if (!missingPaper && !warnings.length) setPreviewIntent(v=>v+1)
    }
    if(tpl) setTemplateRealism(tpl.realism)
    setProject(restored)
    setPendingTemplateRestore(restored ? null : tpl)
    templateHistory.reset(restored ? {template:restored.template,contents:restored.contents} : null)
    setTemplateRevision(v=>v+1)
    setPage(1);setSelected(restored?.template.regions[0]?.id??null)
    setRendered(null);setChecked(null)
    setMode(file.mode)
    setDirty(false)
    announce([`已加载工程「${file.title}」`, ...warnings, ...(missingPaper ? ['工程引用的自定义纸张已不存在，已回退为默认横线纸。'] : [])].join(' · '))
  }, [fonts.installed, project, freeformHistory.reset, templateHistory.reset,refreshPapers])

  const aiSourceText = mode==='freeform'
    ? freeformMd
    : (region && project && isFill(region) ? (project.contents[region.id] ?? '') : '')

  const aiOverflowSummary = useMemo(() => {
    if(mode==='freeform') {
      const issues = freeformRendered?.data.preflight.overflow_warnings ?? freeformRendered?.data.preflight.issues ?? []
      if(!issues.length)return undefined
      return issues.slice(0, 6).map(it => `第${it.page}页 ${it.status}: ${it.message}`).join('；')
    }
    const bad = report?.regions.filter(r => r.status !== 'OK') ?? []
    if(!bad.length)return undefined
    return bad.slice(0, 6).map(r => `第${r.page}页 ${r.id} (${r.status})`).join('；')
  }, [mode, freeformRendered, report])

  const canUndo = mode==='template' ? (!!project && templateHistory.canUndo) : freeformHistory.canUndo
  const canRedo = mode==='template' ? (!!project && templateHistory.canRedo) : freeformHistory.canRedo

  // 样式面板共享字体与笔迹参数，纸墨和版式按工作模式分别保存。
  const changeFreeformLayout=(next:FreeformLayout)=>{markEdited();setFreeformLayout(next)}
  const changeFreeformRealism=(next:PaperRealism)=>{markEdited();setFreeformRealism(next)}
  const styleProps={mode,options,setOptions:(next:Options)=>{markEdited();setOptions(next)},exportDpi,setExportDpi,fonts,body,math,
    setBody:(id:string)=>{markEdited();setBody(id)},setMath:(id:string)=>{markEdited();chooseMath(id)},
    manage,glyphPatches,onOpenGlyphPatches:()=>setModal('glyphPatches'),
    templateRealism:mode==='template'?templateRealism:undefined,
    setTemplateRealism:(next:PaperRealism)=>{markEdited();setTemplateRealism(next)},
    freeformLayout:mode==='freeform'?freeformLayout:undefined,setFreeformLayout:changeFreeformLayout,
    freeformRealism:mode==='freeform'?freeformRealism:undefined,setFreeformRealism:changeFreeformRealism}
  const projectSaveVersion=editVersion.current

  return <div className="studio" data-mobile={mobile}>
    <input type="file" hidden ref={pdfFile} accept=".pdf,.png,.jpg,.jpeg,.webp,application/pdf,image/png,image/jpeg,image/webp" aria-label="选择 PDF 或题目原图" onChange={e=>{const f=e.target.files?.[0];e.target.value='';if(f)open(f)}}/>
    <TopBar
      mode={mode} setMode={switchMode} freeformLayer={freeformLayer}
      loaded={mode==='template' ? !!project : !!freeformMd.trim()}
      busy={!!busy} fonts={fonts.installed.length}
      canUndo={canUndo} canRedo={canRedo} onUndo={handleUndo} onRedo={handleRedo}
      onOpenProjects={()=>setModal('projects')} onOpenAi={()=>setModal('ai')}
      {...{sample,upload,manage,exportJson,exportMarkdown}}
      detectRegions={mode==='template' ? ()=>{void autoDetectRegions()} : undefined}
      freeformSample={()=>{void loadFreeformSample()}}
      importJson={()=>setModal('import')}
      render={()=>mode==='template' ? preview() : void renderFreeform()}
      pdf={()=>mode==='template' ? exportFile('pdf') : exportFreeform('pdf')}
      zip={()=>mode==='template' ? exportFile('zip') : exportFreeform('zip')}
    />
    <nav className="mobile-nav" aria-label="工作台面板">{([
      {key:'regions',name:mode==='template'?'区域管理':'作业源码',Icon:Layers3},
      {key:'canvas',name:mode==='template'?'模板画布':'整页预览',Icon:PencilRuler},
      {key:'inspector',name:'属性检查器',Icon:SlidersHorizontal}] as const)
      .map(({key,name,Icon})=><button key={key} aria-pressed={key===mobile} onClick={()=>{viewIntent.current++;setMobile(key)}}><Icon/>{name}</button>)}</nav>
    {mode === 'template' ? <>
      <fieldset className="workspace" disabled={loadingDoc} aria-busy={loadingDoc} aria-label="文档编辑">
        <RegionListPanel {...{project,page,selected,tool,report}} onTool={chooseTool} onSelect={pick} onCopy={copy} onDelete={remove}
          onAutoDetect={()=>{void autoDetectRegions()}}
          onAdd={protect=>{if(pageInfo)add([.1*pageInfo.width_pt,.15*pageInfo.height_pt,.7*pageInfo.width_pt,.28*pageInfo.height_pt].map(n=>Math.round(n*100)/100) as Rect,protect)}}/>
        <TemplateCanvas {...{project,page,tool,view,selected,report,render,busy,loadingDoc,sample,upload,manage}} setPage={turn} setView={changeView}
          onDropFile={f=>open(f)}
          select={id=>{setSelected(id);setTab('content')}} create={rect=>add(rect,tool==='protect')} move={(id,rect)=>{const r=project && allRegions(project.template).find(i=>i.id===id);if(r && project)change(replaceRegion(project,r,{...r,rect}), {immediate:true})}}
          stale={rendered?.request!==request} noFonts={!fonts.installed.length}/>
        <InspectorPanel {...{tab,setTab,region,edit,preflight,setInvalid,announce,templateRevision,composing,setComposing}} page={pageInfo} template={project?.template??null}
          raw={region && project && isFill(region)?project.contents[region.id]??'':''} setRaw={text=>{if(project && region)change({...project,contents:{...project.contents,[region.id]:text}}, {groupKey:`tpl-text-${region.id}`})}}
          remove={()=>region && remove(region)} render={()=>preview()} loaded={!!project} busy={!!busy}
          style={styleProps}/>
      </fieldset>
    </> : (
      <FreeformWorkspace
        papers={papers} onOpenPaperManager={()=>setModal('papers')}
        aiPrompt={aiPrompt} loadingSample={loadingSample} markdown={freeformMd} setMarkdown={editFreeformMd}
        layout={freeformLayout} setLayout={changeFreeformLayout}
        realism={freeformRealism} setRealism={changeFreeformRealism}
        tweaks={freeformTweaks} setTweaks={editFreeformTweaks}
        view={freeformView} setView={next=>{if(next!==freeformView){markEdited();setFreeformView(next)}}}
        result={freeformRendered?.data ?? null}
        stale={renderedReq !== freeformReq}
        busy={!!busy || freeformRendering} error={freeformError} noFonts={!fonts.installed.length}
        loadSample={()=>{void loadFreeformSample()}}
        renderNow={()=>{void renderFreeform()}}
        manage={manage} style={styleProps}
      />
    )}
    <PreflightBar {...{mode,report,render,freeform:renderedReq===freeformReq ? freeformRendered?.data??null : null,freeformError,notice,connected,focus}}/>
    {modal==='papers' && <PaperManagerDialog papers={papers} currentPaperId={selectedPaper?.paper_id} layout={freeformLayout}
      refreshPapers={refreshPapers} onClose={()=>setModal(null)}
      onChanged={paper=>{
        paperRequest.current++
        setPapers(rows=>[paper,...rows.filter(row=>row.paper_id!==paper.paper_id)])
      }}
      onDeleted={id=>{
        paperRequest.current++
        setPapers(rows=>rows.filter(row=>row.paper_id!==id))
        if(selectedPaper?.paper_id===id){
          markEdited();setFreeformRealism(defaultPaperRealism)
          setFreeformLayout(layout=>({...layout,page_width_pt:null,page_height_pt:null}))
          announce('当前自定义纸张已删除，已回退为默认横线纸。')
        }
      }}
      onApply={paper=>{
        markEdited();setFreeformLayout(layout=>applyPaperLayout(layout,paper))
        setFreeformRealism(current=>({...current,paper:'custom',custom_paper_id:paper.paper_id}))
        setModal(null);announce(`已套用「${paper.name}」及其推荐版式。`)
      }}/>}
    {modal==='fonts' && <FontManagerDialog fonts={fonts} refresh={refreshFonts} action={fontAction} busy={fontBusy}
      feedback={fontFeedback} setFeedback={setFontFeedback} close={()=>setModal(null)}/>}
    {modal==='glyphPatches' && <GlyphPatchDialog
      patches={glyphPatches}
      activePatchId={options.glyph_patch_id}
      refreshPatches={refreshGlyphPatches}
      onSelectActive={patchId=>{
        markEdited()
        setOptions(current=>{
          const next={...current}
          if(patchId) next.glyph_patch_id=patchId
          else delete next.glyph_patch_id
          return next
        })
        announce(patchId ? '已启用个人笔迹补丁' : '已停用个人笔迹补丁')
      }}
      onClose={()=>setModal(null)}
    />}
    {modal==='import' && project && <TemplateImportDialog project={project} close={()=>setModal(null)} apply={({template,contents})=>{
      change({...project,template,contents:Object.fromEntries(template.regions.map(r=>[r.id,contents && Object.hasOwn(contents,r.id)?contents[r.id]:Object.hasOwn(project.contents,r.id)?project.contents[r.id]:'']))}, {immediate:true})
      setTemplateRevision(v=>v+1)
      const first=allRegions(template)[0];setSelected(first?.id??null);setPage(first?.page??1);setTool('select');setView('design');setTab('content');setMobile('canvas');setModal(null);announce('模板已应用')
    }}/>}
    {modal==='projects' && <ProjectManagerDialog
      projectId={projectId} projectTitle={projectTitle} setProjectTitle={next=>{markEdited();setProjectTitle(next)}}
      onSaved={()=>{if(projectSaveVersion===editVersion.current)setDirty(false)}}
      buildProject={buildCurrentProjectFile} applyLoadedProject={applyLoadedProject}
      announce={announce} onClose={()=>setModal(null)}
    />}
    {modal==='ai' && <AiAssistantDialog
      mode={mode} sourceText={aiSourceText} overflowSummary={aiOverflowSummary}
      onApplyText={nextText=>{
        if(mode==='freeform') {
          editFreeformMd(nextText, true)
        } else if(project && region && isFill(region)) {
          change({...project,contents:{...project.contents,[region.id]:nextText}}, {immediate:true})
        } else {
          announce('已解析，但模板模式尚未选中填写区域')
        }
      }}
      announce={announce} onClose={()=>setModal(null)}
    />}
    {mode==='template' && pendingTemplateRestore && <Dialog title="需要绑定原底图文件" onClose={()=>setPendingTemplateRestore(null)}>
      <div className="dialog-scroll">
        <p>该模板工程引用原底图 <strong>{pendingTemplateRestore.doc.filename}</strong>（SHA-256 前 8 位：<code>{pendingTemplateRestore.doc.source_sha256.slice(0,8)}</code>）。</p>
        <p>为保障安全与体积精简，`.inkdraft.json` 不直接内嵌原 PDF/图像二进制。请点击下方按钮上传原底图文件，系统将自动核对校验码并恢复全部框区与填写内容。</p>
      </div>
      <footer className="dialog-actions">
        <button onClick={()=>setPendingTemplateRestore(null)}>暂不恢复</button>
        <button className="primary" onClick={()=>{upload()}}>选择原底图文件</button>
      </footer>
    </Dialog>}
    {draft && <Dialog title="严格导出未通过" onClose={()=>setDraft(null)}><div className="dialog-scroll">
      <p className="warning"><TriangleAlert/>{draft.report.error_count} 项预检错误</p>
      <p>{draft.mode==='template' ? '草稿会裁去框外笔迹，无法排版的内容可能留空。' : '草稿可能裁去超出页面的笔迹，或以占位符显示缺失字形。'}</p>
      {draft.mode==='template'
        ? draft.report.regions.filter(r=>r.status!=='OK').map(r=><button className="issue" key={r.id} onClick={()=>{setDraft(null);focus(r.id)}}>修正第 {r.page} 页 · {r.id}{r.status==='OCCLUDED' && ' · '+r.message}</button>)
        : <ul>{draft.report.issues.map((issue,index)=><li key={index}>第 {issue.page} 页 · {issue.message}</li>)}</ul>}
    </div><footer className="dialog-actions"><button onClick={()=>setDraft(null)}>返回编辑</button><button className="outlined"
      disabled={draft.mode!==mode || (draft.mode==='template' ? draft.request!==request : draft.context!==freeformOutput)}
      onClick={()=>{setDraft(null);if(draft.mode==='template')exportFile(draft.format,true);else exportFreeform(draft.format,true)}}>确认导出草稿</button></footer></Dialog>}
    {replacement && <Dialog title="替换当前文档？" onClose={()=>setReplacement(null)}><div className="dialog-scroll"><p>打开新文档会清除当前工作台里的区域和填写内容。可先保存工程或导出模板 JSON。</p></div><footer className="dialog-actions">
      <button onClick={()=>setReplacement(null)}>继续编辑</button><button className="primary" onClick={()=>{setReplacement(null);void load(replacement.file)}}>替换文档</button></footer></Dialog>}
    {liveHost && createPortal(<span className="sr" aria-live="polite" aria-atomic="true">{notice || busy}</span>,liveHost)}
  </div>
}
