import { useEffect, useRef, useState } from 'react'
import type { FreeformAuditItem, Rect } from '../types/studio'

const PAD = 3.5

export type DragBehavior = 'flow' | 'free'

type Corner = 'nw' | 'ne' | 'sw' | 'se'
type Interaction =
  | { kind: 'marquee'; x0: number; y0: number; x1: number; y1: number; additive: boolean }
  | { kind: 'move'; startX: number; startY: number; dx: number; dy: number; ids: string[] }
  | { kind: 'scale'; corner: Corner; box: Rect; startDist: number; factor: number; ids: string[] }

interface Props {
  pageWidthPt?: number
  pageHeightPt?: number
  items: FreeformAuditItem[]
  selectedIds: string[]
  setSelectedIds: (ids: string[]) => void
  dragMode: DragBehavior
  onCommitMove: (ids: string[], dxPt: number, dyPt: number) => void
  onCommitScale: (ids: string[], factor: number) => void
}

function unionRect(items: FreeformAuditItem[]): Rect | null {
  if (!items.length) return null
  let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity
  for (const it of items) {
    x0 = Math.min(x0, it.rect[0])
    y0 = Math.min(y0, it.rect[1])
    x1 = Math.max(x1, it.rect[2])
    y1 = Math.max(y1, it.rect[3])
  }
  return [x0 - PAD, y0 - PAD, x1 + PAD, y1 + PAD]
}

function intersects(a: Rect, b: Rect): boolean {
  return a[0] <= b[2] && a[2] >= b[0] && a[1] <= b[3] && a[3] >= b[1]
}

export function FreeformCanvasOverlay({
  items, selectedIds, setSelectedIds, dragMode, onCommitMove, onCommitScale, pageWidthPt = 595.2756, pageHeightPt = 841.8898,
}: Props) {
  const svgRef = useRef<SVGSVGElement>(null)
  const [hoveredId, setHoveredId] = useState<string | null>(null)
  const [act, setAct] = useState<Interaction | null>(null)

  const selectedSet = new Set(selectedIds)
  const selectedItems = items.filter(it => selectedSet.has(it.id))
  const groupBox = unionRect(selectedItems)

  // 按当前预览的实际幅面换算指针坐标。
  function toPagePt(clientX: number, clientY: number): [number, number] {
    const svg = svgRef.current
    if (!svg) return [0, 0]
    const rect = svg.getBoundingClientRect()
    if (!rect.width || !rect.height) return [0, 0]
    return [((clientX - rect.left) / rect.width) * pageWidthPt, ((clientY - rect.top) / rect.height) * pageHeightPt]
  }

  // 键盘方向键精调（1pt / Shift+方向键 5pt，Esc 取消选中）
  useEffect(() => {
    if (!selectedIds.length) return
    function onKey(e: KeyboardEvent) {
      const target = e.target as HTMLElement | null
      if (target && (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA' || target.tagName === 'SELECT')) return
      if (e.key === 'Escape') { setSelectedIds([]); return }
      const step = e.shiftKey ? 5 : 1
      if (e.key === 'ArrowLeft') { e.preventDefault(); onCommitMove(selectedIds, -step, 0) }
      else if (e.key === 'ArrowRight') { e.preventDefault(); onCommitMove(selectedIds, step, 0) }
      else if (e.key === 'ArrowUp') { e.preventDefault(); onCommitMove(selectedIds, 0, -step) }
      else if (e.key === 'ArrowDown') { e.preventDefault(); onCommitMove(selectedIds, 0, step) }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [selectedIds, setSelectedIds, onCommitMove])

  function startMarquee(e: React.PointerEvent<SVGSVGElement>) {
    if (e.button !== 0 || e.target !== svgRef.current) return
    e.preventDefault()
    svgRef.current?.setPointerCapture(e.pointerId)
    const [x, y] = toPagePt(e.clientX, e.clientY)
    setAct({ kind: 'marquee', x0: x, y0: y, x1: x, y1: y, additive: e.shiftKey })
  }

  function startItemDrag(e: React.PointerEvent, item: FreeformAuditItem) {
    if (e.button !== 0) return
    e.stopPropagation()
    e.preventDefault()
    svgRef.current?.setPointerCapture(e.pointerId)
    const [x, y] = toPagePt(e.clientX, e.clientY)
    let nextIds: string[]
    if (e.shiftKey) {
      nextIds = selectedSet.has(item.id)
        ? selectedIds.filter(id => id !== item.id)
        : [...selectedIds, item.id]
      setSelectedIds(nextIds)
      return
    }
    nextIds = selectedSet.has(item.id) ? selectedIds : [item.id]
    if (!selectedSet.has(item.id)) setSelectedIds(nextIds)
    setAct({ kind: 'move', startX: x, startY: y, dx: 0, dy: 0, ids: nextIds })
  }

  function startScale(e: React.PointerEvent, corner: Corner) {
    if (e.button !== 0 || !groupBox || !selectedIds.length) return
    e.stopPropagation()
    e.preventDefault()
    svgRef.current?.setPointerCapture(e.pointerId)
    const [x, y] = toPagePt(e.clientX, e.clientY)
    const cx = (groupBox[0] + groupBox[2]) * 0.5
    const cy = (groupBox[1] + groupBox[3]) * 0.5
    const dist = Math.max(12, Math.hypot(x - cx, y - cy))
    setAct({ kind: 'scale', corner, box: groupBox, startDist: dist, factor: 1, ids: selectedIds })
  }

  function onPointerMove(e: React.PointerEvent<SVGSVGElement>) {
    if (!act) return
    const [x, y] = toPagePt(e.clientX, e.clientY)
    if (act.kind === 'marquee') {
      setAct({ ...act, x1: x, y1: y })
    } else if (act.kind === 'move') {
      setAct({ ...act, dx: x - act.startX, dy: y - act.startY })
    } else if (act.kind === 'scale') {
      const cx = (act.box[0] + act.box[2]) * 0.5
      const cy = (act.box[1] + act.box[3]) * 0.5
      const dist = Math.max(8, Math.hypot(x - cx, y - cy))
      const factor = Math.max(0.55, Math.min(1.85, dist / act.startDist))
      setAct({ ...act, factor })
    }
  }

  function finishPointer(e: React.PointerEvent<SVGSVGElement>) {
    if (!act) return
    if (svgRef.current?.hasPointerCapture(e.pointerId)) {
      svgRef.current.releasePointerCapture(e.pointerId)
    }
    if (act.kind === 'marquee') {
      const box: Rect = [
        Math.min(act.x0, act.x1), Math.min(act.y0, act.y1),
        Math.max(act.x0, act.x1), Math.max(act.y0, act.y1),
      ]
      if (box[2] - box[0] < 4 && box[3] - box[1] < 4) {
        if (!act.additive) setSelectedIds([])
      } else {
        const hit = items.filter(it => intersects(it.rect, box)).map(it => it.id)
        setSelectedIds(act.additive ? Array.from(new Set([...selectedIds, ...hit])) : hit)
      }
    } else if (act.kind === 'move') {
      if (Math.abs(act.dx) >= 0.8 || Math.abs(act.dy) >= 0.8) {
        onCommitMove(act.ids, Math.round(act.dx * 2) / 2, Math.round(act.dy * 2) / 2)
      }
    } else if (act.kind === 'scale') {
      if (Math.abs(act.factor - 1) >= 0.02) {
        onCommitScale(act.ids, Math.round(act.factor * 100) / 100)
      }
    }
    setAct(null)
  }

  // 计算实时预览变换后的选框坐标
  function previewBox(r: Rect): Rect {
    if (act?.kind === 'move') {
      return [r[0] + act.dx, r[1] + act.dy, r[2] + act.dx, r[3] + act.dy]
    }
    if (act?.kind === 'scale') {
      const cx = (act.box[0] + act.box[2]) * 0.5
      const cy = (act.box[1] + act.box[3]) * 0.5
      const f = act.factor
      return [cx + (r[0] - cx) * f, cy + (r[1] - cy) * f, cx + (r[2] - cx) * f, cy + (r[3] - cy) * f]
    }
    return r
  }

  const activeGroupBox = groupBox ? previewBox(groupBox) : null
  const hoveredItem = hoveredId ? items.find(it => it.id === hoveredId) : null

  return (
    <svg
      ref={svgRef}
      className="freeform-tweak-overlay"
      viewBox={`0 0 ${pageWidthPt} ${pageHeightPt}`}
      preserveAspectRatio="none"
      aria-label="画布直操微调层"
      onPointerDown={startMarquee}
      onPointerMove={onPointerMove}
      onPointerUp={finishPointer}
      onPointerCancel={finishPointer}
    >
      {/* 所有可点击元素热区 */}
      {items.map(it => {
        const sel = selectedSet.has(it.id)
        const hover = hoveredId === it.id
        const raw: Rect = [it.rect[0] - PAD, it.rect[1] - PAD, it.rect[2] + PAD, it.rect[3] + PAD]
        const r = sel ? previewBox(raw) : raw
        return (
          <g key={it.id} className="tweak-hit-group">
            <rect
              data-tweak-id={it.id}
              x={r[0]} y={r[1]}
              width={Math.max(8, r[2] - r[0])}
              height={Math.max(8, r[3] - r[1])}
              rx={3}
              className={`tweak-box${sel ? ' selected' : ''}${hover ? ' hover' : ''}${it.tweaked ? ' tweaked' : ''}${it.kind === 'display' ? ' formula' : ''}`}
              onPointerEnter={() => setHoveredId(it.id)}
              onPointerLeave={() => setHoveredId(prev => prev === it.id ? null : prev)}
              onPointerDown={e => startItemDrag(e, it)}
            />
            {it.tweaked && !sel && (
              <circle cx={r[2] - 2} cy={r[1] + 2} r={3.2} className="tweak-dot"/>
            )}
          </g>
        )
      })}

      {/* 悬停标签 */}
      {!act && hoveredItem && !selectedSet.has(hoveredItem.id) && (
        <g pointerEvents="none">
          <rect
            x={Math.min(pageWidthPt - 150, Math.max(6, hoveredItem.rect[0] - PAD))}
            y={Math.max(4, hoveredItem.rect[1] - 21)}
            width={Math.min(180, hoveredItem.label.length * 9 + 16)}
            height={16}
            rx={3}
            className="tweak-tip-bg"
          />
          <text
            x={Math.min(pageWidthPt - 144, Math.max(12, hoveredItem.rect[0] - PAD + 6))}
            y={Math.max(15, hoveredItem.rect[1] - 10)}
            className="tweak-tip-text"
          >{hoveredItem.label}</text>
        </g>
      )}

      {/* 选中外接框 + 四角矢量缩放手柄 */}
      {activeGroupBox && (
        <g className="tweak-selection-group">
          <rect
            x={activeGroupBox[0]} y={activeGroupBox[1]}
            width={Math.max(10, activeGroupBox[2] - activeGroupBox[0])}
            height={Math.max(10, activeGroupBox[3] - activeGroupBox[1])}
            rx={3}
            className="tweak-group-frame"
            pointerEvents="none"
          />
          {([
            ['nw', activeGroupBox[0], activeGroupBox[1], 'nwse-resize'],
            ['ne', activeGroupBox[2], activeGroupBox[1], 'nesw-resize'],
            ['sw', activeGroupBox[0], activeGroupBox[3], 'nesw-resize'],
            ['se', activeGroupBox[2], activeGroupBox[3], 'nwse-resize'],
          ] as [Corner, number, number, string][]).map(([corner, cx, cy, cursor]) => (
            <rect
              key={corner}
              data-scale-handle={corner}
              x={cx - 4.5} y={cy - 4.5}
              width={9} height={9} rx={2}
              style={{ cursor }}
              className="tweak-handle"
              onPointerDown={e => startScale(e, corner)}
            />
          ))}
        </g>
      )}

      {/* 拖动/缩放实时读数浮标 */}
      {act && (act.kind === 'move' || act.kind === 'scale') && activeGroupBox && (
        <g pointerEvents="none">
          <rect
            x={Math.min(pageWidthPt - 190, Math.max(8, activeGroupBox[0]))}
            y={Math.max(6, activeGroupBox[1] - 24)}
            width={182} height={19} rx={4}
            className="tweak-hud-bg"
          />
          <text
            x={Math.min(pageWidthPt - 182, Math.max(16, activeGroupBox[0] + 8))}
            y={Math.max(19, activeGroupBox[1] - 11)}
            className="tweak-hud-text"
          >
            {act.kind === 'move'
              ? `ΔX ${act.dx >= 0 ? '+' : ''}${act.dx.toFixed(1)} · ΔY ${act.dy >= 0 ? '+' : ''}${act.dy.toFixed(1)} pt (${dragMode === 'flow' ? '联动顺移' : '自由'})`
              : `矢量缩放 ${(act.factor * 100).toFixed(0)}%`}
          </text>
        </g>
      )}

      {/* 拉框多选虚线框 */}
      {act?.kind === 'marquee' && (
        <rect
          x={Math.min(act.x0, act.x1)} y={Math.min(act.y0, act.y1)}
          width={Math.abs(act.x1 - act.x0)} height={Math.abs(act.y1 - act.y0)}
          className="tweak-marquee"
          pointerEvents="none"
        />
      )}
    </svg>
  )
}
