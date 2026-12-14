export type StudioMode = 'template' | 'freeform'
export type PaperKind = 'none' | 'white-paper' | 'lined-paper' | 'grid-paper' | 'custom'
export type ImagingKind = 'none' | 'clean-scan' | 'desk-photo'
export type FreeformLayer = 'realism' | 'vector'
export type FreeformView = 'realism' | 'vector' | 'compare'
export interface PaperRealism { paper: PaperKind; custom_paper_id?: string | null; imaging: ImagingKind }
export type PaperPageMode = 'uniform' | 'first_and_continuation' | 'pool'
export type PaperPoolOrder = 'sequential' | 'random_no_repeat'
export type PaperSizeMode = 'match_source' | 'a4_contain' | 'a4_cover'
export type PaperGeometryMode = 'flat' | 'rectified' | 'electronic_scan' | 'scene_warp'
export type HeaderPlacement = 'above' | 'first_line' | 'hide'
export type Point2D = [number, number]
export type SlotName = 'first' | 'continuation' | 'pool'
export interface RawSourceRef extends ProjectAsset {
  page_count: number
  page_index: number
  width_pt: number
  height_pt: number
  pixel_width?: number | null
  pixel_height?: number | null
}
export interface AssetGeometry {
  quad?: Point2D[] | null
  curve_midpoints?: Point2D[] | null
  flatten_lighting?: boolean
  bleach_strength?: number
  straighten_lines?: boolean
  redraw_lines?: boolean
  raw_source?: RawSourceRef | null
}
export interface PaperAssetRef extends RawSourceRef {
  geometry?: AssetGeometry | null
}
export interface PaperRecommendedLayout {
  margin_top_pt?: number | null
  first_page_margin_top_pt?: number | null
  margin_bottom_pt?: number | null
  margin_left_pt?: number | null
  margin_right_pt?: number | null
  leading_pt?: number | null
  text_size_pt?: number | null
  header_height_pt?: number | null
  snap_to_lines?: boolean | null
  baseline_offset_pt?: number | null
  header_placement?: HeaderPlacement | null
}
export interface PaperScanReport {
  lines_detected: boolean
  line_count: number
  max_bow_px: number
  spacing_std_px: number
  straightened: boolean
  redrawn: boolean
  auto_applied_layout: boolean
  recommended_layout?: PaperRecommendedLayout
  reason: string
}
export interface CustomPaperProfile {
  paper_id: string
  name: string
  created_at: string
  updated_at: string
  page_mode: PaperPageMode
  pool_order: PaperPoolOrder
  size_mode: PaperSizeMode
  geometry_mode?: PaperGeometryMode
  add_paper_texture: boolean
  match_lighting_field: boolean
  first_asset?: PaperAssetRef | null
  continuation_asset?: PaperAssetRef | null
  pool_assets: PaperAssetRef[]
  recommended_layout: PaperRecommendedLayout
  fingerprint: string
  resolved_page_size_pt: { width_pt: number; height_pt: number }
}
export interface FreeformLayout {
  enable_marks: boolean
  snap_to_lines: boolean
  baseline_offset_pt: number
  header_placement: HeaderPlacement
  text_size_pt: number
  leading_pt: number
  margin_x_pt: number
  margin_left_pt?: number
  margin_right_pt?: number | null
  first_page_margin_top_pt?: number | null
  page_width_pt?: number | null
  page_height_pt?: number | null
  margin_top_pt: number
  margin_bottom_pt: number
  header_height_pt: number
  paragraph_gap_pt: number
  problem_gap_pt: number
  formula_gap_top_pt: number
  formula_gap_bottom_pt: number
}
export interface FreeformItemTweak {
  dx_pt: number
  dy_pt: number
  gap_before_pt: number
  scale: number
  letter_spacing_em: number
  rotate_deg: number
}
export type FreeformTweaks = Record<string, FreeformItemTweak>
export interface FreeformAuditItem {
  id: string
  page: number
  kind: 'header' | 'heading' | 'text' | 'final' | 'display' | 'table' | 'figure'
  problem_index: number
  block_index: number
  row_index: number
  label: string
  rect: Rect
  tweaked: boolean
}
export const defaultItemTweak: FreeformItemTweak = {
  dx_pt: 0, dy_pt: 0, gap_before_pt: 0, scale: 1, letter_spacing_em: 0, rotate_deg: 0,
}
export function isDefaultTweak(t?: FreeformItemTweak | null): boolean {
  if (!t) return true
  return (
    Math.abs(t.dx_pt) < 1e-4 && Math.abs(t.dy_pt) < 1e-4 && Math.abs(t.gap_before_pt) < 1e-4
    && Math.abs(t.scale - 1) < 1e-4 && Math.abs(t.letter_spacing_em) < 1e-4 && Math.abs(t.rotate_deg) < 1e-4
  )
}
export interface FreeformIssue { id: string; page: number; status: string; message: string; missing_chars?: string[] }
export interface FreeformPreflight {
  ok: boolean
  error_count: number
  warning_count: number
  missing_unique: string[]
  page_count: number
  pages: { page: number; problems: string[]; line_count: number }[]
  issues: FreeformIssue[]
  overflow_warnings?: FreeformIssue[]
}
export interface FreeformRenderRequest {
  markdown: string
  body_font_id: string
  math_font_id?: string
  options: Options
  layout: FreeformLayout
  realism: PaperRealism
  tweaks?: FreeformTweaks
  allow_draft: boolean
}
export interface FreeformRenderResult {
  render_id: string
  mode: 'freeform'
  page_count: number
  render_ms: number
  preflight: FreeformPreflight
  audit: {
    mode: 'freeform'
    page_count: number
    problem_count: number
    header: string
    items?: FreeformAuditItem[]
    layout: FreeformLayout
    realism: PaperRealism
  }
}
export const defaultPaperRealism: PaperRealism = { paper: 'lined-paper', imaging: 'clean-scan' }
export const defaultFreeformLayout: FreeformLayout = {
  snap_to_lines: false, baseline_offset_pt: 0, header_placement: 'above',
  enable_marks: false, text_size_pt: 15.0, leading_pt: 24.5, margin_x_pt: 28.0, margin_top_pt: 22.0,
  margin_bottom_pt: 24.0, header_height_pt: 26.0, paragraph_gap_pt: 5.5, problem_gap_pt: 11.0,
  formula_gap_top_pt: 8.5, formula_gap_bottom_pt: 8.5,
}

export type Rect = [number, number, number, number]
export type Kind = 'text' | 'math'
export type Tool = 'select' | 'fill' | 'protect'
export type View = 'design' | 'preview' | 'compare'
export type ExportDpi = 144 | 150 | 180 | 200 | 240 | 300
export interface Page { page: number; width_pt: number; height_pt: number }
export interface Region { id: string; page: number; rect: Rect }
export interface Fill extends Region { kind: Kind; size_pt: number; leading_pt: number }
export interface Template {
  source_sha256?: string
  page_count: number
  regions: Fill[]
  protected_regions: Region[]
}
export interface DocumentInfo {
  doc_id: string
  filename: string
  source_sha256: string
  page_count: number
  pages: Page[]
  source_kind?: 'pdf' | 'image'
}
/** 本地数据目录中按原文件摘要保存的底图引用。 */
export interface ProjectAsset {
  sha256: string
  filename: string
  source_kind: 'pdf' | 'image'
  ext: '.pdf' | '.png' | '.jpg' | '.webp' | '.bmp'
}
export interface DetectRegionsResult {
  doc_id: string
  page: number
  image_size_px: [number, number]
  page_size_pt: [number, number]
  regions: (Fill & { rect_px?: Rect; confidence?: number })[]
}
export interface FontAuditReport {
  file_name: string
  sha256: string
  metadata: { family: string; full_name: string }
  metrics: { upem: number; median_height_em: number; median_ink_area_em2: number; relative_ink_area: number }
  coverage: {
    gb2312_level1_3755: { total: number; covered: number; coverage_ratio: number }
    academic_core: { total: number; covered: number; coverage_ratio: number }
    ascii_math: { total: number; covered: number; coverage_ratio: number }
  }
  calibrated_profile: { internal_em: number; tilt_deg: number; pen_em: number; reference_height_em: number }
  recommendations: { stroke_class: string; recommended_role: string; native_math_potential: boolean; studio_ready: boolean }
}
export interface Project { doc: DocumentInfo; template: Template; contents: Record<string, string>; asset?: ProjectAsset | null }
export interface TemplateError { message: string; index: number | null; status: string }
export interface LatexError { message: string; line: number; column: number; offset: number; snippet: string }
export interface LatexResult { valid: boolean; has_math: boolean; ast: unknown; segments: unknown[]; errors: LatexError[] }
export interface RegionReport extends Region {
  status: string
  message?: string
  error?: string
  missing_chars: string[]
  latex_errors: LatexError[]
  ink_bounds_pt: Rect | null
  line_count: number
  strikethrough_count: number
  overflow_pt: Record<'right' | 'bottom' | 'left' | 'top', number>
}
export interface Preflight {
  ok: boolean
  error_count: number
  warning_count: number
  missing_unique: string[]
  template_errors: TemplateError[]
  document_errors?: TemplateError[]
  regions: RegionReport[]
}
export interface RenderResult {
  render_id: string; doc_id: string; page_count: number; render_ms: number
  preflight: Preflight
  audit: { outside_region_max_delta: number; preview: boolean; occluded_regions: string[]
    pages: {page: number; outside_region_max_delta: number; inside_max_delta: Record<string, number>}[] }
}
export interface Rhythm {
  enabled: boolean
  lean_deg: number
  lean_corr: number
  arc_amp_pt: number
  word_cluster: number
  optical_gap: number
  tempo_gain: number
  left_margin_drift_pt: number
  letter_spacing_em: number
}
export type StrikethroughStyle = 'mixed' | 'single_slash' | 'double_slash' | 'double_line' | 'cross_out' | 'scribble' | 'diagonal'
export interface GlyphStyle {
  body_reference_height_em: number | null
  body_outline_em: number
  body_weight_ratio: number
  body_internal_em: number | null
  body_tilt_deg: number | null
  math_reference_height_em: number | null
  math_outline_em: number
  math_weight_ratio: number
  math_internal_em: number | null
  math_tilt_deg: number | null
  math_size_ratio: number
  math_width_scale: number
  math_rule_scale: number
  large_op_scale: number
}
export const defaultGlyphStyle: GlyphStyle = {
  body_reference_height_em: null, body_outline_em: 0, body_weight_ratio: 1, body_internal_em: null, body_tilt_deg: null,
  math_reference_height_em: null, math_outline_em: 0, math_weight_ratio: 1, math_internal_em: null, math_tilt_deg: null,
  math_size_ratio: 1, math_width_scale: 1, math_rule_scale: 1, large_op_scale: 1,
}
export interface FreeformNormalizeResult {
  markdown: string
  changed: boolean
  stats: { delimiters_converted: number; markdown_cleaned: number; environments_expanded: number; plain_math_converted: number }
  changes: string[]
  warnings: string[]
}
export interface SavedStylePreset {
  id: string
  name: string
  created_at?: string
  updated_at: string
  body_font_id?: string
  math_font_id?: string
  options: Options
  mode?: StudioMode
  layout?: FreeformLayout
  realism?: PaperRealism
}
export interface Options {
  glyph_style: GlyphStyle
  preset: 'screen' | 'print'
  ink_color: 'ink-black' | 'ink-blue-black' | 'ink-navy'
  seed: number
  naturalness: number
  rhythm: Rhythm
  strikethrough: { enabled: boolean; rate: number; max_per_region: number; style: StrikethroughStyle }
  glyph_patch_id?: string | null
}
export interface RenderRequest {
  doc_id: string; template: Template; contents: Project['contents']; body_font_id: string
  math_font_id?: string; options: Options; realism?: PaperRealism; allow_draft: boolean; dpi?: ExportDpi
}
export interface FontItem {
  id: string; family: string; display_name?: string; style_tag?: string; filename: string; sha256: string; installed: boolean; verified_hash: boolean
  size_bytes: number; source: string; role?: string; license?: string; url?: string; bytes?: number; filename_conflict?: boolean
  role_label?: string
  recommended_for_body?: boolean
  recommended_for_math?: boolean
  cjk_coverage?: number
  ascii_coverage?: number
  default_profile?: Record<string, number>
}
export interface FontList { fonts_dir_label: string; installed: FontItem[]; catalog: FontItem[] }
export interface Coverage { total: number; covered: number; missing: string[]; ratio: number }
export type DiagnosedFont = (FontItem & { healthy: true; codepoint_count: number; chinese: Coverage; ascii: Coverage; math: Coverage; missing_chars: string[] }) | { filename: string; healthy: false; error: string }
export interface Doctor { dependencies: Record<string, boolean>; fonts: DiagnosedFont[] }
export interface Health { status: string; app: string; version: string; has_frontend_dist: boolean; installed_fonts_count: number }
export interface TemplateCheck { valid: boolean; errors: TemplateError[]; normalized_template: Template | null }
export interface TemplateExport {
  template: Template; content: { blocks: Record<string, { text?: string; raw_text?: string; math?: unknown; segments?: unknown[] }> }
  warnings: {region_id: string; message: string}[]; handwritten_lab_compatible: boolean
}
export const defaults: Options = {
  glyph_style: defaultGlyphStyle,
  preset: 'screen', ink_color: 'ink-black', seed: 20261202, naturalness: 1,
  rhythm: { enabled: true, lean_deg: 0.9, lean_corr: 0.72, arc_amp_pt: 2.2, word_cluster: 0.65,
    optical_gap: 0.85, tempo_gain: 0.05, left_margin_drift_pt: 2.4, letter_spacing_em: 0 },
  strikethrough: { enabled: false, rate: 0.03, max_per_region: 1, style: 'mixed' },
}
export const isFill = (region: Region): region is Fill => 'kind' in region
export const allRegions = (t: Template): Region[] => [...t.regions, ...t.protected_regions]
export function nextId(t: Template, protect: boolean) {
  const used = new Set(allRegions(t).map(r => r.id))
  const prefix = protect ? 'protected_' : 'r_block_'
  let n = (protect ? t.protected_regions : t.regions).length + 1
  while (used.has(prefix + n)) n++
  return prefix + n
}
export function issueText(r: RegionReport) {
  if (r.message || r.error) return r.message || r.error || ''
  if (r.missing_chars.length) return '缺字 ' + r.missing_chars.join('')
  if (r.latex_errors.length) return r.latex_errors.map(e => `第 ${e.line} 行第 ${e.column} 列 · ${e.message}`).join('，')
  if (r.status === 'OVERFLOW') return `墨迹超界 ${Math.max(...Object.values(r.overflow_pt)).toFixed(2)} pt`
  return r.status === 'OK' ? '通过' : '请检查区域'
}

export interface ProjectDocumentRef {
  doc_id?: string | null
  filename: string
  source_sha256: string
  source_kind: 'pdf' | 'image'
  page_count: number
  pages: Page[]
}

export interface InkDraftProjectFile {
  schema: 'inkdraft/project'
  schema_version: '1.0'
  project_id: string
  title: string
  mode: StudioMode
  created_at: string
  updated_at: string
  body_font_id: string
  math_font_id: string | null
  options: Options
  freeform: {
    markdown: string
    layout: FreeformLayout
    realism: PaperRealism
    tweaks: FreeformTweaks
    view?: FreeformView
  } | null
  template: {
    doc: ProjectDocumentRef
    asset?: ProjectAsset | null
    template: Template
    contents: Record<string, string>
    realism: PaperRealism
  } | null
}

export interface ProjectSummary {
  project_id: string
  title: string
  mode: StudioMode
  body_font_id: string
  math_font_id: string | null
  created_at: string
  updated_at: string
  doc_filename?: string | null
  source_sha256?: string | null
}

export type PromptTaskKind = 'formula_normalize' | 'condense_overflow'
export type ByokProvider = 'openai_compatible' | 'gemini'

export interface PromptEnvelopeResponse {
  envelope: Record<string, unknown>
  prompt_markdown: string
}

export interface ByokConfigState {
  enabled: boolean
  provider: ByokProvider
  base_url: string
  model: string
  timeout_s: number
  has_api_key: boolean
}

export interface ByokRunResponse {
  envelope: Record<string, unknown>
  prompt_markdown: string
  raw_reply: string
  parsed: FreeformNormalizeResult
}

export interface HandChartFitInfo {
  series: string
  mode: string
  coeffs: number[]
  r2: number
  equation: string
}

export interface HandChartPreviewRequest {
  kind: 'chart' | 'table'
  spec?: Record<string, unknown>
  source?: string
  ink_color?: 'ink-black' | 'ink-blue-black' | 'ink-navy'
  body_font_id?: string
  math_font_id?: string
  dpi?: number
  seed?: number
  response_format?: 'png' | 'json'
}

export interface HandChartPreviewJson {
  kind: 'chart' | 'table'
  width_px: number
  height_px: number
  width_pt: number
  height_pt: number
  dpi: number
  fits: HandChartFitInfo[]
  markdown_block: string
  image_base64: string
}

export interface GlyphPatchSummary {
  patch_id: string
  name: string
  created_at: string
  updated_at: string
  content_sha256: string
  alignment_mode: string
  glyph_count: number
  char_count: number
  signature_count: number
  chars_list: string[]
  has_signatures: boolean
  signatures_keys: string[]
}

export interface GlyphPatchTemplateSpec {
  page_size: string
  digit_chars: string[]
  digit_variants: number
  symbol_chars: string[]
  symbol_variants: number
  extra_symbol_chars: string[]
  signature_slots: { key: string; label: string }[]
  total_slots: number
}

interface NativeFileResult { cancelled?: boolean; error?: string }
export interface PywebviewNativeApi {
  save_project_file?: (filename: string, contentJson: string) => Promise<NativeFileResult & { saved: boolean; path?: string }>
  open_project_file?: () => Promise<NativeFileResult & { opened: boolean; filename?: string; content?: string }>
  save_binary_file?: (filename: string, base64Data: string, kindLabel?: string) => Promise<NativeFileResult & { saved: boolean; path?: string }>
}

declare global {
  interface Window {
    pywebview?: {
      api?: PywebviewNativeApi
    }
  }
}
