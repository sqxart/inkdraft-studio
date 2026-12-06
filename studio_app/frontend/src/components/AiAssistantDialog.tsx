import { useEffect, useState } from 'react'
import { Check, ClipboardCopy, KeyRound, LoaderCircle, ShieldCheck, Sparkles, Trash2, Wand2 } from 'lucide-react'
import { api, messageOf } from '../api/client'
import { Dialog } from './Dialog'
import type { ByokConfigState, ByokProvider, PromptTaskKind, StudioMode } from '../types/studio'

interface Props {
  mode: StudioMode
  sourceText: string
  overflowSummary?: string
  onApplyText: (nextText: string) => void
  announce: (msg: string) => void
  onClose: () => void
}

async function copyTextSafe(text: string) {
  try {
    await navigator.clipboard.writeText(text)
    return
  } catch {
    const field = document.createElement('textarea')
    field.className = 'sr'
    field.value = text
    document.body.append(field)
    try {
      field.select()
      if (!document.execCommand('copy')) throw new Error('复制失败，请手动选中下方 Prompt 文本复制')
    } finally {
      field.remove()
    }
  }
}

export function AiAssistantDialog({ mode, sourceText, overflowSummary, onApplyText, announce, onClose }: Props) {
  const [tab, setTab] = useState<'clipboard' | 'byok'>('clipboard')
  const [taskKind, setTaskKind] = useState<PromptTaskKind>(overflowSummary ? 'condense_overflow' : 'formula_normalize')
  const [promptMd, setPromptMd] = useState('')
  const [copied, setCopied] = useState(false)
  const [replyText, setReplyText] = useState('')
  const [autoPlain, setAutoPlain] = useState(true)
  const [busy, setBusy] = useState('')
  const [feedback, setFeedback] = useState('')

  const [byok, setByok] = useState<ByokConfigState>({
    enabled: false,
    provider: 'openai_compatible',
    base_url: 'https://api.openai.com/v1',
    model: 'gpt-4o-mini',
    timeout_s: 60,
    has_api_key: false,
  })
  const [apiKeyInput, setApiKeyInput] = useState('')

  useEffect(() => {
    api.getByokConfig().then(setByok).catch(e => setFeedback(messageOf(e)))
  }, [])

  async function generateAndCopy() {
    if (!sourceText.trim()) {
      setFeedback(mode === 'freeform' ? '当前自由作业正文为空，请先输入内容' : '请先选中并填写一个模板区域')
      return
    }
    setBusy('正在构造 PromptEnvelope...')
    setFeedback('')
    try {
      const res = await api.buildPromptEnvelope(taskKind, sourceText, overflowSummary)
      setPromptMd(res.prompt_markdown)
      await copyTextSafe(res.prompt_markdown)
      setCopied(true)
      setFeedback('已生成 PromptEnvelope v1.0 并复制到剪贴板，请粘贴至网页 AI')
      announce('已复制 PromptEnvelope')
      window.setTimeout(() => setCopied(false), 2200)
    } catch (e) {
      setFeedback(messageOf(e))
    } finally {
      setBusy('')
    }
  }

  async function parseAndApplyReply() {
    if (!replyText.trim()) {
      setFeedback('请先粘贴网页 AI 返回的内容')
      return
    }
    setBusy('正在解析并规范化 AI 回复...')
    setFeedback('')
    try {
      const parsed = await api.parseAiReply(replyText, autoPlain)
      onApplyText(parsed.markdown)
      const detail = parsed.changes.length ? parsed.changes.join(' · ') : '已写入规范内容'
      setFeedback(`已应用：${detail}`)
      announce('AI 回复已解析并写回正文')
      onClose()
    } catch (e) {
      setFeedback(messageOf(e))
    } finally {
      setBusy('')
    }
  }

  function changeProvider(provider: ByokProvider) {
    const nextUrl =
      provider === 'gemini'
        ? 'https://generativelanguage.googleapis.com/v1beta'
        : 'https://api.openai.com/v1'
    const nextModel = provider === 'gemini' ? 'gemini-2.5-flash' : 'gpt-4o-mini'
    setByok(prev => ({
      ...prev,
      provider,
      base_url:
        prev.base_url.includes('googleapis.com') || prev.base_url.includes('api.openai.com')
          ? nextUrl
          : prev.base_url,
      model: prev.model === 'gpt-4o-mini' || prev.model === 'gemini-2.5-flash' ? nextModel : prev.model,
    }))
  }

  async function saveByok() {
    setBusy('正在加密保存设置...')
    setFeedback('')
    try {
      const saved = await api.saveByokConfig({
        enabled: byok.enabled,
        provider: byok.provider,
        base_url: byok.base_url,
        model: byok.model,
        timeout_s: byok.timeout_s,
        api_key: apiKeyInput.trim() || undefined,
      })
      setByok(saved)
      setApiKeyInput('')
      setFeedback('配置已保存（API Key 仅存于系统安全密钥环，不会写入工程或配置文件）')
      announce('BYOK 设置已保存')
    } catch (e) {
      setFeedback(messageOf(e))
    } finally {
      setBusy('')
    }
  }

  async function clearKey() {
    setBusy('正在清除密钥...')
    setFeedback('')
    try {
      await api.deleteByokKey(byok.provider)
      const refreshed = await api.getByokConfig()
      setByok(refreshed)
      setApiKeyInput('')
      setFeedback('已从系统密钥环删除当前通道 API Key')
    } catch (e) {
      setFeedback(messageOf(e))
    } finally {
      setBusy('')
    }
  }

  async function runByokNow() {
    if (!sourceText.trim()) {
      setFeedback('待处理正文为空')
      return
    }
    setBusy('正在调用 BYOK 模型处理...')
    setFeedback('')
    try {
      const res = await api.runByok(taskKind, sourceText, overflowSummary, undefined, autoPlain)
      onApplyText(res.parsed.markdown)
      announce('BYOK 处理完成并已应用')
      onClose()
    } catch (e) {
      setFeedback(messageOf(e))
    } finally {
      setBusy('')
    }
  }

  return (
    <Dialog title="双轨 AI 助手（零成本复制 / 可选 BYOK）" onClose={onClose} wide>
      <div className="segmented dialog-tabs" role="tablist" aria-label="AI 工作流">
        <button role="tab" aria-selected={tab === 'clipboard'} onClick={() => setTab('clipboard')}>
          <ClipboardCopy size={14} /> 复制 PromptEnvelope（推荐）
        </button>
        <button role="tab" aria-selected={tab === 'byok'} onClick={() => setTab('byok')}>
          <KeyRound size={14} /> 可选 BYOK 外挂
        </button>
      </div>

      <div className="dialog-scroll ai-dialog-body">
        <div className="field-row">
          <label>
            任务类型
            <select value={taskKind} onChange={e => setTaskKind(e.target.value as PromptTaskKind)}>
              <option value="formula_normalize">公式与 Markdown 规范化（formula_normalize）</option>
              <option value="condense_overflow">超页内容精简（condense_overflow）</option>
            </select>
          </label>
          {overflowSummary && <small className="field-hint">已自动附带当前溢出诊断：{overflowSummary}</small>}
        </div>

        {tab === 'clipboard' ? (
          <>
            <div className="ai-step-card">
              <div className="ai-step-head">
                <strong>第一步：复制标准化上下文信封给免费网页 AI</strong>
                <button className="primary" onClick={() => void generateAndCopy()} disabled={!!busy}>
                  {copied ? <Check size={14} /> : <ClipboardCopy size={14} />}
                  <span>{copied ? '已复制 Prompt' : '生成并复制 PromptEnvelope'}</span>
                </button>
              </div>
              {promptMd && (
                <textarea
                  className="ai-preview-box"
                  readOnly
                  value={promptMd}
                  aria-label="PromptEnvelope Markdown 预览"
                  rows={6}
                />
              )}
            </div>

            <div className="ai-step-card">
              <div className="ai-step-head">
                <strong>第二步：贴回网页 AI 回复，一键自动解析写回</strong>
                <label className="inline-check">
                  <input type="checkbox" checked={autoPlain} onChange={e => setAutoPlain(e.target.checked)} />
                  <span>转写纯文本分数/根号</span>
                </label>
              </div>
              <textarea
                className="ai-reply-box"
                value={replyText}
                onChange={e => setReplyText(e.target.value)}
                placeholder="将 ChatGPT / DeepSeek / Claude / Kimi / Gemini 网页版返回内容直接粘贴到这里..."
                rows={7}
              />
              <div className="dialog-inline-actions">
                <button className="primary" onClick={() => void parseAndApplyReply()} disabled={!!busy || !replyText.trim()}>
                  <Wand2 size={14} />
                  <span>解析回复并应用到{mode === 'freeform' ? '自由正文' : '当前填写区'}</span>
                </button>
              </div>
            </div>
          </>
        ) : (
          <div className="ai-step-card">
            <div className="byok-security-note">
              <ShieldCheck size={16} />
              <span>API Key 仅使用系统安全密钥环（Keyring）加密保存，绝不写入 `.inkdraft.json`、PromptEnvelope 或日志。</span>
            </div>

            <label className="inline-check">
              <input
                type="checkbox"
                checked={byok.enabled}
                onChange={e => setByok(prev => ({ ...prev, enabled: e.target.checked }))}
              />
              <span>启用可选 BYOK 直连调用</span>
            </label>

            <div className="byok-grid">
              <label>
                接口协议
                <select value={byok.provider} onChange={e => changeProvider(e.target.value as ByokProvider)}>
                  <option value="openai_compatible">OpenAI 兼容接口</option>
                  <option value="gemini">Google Gemini REST</option>
                </select>
              </label>
              <label>
                模型 ID
                <input
                  type="text"
                  value={byok.model}
                  onChange={e => setByok(prev => ({ ...prev, model: e.target.value }))}
                  placeholder="如 gpt-4o-mini / gemini-2.5-flash"
                />
              </label>
            </div>

            <label>
              Base URL（仅允许 HTTPS 或本机回环地址）
              <input
                type="url"
                value={byok.base_url}
                onChange={e => setByok(prev => ({ ...prev, base_url: e.target.value }))}
              />
            </label>

            <label>
              API Key（{byok.has_api_key ? '当前通道已保存密钥，留空则保持不变' : '尚未设置密钥'}）
              <input
                type="password"
                autoComplete="off"
                value={apiKeyInput}
                onChange={e => setApiKeyInput(e.target.value)}
                placeholder={byok.has_api_key ? '••••••••（留空保持现有密钥环凭据）' : '输入 API Key，保存后立即清空输入框'}
              />
            </label>

            <div className="dialog-inline-actions">
              <button className="outlined" onClick={() => void saveByok()} disabled={!!busy}>
                保存配置到密钥环
              </button>
              {byok.has_api_key && (
                <button className="outlined danger-text" onClick={() => void clearKey()} disabled={!!busy}>
                  <Trash2 size={14} /> 清除密钥
                </button>
              )}
              <button
                className="primary"
                onClick={() => void runByokNow()}
                disabled={!!busy || !byok.enabled || !byok.has_api_key}
              >
                <Sparkles size={14} /> 执行 BYOK 并应用
              </button>
            </div>
          </div>
        )}

        {(busy || feedback) && (
          <p className="feedback" role="status">
            {busy && <LoaderCircle size={14} className="spin" />}
            <span>{busy || feedback}</span>
          </p>
        )}
      </div>

      <footer className="dialog-actions">
        <button onClick={onClose}>关闭</button>
      </footer>
    </Dialog>
  )
}
