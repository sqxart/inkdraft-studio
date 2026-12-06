import { useEffect, useId, useRef, useState, type PointerEvent } from 'react'
import { AlertCircle, Download, FilePlus2, FileUp, Layers3, Ruler, Trash2 } from 'lucide-react'
import { api, messageOf, saveBlob, type PaperUpdate, type SlotGeometryPatch } from '../api/client'
import type { CustomPaperProfile, FreeformLayout, HeaderPlacement, PaperAssetRef, PaperGeometryMode, PaperPageMode, PaperPoolOrder, PaperRecommendedLayout, PaperSizeMode, Point2D, SlotName } from '../types/studio'
import { headerPlacementLabels, paperGeometryLabels, paperModeLabel, paperSizeModes, paperSizeTag } from '../utils/stylePresets'
import { Dialog } from './Dialog'

const assetTypes = '.pdf,.png,.jpg,.jpeg,.webp,.bmp,.avif,.tif,.tiff'
const pageModes = {uniform: '单页通用', first_and_continuation: '首页 + 续页', pool: '多图轮换池'}
const geometryModeHints: Record<PaperGeometryMode, string> = {
  flat: '直接使用已平整的电子 PDF 或扫描件，不做透视裁切。',
  rectified: '裁掉桌面并透视拉直，保留自然纸色与柔和光影，适合电子提交作业。',
  electronic_scan: '裁边拉直、去阴影漂白为纯白底并自动等距拉平横线，适合直接打印与分享。',
  scene_warp: '保留实拍桌面与真实光影，手写笔迹随纸张透视与弯曲自然贴合。',
}
const clamp = (value: number, min: number, max: number) => Math.max(min, Math.min(max, value))
const round2 = (value: number) => Math.round(value * 100) / 100
type Handle = 'top' | 'bottom' | 'left' | 'right' | 'firstLine' | 'lastLine'
type Run = (work: () => Promise<void | string>, status?: string) => void
type CropMode = Extract<PaperGeometryMode, 'rectified' | 'electronic_scan'>
type GeometryDraft = {
  quad: Point2D[]; midpoints: Point2D[] | null; flattenLighting: boolean; recropping: boolean
  bleachStrength: number; straightenLines: boolean; redrawLines: boolean; autoApplyLayout: boolean
}
type GeometryHandle = {kind: 'corner' | 'midpoint'; index: number}
type Drag = {pointer: number; edits: PaperRecommendedLayout; geometry: GeometryDraft} & (
  | {kind: 'layout'; handle: Handle; offset: number; anchor: number}
  | {kind: 'geometry'; handle: GeometryHandle; offset: Point2D}
)
type ProjectPoint = (x: number, y: number) => Point2D
const defaultQuad: Point2D[] = [[.04,.04],[.96,.04],[.96,.96],[.04,.96]]
const cornerLabels = ['左上 TL', '右上 TR', '右下 BR', '左下 BL']
const edgeLabels = ['上边中点', '右边中点', '下边中点', '左边中点']
const subtract = (a: Point2D, b: Point2D): Point2D => [a[0] - b[0], a[1] - b[1]]
const cross = (a: Point2D, b: Point2D) => a[0] * b[1] - a[1] * b[0]

// 中点顺序与后端一致：上、右、下、左。
function chordMidpoints(quad: Point2D[]): Point2D[] {
  return quad.map(([x, y], i) => [(x + quad[(i + 1) % 4][0]) / 2, (y + quad[(i + 1) % 4][1]) / 2])
}

// 复用后端的最小面积和转角正弦阈值，排除自交与近共线的四角。
function validQuad(quad: Point2D[]) {
  const edges = quad.map((p, i) => subtract(quad[(i + 1) % 4], p))
  const area = quad.reduce((sum, p, i) => sum + cross(p, quad[(i + 1) % 4]), 0) / 2
  return area >= .02 && edges.every((edge, i) => {
    const next = edges[(i + 1) % 4]
    return cross(edge, next) > .001 * Math.hypot(...edge) * Math.hypot(...next)
  })
}

// 将二阶贝塞尔边界写成直弦加 4t(1−t) 倍的中点偏移。
function coonsCorrection(quad: Point2D[], midpoints: Point2D[]) {
  return chordMidpoints(quad).map(([x, y], i): Point2D => [4 * (midpoints[i][0] - x), 4 * (midpoints[i][1] - y)])
}

// 对应后端 _eval_coons 的双线性角点项与两组曲率项。
function evalCoonsPoint(u: number, v: number, quad: Point2D[], midpoints: Point2D[]): Point2D {
  const [tl, tr, br, bl] = quad
  const [top, right, bottom, left] = coonsCorrection(quad, midpoints)
  const component = (i: number) => (1 - v) * (tl[i] + u * (tr[i] - tl[i])) + v * (bl[i] + u * (br[i] - bl[i]))
    + u * (1 - u) * ((1 - v) * top[i] + v * bottom[i]) + v * (1 - v) * ((1 - u) * left[i] + u * right[i])
  return [component(0), component(1)]
}

// 解析雅可比同时用于折叠校验和二维牛顿反解。
function coonsTangents(u: number, v: number, quad: Point2D[], correction: Point2D[]): [Point2D, Point2D] {
  const [tl, tr, br, bl] = quad
  const [top, right, bottom, left] = correction
  const du = (i: number) => (1 - v) * (tr[i] - tl[i]) + v * (br[i] - bl[i])
    + (1 - 2 * u) * ((1 - v) * top[i] + v * bottom[i]) + v * (1 - v) * (right[i] - left[i])
  const dv = (i: number) => (1 - u) * (bl[i] - tl[i]) + u * (br[i] - tr[i])
    + u * (1 - u) * (bottom[i] - top[i]) + (1 - 2 * v) * ((1 - u) * left[i] + u * right[i])
  return [[du(0),du(1)], [dv(0),dv(1)]]
}

// 后端在 17 × 17 网格上检查雅可比，中点偏移上限是原图尺度的 0.22。
function curveError(quad: Point2D[], midpoints: Point2D[]) {
  const correction = coonsCorrection(quad, midpoints)
  if (correction.some(delta => Math.hypot(...delta) > .88)) return '边中点偏移过大，请往边内收回。'
  for (let v = 0; v <= 16; v++) {
    for (let u = 0; u <= 16; u++) {
      if (cross(...coonsTangents(u / 16, v / 16, quad, correction)) <= 1e-4) return '纸面曲线发生折叠，请收回中点或重置曲边。'
    }
  }
  return ''
}

// 直边使用单位矩形到纸面四角的单应变换，与后端无有效微弯时的渲染一致。
function projectiveMap(quad: Point2D[]) {
  const [tl, tr, br, bl] = quad
  const right = subtract(tr, br), bottom = subtract(bl, br)
  const delta: Point2D = [tl[0] - tr[0] + br[0] - bl[0], tl[1] - tr[1] + br[1] - bl[1]]
  const determinant = cross(right, bottom)
  const g = cross(delta, bottom) / determinant, h = cross(right, delta) / determinant
  const a: Point2D = [(1 + g) * tr[0] - tl[0], (1 + g) * tr[1] - tl[1]]
  const b: Point2D = [(1 + h) * bl[0] - tl[0], (1 + h) * bl[1] - tl[1]]
  return {
    project(u: number, v: number): Point2D {
      const w = 1 + g * u + h * v
      return [(tl[0] + a[0] * u + b[0] * v) / w, (tl[1] + a[1] * u + b[1] * v) / w]
    },
    invert(x: number, y: number): Point2D {
      const left: Point2D = [a[0] - x * g, a[1] - y * g], right: Point2D = [b[0] - x * h, b[1] - y * h]
      const target = subtract([x, y], tl), det = cross(left, right)
      return Math.abs(det) < 1e-10 ? [.5, .5] : [cross(target, right) / det, cross(left, target) / det]
    },
  }
}

// 以单应反解为初值，限制牛顿步长，避免拖到照片外的点拉偏整条辅助线。
function invertCoonsPoint(nx: number, ny: number, quad: Point2D[], midpoints: Point2D[]): Point2D | null {
  let [u, v] = projectiveMap(quad).invert(nx, ny).map(value => clamp(value, -.5, 1.5))
  const correction = coonsCorrection(quad, midpoints)
  for (let i = 0; i < 12; i++) {
    const error = subtract(evalCoonsPoint(u, v, quad, midpoints), [nx, ny])
    if (Math.hypot(...error) < 1e-7) return [u, v]
    const [du, dv] = coonsTangents(u, v, quad, correction)
    const det = cross(du, dv)
    if (Math.abs(det) < 1e-12) break
    const stepU = cross(error, dv) / det, stepV = cross(du, error) / det
    const damping = Math.max(1, Math.abs(stepU) / .35, Math.abs(stepV) / .35)
    u -= stepU / damping
    v -= stepV / damping
  }
  return null
}

// 在逻辑纸面上等距采样，生成照片坐标系中的辅助线。
function segmentPath(project: ProjectPoint, x0: number, y0: number, x1: number, y1: number, steps = 24) {
  return Array.from({length: steps + 1}, (_, i) => project(x0 + (x1 - x0) * i / steps, y0 + (y1 - y0) * i / steps))
    .map(([x, y], i) => `${i ? 'L' : 'M'}${round2(x)} ${round2(y)}`).join(' ')
}

interface Props {
  papers: CustomPaperProfile[]
  currentPaperId?: string
  layout: FreeformLayout
  refreshPapers: () => Promise<CustomPaperProfile[]>
  onChanged: (paper: CustomPaperProfile) => void
  onDeleted: (id: string) => void
  onApply: (paper: CustomPaperProfile) => void
  onClose: () => void
}

function FileButton({label, accept = assetTypes, multiple, onFiles, icon}: {
  label: string; accept?: string; multiple?: boolean; onFiles: (files: File[]) => void; icon?: React.ReactNode
}) {
  const input = useRef<HTMLInputElement>(null)
  return <><button type="button" className="outlined" onClick={() => input.current?.click()}>{icon}{label}</button>
    <input hidden type="file" ref={input} aria-label={label} accept={accept} multiple={multiple} onChange={e => {
      const files = Array.from(e.target.files ?? [])
      e.target.value = ''
      if (files.length) onFiles(files)
    }}/></>
}

function NumberField({label, value, min, max, step = 'any', onChange}: {
  label: string; value: number; min: number; max: number; step?: number | 'any'; onChange: (n: number) => void
}) {
  const [input, setInput] = useState<string | null>(null)
  function normalized(raw: string) {
    const n = raw.trim() ? Number(raw) : value
    return clamp(step === 'any' ? round2(n) : Math.round(n / step) * step, min, max)
  }
  return <label>{label}<input type="number" min={min} max={max} step={step} value={input ?? value}
    onChange={e => {
      setInput(e.target.value)
      if (e.target.validity.valid && e.target.value) onChange(normalized(e.target.value))
    }} onBlur={e => {onChange(normalized(e.target.value)); setInput(null)}}/></label>
}

// 以和后端相同的等比放置矩形，将源图坐标与显示画布坐标互换。
function imagePlacement(width: number, height: number, sourceWidth: number, sourceHeight: number, cover: boolean) {
  const fit = cover ? Math.max : Math.min
  const scale = fit(width / sourceWidth, height / sourceHeight)
  const w = sourceWidth * scale, h = sourceHeight * scale
  return {x: (width - w) / 2, y: (height - h) / 2, w, h}
}

function activePaperAssets(paper?: CustomPaperProfile | null): (PaperAssetRef | null | undefined)[] {
  if (!paper) return []
  if (paper.page_mode === 'pool') return paper.pool_assets
  return paper.page_mode === 'first_and_continuation' ? [paper.first_asset, paper.continuation_asset] : [paper.first_asset]
}

function isCropMode(mode: PaperGeometryMode): mode is CropMode {
  return mode === 'rectified' || mode === 'electronic_scan'
}

function hasRawSources(paper: CustomPaperProfile) {
  return [paper.first_asset, paper.continuation_asset, ...paper.pool_assets].some(asset => !!asset?.geometry?.raw_source)
}

function hasCropMaster(asset: PaperAssetRef | null | undefined, mode: CropMode, backendMode: PaperGeometryMode, hasAnyRaw: boolean) {
  if (!asset) return false
  // 成品文件名区分两种裁切结果，即使扫描参数全为默认值，后端也可能省略参数字段。
  const scan = /^electronic-scan\.(png|jpg)$/.test(asset.filename)
  if (asset.geometry?.raw_source) return mode === (scan ? 'electronic_scan' : 'rectified')
  // 分享包会移除原图引用，保留成品文件名和整张纸的模式。
  if (backendMode !== mode || hasAnyRaw || asset.geometry) return false
  const rectified = /^rectified-paper\.(png|jpg)$/.test(asset.filename)
  if (scan || rectified) return mode === (scan ? 'electronic_scan' : 'rectified')
  return true
}

function geometryDraftKey(mode: PaperGeometryMode, slot: SlotName, index: number, asset?: PaperAssetRef | null) {
  return `${slot}:${index}:${mode}:${asset?.sha256}:${asset?.page_index}:${asset?.geometry?.raw_source?.sha256}`
}

// 逐字在基线上取局部切空间，让弯纸上的字距、方向和字号一起随纸面变化。
function InkSample({text, x, y, size, project}: {text: string; x: number; y: number; size: number; project: ProjectPoint}) {
  let cursor = x
  return [...text].map((char, index) => {
    const point = project(cursor, y)
    const [dx, dy] = subtract(project(cursor + .25, y), point)
    const [vx, vy] = subtract(project(cursor, y + .25), point)
    cursor += size * (/\s/.test(char) ? .35 : /[\u3000-\u9fff]/.test(char) ? 1 : .58)
    return char === ' ' ? null : <text key={index} fontSize={size}
      transform={`matrix(${dx * 4} ${dy * 4} ${vx * 4} ${vy * 4} ${point[0]} ${point[1]})`}>{char}</text>
  })
}

function Calibration({paper, mode, hasAnyRaw, slotIndex, setSlotIndex, layout, busy, run, onChanged, onApply}: {
  paper: CustomPaperProfile; mode: PaperGeometryMode; hasAnyRaw: boolean
  slotIndex: number; setSlotIndex: (index: number) => void
  layout: FreeformLayout; busy: boolean; run: Run
  onChanged: Props['onChanged']; onApply: Props['onApply']
}) {
  const clipId = useId()
  const [edits, setEdits] = useState<PaperRecommendedLayout>({})
  const [drafts, setDrafts] = useState<Record<string, GeometryDraft>>({})
  const [enabled, setEnabled] = useState(true)
  const [overlay, setOverlay] = useState(true)
  const [count, setCount] = useState(10)
  const drag = useRef<Drag | null>(null)
  const [hud, setHud] = useState('')
  const [loadedUrl, setLoadedUrl] = useState('')
  const [failedUrl, setFailedUrl] = useState('')
  const scene = mode === 'scene_warp'
  const paired = paper.page_mode === 'first_and_continuation'
  const slots = paper.page_mode === 'pool' ? paper.pool_assets.length : paired ? 2 : 1
  const index = Math.max(0, Math.min(slotIndex, slots - 1))
  const slot: SlotName = paper.page_mode === 'pool' ? 'pool' : paired && index === 1 ? 'continuation' : 'first'
  const apiIndex = slot === 'pool' ? index : 0
  const asset = slot === 'pool' ? paper.pool_assets[index] : slot === 'continuation' ? paper.continuation_asset : paper.first_asset
  const stored = asset?.geometry
  const raw = stored?.raw_source
  const restoreForScene = scene && !!raw
  const draftKey = geometryDraftKey(mode, slot, apiIndex, asset)
  const savedGeometry: GeometryDraft = {
    quad: stored?.quad ?? defaultQuad, midpoints: scene ? stored?.curve_midpoints ?? null : null,
    flattenLighting: stored?.flatten_lighting ?? false, recropping: false,
    bleachStrength: stored?.bleach_strength ?? .65, straightenLines: stored?.straighten_lines ?? true,
    redrawLines: stored?.redraw_lines ?? false, autoApplyLayout: true,
  }
  const geometry = drafts[draftKey] ?? savedGeometry
  const {quad, midpoints, flattenLighting, bleachStrength, straightenLines, redrawLines, autoApplyLayout} = geometry
  const backendMode = paper.geometry_mode ?? 'flat'
  const scan = mode === 'electronic_scan'
  const hasMaster = isCropMode(mode) && hasCropMaster(asset, mode, backendMode, hasAnyRaw)
  const crop = isCropMode(mode) && (!hasMaster || geometry.recropping)
  const source = crop ? raw ?? asset : asset
  const previewSize = paper.resolved_page_size_pt
  let canvasW = previewSize.width_pt, canvasH = previewSize.height_pt
  if (source && crop && raw) {
    // 有原图引用时，预览接口直接使用原幅面。
    canvasW = raw.width_pt
    canvasH = raw.height_pt
  } else if (source && paper.size_mode === 'match_source') {
    const scale = Math.min(Math.max(1, 180 / source.width_pt, 180 / source.height_pt), 1200 / source.width_pt, 1600 / source.height_pt)
    canvasW = clamp(source.width_pt * scale, 180, 1200)
    canvasH = clamp(source.height_pt * scale, 180, 1600)
  }
  const placement = imagePlacement(canvasW, canvasH, source?.pixel_width ?? source?.width_pt ?? canvasW,
    source?.pixel_height ?? source?.height_pt ?? canvasH, !(crop && raw) && paper.size_mode === 'a4_cover')
  const toCanvas: ProjectPoint = (x, y) => [placement.x + x * placement.w, placement.y + y * placement.h]
  const fromCanvas: ProjectPoint = (x, y) => [(x - placement.x) / placement.w, (y - placement.y) / placement.h]
  // 作业渲染用首页物理幅面排版，池内每张照片再各自投影。
  const pageW = scene ? previewSize.width_pt : canvasW
  const pageH = scene ? previewSize.height_pt : canvasH
  const previewUrl = api.paperPreviewUrl(paper.paper_id, slot, apiIndex, 1000,
    source ? `${source.sha256}-${source.page_index}-${paper.size_mode}-${canvasW}-${canvasH}` : undefined, crop ? 'raw' : 'active')
  const ready = !!asset && loadedUrl === previewUrl && failedUrl !== previewUrl
  const rec = {...paper.recommended_layout, ...edits}
  const normalTop = clamp(rec.margin_top_pt ?? layout.margin_top_pt, 12, 240)
  const firstTop = clamp(rec.first_page_margin_top_pt ?? layout.first_page_margin_top_pt ?? normalTop, 12, 320)
  const first = slot !== 'continuation'
  const specialTop = paired && first
  const topKey = specialTop ? 'first_page_margin_top_pt' : 'margin_top_pt'
  const top = specialTop ? firstTop : normalTop
  const bottom = clamp(rec.margin_bottom_pt ?? layout.margin_bottom_pt, 12, 180)
  const left = clamp(rec.margin_left_pt ?? layout.margin_left_pt ?? layout.margin_x_pt, 12, 120)
  const right = clamp(rec.margin_right_pt ?? layout.margin_right_pt ?? left, 12, 120)
  const leading = clamp(rec.leading_pt ?? layout.leading_pt, 14, 50)
  const textSize = clamp(rec.text_size_pt ?? layout.text_size_pt, 10, 26)
  const headerHeight = clamp(rec.header_height_pt ?? layout.header_height_pt, 18, 48)
  const snap = rec.snap_to_lines ?? true
  const baselineOffset = clamp(rec.baseline_offset_pt ?? layout.baseline_offset_pt, -12, 12)
  const headerPlacement = rec.header_placement ?? layout.header_placement
  const headerFirst = headerPlacement === 'first_line' && first
  const headerSpace = headerPlacement === 'above' ? headerHeight + 8 : headerFirst ? leading : 0
  const y1 = top + headerSpace + textSize * .85
  const yN = y1 + (count - 1) * leading
  const bottomY = pageH - bottom, rightX = pageW - right
  const safeArea = rightX > left && bottomY > top
  const lineCount = Math.max(0, Math.floor((bottomY - y1) / leading) + 1)
  const coordinates = {top, bottom: bottomY, left, right: rightX, firstLine: y1, lastLine: yN}
  const quadError = validQuad(quad) ? '' : '四角须按顺时针组成严格凸四边形，且面积至少为原图的 2%。'
  const geometryError = quadError || (scene && midpoints ? curveError(quad, midpoints) : '')
  const perspective = scene && !restoreForScene && !geometryError ? projectiveMap(quad) : null
  const curved = !!midpoints && coonsCorrection(quad, midpoints).some(delta => Math.hypot(...delta) > .0004)
  const project: ProjectPoint = (x, y) => {
    if (!perspective) return [x, y]
    const u = x / pageW, v = y / pageH
    return toCanvas(...(curved && midpoints ? evalCoonsPoint(u, v, quad, midpoints) : perspective.project(u, v)))
  }
  const boundaryProject: ProjectPoint = (u, v) => toCanvas(...(scene && midpoints ? evalCoonsPoint(u, v, quad, midpoints) : straightOutline.project(u, v)))
  const straightOutline = !quadError ? projectiveMap(quad) : null!
  const outline = quadError ? quad.map((p, i) => `${i ? 'L' : 'M'}${toCanvas(...p).join(' ')}`).join(' ') + ' Z' :
    `${segmentPath(boundaryProject,0,0,1,0)} ${segmentPath(boundaryProject,1,0,1,1).replace(/^M/,'L')} ${segmentPath(boundaryProject,1,1,0,1).replace(/^M/,'L')} ${segmentPath(boundaryProject,0,1,0,0).replace(/^M/,'L')} Z`
  const edges = [
    ['top', left, top, rightX, top], ['bottom', left, bottomY, rightX, bottomY],
    ['left', left, top, left, bottomY], ['right', rightX, top, rightX, bottomY],
  ] as const
  const safePath = edges.map(([,x0,y0,x1,yEnd], i) => {
    const reversed = i === 1 || i === 2
    return reversed ? segmentPath(project,x1,yEnd,x0,y0) : segmentPath(project,x0,y0,x1,yEnd)
  })
  const safeOutline = [0,3,1,2].map((i, order) => order ? safePath[i].replace(/^M/,'L') : safePath[i]).join(' ') + ' Z'
  const frame = `M0 0H${canvasW}V${canvasH}H0Z`

  // 每个槽位和底图版本各自持有草稿；接口只写当前槽位。
  function setGeometry(next: GeometryDraft) {
    setDrafts(current => ({...current, [draftKey]: next}))
  }
  function sceneSettings(next: GeometryDraft): PaperUpdate {
    const patch: SlotGeometryPatch = {slot, index: apiIndex, quad: next.quad, curve_midpoints: next.midpoints}
    return {geometry_mode: 'scene_warp', slot_geometries: [patch]}
  }
  function saveGeometry(next: GeometryDraft) {
    if (!scene || !validQuad(next.quad) || (next.midpoints && curveError(next.quad, next.midpoints))) return
    run(async () => onChanged((await api.updatePaper(paper.paper_id, sceneSettings(next))).paper), '当前槽位的纸面标定已保存。')
  }
  function editGeometry(next: GeometryDraft) {
    setGeometry(next)
    saveGeometry(next)
  }
  function detect() {
    run(async () => {
      const result = await api.detectPaperQuad(paper.paper_id, slot, apiIndex, crop ? 'raw' : 'active')
      const next = {...geometry, quad: result.quad, midpoints: midpoints ? result.curve_midpoints : null}
      setGeometry(next)
      if (scene) onChanged((await api.updatePaper(paper.paper_id, sceneSettings(next))).paper)
    }, '已识别四角，可拖动角点微调。')
  }
  function rectify() {
    if (!isCropMode(mode)) return
    run(async () => {
      const result = await api.rectifyPaper(paper.paper_id, {slot, index: apiIndex, quad, mode,
        ...(scan ? {bleach_strength: bleachStrength, straighten_lines: straightenLines,
          redraw_lines: redrawLines, auto_apply_layout: autoApplyLayout} : {flatten_lighting: flattenLighting})})
      const nextKey = geometryDraftKey(mode, slot, apiIndex, activePaperAssets(result.paper)[index])
      setDrafts(current => {
        const next = {...current}
        delete next[draftKey]
        next[nextKey] = {...geometry, recropping: false}
        return next
      })
      const report = result.scan_report
      if (report?.auto_applied_layout) setEdits({})
      onChanged(result.paper)
      if (!scan) return '已完成实拍拉直，可继续标定边距和横线。'
      if (!report) return '已生成纯白电子扫描版。'
      if (!report.lines_detected) return '已生成纯白电子扫描版，未检测到规则通栏横线，已保留原始版面。'
      return `已生成纯白电子扫描版，检测到 ${report.line_count} 条横线${report.straightened ? '并拉平对齐' : ''}${report.redrawn ? '，已纯净重绘' : ''}${report.auto_applied_layout ? '，已自动同步推荐版式' : ''}。`
    })
  }
  function restore() {
    run(async () => {
      const result = await api.restorePaperRaw(paper.paper_id, slot, apiIndex)
      setDrafts(current => Object.fromEntries(Object.entries(current).filter(([key]) => !key.startsWith(`${slot}:${apiIndex}:`))))
      onChanged(result.paper)
    }, '当前槽位已恢复为原图。')
  }
  function exportBlank(format: 'pdf' | 'png') {
    run(async () => {
      const {blob, filename} = await api.exportBlankPaper(paper.paper_id, format, slot, apiIndex, 300)
      if (await saveBlob(blob, filename) === 'saved') return `已导出空白 ${format.toUpperCase()}。`
    })
  }
  function save(apply: boolean) {
    const recommended_layout = {margin_top_pt: normalTop, first_page_margin_top_pt: paired ? firstTop : null,
      margin_bottom_pt: bottom, margin_left_pt: left, margin_right_pt: right, leading_pt: leading, text_size_pt: textSize,
      header_height_pt: headerHeight, snap_to_lines: snap, baseline_offset_pt: baselineOffset, header_placement: headerPlacement}
    run(async () => {
      const {paper: saved} = await api.updatePaper(paper.paper_id, {...(scene ? sceneSettings(geometry) : {}), recommended_layout})
      onChanged(saved)
      if (apply) onApply(saved)
    }, '纸张配置已保存。')
  }
  function setValue<K extends keyof PaperRecommendedLayout>(key: K, value: PaperRecommendedLayout[K]) {
    setEdits(current => ({...current, ...(key === 'margin_left_pt' ? {margin_right_pt:right} : {}),
      ...(paired && key === 'margin_top_pt' ? {first_page_margin_top_pt:firstTop} : {}), [key]: value}))
  }
  // SVG 的显示坐标先还原为照片归一化坐标，再逆投影到逻辑纸面。
  function pointerPosition(e: PointerEvent<SVGElement>, sourceCoordinates: boolean): Point2D | null {
    const svg = e.currentTarget instanceof SVGSVGElement ? e.currentTarget : e.currentTarget.ownerSVGElement!
    const box = svg.getBoundingClientRect()
    const x = (e.clientX - box.left) * canvasW / box.width, y = (e.clientY - box.top) * canvasH / box.height
    if (!sourceCoordinates && !perspective) return [x, y]
    const photo = fromCanvas(x, y)
    if (sourceCoordinates) return photo
    const uv = curved && midpoints ? invertCoonsPoint(...photo, quad, midpoints) : perspective!.invert(...photo)
    return uv && [uv[0] * pageW, uv[1] * pageH]
  }
  function start(e: PointerEvent<SVGGElement>, handle: Handle | GeometryHandle) {
    if (e.button !== 0 || drag.current || busy) return
    const base = {pointer: e.pointerId, edits, geometry}
    if (typeof handle === 'string') {
      const point = pointerPosition(e, false)
      if (!point) return
      drag.current = {...base, kind:'layout', handle, offset: point[handle === 'left' || handle === 'right' ? 0 : 1] - coordinates[handle],
        anchor: handle === 'firstLine' ? yN : y1}
    } else {
      const point = pointerPosition(e, true)!
      const target = (handle.kind === 'corner' ? quad : midpoints!)[handle.index]
      drag.current = {...base, kind:'geometry', handle, offset: subtract(point, target)}
    }
    e.preventDefault()
    e.currentTarget.ownerSVGElement!.setPointerCapture(e.pointerId)
  }
  function move(e: PointerEvent<SVGSVGElement>, active: Drag): GeometryDraft {
    if (active.kind === 'geometry') {
      const {handle} = active
      const position = subtract(pointerPosition(e, true)!, active.offset)
      const point: Point2D = [clamp(position[0],0,1), clamp(position[1],0,1)]
      const replace = (points: Point2D[]) => points.map((p, i) => i === handle.index ? point : p)
      const nextQuad = handle.kind === 'corner' ? replace(active.geometry.quad) : active.geometry.quad
      let nextMidpoints = active.geometry.midpoints
      if (nextMidpoints && handle.kind === 'corner') {
        // 挪动四角时随对应直弦移动中点，保留用户调出的微弯幅度。
        const oldChords = chordMidpoints(active.geometry.quad)
        const previous = nextMidpoints
        nextMidpoints = chordMidpoints(nextQuad).map(([x,y], i) => [clamp(x + previous[i][0] - oldChords[i][0],0,1),
          clamp(y + previous[i][1] - oldChords[i][1],0,1)])
      } else if (nextMidpoints) nextMidpoints = replace(nextMidpoints)
      const next = {...active.geometry, quad: nextQuad, midpoints: nextMidpoints}
      setGeometry(next)
      const label = handle.kind === 'corner' ? cornerLabels[handle.index] : edgeLabels[handle.index]
      setHud(`${label} · ${(point[0] * 100).toFixed(1)}%, ${(point[1] * 100).toFixed(1)}%`)
      return next
    }
    const point = pointerPosition(e, false)
    if (!point) return geometry
    const {handle, anchor} = active
    const value = round2(point[handle === 'left' || handle === 'right' ? 0 : 1] - active.offset)
    const maxTop = specialTop ? 320 : 240
    switch (handle) {
      case 'top': {
        const next = clamp(value, 12, maxTop)
        setValue(topKey, next); setHud(`上边距 ${next} pt`); break
      }
      case 'bottom': {
        const next = clamp(round2(pageH - value), 12, 180)
        setValue('margin_bottom_pt', next); setHud(`下边距 ${next} pt`); break
      }
      case 'left': {
        const next = clamp(value, 12, 120)
        setValue('margin_left_pt', next); setHud(`左边距 ${next} pt`); break
      }
      case 'right': {
        const next = clamp(round2(pageW - value), 12, 120)
        setValue('margin_right_pt', next); setHud(`右边距 ${next} pt`); break
      }
      default: {
        const firstY = handle === 'firstLine' ? value : anchor
        const lastY = handle === 'lastLine' ? value : anchor
        const nextLeading = clamp(round2((lastY - firstY) / (count - 1)), 14, 50)
        const nextTop = clamp(round2(firstY - textSize * .85 - (headerFirst ? nextLeading : headerSpace)), 12, maxTop)
        setEdits(current => ({...current, ...(paired && !specialTop ? {first_page_margin_top_pt:firstTop} : {}),
          leading_pt: nextLeading, [topKey]: nextTop}))
        setHud(`上边距 ${nextTop} pt · 行距 ${nextLeading} pt`)
      }
    }
    return geometry
  }
  // 取消指针捕获时撤回本次拖动，结束时保存最终事件的几何坐标。
  function finish(e: PointerEvent<SVGSVGElement>, cancelled = false) {
    const active = drag.current
    if (!active || e.pointerId !== active.pointer) return
    drag.current = null
    setHud('')
    if (cancelled) {
      setEdits(active.edits)
      if (active.kind === 'geometry') setGeometry(active.geometry)
    } else {
      const next = move(e, active)
      setHud('')
      saveGeometry(next)
    }
  }

  const lineHandles = [['firstLine',y1,'第 1 行基线'], ['lastLine',yN,`第 ${count} 行基线`]] as const
  const inkOffset = snap ? baselineOffset : 0
  const samples = ['1. 正态总体抽样分布…', '由抽样分布得，标准误为 2θ / √n。', '代入样本均值，得统计量。', '因此可求总体参数的置信区间。']
  const headerSize = Math.min(15.5, textSize * .96)
  const headerY = headerFirst ? y1 - leading - baselineOffset : top + 4 + headerSize * .85
  const showLayout = !crop && !restoreForScene && (!scene || !geometryError)
  const showGeometry = crop || (scene && !restoreForScene)
  return <section className="paper-calibration">
    <header className="paper-section-title"><h3><Ruler/>{crop ? '四角裁剪标定' : '版式标定'}</h3>
      {slots > 1 && <label>预览槽位<select value={index} onChange={e => setSlotIndex(Number(e.target.value))}>
        {Array.from({length: slots}, (_, i) => <option key={i} value={i}>{paired ? (i ? '续页' : '首页') : `第 ${i + 1} 张`}</option>)}
      </select></label>}</header>
    {restoreForScene && <div className="paper-actions"><small>请恢复当前槽位的原图，再标定保留环境的纸面。</small>
      <button className="outlined" onClick={restore}>恢复原图</button></div>}
    {showGeometry && <div className="paper-cal-tools">
      <div className="paper-actions"><button className="outlined" disabled={!asset} onClick={detect}>自动识别纸张四角</button>
        {scene && <><label><input type="checkbox" checked={!!midpoints} onChange={e => editGeometry({...geometry, midpoints:e.target.checked ? chordMidpoints(quad) : null})}/>纸面微弯中点控制（4 边中点手柄）</label>
          <button disabled={!midpoints} onClick={()=>editGeometry({...geometry, midpoints:chordMidpoints(quad)})}>重置曲边</button></>}
        {crop && !scan && <label><input type="checkbox" checked={flattenLighting} onChange={e=>setGeometry({...geometry, flattenLighting:e.target.checked})}/>轻度去暗角匀光</label>}</div>
      {geometryError && <small className="field-warn" role="status">{geometryError}</small>}
    </div>}
    {crop && scan && <div className="paper-scan-controls">
      <label className="paper-scan-slider"><span>漂白强度</span>
        <input type="range" min={0} max={1} step={.05} value={bleachStrength} aria-valuetext={`${Math.round(bleachStrength * 100)}%`}
          onChange={e=>setGeometry({...geometry, bleachStrength:Number(e.target.value)})}/>
        <span aria-hidden="true">{Math.round(bleachStrength * 100)}%</span>
      </label>
      <label><input type="checkbox" checked={straightenLines} onChange={e=>setGeometry({...geometry, straightenLines:e.target.checked})}/>自动等距拉平横线</label>
      <label><input type="checkbox" checked={redrawLines} onChange={e=>setGeometry({...geometry, redrawLines:e.target.checked})}/>纯净重绘横线（印刷级超清）</label>
      <label><input type="checkbox" checked={autoApplyLayout} onChange={e=>setGeometry({...geometry, autoApplyLayout:e.target.checked})}/>自动同步横线版式</label>
    </div>}
    {isCropMode(mode) && <div className="paper-actions">
      {crop && <button className="primary" disabled={!ready || !!geometryError} onClick={rectify}>{scan ? '生成电子扫描版' : '应用拉直切边'}</button>}
      {crop && hasMaster && <button onClick={()=>setGeometry(savedGeometry)}>取消重调</button>}
      {!crop && <button className="outlined" onClick={()=>setGeometry({...geometry, recropping:true})}>{scan ? '重调扫描参数 / 四角' : '重调四角'}</button>}
      {raw && <button className="outlined" onClick={restore}>恢复原图</button>}
    </div>}
    {backendMode !== 'scene_warp' && <div className="paper-actions">
      <button className="outlined" onClick={()=>exportBlank('pdf')}><Download aria-hidden="true"/>导出空白 PDF（打印）</button>
      <button className="outlined" onClick={()=>exportBlank('png')}><Download aria-hidden="true"/>导出空白 PNG</button>
    </div>}
    {!crop && !restoreForScene && <>
      <div className="paper-cal-tools paper-cal-toggles">
        <label><input type="checkbox" checked={enabled} onChange={e => setEnabled(e.target.checked)}/>启用「两点拉齐横线」标定</label>
        <label><input type="checkbox" checked={overlay} onChange={e => setOverlay(e.target.checked)}/>叠字预览（模拟手写落位）</label>
      </div>
      {enabled && <div className="paper-fields"><NumberField label="标定基准行数" value={count} min={2} max={30} step={1} onChange={setCount}/></div>}
    </>}
    <div className="cal-stage"><div className="cal-sheet" style={{aspectRatio: `${canvasW} / ${canvasH}`, width: `min(100%, 490px, ${490 * canvasW / canvasH}px)`}}>
      <img key={previewUrl} src={previewUrl} alt={`${paper.name}标定底图`} onLoad={()=>{setLoadedUrl(previewUrl); setFailedUrl('')}}
        onError={()=>setFailedUrl(previewUrl)}/>
      {ready && <svg viewBox={`0 0 ${canvasW} ${canvasH}`} preserveAspectRatio="none" aria-label={crop ? '纸张四角裁剪' : '纸面安全区与正文基线'}
        onPointerMove={e=>{const active = drag.current; if (active?.pointer === e.pointerId) move(e, active)}}
        onPointerUp={e=>finish(e)} onPointerCancel={e=>finish(e,true)} onLostPointerCapture={e=>finish(e,true)}>
        <defs><clipPath id={clipId}><path d={safeOutline}/></clipPath></defs>
        {showGeometry && <><path className="cal-shade" fillRule="evenodd" d={`${frame} ${outline}`}/>
          <path className={`cal-outline${geometryError ? ' invalid' : ''}`} d={outline}/></>}
        {showLayout && safeArea && <>
          <path className="cal-shade" fillRule="evenodd" d={`${scene ? outline : frame} ${safeOutline}`}/>
          {enabled && <g className="cal-guides">{Array.from({length: lineCount}, (_, i) => <path key={i}
            d={segmentPath(project,left,y1+i*leading,rightX,y1+i*leading)}/>)}
            {headerFirst && <path d={segmentPath(project,left,y1-leading,rightX,y1-leading)}/>}</g>}
          {overlay && <g clipPath={`url(#${clipId})`} className="cal-ink">
            {headerPlacement !== 'hide' && (headerPlacement === 'above' || first) && <InkSample text="姓名：张同学　学号：20260001"
              x={Math.max(left, (left + rightX - headerSize * 15) / 2)} y={headerY} size={headerSize} project={project}/>}
            {samples.slice(0, lineCount).map((text,i)=><InkSample key={text} text={text} x={left+2}
              y={y1 + i * leading - inkOffset} size={textSize} project={project}/>)}
          </g>}
          {edges.map(([key,x0,y0,x1,yEnd], i) => {
            const point = project((x0+x1)/2, (y0+yEnd)/2)
            const path = safePath[i]
            return <g key={key} className={'cal-edge ' + (x0===x1 ? 'horizontal-drag' : 'vertical-drag')} onPointerDown={e=>start(e,key)}>
              <title>{{top:'上边距',bottom:'下边距',left:'左边距',right:'右边距'}[key]}</title>
              <path className="cal-hit" d={path}/><path className="cal-boundary" d={path}/>
              <circle cx={point[0]} cy={point[1]} r="4"/></g>
          })}
          {enabled && lineHandles.filter(([,y])=>y <= pageH).map(([key,y,label]) => {
            const path = segmentPath(project,left,y,rightX,y)
            const point = project(rightX - Math.min(12, (rightX-left)/2),y)
            const badge = project(left,y)
            return <g key={key} className={`cal-baseline vertical-drag ${key}`} onPointerDown={e=>start(e,key)}>
              <title>{label}</title><path className="cal-hit" d={path}/><path className="cal-rule" d={path}/>
              <g transform={`translate(${badge.join(' ')})`}><rect y="-17" width="88" height="16" rx="3"/><text x="5" y="-5">{label}</text></g>
              <circle cx={point[0]} cy={point[1]} r="5"/>
            </g>
          })}
        </>}
        {showGeometry && quad.map((point,i)=><g key={i} className={`cal-point${geometryError ? ' invalid' : ''}`}
          transform={`translate(${toCanvas(...point).join(' ')})`} onPointerDown={e=>start(e,{kind:'corner',index:i})}>
          <title>{cornerLabels[i]}</title><circle className="cal-point-hit" r="15"/><circle className="cal-point-mark" r="6"/>
          <text x={i === 1 || i === 2 ? -11 : 11} y={i > 1 ? -10 : 15} textAnchor={i === 1 || i === 2 ? 'end' : 'start'}>{cornerLabels[i].slice(-2)}</text>
        </g>)}
        {showGeometry && scene && midpoints?.map((point,i)=><g key={i} className={`cal-point midpoint${geometryError ? ' invalid' : ''}`}
          transform={`translate(${toCanvas(...point).join(' ')})`} onPointerDown={e=>start(e,{kind:'midpoint',index:i})}>
          <title>{edgeLabels[i]}</title><circle className="cal-point-hit" r="14"/><path className="cal-point-mark" d="M0 -6L6 0L0 6L-6 0Z"/>
        </g>)}
      </svg>}
      {hud && <output className="cal-hud">{hud}</output>}
      {failedUrl === previewUrl && <span className="cal-hud" role="alert">底图预览加载失败</span>}
    </div></div>
    {!crop && !restoreForScene && <>
      {!safeArea && <small className="field-warn">边距超出可用纸面，请缩小边距。</small>}
      {enabled && yN > bottomY && <small className="field-warn">第 {count} 行基线超出安全区，可减小基准行数。</small>}
      <h3>推荐版式（pt）</h3><div className="paper-cal-tools">
        <label><input type="checkbox" checked={snap} onChange={e=>setValue('snap_to_lines',e.target.checked)}/>推荐启用横线基线网格吸附</label>
        <div className="paper-fields">
          <NumberField label="基线落脚微调 (pt)" value={baselineOffset} min={-12} max={12} step={.5} onChange={v=>setValue('baseline_offset_pt',v)}/>
          <label>身份栏位置<select value={headerPlacement} onChange={e=>setValue('header_placement',e.target.value as HeaderPlacement)}>
            {Object.entries(headerPlacementLabels).map(([key,label])=><option key={key} value={key}>{label}</option>)}
          </select></label>
        </div>
      </div><div className="paper-fields paper-metrics">
        <NumberField label="常规上边距" value={normalTop} min={12} max={240} onChange={v=>setValue('margin_top_pt',v)}/>
        {paired && <NumberField label="首页上边距" value={firstTop} min={12} max={320} onChange={v=>setValue('first_page_margin_top_pt',v)}/>}
        <NumberField label="下边距" value={bottom} min={12} max={180} onChange={v=>setValue('margin_bottom_pt',v)}/>
        <NumberField label="左边距" value={left} min={12} max={120} onChange={v=>setValue('margin_left_pt',v)}/>
        <NumberField label="右边距" value={right} min={12} max={120} onChange={v=>setValue('margin_right_pt',v)}/>
        <NumberField label="行距" value={leading} min={14} max={50} onChange={v=>setValue('leading_pt',v)}/>
        <NumberField label="正文字号" value={textSize} min={10} max={26} onChange={v=>setValue('text_size_pt',v)}/>
      </div><div className="paper-actions paper-submit">
        <button className="outlined" disabled={!safeArea || (scene && !!geometryError)} onClick={()=>save(false)}>仅保存纸张配置</button>
        <button className="primary" disabled={!safeArea || (scene && !!geometryError)} onClick={()=>save(true)}>保存并套用到当前作业</button>
      </div>
    </>}
  </section>
}

function PaperEditor({paper, layout, busy, run, onChanged, onApply}: Pick<Props,'layout'|'onChanged'|'onApply'> & {paper: CustomPaperProfile; busy: boolean; run: Run}) {
  const [name, setName] = useState(paper.name)
  const [slotIndex, setSlotIndex] = useState(0)
  const backendMode = paper.geometry_mode ?? 'flat'
  const [uiMode, setUiMode] = useState<PaperGeometryMode>(backendMode)
  useEffect(() => { setUiMode(backendMode) }, [backendMode])
  const assets = activePaperAssets(paper)
  const hasAnyRaw = hasRawSources(paper)
  function update(settings: PaperUpdate, apply = false) {
    run(async () => {
      const {paper: saved} = await api.updatePaper(paper.paper_id, settings)
      onChanged(saved)
      if (settings.name) setName(saved.name)
      if (apply) onApply(saved)
    }, '纸张配置已保存。')
  }
  function selectMode(mode: PaperGeometryMode) {
    if (uiMode === mode) return
    if (isCropMode(mode)) {
      const pending = assets.findIndex(asset => !hasCropMaster(asset, mode, backendMode, hasAnyRaw))
      if (pending >= 0) {
        const current = Math.min(slotIndex, assets.length - 1)
        if (hasCropMaster(assets[current], mode, backendMode, hasAnyRaw)) setSlotIndex(pending)
        setUiMode(mode)
        return
      }
    }
    if (backendMode === mode) setUiMode(mode)
    else run(async () => {
      const {paper: saved} = await api.updatePaper(paper.paper_id, {geometry_mode: mode})
      onChanged(saved)
      setUiMode(saved.geometry_mode ?? 'flat')
    }, '纸张配置已保存。')
  }
  return <div className="paper-editor"><section className="paper-settings">
    <h3>纸张配置</h3>
    <div className="segmented paper-geometry-modes" role="group" aria-label="纸张几何模式" aria-describedby="paper-mode-hint">
      {(Object.entries(paperGeometryLabels) as [PaperGeometryMode, string][]).map(([mode,label]) => <button key={mode} type="button"
        aria-pressed={uiMode === mode} onClick={()=>selectMode(mode)}>{label}</button>)}
    </div>
    <small className="paper-mode-hint" id="paper-mode-hint">{geometryModeHints[uiMode]}</small>
    <div className="paper-rename"><label>纸张名称<input maxLength={120} value={name} onChange={e=>setName(e.target.value)}/></label>
      <button className="outlined" disabled={!name.trim() || name.trim()===paper.name} onClick={()=>update({name:name.trim()})}>保存名称</button></div>
    <div className="paper-fields"><label>页面映射<select value={paper.page_mode} onChange={e=>update({page_mode:e.target.value as PaperPageMode})}>
      {Object.entries(pageModes).map(([key,label])=><option key={key} value={key}>{label}</option>)}</select></label>
      <label>幅面策略<select value={paper.size_mode} onChange={e=>update({size_mode:e.target.value as PaperSizeMode})}>
        {Object.entries(paperSizeModes).map(([key,label])=><option key={key} value={key}>{label}</option>)}</select></label>
      {paper.page_mode==='pool' && <label>轮换顺序<select value={paper.pool_order} onChange={e=>update({pool_order:e.target.value as PaperPoolOrder})}>
        <option value="sequential">顺序循环</option><option value="random_no_repeat">随机且相邻不重复</option></select></label>}</div>
    <div className="paper-actions">{paper.page_mode==='pool'
      ? <FileButton label="重新上传轮换池图片" multiple onFiles={pool_files=>update({pool_files})}/>
      : <><FileButton label={paper.page_mode==='uniform' ? '替换底图' : '替换首页'} onFiles={([first_file])=>update({first_file})}/>
        {paper.page_mode==='first_and_continuation' && <FileButton label="替换续页" onFiles={([continuation_file])=>update({continuation_file})}/>}</>}</div>
    <label><input type="checkbox" checked={paper.add_paper_texture} onChange={e=>update({add_paper_texture:e.target.checked})}/>叠加纸纤维微纹理（适合纯白 PDF）</label>
    <label><input type="checkbox" checked={paper.match_lighting_field} onChange={e=>update({match_lighting_field:e.target.checked})}/>实拍明暗场联动（笔迹随底图光影变化）</label>
  </section><Calibration {...{paper, mode: uiMode, hasAnyRaw, slotIndex, setSlotIndex, layout, busy, run, onChanged, onApply}}/></div>
}

export function PaperManagerDialog({papers, currentPaperId, refreshPapers, onClose, onDeleted, onChanged, onApply, layout}: Props) {
  const [selected, select] = useState(currentPaperId)
  const [confirmId, confirm] = useState('')
  const [busy, setBusy] = useState(false)
  const running = useRef(false)
  const [feedback, report] = useState<{text: string; isError: boolean}>({text: '', isError: false})
  const paper = papers.find(row=>row.paper_id===selected) ?? papers[0]
  const backendMode = paper?.geometry_mode ?? 'flat'
  const cropped = isCropMode(backendMode)
  const hasAnyRaw = !!paper && hasRawSources(paper)
  const unfinished = cropped && activePaperAssets(paper).some(asset => !hasCropMaster(asset, backendMode, backendMode, hasAnyRaw))
  useEffect(()=>{
    let active = true
    void refreshPapers().catch(e=>{if (active) report({text: messageOf(e), isError: true})})
    return ()=>{active=false}
  },[refreshPapers])
  async function run(work: () => Promise<void | string>, status = '') {
    if (running.current) return
    running.current = true
    setBusy(true); report({text: '', isError: false})
    try {report({text: (await work()) ?? status, isError: false})} catch (e) {report({text: messageOf(e), isError: true})} finally {running.current = false; setBusy(false)}
  }
  function choose(id: string) {select(id); confirm(''); report({text: '', isError: false})}
  function create(work: () => Promise<{paper: CustomPaperProfile}>) {
    void run(async()=>{const {paper} = await work(); onChanged(paper); choose(paper.paper_id)}, '纸张已加入我的纸张。')
  }
  return <Dialog title="自定义纸张与版式标定" wide onClose={()=>{if (!busy) onClose()}}>
    <div className="dialog-scroll paper-manager-scroll"><fieldset disabled={busy} aria-busy={busy} className="paper-manager">
      <aside className="paper-library"><h3><Layers3/>我的纸张</h3>
        <div className="paper-library-actions"><FileButton label="新建纸张" icon={<FilePlus2/>} multiple onFiles={files=>create(()=>api.createPaper({name:files[0].name.replace(/\.[^.]+$/, '').slice(0,120) || '新纸张', files}))}/>
          <FileButton label="导入 .inkpaper.zip" icon={<FileUp/>} accept=".zip,.inkpaper.zip" onFiles={([file])=>create(()=>api.importPaperPackage(file))}/></div>
        <small>可选择 1 至 32 个 PDF 或图片文件。</small>
        <div className="paper-list">{papers.map(row=>{
          const {width_pt:w,height_pt:h} = row.resolved_page_size_pt
          return <button key={row.paper_id} aria-pressed={row===paper} onClick={()=>choose(row.paper_id)}><strong>{row.name}</strong>
            <span className="paper-mode-badge">{paperModeLabel(row)}</span><small>{paperSizeTag(w,h)} · {Math.round(w)} × {Math.round(h)} pt</small></button>
        })}</div>
        {paper && <div className="paper-actions"><button className="outlined" disabled={unfinished} onClick={()=>void run(async()=>{
          const {blob,filename}=await api.exportPaperPackage(paper.paper_id); await saveBlob(blob,filename)
        },'')}><Download/>导出分享包</button><button onClick={()=>confirm(paper.paper_id)}><Trash2/>删除</button></div>}
        {cropped && <small>实拍拉直与电子扫描版分享包仅打包裁切处理后的纸底，不包含未裁切的桌面原图{unfinished && '。请先处理全部槽位。'}</small>}
        {paper && confirmId===paper.paper_id && <div className="paper-confirm"><p>确认删除「{paper.name}」？</p>
          <button onClick={()=>confirm('')}>取消</button><button className="outlined" onClick={()=>void run(async()=>{
            await api.deletePaper(paper.paper_id); onDeleted(paper.paper_id); confirm('')
          },paper.paper_id===currentPaperId ? '纸张已删除，当前作业已回退为默认横线纸。' : '纸张已删除。')}>确认删除</button></div>}
      </aside>
      {paper ? <PaperEditor key={paper.paper_id} {...{paper,layout,busy,run,onChanged,onApply}}/>
        : <div className="paper-empty"><Layers3/><h3>尚无自定义纸张</h3><p>选择底图新建纸张，或导入已有纸张分享包后开始标定。</p></div>}
    </fieldset></div><footer className="dialog-actions"><span className={`paper-status${!busy && feedback.isError ? ' is-error' : ''}`} role={!busy && feedback.isError ? 'alert' : 'status'}>{busy ? '正在处理…' : <>{feedback.isError && feedback.text && <AlertCircle size={15}/>}{feedback.text}</>}</span>
      <button disabled={busy} onClick={onClose}>关闭</button></footer>
  </Dialog>
}
