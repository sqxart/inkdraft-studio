import { useCallback, useEffect, useState } from 'react'
import { Check, Download, Plus, RefreshCw, Table, TrendingUp, TriangleAlert } from 'lucide-react'
import { api, messageOf, saveBlob } from '../api/client'
import { Dialog } from './Dialog'
import type { HandChartPreviewJson, Options } from '../types/studio'

interface Props {
  inkColor: Options['ink_color']
  seed: number
  bodyFontId: string
  mathFontId: string
  onInsertMarkdown: (block: string) => void
  onClose: () => void
}

const CHART_PRESETS = [
  {
    name: '单摆 T²-L 线性拟合',
    title: '单摆周期平方与摆长关系图',
    xLabel: '摆长 L / m',
    yLabel: 'T² / s²',
    fit: 'linear' as const,
    grid: 'millimeter' as const,
    csv: [
      'L (m), T^2 (s^2), err',
      '0.40, 1.62, 0.04',
      '0.50, 2.01, 0.04',
      '0.60, 2.43, 0.05',
      '0.70, 2.81, 0.04',
      '0.80, 3.22, 0.05',
    ].join('\n'),
  },
  {
    name: '抛物线二次拟合',
    title: '自由落体位移与时间关系',
    xLabel: '时间 t / s',
    yLabel: '位移 h / m',
    fit: 'poly2' as const,
    grid: 'millimeter' as const,
    csv: [
      't (s), h (m)',
      '0.10, 0.05',
      '0.20, 0.19',
      '0.30, 0.44',
      '0.40, 0.79',
      '0.50, 1.22',
      '0.60, 1.77',
    ].join('\n'),
  },
]

const TABLE_PRESET = {
  title: '表 1  单摆周期测量数据记录表',
  style: 'grid' as const,
  csv: [
    '次数 i, 摆长 L/m, 20T / s, 周期 T/s, T² / s²',
    '1, 0.400, 25.42, 1.271, 1.615',
    '2, 0.500, 28.36, 1.418, 2.011',
    '3, 0.600, 31.18, 1.559, 2.430',
    '4, 0.700, 33.54, 1.677, 2.812',
    '5, 0.800, 35.88, 1.794, 3.218',
  ].join('\n'),
}

export function HandChartDialog(p: Props) {
  const [kind, setKind] = useState<'chart' | 'table'>('chart')
  const [title, setTitle] = useState(CHART_PRESETS[0].title)
  const [xLabel, setXLabel] = useState(CHART_PRESETS[0].xLabel)
  const [yLabel, setYLabel] = useState(CHART_PRESETS[0].yLabel)
  const [fit, setFit] = useState<'none' | 'linear' | 'poly2'>(CHART_PRESETS[0].fit)
  const [grid, setGrid] = useState<'millimeter' | 'major' | 'none'>(CHART_PRESETS[0].grid)
  const [showEq, setShowEq] = useState(true)
  const [chartCsv, setChartCsv] = useState(CHART_PRESETS[0].csv)

  const [tableTitle, setTableTitle] = useState(TABLE_PRESET.title)
  const [tableStyle, setTableStyle] = useState<'grid' | 'three_line'>(TABLE_PRESET.style)
  const [tableCsv, setTableCsv] = useState(TABLE_PRESET.csv)

  const [inkColor, setInkColor] = useState<Options['ink_color']>(p.inkColor)
  const [seed, setSeed] = useState(p.seed)
  const [preview, setPreview] = useState<HandChartPreviewJson | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [status, setStatus] = useState('')

  const buildPayload = useCallback(() => {
    if (kind === 'chart') {
      const header = [
        title.trim() ? `title: ${title.trim()}` : '',
        xLabel.trim() ? `x_label: ${xLabel.trim()}` : '',
        yLabel.trim() ? `y_label: ${yLabel.trim()}` : '',
        `fit: ${fit}`,
        `grid: ${grid}`,
        `show_equation: ${showEq ? 'true' : 'false'}`,
        `ink_color: ${inkColor}`,
        `seed: ${seed}`,
        '---',
        chartCsv.trim(),
      ].filter(Boolean).join('\n')
      return {
        kind: 'chart' as const,
        source: header,
        ink_color: inkColor,
        body_font_id: p.bodyFontId || undefined,
        math_font_id: p.mathFontId || undefined,
        dpi: 300,
        seed,
      }
    }
    const header = [
      tableTitle.trim() ? `title: ${tableTitle.trim()}` : '',
      `style: ${tableStyle}`,
      `ink_color: ${inkColor}`,
      `seed: ${seed}`,
      '---',
      tableCsv.trim(),
    ].filter(Boolean).join('\n')
    return {
      kind: 'table' as const,
      source: header,
      ink_color: inkColor,
      body_font_id: p.bodyFontId || undefined,
      math_font_id: p.mathFontId || undefined,
      dpi: 300,
      seed,
    }
  }, [kind, title, xLabel, yLabel, fit, grid, showEq, chartCsv, tableTitle, tableStyle, tableCsv, inkColor, seed, p.bodyFontId, p.mathFontId])

  const refreshPreview = useCallback(async () => {
    setBusy(true)
    setError('')
    setStatus('')
    try {
      const res = await api.previewHandChartJson(buildPayload())
      setPreview(res)
    } catch (e) {
      setError(messageOf(e))
    } finally {
      setBusy(false)
    }
  }, [buildPayload])

  useEffect(() => {
    void refreshPreview()
  }, [kind, fit, grid, showEq, tableStyle, inkColor])

  async function downloadPng() {
    setBusy(true)
    setError('')
    try {
      const blob = await api.downloadHandChartPng(buildPayload())
      const saved = await saveBlob(blob, kind === 'chart' ? 'inkdraft-handchart-300dpi.png' : 'inkdraft-handtable-300dpi.png')
      if (saved === 'saved') setStatus('已导出 300 DPI 高清透明 PNG。')
    } catch (e) {
      setError(messageOf(e))
    } finally {
      setBusy(false)
    }
  }

  function insertToEditor() {
    if (!preview?.markdown_block) return
    p.onInsertMarkdown('\n' + preview.markdown_block + '\n')
    p.onClose()
  }

  return (
    <Dialog title="手绘坐标图与实验记录表生成器" onClose={p.onClose} wide>
      <div className="dialog-tabs" role="tablist" aria-label="图表类型">
        <button type="button" role="tab" aria-selected={kind === 'chart'} onClick={() => setKind('chart')}>
          <TrendingUp size={15}/><span>仿手绘坐标曲线图 (`handchart`)</span>
        </button>
        <button type="button" role="tab" aria-selected={kind === 'table'} onClick={() => setKind('table')}>
          <Table size={15}/><span>手写实验数据记录表 (`handtable`)</span>
        </button>
      </div>

      <div className="dialog-scroll">
        <div className="handchart-grid">
          <div className="handchart-form">
            {kind === 'chart' ? (
              <>
                <div className="handchart-presets">
                  <span>示例：</span>
                  {CHART_PRESETS.map(item => (
                    <button
                      key={item.name}
                      type="button"
                      className="outlined"
                      onClick={() => {
                        setTitle(item.title)
                        setXLabel(item.xLabel)
                        setYLabel(item.yLabel)
                        setFit(item.fit)
                        setGrid(item.grid)
                        setChartCsv(item.csv)
                      }}
                    >
                      {item.name}
                    </button>
                  ))}
                </div>
                <label>图表标题
                  <input value={title} onChange={e => setTitle(e.target.value)} placeholder="例如：单摆 T²-L 关系图"/>
                </label>
                <div className="field-grid">
                  <label>横轴标签 (X)<input value={xLabel} onChange={e => setXLabel(e.target.value)}/></label>
                  <label>纵轴标签 (Y)<input value={yLabel} onChange={e => setYLabel(e.target.value)}/></label>
                </div>
                <div className="field-grid">
                  <label>曲线拟合
                    <select value={fit} onChange={e => setFit(e.target.value as 'none' | 'linear' | 'poly2')}>
                      <option value="linear">线性拟合 (y = kx + b)</option>
                      <option value="poly2">二次多项式拟合</option>
                      <option value="none">不拟合（手绘折线/散点）</option>
                    </select>
                  </label>
                  <label>坐标纸底纹
                    <select value={grid} onChange={e => setGrid(e.target.value as 'millimeter' | 'major' | 'none')}>
                      <option value="millimeter">工程毫米坐标纸</option>
                      <option value="major">主刻度淡虚线网格</option>
                      <option value="none">无底纹（纯透明）</option>
                    </select>
                  </label>
                </div>
                <label className="inline-check">
                  <input type="checkbox" checked={showEq} onChange={e => setShowEq(e.target.checked)}/>
                  <span>在图中手写标注拟合方程与 R²</span>
                </label>
                <label>实验数据（CSV，第 1 列为 X，第 2 列为 Y，可选第 3 列误差 err 或多组 Y）
                  <textarea rows={6} value={chartCsv} onChange={e => setChartCsv(e.target.value)} spellCheck={false}/>
                </label>
              </>
            ) : (
              <>
                <label>表格标题
                  <input value={tableTitle} onChange={e => setTableTitle(e.target.value)} placeholder="例如：表 1  单摆周期测量记录表"/>
                </label>
                <label>手绘边框样式
                  <select value={tableStyle} onChange={e => setTableStyle(e.target.value as 'grid' | 'three_line')}>
                    <option value="grid">完整手绘实验方格表</option>
                    <option value="three_line">手绘三线表</option>
                  </select>
                </label>
                <label>表头与数据（逗号、制表符或 Markdown 竖线分隔，首行为表头）
                  <textarea rows={7} value={tableCsv} onChange={e => setTableCsv(e.target.value)} spellCheck={false}/>
                </label>
              </>
            )}

            <div className="field-grid">
              <label>手绘墨色
                <select value={inkColor} onChange={e => setInkColor(e.target.value as Options['ink_color'])}>
                  <option value="ink-black">经典黑</option>
                  <option value="ink-blue-black">钢笔蓝黑</option>
                  <option value="ink-navy">深海蓝</option>
                </select>
              </label>
              <label>抖动随机种子
                <input type="number" value={seed} onChange={e => setSeed(Number(e.target.value) || 0)}/>
              </label>
            </div>
            <button type="button" className="outlined" disabled={busy} onClick={() => void refreshPreview()}>
              <RefreshCw size={14} className={busy ? 'spin' : ''}/><span>{busy ? '正在绘制 300 DPI 预览…' : '刷新手绘预览'}</span>
            </button>
          </div>

          <div className="handchart-preview-pane">
            <div className="handchart-stage">
              {preview ? (
                <img
                  src={`data:image/png;base64,${preview.image_base64}`}
                  alt={kind === 'chart' ? '仿手绘坐标图预览' : '手写实验记录表预览'}
                />
              ) : (
                <span className="muted">正在生成手绘预览…</span>
              )}
            </div>
            {preview && (
              <div className="handchart-meta">
                <small>输出规格：{preview.width_px} × {preview.height_px} px · {preview.dpi} DPI · 透明底 RGBA PNG（排版宽度 {preview.width_pt.toFixed(0)} pt）</small>
                {preview.fits.length > 0 && (
                  <div className="handchart-fits">
                    {preview.fits.map((f, idx) => (
                      <small key={idx}><strong>拟合结果：</strong>{f.equation}</small>
                    ))}
                  </div>
                )}
              </div>
            )}
            {error && <div className="paper-status is-error" role="alert"><TriangleAlert size={15}/><span>{error}</span></div>}
            {status && <div className="feedback" role="status"><Check size={15}/><span>{status}</span></div>}
          </div>
        </div>
      </div>

      <footer className="dialog-actions">
        <button type="button" onClick={p.onClose}>关闭</button>
        <button type="button" className="outlined" disabled={busy} onClick={() => void downloadPng()}>
          <Download size={15}/><span>下载 300 DPI PNG</span>
        </button>
        <button type="button" className="primary" disabled={busy || !preview} onClick={insertToEditor}>
          <Plus size={15}/><span>插入作业代码块</span>
        </button>
      </footer>
    </Dialog>
  )
}
