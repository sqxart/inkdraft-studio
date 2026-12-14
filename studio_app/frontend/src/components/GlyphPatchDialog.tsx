import { useEffect, useRef, useState } from 'react'
import { Check, FileDown, PenTool, Trash2, TriangleAlert, Upload } from 'lucide-react'
import { api, messageOf, saveBlob } from '../api/client'
import { Dialog } from './Dialog'
import type { GlyphPatchSummary, GlyphPatchTemplateSpec } from '../types/studio'

interface Props {
  patches: GlyphPatchSummary[]
  activePatchId: string | null | undefined
  refreshPatches: () => Promise<GlyphPatchSummary[]>
  onSelectActive: (patchId: string | null) => void
  onClose: () => void
}

const ALIGNMENT_LABELS: Record<string, string> = {
  anchors_direct: '四角靶标精准透视对齐',
  paper_quad_then_anchors: '实拍检边 + 四角靶标精对齐',
  paper_quad_fallback: '纸张检边透视对齐',
  direct_resize: '标准幅面直读',
}

export function GlyphPatchDialog(p: Props) {
  const [selectedId, setSelectedId] = useState<string>(p.activePatchId || p.patches[0]?.patch_id || '')
  const [spec, setSpec] = useState<GlyphPatchTemplateSpec | null>(null)
  const [name, setName] = useState('我的手写笔迹')
  const [bleach, setBleach] = useState(0.72)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [status, setStatus] = useState('')
  const fileRef = useRef<HTMLInputElement>(null)

  useEffect(() => {
    void api.glyphPatchTemplateSpec().then(setSpec).catch(() => {})
  }, [])

  useEffect(() => {
    if (selectedId && p.patches.some(row => row.patch_id === selectedId)) return
    setSelectedId(p.activePatchId || p.patches[0]?.patch_id || '')
  }, [p.patches, p.activePatchId, selectedId])

  const selected = p.patches.find(row => row.patch_id === selectedId) ?? null

  async function downloadTemplate() {
    setBusy(true)
    setError('')
    setStatus('')
    try {
      const blob = await api.downloadGlyphPatchTemplate()
      const saved = await saveBlob(blob, 'inkdraft-glyph-template.pdf')
      if (saved === 'saved') setStatus('已保存 A4 个人笔迹采集纸 PDF，打印填写后即可拍照上传。')
    } catch (e) {
      setError(messageOf(e))
    } finally {
      setBusy(false)
    }
  }

  async function handleFile(file: File) {
    setBusy(true)
    setError('')
    setStatus('')
    try {
      const { patch } = await api.importGlyphPatch(file, name, bleach)
      await p.refreshPatches()
      setSelectedId(patch.patch_id)
      p.onSelectActive(patch.patch_id)
      setStatus(`识别成功并已启用「${patch.name}」：共切分 ${patch.char_count} 类字符（${patch.glyph_count} 个手写变体）${patch.has_signatures ? '及个人签名格' : ''}。`)
    } catch (e) {
      setError(messageOf(e))
    } finally {
      setBusy(false)
    }
  }

  async function handleDelete(patchId: string) {
    setBusy(true)
    setError('')
    setStatus('')
    try {
      await api.deleteGlyphPatch(patchId)
      const next = await p.refreshPatches()
      if (p.activePatchId === patchId) p.onSelectActive(null)
      setSelectedId(next[0]?.patch_id || '')
      setStatus('个人笔迹补丁已删除。')
    } catch (e) {
      setError(messageOf(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog title="个人笔迹补丁采集与管理" onClose={p.onClose} wide>
      <div className="dialog-scroll">
        <div className="glyph-patch-layout">
          <div className="glyph-patch-sidebar">
            <section className="glyph-step-card">
              <h3>1. 打印采集纸（A4）</h3>
              <p className="muted">
                覆盖数字 0–9（每字 3 变体）、{spec?.symbol_chars.length ?? 28} 个高频数理符号（每符 2 变体）及姓名/学号/签名长格。
              </p>
              <button type="button" className="outlined" disabled={busy} onClick={() => void downloadTemplate()}>
                <FileDown size={15}/><span>下载 A4 网格采集纸 PDF</span>
              </button>
            </section>

            <section className="glyph-step-card">
              <h3>2. 拍照上传自动切字入库</h3>
              <label>补丁名称
                <input value={name} maxLength={80} onChange={e => setName(e.target.value)} placeholder="例如：黑色中性笔笔迹"/>
              </label>
              <label className="slider">
                <span>纸底去阴影漂白强度<b>{Math.round(bleach * 100)}%</b></span>
                <input type="range" min={0.4} max={0.95} step={0.01} value={bleach} onChange={e => setBleach(e.target.valueAsNumber)}/>
              </label>
              <button type="button" className="primary" disabled={busy} onClick={() => fileRef.current?.click()}>
                <Upload size={15}/><span>{busy ? '正在定位四角并切字…' : '上传采集纸照片 / 扫描件'}</span>
              </button>
              <input
                ref={fileRef}
                hidden
                type="file"
                accept=".png,.jpg,.jpeg,.webp,.bmp,.pdf,image/*,application/pdf"
                aria-label="选择采集纸拍照或扫描图"
                onChange={e => {
                  const file = e.target.files?.[0]
                  e.target.value = ''
                  if (file) void handleFile(file)
                }}
              />
              <small>建议正上方拍全四角定位黑框；未填写的方格将自动留空回退当前字体。</small>
            </section>

            <section className="glyph-step-card">
              <h3>已保存补丁（{p.patches.length}）</h3>
              {p.patches.length === 0 ? (
                <small>尚未导入个人笔迹补丁。</small>
              ) : (
                <div className="paper-list" role="listbox" aria-label="已保存笔迹补丁列表">
                  {p.patches.map(row => (
                    <button
                      key={row.patch_id}
                      type="button"
                      aria-pressed={selectedId === row.patch_id}
                      onClick={() => setSelectedId(row.patch_id)}
                    >
                      <strong>{row.name}{p.activePatchId === row.patch_id ? ' · 当前启用' : ''}</strong>
                      <small>{row.char_count} 类字符 · {row.glyph_count} 变体</small>
                    </button>
                  ))}
                </div>
              )}
            </section>
          </div>

          <div className="glyph-patch-detail">
            {selected ? (
              <>
                <div className="glyph-detail-head">
                  <div>
                    <h3><PenTool size={15}/>{selected.name}</h3>
                    <small>
                      编号 {selected.patch_id} · {ALIGNMENT_LABELS[selected.alignment_mode] ?? selected.alignment_mode} ·
                      已识别 {selected.char_count} 类字符 / {selected.glyph_count} 个变体
                      {selected.has_signatures ? ` · 含 ${selected.signature_count} 个签名格` : ''}
                    </small>
                  </div>
                  <div className="dialog-inline-actions">
                    {p.activePatchId === selected.patch_id ? (
                      <button type="button" className="outlined" disabled={busy} onClick={() => p.onSelectActive(null)}>
                        停用补丁
                      </button>
                    ) : (
                      <button type="button" className="primary" disabled={busy} onClick={() => p.onSelectActive(selected.patch_id)}>
                        <Check size={14}/><span>设为当前启用</span>
                      </button>
                    )}
                    <button type="button" className="outlined danger-text" disabled={busy} onClick={() => void handleDelete(selected.patch_id)}>
                      <Trash2 size={14}/><span>删除</span>
                    </button>
                  </div>
                </div>

                <div className="glyph-chars-strip" aria-label="已覆盖字符">
                  {selected.chars_list.map(ch => <span key={ch} className="glyph-char-pill">{ch}</span>)}
                </div>

                <div className="glyph-preview-stage">
                  <img
                    src={api.glyphPatchPreviewUrl(selected.patch_id, selected.content_sha256)}
                    alt={`${selected.name} 切字预览`}
                  />
                </div>
              </>
            ) : (
              <div className="paper-empty">
                <PenTool size={28}/>
                <p>用自己的真实数字与数理符号替换字体，显著提升手写质感</p>
                <small>下载左侧 A4 采集纸填写并拍照上传，即可在此预览切字效果并一键启用。</small>
              </div>
            )}

            {error && <div className="paper-status is-error" role="alert"><TriangleAlert size={15}/><span>{error}</span></div>}
            {status && <div className="feedback" role="status"><Check size={15}/><span>{status}</span></div>}
          </div>
        </div>
      </div>

      <footer className="dialog-actions">
        <button type="button" onClick={p.onClose}>完成</button>
      </footer>
    </Dialog>
  )
}
