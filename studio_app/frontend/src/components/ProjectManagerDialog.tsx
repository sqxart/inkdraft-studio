import { useEffect, useRef, useState } from 'react'
import { FolderOpen, FileDown, FileUp, LoaderCircle, Save, Trash2 } from 'lucide-react'
import { api, messageOf } from '../api/client'
import { Dialog } from './Dialog'
import { exportProjectToDisk } from '../utils/projectStorage'
import type { InkDraftProjectFile, ProjectSummary } from '../types/studio'

interface Props {
  projectId: string
  projectTitle: string
  setProjectTitle: (v: string) => void
  onSaved: () => void
  buildProject: () => InkDraftProjectFile
  applyLoadedProject: (file: InkDraftProjectFile, warnings?: string[]) => Promise<void>
  announce: (msg: string) => void
  onClose: () => void
}

export function ProjectManagerDialog({
  projectId,
  projectTitle,
  setProjectTitle,
  onSaved,
  buildProject,
  applyLoadedProject,
  announce,
  onClose,
}: Props) {
  const [projects, setProjects] = useState<ProjectSummary[]>([])
  const [busy, setBusy] = useState('')
  const [feedback, setFeedback] = useState('')
  const fileInputRef = useRef<HTMLInputElement>(null)

  async function refreshList() {
    try {
      const res = await api.listProjects()
      setProjects(res.projects)
    } catch (e) {
      setFeedback(messageOf(e))
    }
  }

  useEffect(() => {
    void refreshList()
  }, [])

  async function saveToLocalLibrary() {
    setBusy('正在保存工程到本地数据目录...')
    setFeedback('')
    try {
      const payload = buildProject()
      const res = await api.saveProject(payload)
      onSaved()
      await refreshList()
      setFeedback(`已保存工程「${res.project.title}」（${res.project.project_id}.inkdraft.json）`)
      announce('工程已保存到本地库')
    } catch (e) {
      setFeedback(messageOf(e))
    } finally {
      setBusy('')
    }
  }

  async function exportFile() {
    setBusy('正在校验并导出 .inkdraft.json...')
    setFeedback('')
    try {
      const payload = buildProject()
      const checked = await api.validateProject(payload)
      const saved = await exportProjectToDisk(checked.project)
      if (saved === 'saved') {
        onSaved()
        setFeedback('已导出 .inkdraft.json 工程文件')
        announce('已导出 .inkdraft.json')
      }
    } catch (e) {
      setFeedback(messageOf(e))
    } finally {
      setBusy('')
    }
  }

  async function importJsonText(rawText: string) {
    setBusy('正在校验并载入工程文件...')
    setFeedback('')
    try {
      const parsed = JSON.parse(rawText)
      const res = await api.validateProject(parsed)
      await applyLoadedProject(res.project)
      onClose()
    } catch (e) {
      setFeedback(messageOf(e))
    } finally {
      setBusy('')
    }
  }

  async function openFromDisk() {
    const nativeOpen = window.pywebview?.api?.open_project_file
    if (nativeOpen) {
      setBusy('正在打开工程文件...')
      setFeedback('')
      try {
        const res = await nativeOpen()
        if (res?.opened && typeof res.content === 'string') {
          await importJsonText(res.content)
          return
        }
        if (res?.cancelled === true) return
        throw new Error(res?.error || '桌面工程打开失败，请检查文件后重试。')
      } catch (e) {
        setFeedback(messageOf(e))
      } finally {
        setBusy('')
      }
      return
    }
    fileInputRef.current?.click()
  }

  async function openSaved(id: string) {
    setBusy('正在读取工程...')
    setFeedback('')
    try {
      const res = await api.loadProject(id)
      await applyLoadedProject(res.project, res.warnings)
      onClose()
    } catch (e) {
      setFeedback(messageOf(e))
    } finally {
      setBusy('')
    }
  }

  async function removeSaved(id: string) {
    setBusy('正在删除工程...')
    setFeedback('')
    try {
      await api.deleteProject(id)
      await refreshList()
      setFeedback('已删除本地工程')
    } catch (e) {
      setFeedback(messageOf(e))
    } finally {
      setBusy('')
    }
  }

  return (
    <Dialog title="工程保存与管理（.inkdraft.json v1.0）" onClose={onClose} wide>
      <input
        ref={fileInputRef}
        type="file"
        hidden
        accept=".json,.inkdraft.json,application/json"
        onChange={e => {
          const f = e.target.files?.[0]
          e.target.value = ''
          if (!f) return
          void f.text().then(importJsonText).catch(err => setFeedback(messageOf(err)))
        }}
      />

      <div className="dialog-scroll">
        <div className="project-save-bar">
          <label className="project-title-field">
            当前工程标题（ID: <code>{projectId}</code>）
            <input
              type="text"
              value={projectTitle}
              maxLength={120}
              disabled={!!busy}
              onChange={e => setProjectTitle(e.target.value)}
              placeholder="输入作业工程名称..."
            />
          </label>
          <div className="dialog-inline-actions">
            <button className="primary" onClick={() => void saveToLocalLibrary()} disabled={!!busy}>
              <Save size={14} /> 保存到本地库
            </button>
            <button className="outlined" onClick={() => void exportFile()} disabled={!!busy}>
              <FileDown size={14} /> 导出 .inkdraft.json
            </button>
            <button className="outlined" onClick={() => void openFromDisk()} disabled={!!busy}>
              <FileUp size={14} /> 从文件导入
            </button>
          </div>
        </div>

        <h3 className="project-list-title">本地已保存工程（{projects.length}）</h3>
        {projects.length === 0 ? (
          <p className="muted">暂无保存的工程，点击上方「保存到本地库」即可持久化当前完整排版与字风设置。</p>
        ) : (
          <ul className="project-list">
            {projects.map(item => (
              <li key={item.project_id} className="project-row">
                <div className="project-meta">
                  <strong>{item.title}</strong>
                  <small>
                    {item.mode === 'freeform' ? '自由整页' : `模板模式${item.doc_filename ? ` · ${item.doc_filename}` : ''}`}
                    {' · '}更新于 {item.updated_at.replace('T', ' ').replace('Z', '')}
                  </small>
                </div>
                <div className="project-row-actions">
                  <button className="outlined" onClick={() => void openSaved(item.project_id)} disabled={!!busy}>
                    <FolderOpen size={14} /> 打开
                  </button>
                  <button
                    className="icon-button"
                    title="删除工程"
                    aria-label={`删除 ${item.title}`}
                    onClick={() => void removeSaved(item.project_id)}
                    disabled={!!busy}
                  >
                    <Trash2 size={14} />
                  </button>
                </div>
              </li>
            ))}
          </ul>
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
