import { defaultFreeformLayout, defaultGlyphStyle, defaultPaperRealism, defaults, type GlyphStyle, type Options, type Rhythm, type SavedStylePreset, type StrikethroughStyle } from '../types/studio'
import { api } from '../api/client'
import type { CustomPaperProfile, FreeformLayout, HeaderPlacement, PaperGeometryMode, PaperSizeMode } from '../types/studio'

export const paperSizeModes: Record<PaperSizeMode, string> = {
  match_source: '跟随底图原幅面', a4_contain: '锁定 A4 等比留白', a4_cover: '锁定 A4 等比铺满裁切',
}
export const paperGeometryLabels: Record<PaperGeometryMode, string> = {
  flat: '原图直用', rectified: '实拍拉直', electronic_scan: '电子扫描版', scene_warp: '保留环境',
}
export const headerPlacementLabels: Record<HeaderPlacement, string> = {
  above: '抬头上方预留', first_line: '并入正文第 1 行', hide: '隐藏身份栏（避让校徽抬头）',
}
export function paperModeLabel(paper: CustomPaperProfile) {
  if (paper.page_mode === 'pool') return `${paper.pool_assets.length} 页轮换池`
  return paper.page_mode === 'uniform' ? '单页' : '首续页'
}
export function paperSizeTag(width: number, height: number) {
  for (const [name, w, h] of [['A4', 595, 842], ['B5', 516, 729], ['16K', 522, 737]] as const) {
    if (Math.abs(width - w) <= 3 && Math.abs(height - h) <= 3) return name
  }
  return '自定义'
}
export function applyPaperLayout(layout: FreeformLayout, paper: CustomPaperProfile): FreeformLayout {
  const next = {...defaultFreeformLayout, ...layout, page_width_pt: null, page_height_pt: null}
  const rec = paper.recommended_layout
  for (const key of ['margin_top_pt','margin_bottom_pt','leading_pt','text_size_pt','header_height_pt'] as const) {
    if (rec[key] != null) next[key] = rec[key]
  }
  if (rec.snap_to_lines != null) next.snap_to_lines = rec.snap_to_lines
  if (rec.baseline_offset_pt != null) next.baseline_offset_pt = rec.baseline_offset_pt
  if (rec.header_placement != null) next.header_placement = rec.header_placement
  if (rec.margin_left_pt != null) next.margin_x_pt = rec.margin_left_pt
  delete next.margin_left_pt
  if (rec.margin_right_pt != null || rec.margin_left_pt != null) next.margin_right_pt = rec.margin_right_pt ?? null
  if (rec.first_page_margin_top_pt != null || rec.margin_top_pt != null) next.first_page_margin_top_pt = rec.first_page_margin_top_pt ?? null
  return next
}

const STORAGE_KEY = 'inkdraft.studio.style_presets.v1'
const MIGRATED_KEY = 'inkdraft_presets_migrated_v1'
let migration: Promise<void> | undefined
type Control<K> = readonly [key: K, label: string, min: number, max: number, step: number, hint?: string]

export const rhythmControls: Control<Exclude<keyof Rhythm, 'enabled'>>[] = [
  ['lean_deg', '行倾斜幅度', 0, 4, .01, '每行整体倾斜的最大角度'],
  ['lean_corr', '相邻行相关性', 0, .98, .01, '让相邻行延续相近的倾斜方向'],
  ['arc_amp_pt', '行内基线弧度', 0, 10, .05, '控制同一行文字上下起伏的幅度'],
  ['word_cluster', '词组聚散', 0, 1.8, .01, '调整词组内外的松紧变化'],
  ['optical_gap', '光学动态字距', 0, 1.5, .01, '按相邻字形的墨迹调整间距'],
  ['tempo_gain', '段末加速', 0, .25, .001, '调整段落收尾处的书写节奏'],
  ['left_margin_drift_pt', '行首缓漂', 0, 14, .1, '允许行首左右缓慢移动'],
  ['letter_spacing_em', '字距微调', -.16, .45, .01, '整体收紧或放宽字符间距'],
]
export const bodyControls: Control<keyof GlyphStyle>[] = [
  ['body_reference_height_em', '字面高度', .55, 1.35, .01],
  ['body_outline_em', '轮廓加粗', 0, .045, .001],
  ['body_weight_ratio', '轮廓减细', .50, 1, .01, '低于 1.00 时需安装可选的 pyclipper，缺失时沿用原粗细。'],
  ['body_internal_em', '笔势变形', 0, .035, .001],
  ['body_tilt_deg', '单字倾斜', 0, 5, .05],
]
export const mathControls: Control<keyof GlyphStyle>[] = [
  ['math_size_ratio', '公式相对字号', .70, 1.40, .01],
  ['math_width_scale', '数学字宽比例', .75, 1.35, .01],
  ['math_reference_height_em', '数学字面高度', .55, 1.35, .01],
  ['math_outline_em', '数学轮廓加粗', 0, .045, .001],
  ['math_weight_ratio', '数学轮廓减细', .50, 1, .01],
  ['math_internal_em', '数学笔势变形', 0, .035, .001],
  ['math_tilt_deg', '数学单字倾斜', 0, 5, .05],
  ['math_rule_scale', '结构线粗细', .55, 2, .05, '分数线、根号和绝对值'],
  ['large_op_scale', '求和连乘缩放', .65, 1.50, .02, '∑ / ∏'],
]
export const gestures = {
  mixed: '随机混用（5 种手势，推荐）', single_slash: '单斜划', double_slash: '双斜划',
  double_line: '波纹双横划', cross_out: '随机打叉', scribble: '连续之字团涂',
} satisfies Record<Exclude<StrikethroughStyle, 'diagonal'>, string>

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}
function clamp(value: unknown, min: number, max: number, fallback: number): number {
  return typeof value === 'number' && Number.isFinite(value) ? Math.min(max, Math.max(min, value)) : fallback
}
function cleanOptions(raw: Record<string, unknown>): Options {
  const r = isRecord(raw.rhythm) ? raw.rhythm : {}
  const s = isRecord(raw.strikethrough) ? raw.strikethrough : {}
  const g = isRecord(raw.glyph_style) ? raw.glyph_style : {}
  const rhythm = {...defaults.rhythm, enabled: typeof r.enabled === 'boolean' ? r.enabled : defaults.rhythm.enabled}
  for (const [key,,min,max] of rhythmControls) rhythm[key] = clamp(r[key], min, max, rhythm[key])
  const glyph_style = {...defaultGlyphStyle}
  for (const [key,,min,max] of [...bodyControls, ...mathControls]) {
    const value = g[key]
    if (typeof value === 'number' && Number.isFinite(value)) glyph_style[key] = clamp(value, min, max, min)
  }
  const style = s.style === 'diagonal' ? 'single_slash' : s.style
  const patchId = typeof raw.glyph_patch_id === 'string' && raw.glyph_patch_id.trim() ? raw.glyph_patch_id.trim() : undefined
  return {
    preset: raw.preset === 'print' ? 'print' : defaults.preset,
    ink_color: raw.ink_color === 'ink-blue-black' || raw.ink_color === 'ink-navy' ? raw.ink_color : defaults.ink_color,
    seed: typeof raw.seed === 'number' && Number.isSafeInteger(raw.seed) ? raw.seed : defaults.seed,
    naturalness: clamp(raw.naturalness, 0, 2, defaults.naturalness),
    rhythm, glyph_style,
    ...(patchId ? { glyph_patch_id: patchId } : {}),
    strikethrough: {
      enabled: typeof s.enabled === 'boolean' ? s.enabled : defaults.strikethrough.enabled,
      rate: clamp(s.rate, 0, .25, defaults.strikethrough.rate),
      max_per_region: Math.round(clamp(s.max_per_region, 0, 8, defaults.strikethrough.max_per_region)),
      style: typeof style === 'string' && Object.hasOwn(gestures, style) ? style as keyof typeof gestures : 'mixed',
    },
  }
}
function mergePresetDefaults<T extends object>(defaults: T, overrides: Record<string, unknown>): T {
  const required = new Set(Object.keys(defaults))
  const values = Object.entries(overrides).filter(([key, value]) => value != null || !required.has(key))
  return {...defaults, ...Object.fromEntries(values)}
}

/** 兼容旧浏览器数据与 JSON 导入，并补齐界面使用的风格默认值。 */
export function cleanPreset(value: unknown, index: number): SavedStylePreset {
  if (!isRecord(value) || !isRecord(value.options)) throw new Error(`第 ${index + 1} 条预设缺少有效的 options 参数对象。`)
  const date = typeof value.updated_at === 'string' ? Date.parse(value.updated_at) : NaN
  const created = typeof value.created_at === 'string' ? Date.parse(value.created_at) : NaN
  const id = typeof value.id === 'string' ? value.id.trim() : ''
  const layout = isRecord(value.layout) ? value.layout : undefined
  const realism = isRecord(value.realism) ? value.realism : undefined
  return {
    id: /^[A-Za-z0-9_-]{1,128}$/.test(id) ? id : crypto.randomUUID(),
    name: typeof value.name === 'string' && value.name.trim() ? value.name.trim().slice(0, 120) : `自定义风格 ${index + 1}`,
    created_at: Number.isFinite(created) ? new Date(created).toISOString() : undefined,
    updated_at: new Date(Number.isFinite(date) ? date : Date.now()).toISOString(),
    body_font_id: typeof value.body_font_id === 'string' && value.body_font_id ? value.body_font_id : undefined,
    math_font_id: typeof value.math_font_id === 'string' ? value.math_font_id : undefined,
    options: cleanOptions(value.options),
    mode: value.mode === 'template' || value.mode === 'freeform' ? value.mode : undefined,
    // 完整保留纸张引用、独立边距和幅面，旧预设仅补齐缺省项。
    layout: layout ? mergePresetDefaults(defaultFreeformLayout, layout) : undefined,
    realism: realism ? mergePresetDefaults(defaultPaperRealism, realism) : undefined,
  }
}
export function mergePresets(current: SavedStylePreset[], incoming: SavedStylePreset[]) {
  const rows = new Map(current.map(row => [row.id, row]))
  for (const row of incoming) rows.set(row.id, row)
  return [...rows.values()]
}
/** 迁移成功后再标记。同一页面的调用共用请求，失败可重新尝试。 */
export function migratePresets(): Promise<void> {
  migration ??= migrateLegacyPresets().finally(() => { migration = undefined })
  return migration
}

/** 从旧浏览器存储读取预设，合并进当前用户的磁盘库。 */
async function migrateLegacyPresets(): Promise<void> {
  let raw: string | null
  try {
    if (localStorage.getItem(MIGRATED_KEY)) return
    raw = localStorage.getItem(STORAGE_KEY)
  } catch { return }
  if (!raw) return
  const parsed: unknown = JSON.parse(raw)
  const rows = Array.isArray(parsed) ? parsed : [parsed]
  const presets = rows.filter(row => isRecord(row) && isRecord(row.options)).map(cleanPreset)
  if (presets.length) await api.savePresets(presets, true)
  try { localStorage.setItem(MIGRATED_KEY, '1') } catch { /* 旧数据保留，之后仍可重试。 */ }
}

/** 迁移完成后读取磁盘上的最新列表。 */
export async function loadPresets(): Promise<SavedStylePreset[]> {
  await migratePresets()
  return (await api.listPresets()).presets.map(cleanPreset)
}
export function parseImportedPresets(jsonText: string): SavedStylePreset[] {
  let raw: unknown
  try { raw = JSON.parse(jsonText.replace(/^\uFEFF/, '')) }
  catch { throw new Error('文件不是有效的 JSON，请检查文件内容。') }
  const rows = Array.isArray(raw) ? raw : [raw]
  if (!rows.length) throw new Error('文件中没有风格预设。')
  return mergePresets([], rows.map(cleanPreset))
}
export function exportPresetsJson(list: SavedStylePreset[]): string {
  return JSON.stringify(list, null, 2)
}
