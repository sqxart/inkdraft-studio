import type { ByokConfigState, ByokProvider, ByokRunResponse, DetectRegionsResult, DocumentInfo, Doctor, ExportDpi, FontAuditReport, FontItem, FontList, FreeformLayer, FreeformNormalizeResult, FreeformPreflight, FreeformRenderRequest, FreeformRenderResult, GlyphPatchSummary, GlyphPatchTemplateSpec, HandChartPreviewJson, HandChartPreviewRequest, Health, InkDraftProjectFile, Kind, LatexResult, Preflight, Project, ProjectAsset, ProjectSummary, PromptEnvelopeResponse, PromptTaskKind, RenderRequest, RenderResult, SavedStylePreset, Template, TemplateCheck, TemplateExport } from '../types/studio'

import type { CustomPaperProfile, PaperGeometryMode, PaperPageMode, PaperPoolOrder, PaperRecommendedLayout, PaperScanReport, PaperSizeMode, Point2D, SlotName } from '../types/studio'

export interface SlotGeometryPatch {
  slot: SlotName
  index?: number
  quad?: Point2D[] | null
  curve_midpoints?: Point2D[] | null
  flatten_lighting?: boolean | null
  clear?: boolean
}

interface PaperSettings {
  name?: string
  page_mode?: PaperPageMode
  pool_order?: PaperPoolOrder
  size_mode?: PaperSizeMode
  geometry_mode?: PaperGeometryMode
  slot_geometries?: SlotGeometryPatch[]
  add_paper_texture?: boolean
  match_lighting_field?: boolean
  recommended_layout?: PaperRecommendedLayout
}
export interface PaperUpdate extends PaperSettings { first_file?: File; continuation_file?: File; pool_files?: File[] }
type PaperCreate = Omit<PaperSettings, 'page_mode' | 'add_paper_texture' | 'slot_geometries'> & {
  name: string; page_mode?: 'auto' | PaperPageMode; add_paper_texture?: boolean | null; files: File[]
}
export async function fileToBase64(file: File) { return blobToBase64(file) }
async function encodeFile(file: File) { return {filename: file.name, content_base64: await fileToBase64(file)} }
function encodeFiles(files: File[]) {
  if (files.length < 1 || files.length > 32) throw new Error('请选择 1 至 32 个纸张底图文件。')
  return Promise.all(files.map(encodeFile))
}

export class ApiError extends Error {
  constructor(message: string, readonly status: number, readonly preflight?: Preflight | FreeformPreflight, readonly line?: number) { super(message) }
}
async function request(path: string, init?: RequestInit) {
  let res: Response
  try { res = await fetch('/api' + path, init) }
  catch (e) {
    if (init?.signal?.aborted) throw e
    throw new Error('无法连接本地工作室，请检查服务后重试。')
  }
  if (!res.ok) {
    const data = await res.json().catch(() => ({}))
    const detail = typeof data.detail === 'string' ? data.detail : '工作室请求失败'
    const issues = Array.isArray(data.errors) ? data.errors : data.preflight?.issues?.slice(0, 1)
    const errors = issues?.map((e: {message: string}) => e.message).join('，')
    throw new ApiError(errors ? detail + ' · ' + errors : detail, res.status, data.preflight, typeof data.line === 'number' ? data.line : undefined)
  }
  return res
}
const json = async <T,>(path: string, init?: RequestInit): Promise<T> => (await request(path, init)).json()
const body = (value?: unknown, signal?: AbortSignal): RequestInit => ({
  method: 'POST', signal, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(value),
})
const upload = (file: File): RequestInit => ({ method: 'POST', headers: { 'Content-Type': 'application/octet-stream' }, body: file })
const id = encodeURIComponent
async function paperDownload(path: string, fallback: string) {
  const res = await request(path)
  const name = /filename\*=UTF-8''([^;]+)/i.exec(res.headers.get('Content-Disposition') ?? '')?.[1]
  return {blob: await res.blob(), filename: name ? decodeURIComponent(name) : fallback}
}
const renderPath = (key: string) => '/renders/' + id(key)
async function downloadRenderPdf(key: string, allowDraft?: boolean) {
  return (await request(renderPath(key) + '/download.pdf' + (allowDraft ? '?allow_draft=true' : ''))).blob()
}
async function downloadRenderPages(key: string, dpi = 200, allowDraft?: boolean) {
  return (await request(renderPath(key) + '/download-pages.zip?dpi=' + dpi + (allowDraft ? '&allow_draft=true' : ''))).blob()
}
export const api = {
  health: () => json<Health>('/health'),
  sample: () => json<DocumentInfo & Pick<Project,'template'|'contents'>>('/sample/load', body()),
  uploadPdf: (file: File) => json<DocumentInfo & {default_template: Template}>('/documents/upload?filename=' + id(file.name), upload(file)),
  detectRegions: (doc_id: string, page = 1) => json<DetectRegionsResult>(`/documents/${id(doc_id)}/detect-regions`, body({page})),
  document: (key: string) => json<DocumentInfo>('/documents/' + id(key)),
  persistDocument: (key: string) => json<{asset: ProjectAsset}>(`/documents/${id(key)}/persist`, body()),
  restoreDocument: (asset: ProjectAsset) => json<DocumentInfo>('/documents/restore', body(asset)),
  pageUrl: (key: string, page: number, dpi = 150) => `/api/documents/${id(key)}/pages/${page}.png?dpi=${dpi}`,
  validateTemplate: (template: unknown, doc_id?: string, signal?: AbortSignal) => json<TemplateCheck>('/template/validate', body({doc_id, template}, signal)),
  exportTemplate: (p: Project) => json<TemplateExport>('/template/export', body({doc_id: p.doc.doc_id, template: p.template, contents: p.contents})),
  validateLatex: (raw_text: string, region_kind: Kind, signal?: AbortSignal) => json<LatexResult>('/latex/validate', body({raw_text, region_kind}, signal)),
  preflight: (value: RenderRequest) => json<Preflight>('/preflight', body(value)),
  render: (value: RenderRequest) => json<RenderResult>('/render', body(value)),
  renderPageUrl: (key: string, page: number, dpi = 150) => `/api${renderPath(key)}/pages/${page}.png?dpi=${dpi}`,
  downloadRenderPdf, downloadRenderPages,
  downloadPdf: downloadRenderPdf,
  downloadPages: downloadRenderPages,
  exportPdf: async (value: RenderRequest) => (await request('/export/pdf', body(value))).blob(),
  exportPages: async (value: RenderRequest) => (await request('/export/png-zip', body(value))).blob(),
  freeformSample: () => json<{title: string; markdown: string; ai_prompt_template?: string}>('/freeform/sample'),
  freeformNormalize: (raw_text: string, auto_convert_plain_math: boolean) =>
    json<FreeformNormalizeResult>('/freeform/normalize', body({raw_text, auto_convert_plain_math})),
  freeformPreflight: (value: FreeformRenderRequest) => json<FreeformPreflight>('/freeform/preflight', body(value)),
  freeformRender: (value: FreeformRenderRequest) => json<FreeformRenderResult>('/freeform/render', body(value)),
  freeformPageUrl: (key: string, page: number, layer: FreeformLayer = 'realism', dpi = 150, maxWidth?: number) =>
    `/api/freeform/renders/${id(key)}/pages/${page}.png?dpi=${dpi}&layer=${layer}${maxWidth ? `&max_width=${Math.round(maxWidth)}` : ''}`,
  freeformExportPdf: async (value: FreeformRenderRequest & {layer: FreeformLayer}, dpi: ExportDpi = 200) =>
    (await request('/freeform/export/pdf?dpi=' + dpi, body(value))).blob(),
  freeformExportPages: async (value: FreeformRenderRequest & {layer: FreeformLayer}, dpi: ExportDpi = 200) =>
    (await request('/freeform/export/png-zip?dpi=' + dpi, body(value))).blob(),
  fonts: () => json<FontList>('/fonts'),
  downloadFont: (key: string) => json<FontItem>('/fonts/catalog/' + id(key) + '/download', body()),
  uploadFont: (file: File) => json<FontItem>('/fonts/upload?filename=' + id(file.name), upload(file)),
  deleteFont: (key: string) => json<{deleted: boolean; font_id: string}>('/fonts/' + id(key), {method: 'DELETE'}),
  doctor: (probe_text?: string, font_id?: string) => json<Doctor>('/fonts/doctor', body({font_id, probe_text})),
  auditFont: (font_id: string) => json<{report: FontAuditReport}>('/fonts/audit', body({font_id})),
  listPresets: () => json<{presets: SavedStylePreset[]}>('/presets'),
  savePresets: (presets: SavedStylePreset[], migrate = false) => json<{presets: SavedStylePreset[]}>('/presets', body({presets, migrate})),
  deletePreset: (key: string) => json<{presets: SavedStylePreset[]}>('/presets/' + id(key), {method: 'DELETE'}),
  listProjects: () => json<{projects: ProjectSummary[]}>('/projects'),
  saveProject: (project: Partial<InkDraftProjectFile>) => json<{project: InkDraftProjectFile}>('/projects', body(project)),
  loadProject: (project_id: string) => json<{project: InkDraftProjectFile; warnings?: string[]}>('/projects/' + id(project_id)),
  listPapers: () => json<{papers: CustomPaperProfile[]}>('/papers'),
  createPaper: async ({files, ...settings}: PaperCreate) => json<{paper: CustomPaperProfile}>('/papers', body({...settings, files: await encodeFiles(files)})),
  updatePaper: async (paperId: string, {first_file, continuation_file, pool_files, ...settings}: PaperUpdate) => {
    const payload = {...settings, first_file: first_file && await encodeFile(first_file),
      continuation_file: continuation_file && await encodeFile(continuation_file), pool_files: pool_files && await encodeFiles(pool_files)}
    return json<{paper: CustomPaperProfile}>('/papers/' + id(paperId), {...body(payload), method: 'PATCH'})
  },
  deletePaper: (paperId: string) => json<{deleted: boolean; paper_id: string}>('/papers/' + id(paperId), {method:'DELETE'}),
  paperPreviewUrl: (paperId: string, slot: SlotName = 'first', index = 0, maxWidth = 1000, fingerprint?: string, source: 'active' | 'raw' = 'active') =>
    `/api/papers/${id(paperId)}/preview?slot=${slot}&index=${index}&max_width=${maxWidth}${fingerprint ? '&v=' + id(fingerprint) : ''}${source === 'raw' ? `&source=${source}` : ''}`,
  detectPaperQuad: (paperId: string, slot: SlotName = 'first', index = 0, source: 'active' | 'raw' = 'raw') =>
    json<{quad: Point2D[]; curve_midpoints: Point2D[]}>(`/papers/${id(paperId)}/detect-quad`, body({slot, index, source})),
  rectifyPaper: (paperId: string, payload: {
    slot?: SlotName; index?: number; quad: Point2D[]; flatten_lighting?: boolean
    mode?: 'rectified' | 'electronic_scan'; bleach_strength?: number; straighten_lines?: boolean
    redraw_lines?: boolean; auto_apply_layout?: boolean
  }) => json<{paper: CustomPaperProfile; scan_report?: PaperScanReport | null}>(`/papers/${id(paperId)}/rectify`, body(payload)),
  restorePaperRaw: (paperId: string, slot: SlotName = 'first', index = 0) =>
    json<{paper: CustomPaperProfile}>(`/papers/${id(paperId)}/restore-raw`, body({slot, index})),
  exportPaperPackage: (paperId: string) => paperDownload(`/papers/${id(paperId)}/export`, `${paperId}.inkpaper.zip`),
  exportBlankPaper: (paperId: string, format: 'pdf' | 'png' = 'pdf', slot: SlotName = 'first', index = 0, dpi = 300) =>
    paperDownload(`/papers/${id(paperId)}/blank?format=${format}&slot=${slot}&index=${index}&dpi=${dpi}`, `${paperId}-blank.${format}`),
  importPaperPackage: (file: File) => json<{paper: CustomPaperProfile}>('/papers/import?filename=' + id(file.name), upload(file)),
  deleteProject: (project_id: string) => json<{deleted: boolean; project_id: string}>('/projects/' + id(project_id), {method: 'DELETE'}),
  validateProject: (project: unknown) => json<{valid: boolean; project: InkDraftProjectFile}>('/projects/validate', body(project)),
  buildPromptEnvelope: (task_kind: PromptTaskKind, source_text: string, overflow_summary?: string, max_chars?: number) =>
    json<PromptEnvelopeResponse>('/ai/prompt-envelope', body({task_kind, source_text, overflow_summary, max_chars})),
  parseAiReply: (raw_reply: string, auto_convert_plain_math = true) =>
    json<FreeformNormalizeResult>('/ai/parse-reply', body({raw_reply, auto_convert_plain_math})),
  getByokConfig: () => json<ByokConfigState>('/ai/byok/config'),
  saveByokConfig: (payload: Omit<ByokConfigState, 'has_api_key'> & {api_key?: string}) =>
    json<ByokConfigState>('/ai/byok/config', body(payload)),
  deleteByokKey: (provider: ByokProvider) =>
    json<{deleted: boolean; provider: ByokProvider}>('/ai/byok/key?provider=' + id(provider), {method: 'DELETE'}),
  runByok: (task_kind: PromptTaskKind, source_text: string, overflow_summary?: string, max_chars?: number, auto_convert_plain_math = true) =>
    json<ByokRunResponse>('/ai/byok/run', body({task_kind, source_text, overflow_summary, max_chars, auto_convert_plain_math})),
  previewHandChartJson: (payload: HandChartPreviewRequest) =>
    json<HandChartPreviewJson>('/handchart/preview', body({ ...payload, response_format: 'json' })),
  downloadHandChartPng: async (payload: HandChartPreviewRequest) =>
    (await request('/handchart/preview', body({ ...payload, response_format: 'png' }))).blob(),
  listGlyphPatches: () => json<{ patches: GlyphPatchSummary[] }>('/glyph-patches'),
  glyphPatchTemplateSpec: () => json<GlyphPatchTemplateSpec>('/glyph-patches/template-spec'),
  downloadGlyphPatchTemplate: async () => (await request('/glyph-patches/template.pdf')).blob(),
  importGlyphPatch: async (file: File, name: string, bleach_strength = 0.72) =>
    json<{ patch: GlyphPatchSummary }>('/glyph-patches/import', body({
      filename: file.name,
      content_base64: await fileToBase64(file),
      name: name.trim() || '我的个人笔迹',
      bleach_strength,
    })),
  glyphPatchPreviewUrl: (patchId: string, sha?: string) =>
    `/api/glyph-patches/${id(patchId)}/preview.png${sha ? '?v=' + id(sha.slice(0, 12)) : ''}`,
  deleteGlyphPatch: (patchId: string) =>
    json<{ deleted: boolean; patch_id: string }>('/glyph-patches/' + id(patchId), { method: 'DELETE' }),
}
function blobToBase64(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => {
      const dataUrl = String(reader.result || '')
      resolve(dataUrl.includes(',') ? dataUrl.split(',', 2)[1] : '')
    }
    reader.onerror = () => reject(new Error('文件编码失败'))
    reader.readAsDataURL(blob)
  })
}
export async function saveBlob(blob: Blob, filename: string): Promise<'saved' | 'cancelled'> {
  const nativeSave = window.pywebview?.api?.save_binary_file
  if (nativeSave) {
    if (blob.size > 64 * 1024 * 1024) throw new Error('导出文件超过桌面保存上限（64 MB），请降低分辨率或拆分文档。')
    const b64 = await blobToBase64(blob)
    const res = await nativeSave(filename, b64)
    if (res?.saved === true) return 'saved'
    if (res?.cancelled === true) return 'cancelled'
    throw new Error(res?.error || '桌面保存失败，请检查目标目录后重试。')
  }
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  document.body.append(a)
  a.click()
  a.remove()
  window.setTimeout(() => URL.revokeObjectURL(url), 15000)
  return 'saved'
}
export const messageOf = (e: unknown) => e instanceof Error ? e.message : '操作失败，请重试。'
