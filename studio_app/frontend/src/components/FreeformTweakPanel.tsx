import { AlignHorizontalJustifyCenter, Crosshair, Move, RotateCcw, Trash2 } from 'lucide-react'
import { defaultItemTweak, isDefaultTweak, type FreeformAuditItem, type FreeformItemTweak, type FreeformTweaks } from '../types/studio'
import type { DragBehavior } from './FreeformCanvasOverlay'

interface Props {
  items: FreeformAuditItem[]
  allItems: FreeformAuditItem[]
  selectedIds: string[]
  setSelectedIds: (ids: string[]) => void
  tweaks: FreeformTweaks
  setTweaks: (next: FreeformTweaks) => void
  tweakMode: boolean
  setTweakMode: (v: boolean) => void
  dragMode: DragBehavior
  setDragMode: (m: DragBehavior) => void
}

function clamp(v: number, lo: number, hi: number) {
  return Math.max(lo, Math.min(hi, v))
}

function Slider({ label, hint, value, min, max, step, unit, change }: {
  label: string; hint?: string; value: number; min: number; max: number; step: number; unit?: string
  change: (v: number) => void
}) {
  return (
    <label className="slider">
      <span>{label}<b>{value.toFixed(step < 0.1 ? 2 : step < 1 ? 1 : 0)}{unit ?? ''}</b></span>
      {hint && <small>{hint}</small>}
      <input type="range" min={min} max={max} step={step} value={value} onChange={e => change(e.target.valueAsNumber)}/>
    </label>
  )
}

export function FreeformTweakPanel({
  items, allItems, selectedIds, setSelectedIds, tweaks, setTweaks,
  tweakMode, setTweakMode, dragMode, setDragMode,
}: Props) {
  const byId = new Map(allItems.map(it => [it.id, it]))
  const orderedSelected = allItems.filter(it => selectedIds.includes(it.id))
  const activeCount = Object.values(tweaks).filter(t => !isDefaultTweak(t)).length

  function getTweak(id: string): FreeformItemTweak {
    return tweaks[id] ? { ...defaultItemTweak, ...tweaks[id] } : { ...defaultItemTweak }
  }

  function patchIds(ids: string[], updater: (prev: FreeformItemTweak, idx: number) => FreeformItemTweak) {
    const next: FreeformTweaks = { ...tweaks }
    ids.forEach((id, idx) => {
      const updated = updater(getTweak(id), idx)
      if (isDefaultTweak(updated)) delete next[id]
      else next[id] = updated
    })
    setTweaks(next)
  }

  function resetSelected() {
    if (!selectedIds.length) return
    const next: FreeformTweaks = { ...tweaks }
    for (const id of selectedIds) delete next[id]
    setTweaks(next)
  }

  function resetAll() {
    setTweaks({})
  }

  // 多选时的公共展示值（取首项）及局部行距（取第 2~N 项的段前间距偏移均值）
  const firstItem = orderedSelected[0]
  const firstTweak = firstItem ? getTweak(firstItem.id) : defaultItemTweak
  const innerIds = orderedSelected.slice(1).map(it => it.id)
  const innerSpacing = innerIds.length
    ? innerIds.reduce((sum, id) => sum + getTweak(id).gap_before_pt, 0) / innerIds.length
    : 0

  return (
    <div className="style-controls tweak-panel">
      <section className="ins-section">
        <h3><Move size={15}/>画布直操微调</h3>
        <label className="toggle">
          <span>开启画布选框与拖放</span>
          <input type="checkbox" checked={tweakMode} onChange={e => setTweakMode(e.target.checked)}/>
        </label>
        <label>拖动模式</label>
        <div className="segmented">
          <button type="button" aria-pressed={dragMode === 'flow'} onClick={() => setDragMode('flow')}>联动顺移</button>
          <button type="button" aria-pressed={dragMode === 'free'} onClick={() => setDragMode('free')}>自由拖放</button>
        </div>
        <small className="tweak-help">
          {dragMode === 'flow'
            ? '纵向拖动会同步调整与上一行间距，下方内容自动顺移不留空洞。'
            : '自由拖放到纸面任意位置，不挤动周围其他行；支持 Shift 多选、拉框多选和方向键 1pt 精调。'}
        </small>
      </section>

      {orderedSelected.length > 0 ? (
        <section className="ins-section tweak-selected-card">
          <div className="tweak-head">
            <h3><Crosshair size={15}/>{orderedSelected.length === 1 ? firstItem.label : `已选 ${orderedSelected.length} 项`}</h3>
            <button type="button" className="text-button" onClick={() => setSelectedIds([])}>取消选择</button>
          </div>

          {orderedSelected.length >= 2 && (
            <div className="tweak-multi-highlight">
              <Slider
                label="选中行局部行距增量"
                hint="仅拉紧或放宽当前选中的这几行行距（不影响整篇其他行）"
                value={clamp(innerSpacing, -24, 48)}
                min={-24} max={48} step={0.5} unit=" pt"
                change={v => patchIds(innerIds, prev => ({ ...prev, gap_before_pt: clamp(v, -60, 160) }))}
              />
            </div>
          )}

          <Slider
            label={orderedSelected.length > 1 ? '选中区上方间距（带动顺移）' : '段前间距偏移（带动顺移）'}
            hint="负值向上贴近上一行，正值向下留白，后续行自动跟随"
            value={clamp(firstTweak.gap_before_pt, -40, 80)}
            min={-40} max={80} step={0.5} unit=" pt"
            change={v => patchIds([firstItem.id], prev => ({ ...prev, gap_before_pt: clamp(v, -60, 160) }))}
          />
          <Slider
            label="矢量大小缩放"
            hint="按原字矢量重绘，也可直接拖动选框四角缩放"
            value={firstTweak.scale}
            min={0.5} max={2.0} step={0.02} unit="×"
            change={v => patchIds(selectedIds, prev => ({ ...prev, scale: clamp(v, 0.5, 2.0) }))}
          />
          <Slider
            label="水平自由位置 (X)"
            value={clamp(firstTweak.dx_pt, -260, 260)}
            min={-260} max={260} step={1} unit=" pt"
            change={v => patchIds(selectedIds, prev => ({ ...prev, dx_pt: clamp(v, -480, 480) }))}
          />
          <Slider
            label="垂直自由偏移 (Y)"
            hint="仅移动选中项，不带动下方正文"
            value={clamp(firstTweak.dy_pt, -300, 300)}
            min={-300} max={300} step={1} unit=" pt"
            change={v => patchIds(selectedIds, prev => ({ ...prev, dy_pt: clamp(v, -720, 720) }))}
          />
          <Slider
            label="局部字距微调"
            value={firstTweak.letter_spacing_em}
            min={-0.16} max={0.45} step={0.01} unit=" em"
            change={v => patchIds(selectedIds, prev => ({ ...prev, letter_spacing_em: clamp(v, -0.16, 0.45) }))}
          />
          <Slider
            label="局部旋转角度"
            value={firstTweak.rotate_deg}
            min={-15} max={15} step={0.5} unit="°"
            change={v => patchIds(selectedIds, prev => ({ ...prev, rotate_deg: clamp(v, -15, 15) }))}
          />

          <div className="preset-actions">
            <button
              type="button"
              onClick={() => patchIds(selectedIds, prev => ({ ...prev, dx_pt: 0 }))}
              title="将水平偏移归零"
            ><AlignHorizontalJustifyCenter size={14}/>水平归位</button>
            <button type="button" className="outlined" onClick={resetSelected}><RotateCcw size={14}/>重置选中项</button>
          </div>
        </section>
      ) : (
        <section className="ins-section">
          <h3>本页元素快选（{items.length} 项）</h3>
          <small className="tweak-help">点击下方元素或直接在画布点选/框选，即可拖拽移动、拖角缩放和调局部行距。</small>
          <div className="tweak-item-list">
            {items.map(it => (
              <button
                key={it.id}
                type="button"
                className={`tweak-list-btn${it.tweaked ? ' tweaked' : ''}`}
                onClick={() => { setTweakMode(true); setSelectedIds([it.id]) }}
              >
                <span>{it.label}</span>
                {it.tweaked && <small>已调</small>}
              </button>
            ))}
          </div>
        </section>
      )}

      {activeCount > 0 && (
        <section className="ins-section">
          <div className="tweak-head">
            <h3>已微调条目（{activeCount}）</h3>
            <button type="button" className="text-button" onClick={resetAll}><Trash2 size={13}/>清空全部</button>
          </div>
          <div className="tweak-item-list">
            {Object.entries(tweaks)
              .filter(([, tw]) => !isDefaultTweak(tw))
              .map(([id, tw]) => {
                const meta = byId.get(id)
                const desc = [
                  tw.gap_before_pt ? `段前${tw.gap_before_pt > 0 ? '+' : ''}${tw.gap_before_pt}pt` : '',
                  tw.dx_pt || tw.dy_pt ? `偏移(${tw.dx_pt},${tw.dy_pt})` : '',
                  tw.scale !== 1 ? `${Math.round(tw.scale * 100)}%` : '',
                  tw.letter_spacing_em ? `字距${tw.letter_spacing_em > 0 ? '+' : ''}${tw.letter_spacing_em}` : '',
                  tw.rotate_deg ? `旋转${tw.rotate_deg}°` : '',
                ].filter(Boolean).join(' · ')
                return (
                  <button
                    key={id}
                    type="button"
                    className={`tweak-list-btn tweaked${selectedIds.includes(id) ? ' active' : ''}`}
                    onClick={() => { setTweakMode(true); setSelectedIds([id]) }}
                  >
                    <span>{meta ? meta.label : id}</span>
                    <small>{desc}</small>
                  </button>
                )
              })}
          </div>
        </section>
      )}
    </div>
  )
}
