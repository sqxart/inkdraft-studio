import type {
  FreeformLayout,
  FreeformTweaks,
  FreeformView,
  InkDraftProjectFile,
  Options,
  PaperRealism,
  Project,
  StudioMode,
} from '../types/studio'
import { api, saveBlob } from '../api/client'

const DB_NAME = 'inkdraft-studio-v1'
const STORE_NAME = 'drafts'
const AUTOSAVE_KEY = 'autosave-v1'

export interface AutosaveDraft {
  savedAt: string
  projectId: string
  title: string
  mode: StudioMode
  bodyFontId: string
  mathFontId: string
  options: Options
  freeformMd: string
  freeformLayout: FreeformLayout
  freeformRealism: PaperRealism
  freeformTweaks: FreeformTweaks
  freeformView?: FreeformView
  templateProject: Project | null
  pendingTemplate?: InkDraftProjectFile['template']
  templateRealism: PaperRealism
  templatePage?: number
  selectedRegionId?: string | null
}

/** 优先使用当前工作区里的底图，失效后从持久化附件重新载入。 */
export async function restoreTemplateProject(saved: NonNullable<InkDraftProjectFile['template']>): Promise<Project | null> {
  const { doc, asset, template, contents } = saved
  if (doc.doc_id) {
    try {
      const info = await api.document(doc.doc_id)
      if (info.source_sha256 === doc.source_sha256) return {doc: {...info, source_kind: doc.source_kind}, asset, template, contents}
    } catch { /* 进程重启或内存淘汰后尝试本地附件。 */ }
  }
  if (asset) {
    try {
      const info = await api.restoreDocument(asset)
      if (info.source_sha256 === doc.source_sha256) return {doc: info, asset, template, contents}
    } catch { /* 附件不可用时由界面保留框区并请求补传。 */ }
  }
  return null
}

function openDraftDb(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    if (typeof indexedDB === 'undefined') {
      reject(new Error('IndexedDB 不可用'))
      return
    }
    const req = indexedDB.open(DB_NAME, 1)
    req.onupgradeneeded = () => {
      const db = req.result
      if (!db.objectStoreNames.contains(STORE_NAME)) {
        db.createObjectStore(STORE_NAME)
      }
    }
    req.onsuccess = () => resolve(req.result)
    req.onerror = () => reject(req.error ?? new Error('打开草稿库失败'))
  })
}

export async function saveAutosaveDraft(draft: AutosaveDraft): Promise<void> {
  try {
    const db = await openDraftDb()
    await new Promise<void>((resolve, reject) => {
      const tx = db.transaction(STORE_NAME, 'readwrite')
      tx.objectStore(STORE_NAME).put(draft, AUTOSAVE_KEY)
      tx.oncomplete = () => resolve()
      tx.onerror = () => reject(tx.error ?? new Error('写入草稿失败'))
    })
    db.close()
  } catch {
    // 隐私模式或存储受限时静默忽略
  }
}

export async function loadAutosaveDraft(): Promise<AutosaveDraft | null> {
  try {
    const db = await openDraftDb()
    const value = await new Promise<AutosaveDraft | null>((resolve, reject) => {
      const tx = db.transaction(STORE_NAME, 'readonly')
      const req = tx.objectStore(STORE_NAME).get(AUTOSAVE_KEY)
      req.onsuccess = () => resolve((req.result as AutosaveDraft | undefined) ?? null)
      req.onerror = () => reject(req.error ?? new Error('读取草稿失败'))
    })
    db.close()
    return value
  } catch {
    return null
  }
}

export async function clearAutosaveDraft(): Promise<void> {
  try {
    const db = await openDraftDb()
    await new Promise<void>((resolve, reject) => {
      const tx = db.transaction(STORE_NAME, 'readwrite')
      tx.objectStore(STORE_NAME).delete(AUTOSAVE_KEY)
      tx.oncomplete = () => resolve()
      tx.onerror = () => reject(tx.error ?? new Error('清理草稿失败'))
    })
    db.close()
  } catch {
    // 静默忽略
  }
}

export function buildInkDraftProject(params: {
  projectId: string
  title: string
  mode: StudioMode
  bodyFontId: string
  mathFontId: string
  options: Options
  freeformMd: string
  freeformLayout: FreeformLayout
  freeformRealism: PaperRealism
  freeformTweaks: FreeformTweaks
  freeformView: FreeformView
  templateProject: Project | null
  pendingTemplate?: InkDraftProjectFile['template']
  templateRealism: PaperRealism
}): InkDraftProjectFile {
  const now = new Date().toISOString().replace(/\.\d{3}Z$/, 'Z')
  return {
    schema: 'inkdraft/project',
    schema_version: '1.0',
    project_id: params.projectId,
    title: params.title.trim() || '未命名作业',
    mode: params.mode,
    created_at: now,
    updated_at: now,
    body_font_id: params.bodyFontId,
    math_font_id: params.mathFontId || null,
    options: params.options,
    freeform: {
      markdown: params.freeformMd,
      layout: params.freeformLayout,
      realism: params.freeformRealism,
      tweaks: params.freeformTweaks,
      view: params.freeformView,
    },
    template: params.templateProject
      ? {
          doc: {
            doc_id: params.templateProject.doc.doc_id,
            filename: params.templateProject.doc.filename,
            source_sha256: params.templateProject.doc.source_sha256,
            source_kind: params.templateProject.doc.source_kind ?? 'pdf',
            page_count: params.templateProject.doc.page_count,
            pages: params.templateProject.doc.pages,
          },
          template: params.templateProject.template,
          asset: params.templateProject.asset,
          contents: params.templateProject.contents,
          realism: params.templateRealism,
        }
      : params.pendingTemplate ?? null,
  }
}

export async function exportProjectToDisk(project: InkDraftProjectFile): Promise<'saved' | 'cancelled'> {
  const safeName = (project.title || project.project_id)
    .replace(/[<>:"/\\|?*]+/g, '_')
    .trim() || 'inkdraft-project'
  const filename = safeName.endsWith('.inkdraft.json') ? safeName : `${safeName}.inkdraft.json`
  const jsonText = JSON.stringify(project, null, 2) + '\n'
  const nativeSave = window.pywebview?.api?.save_project_file
  if (nativeSave) {
    const res = await nativeSave(filename, jsonText)
    if (res?.saved === true) return 'saved'
    if (res?.cancelled === true) return 'cancelled'
    throw new Error(res?.error || '桌面工程保存失败，请检查目标目录后重试。')
  }
  return saveBlob(new Blob([jsonText], { type: 'application/json;charset=utf-8' }), filename)
}
