import { useLayoutEffect, useRef, useState, type PointerEvent as ReactPointer } from 'react'
import type { Page, Rect, Region, Tool } from '../types/studio'

export const handles = ['nw','n','ne','e','se','s','sw','w'] as const
type Operation = 'new' | 'move' | typeof handles[number]
type Point = [number, number]
const clamp = (v: number, min: number, max: number) => Math.max(min, Math.min(v, max))
const round = (v: number) => Math.round(v * 100) / 100
interface Drag {
  pointer: number; operation: Operation; id?: string; start: Point; original: Rect; rect: Rect
}
interface Params {
  page: Page; tool: Tool; regions: Region[]; enabled: boolean
  select: (id: string | null) => void; create: (rect: Rect) => void; move: (id: string, rect: Rect) => void
}
export function useCanvasInteraction(p: Params) {
  const surface = useRef<HTMLDivElement>(null)
  const pending = useRef<Drag | null>(null)
  const [draft, setDraft] = useState<Drag | null>(null)
  useLayoutEffect(()=>{
    if(!p.enabled){pending.current=null;setDraft(null)}
  },[p.enabled])
  function point(e: ReactPointer): Point {
    const box = surface.current!.getBoundingClientRect()
    return [clamp((e.clientX-box.left) * p.page.width_pt / box.width, 0, p.page.width_pt),
      clamp((e.clientY-box.top) * p.page.height_pt / box.height, 0, p.page.height_pt)]
  }
  function onPointerDown(e: ReactPointer<HTMLDivElement>) {
    if (!p.enabled || e.button !== 0 || !e.isPrimary || pending.current) return
    const target = e.target as HTMLElement
    const id = target.closest<HTMLElement>('[data-region]')?.dataset.region
    const r = p.regions.find(row => row.id === id)
    const start = point(e)
    let operation: Operation = 'new'
    if (p.tool === 'select') {
      p.select(r?.id ?? null)
      if (!r) return
      operation = target.dataset.handle as Operation || 'move'
    }
    const rect: Rect = operation !== 'new' && r ? r.rect : [...start, ...start]
    pending.current = {pointer:e.pointerId, operation, id:operation === 'new' ? undefined : id, start, original:rect, rect}
    setDraft(pending.current)
    surface.current!.setPointerCapture(e.pointerId)
    e.preventDefault()
  }
  function update(e: ReactPointer) {
    const d = pending.current
    if (!d || d.pointer !== e.pointerId) return null
    const [x,y] = point(e), [sx,sy] = d.start, [l,t,r,b] = d.original
    const w = p.page.width_pt, h = p.page.height_pt
    let rect: Rect
    if (d.operation === 'new') rect = [Math.min(x,sx),Math.min(y,sy),Math.max(x,sx),Math.max(y,sy)]
    else if (d.operation === 'move') {
      const dx = clamp(x-sx,-l,w-r), dy = clamp(y-sy,-t,h-b)
      rect = [l+dx,t+dy,r+dx,b+dy]
    } else {
      const op = d.operation
      rect = [op.includes('w') ? clamp(l+x-sx,0,r-Math.min(1,r-l)) : l,
        op.includes('n') ? clamp(t+y-sy,0,b-Math.min(1,b-t)) : t,
        op.includes('e') ? clamp(r+x-sx,l+Math.min(1,r-l),w) : r,
        op.includes('s') ? clamp(b+y-sy,t+Math.min(1,b-t),h) : b]
    }
    rect = rect.map((v,i) => clamp(round(v),0,i%2 ? h : w)) as Rect
    return {...d, rect}
  }
  function cancel() { pending.current = null; setDraft(null) }
  function finish(e: ReactPointer) {
    const d = update(e)
    if (!d) return
    cancel()
    if (d.operation === 'new') {
      if (d.rect[2]-d.rect[0] >= 2 && d.rect[3]-d.rect[1] >= 2) p.create(d.rect)
    } else if (d.id && d.rect.some((v,i) => Math.abs(v - d.original[i]) > 0.01)) p.move(d.id, d.rect)
  }
  return {surface, draft, events:{onPointerDown, onPointerMove:(e: ReactPointer) => { if (pending.current) setDraft(update(e)) },
    onPointerUp:finish, onPointerCancel:cancel, onLostPointerCapture:cancel}}
}
