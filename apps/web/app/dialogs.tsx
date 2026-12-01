'use client'
import { useEffect, useState } from 'react'
import { Icon, FileDrop } from './prototype'
import { api, Asset, Task, UploadedFile, errorText, sizeLabel, translationPages } from './api'
import { CheckIssues } from './checks'
export function ReferenceModal({ task, onClose, onStart }: { task: Task; onClose: () => void; onStart: (referenceId: string) => Promise<void> }) {
  const [file, setFile] = useState<UploadedFile | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const receive = async (selected: File) => {
    if (!selected.name.toLowerCase().endsWith('.pdf')) { setError('文件格式不支持，请上传 PDF。'); return }
    if (selected.size > 500 * 1024 * 1024) { setError('文件超过 500 MB。'); return }
    setError(''); setBusy(true); setFile(null)
    const body = new FormData(); body.append('file', selected)
    try {
      const asset = await api<Asset>(`/manuals/tasks/${task.id}/reference`, { method: 'POST', body })
      setFile({ ...asset, size: sizeLabel(asset.size_bytes) })
    } catch (error) { setError(errorText(error)) }
    finally { setBusy(false) }
  }
  const start = async () => {
    if (!file || busy) return
    setBusy(true); setError('')
    try { await onStart(file.id) }
    catch (error) { setError(errorText(error)); setBusy(false) }
  }
  return (
    <div className="modal-backdrop" onMouseDown={busy ? undefined : onClose}>
      <div className="modal" role="dialog" aria-modal="true" aria-label="上传人工参考译文" onMouseDown={(event) => event.stopPropagation()}>
        <div className="modal-header">
          <div>
            <h2>上传人工参考译文</h2>
            <p>新参考将生成新的评估版本，历史结果会保留</p>
          </div>
          <button className="icon-button" onClick={onClose} disabled={busy} aria-label="关闭">
            <Icon name="close" />
          </button>
        </div>
        <div className="comparison-context">
          <div>
            <span>当前原文件</span>
            <strong>{task.file}</strong>
          </div>
          <div>
            <span>目标语言</span>
            <strong>{task.language}</strong>
          </div>
          <div>
            <span>机器译文版本</span>
            <strong>{task.id.slice(0, 8)}</strong>
          </div>
        </div>
        <FileDrop file={file} onFile={receive} onRemove={() => setFile(null)} />
        {file && !error && (
          <div className="validation-success">
            <Icon name="check" size={16} />
            PDF 解析完成 · {file.pages} 页 · 目标语言：{task.language}（由任务指定）
          </div>
        )}
        {error && (
          <div className="validation-error">
            <Icon name="alert" size={16} />
            <div>
              <strong>无法开始对比</strong>
              <span>{error}</span>
            </div>
          </div>
        )}
        <div className="modal-tip">
          {translationPages(task) < task.pages ? `本任务仅翻译前 ${translationPages(task)} 页；参考译文会自动按内容对页，但至少需包含 ${translationPages(task)} 页。其余页不参与对比。` : '系统先按内容自动对应页面，再按段落对齐参考译文；差异仅作为待复核候选，人工确认后才计入准确率。'}参考译文仅用于本次任务对比，不进入 RAG 知识库，需为可复制文本的 PDF（扫描件无法对比）。
        </div>
        <div className="modal-footer">
          <button className="secondary-button" onClick={onClose} disabled={busy}>
            取消
          </button>
          <button className="primary-button" disabled={!file || !!error || busy} onClick={start}>
            {busy ? '正在处理…' : '开始对比'}
          </button>
        </div>
      </div>
    </div>
  )
}

export function LayoutAdjustmentModal({
  task,
  onClose,
  onApplied,
}: {
  task: Task
  onClose: () => void
  onApplied: (task: Task) => void
}) {
  const [options, setOptions] = useState({
    font: true,
    lineHeight: true,
    textBox: true,
  })
  const [processing, setProcessing] = useState(false)
  const toggle = (key: keyof typeof options) =>
    setOptions((current) => ({ ...current, [key]: !current[key] }))
  const selectedCount = Object.values(options).filter(Boolean).length

  const [error, setError] = useState('')
  const [issues, setIssues] = useState(task.layout_issues || [])
  useEffect(() => {
    let active = true
    api<Task>(`/manuals/tasks/${task.id}`).then(value => { if (active) setIssues(value.layout_issues || []) })
      .catch(error => { if (active) setError(errorText(error)) })
    return () => { active = false }
  }, [task.id])
  const apply = async () => {
    if (!selectedCount) return
    setProcessing(true)
    setError('')
    try {
      const updated = await api<Task>(`/manuals/tasks/${task.id}/layout`, { method: 'POST', body: JSON.stringify(options) })
      onApplied(updated)
    } catch (error) { setError(errorText(error)); setProcessing(false) }
  }

  return (
    <div className="modal-backdrop" onMouseDown={processing ? undefined : onClose}>
      <div className="modal layout-adjust-modal" role="dialog" aria-modal="true" aria-label="版式调整" onMouseDown={(event) => event.stopPropagation()}>
        <div className="modal-header">
          <div>
            <h2>版式调整</h2>
            <p>仅显示需人工判断的数字问题；版式调整不会修改译文。</p>
          </div>
          <button className="icon-button" onClick={onClose} disabled={processing}>
            <Icon name="close" />
          </button>
        </div>
        <div className="content-lock-banner">
          <div className="lock-symbol">
            <Icon name="lock" size={19} />
          </div>
          <div>
            <strong>译文内容已锁定</strong>
            <span>严禁新增、删除、替换或改写任何翻译文字，仅调整视觉版式。</span>
          </div>
          <span className="locked-badge">不可修改</span>
        </div>
        <div className="layout-issue-summary">
          <strong>待处理异常</strong>
          <span>版式检查记录 {task.layout_issue_count} 项</span>
        </div>
        <CheckIssues issues={issues} />
        <div className="layout-options">
          <div className="layout-options-title">
            <strong>允许使用的版式调整</strong>
            <span>可多选</span>
          </div>
          <button className={options.font ? 'selected' : ''} onClick={() => toggle('font')}>
            <span className="fake-checkbox">{options.font && <Icon name="check" size={13} />}</span>
            <div>
              <strong>适度缩小字号</strong>
              <small>仅在发生溢出的文本框内调整，最小不低于 9 pt</small>
            </div>
          </button>
          <button
            className={options.lineHeight ? 'selected' : ''}
            onClick={() => toggle('lineHeight')}
          >
            <span className="fake-checkbox">
              {options.lineHeight && <Icon name="check" size={13} />}
            </span>
            <div>
              <strong>收紧行距与段落间距</strong>
              <small>保持可读性，优先维持原文件页数</small>
            </div>
          </button>
          <button className={options.textBox ? 'selected' : ''} onClick={() => toggle('textBox')}>
            <span className="fake-checkbox">
              {options.textBox && <Icon name="check" size={13} />}
            </span>
            <div>
              <strong>微调文本框尺寸与位置</strong>
              <small>允许在原页面安全区域内调整，不移动或修改原图</small>
            </div>
          </button>
        </div>
        <div className="layout-guardrails">
          <Icon name="alert" size={15} />
          <p>
            不允许修改译文内容、改变数字和单位、替换术语或擅自增加页面。“超出整行”增页规则尚未确认，本次不会自动增页。
          </p>
        </div>
        {error && <div className="validation-error" role="alert">{error}</div>}
        <div className="modal-footer">
          <button className="secondary-button" onClick={onClose} disabled={processing}>
            取消
          </button>
          <button
            className="primary-button"
            disabled={!selectedCount || processing}
            onClick={apply}
          >
            {processing ? (
              <>
                <span className="button-spinner" />
                正在调整版式…
              </>
            ) : (
              `开始调整（${selectedCount} 项）`
            )}
          </button>
        </div>
      </div>
    </div>
  )
}

