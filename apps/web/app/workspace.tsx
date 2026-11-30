'use client'
import { useEffect, useMemo, useRef, useState } from 'react'
import { Icon, FileDrop, languages } from './prototype'
import { TaskIdentifier } from './task-id'
import { api, Asset, UploadedFile, Task, taskLabel, uploadPDF, errorText, sizeLabel, dateLabel, pageScopeLabel, translationPages } from './api'
const formatSize = sizeLabel
const sourceLabels: Record<string, string> = { zh: '中文', en: '英语', ja: '日语', de: '德语', fr: '法语', es: '西班牙语', pt: '葡萄牙语', ru: '俄语', ko: '韩语', ar: '阿拉伯语' }

type KbItem = { id: string; name: string; product: string; version: string; language: string; pages: number; updated: string; original: string; status: string }
type RagSourceMetadata = { product: string; model_year: string; version: string; market: string; language: string; document_date: string; warnings: string[] }
type RagSourceItem = { path: string; name: string; size_bytes: number; modified_ns: string; sha256: string; metadata: RagSourceMetadata; duplicate_of: string; scan_error: string }
type RagSourceScan = { items: RagSourceItem[]; total: number; scanned: number; failed: number; duplicates: number }
type RagSourceBatch = { id: string; status: string; total: number; completed: number; attempt: number; created_at: number; stage: string; error: string; counts: { pending: number; indexing?: number; indexed?: number; duplicate: number; scan_failed?: number; failed: number } }
type RagTiming = {
  read_file_ms?: number
  parse_ms?: number
  total_ms?: number
  source_blocks?: number
  embedded_source_blocks?: number
  generated_chunks?: number
  indexable_chunks?: number
  embedded_chunks?: number
  inserted?: number
  status?: string
  failed_at?: string
  duration_ms?: Record<string, number>
  call_count?: Record<string, number>
  resources?: { rss_mb?: number; cpu_percent?: number }
}
type RagSourceBatchFile = { path: string; name: string; size_bytes: number; status: string; stage?: string; progress?: { stage: string; completed: number; total: number | null }; error: string; duplicate_of: string; chunk_count?: number; metadata: RagSourceMetadata; timing?: RagTiming }
function kbItem(asset: Asset): KbItem { return { ...asset, original: asset.original_id, updated: dateLabel(asset.created_at), status: '可用于评估' } }
function durationLabel(value?: number) { return value == null ? '' : `${(value / 1000).toFixed(value >= 10000 ? 1 : 2)} 秒` }
function RagTimingView({ timing }: { timing?: RagTiming }) {
  if (!timing) return null
  const duration = timing.duration_ms || {}
  const rows = [
    ['读取文件', timing.read_file_ms],
    ['解析文档', timing.parse_ms],
    ['源块预编码', duration.source_embedding],
    ['结构切块', duration.chunking],
    ['检索块嵌入', duration.chunk_embedding],
    ['Milvus 写入', duration.milvus_write],
    ['文件总计', timing.total_ms],
  ] as const
  const active = rows.filter(([, value]) => value != null && value > 0)
  if (!active.length && timing.source_blocks == null && timing.generated_chunks == null) return null
  return (
    <small className="rag-file-timing">
      {active.map(([label, value]) => `${label} ${durationLabel(value ?? 0)}`).join(' · ')}
      {timing.source_blocks != null ? ` · 源块 ${timing.source_blocks}` : ''}
      {timing.generated_chunks != null ? ` / 生成块 ${timing.generated_chunks}` : ''}
      {timing.inserted != null ? ` · 写入 ${timing.inserted}` : ''}
      {timing.resources?.rss_mb != null ? ` · RSS ${timing.resources.rss_mb.toFixed(1)}MB` : ''}
      {timing.status === 'failed' ? ` · 失败于 ${timing.failed_at || '未知阶段'}` : ''}
    </small>
  )
}
function StatusBadge({ task }: { task: Task }) {
  if (task.state === 'processing') {
    return (
      <div className="progress-wrap">
        <div>
          <span className="status-dot blue" />
          正在翻译 <b>{task.progress}%</b>
        </div>
        <div className="progress-track">
          <span style={{ width: `${task.progress}%` }} />
        </div>
        <small className="page-progress">已处理 {task.completed_pages ?? 0} / {translationPages(task)} 页</small>
      </div>
    )
  }
  const labels = {
    completed: ['green', '已完成'],
    queued: ['gray', '排队中'],
    failed: ['red', '失败'],
    pausing: ['gray', '暂停中'],
    paused: ['gray', '已暂停'],
  } as const
  return (
    <div><span className="plain-status">
      <span className={`status-dot ${labels[task.state][0]}`} />
      {labels[task.state][1]}
    </span>{(task.state === 'paused' || task.state === 'pausing') && <small className="page-progress">已处理 {task.completed_pages ?? 0} / {translationPages(task)} 页</small>}</div>
  )
}

function LayoutStatus({ value, onAdjust, count = 0 }: { value: Task['layout']; onAdjust?: () => void; count?: number }) {
  if (value === 'passed')
    return (
      <span className="layout-state pass">
        <Icon name="check" size={14} />
        检查通过
      </span>
    )
  if (value === 'warning')
    return (
      <div className="layout-warning-cell">
        <span className="layout-state warn">
          <Icon name="alert" size={14} />
          发现 {count} 处异常
        </span>
        {onAdjust && (
          <button className="layout-adjust-link" onClick={onAdjust}>
            版式调整
          </button>
        )}
      </div>
    )
  return (
    <span className="layout-state pending">
      <Icon name="clock" size={14} />
      等待检查
    </span>
  )
}

export function Workspace({
  onOpenResult,
  onCompare,
  onOpenEvaluation,
  onLayout,
}: {
  onOpenResult: (task: Task) => void
  onCompare: (task: Task) => void
  onOpenEvaluation: (task: Task) => void
  onLayout: (task: Task) => void
}) {
  const [file, setFile] = useState<UploadedFile | null>(null)
  const [error, setError] = useState('')
  const [selectedLanguages, setSelectedLanguages] = useState<string[]>(['英语'])
  const [sourceLanguage, setSourceLanguage] = useState('zh')
  const [pageMode, setPageMode] = useState<'all' | 'first'>('all')
  const [pageCount, setPageCount] = useState('10')
  const [languageSearch, setLanguageSearch] = useState('')
  const [tasks, setTasks] = useState<Task[]>([])
  const [search, setSearch] = useState('')
  const [status, setStatus] = useState('全部状态')
  const [language, setLanguage] = useState('全部语言')
  const [toast, setToast] = useState('')
  const [uploading, setUploading] = useState(false)
  const [submitting, setSubmitting] = useState(false)
  const [controlling, setControlling] = useState<Record<string, boolean>>({})
  const [service, setService] = useState('正在连接翻译服务')
  const request = useRef({ fingerprint: '', id: '' })
  const selectedPageCount = Number(pageCount)
  const pageLimitError = file && pageMode === 'first' &&
    (!/^\d+$/.test(pageCount) || !Number.isInteger(selectedPageCount) || selectedPageCount < 1 || selectedPageCount > file.pages)
    ? `请输入 1～${file.pages} 之间的整数页数` : ''
  const pageLimit = pageMode === 'first' ? selectedPageCount : null
  const startDisabledReason = uploading ? '正在上传并解析 PDF，请稍候' : submitting ? '正在创建翻译任务，请稍候' :
    !file ? '请先上传 PDF 文件' : !selectedLanguages.length ? '请至少选择一种目标语言' :
    selectedLanguages.includes(sourceLabels[sourceLanguage]) ? '源语言与目标语言不能相同，请调整目标语言' : pageLimitError

  useEffect(() => {
    const controller = new AbortController()
    const load = async () => {
      try {
        const [tasks, health] = await Promise.all([
          api<Task[]>('/manuals/tasks', { signal: controller.signal }),
          api<{ model_provider: string; model_name: string }>('/health', { signal: controller.signal }),
        ])
        setTasks(tasks.map(taskLabel))
        setService(health.model_provider === 'demo' ? '演示模型 · 尚未配置真实翻译' : health.model_provider === 'ollama' ? `本地 Ollama · ${health.model_name}` : '翻译服务运行正常')
      } catch (error) {
        if (!controller.signal.aborted) setService('翻译服务暂不可用')
      }
    }
    void load()
    const timer = window.setInterval(load, 10000)
    return () => { controller.abort(); window.clearInterval(timer) }
  }, [])

  const receiveFile = async (selected: File) => {
    setError(''); setUploading(true); setFile(null)
    try {
      const uploaded = await uploadPDF(selected)
      setFile(uploaded); setPageMode('all'); setPageCount(String(Math.min(10, uploaded.pages)))
    }
    catch (error) { setError(errorText(error)) }
    finally { setUploading(false) }
  }

  const toggleLanguage = (item: string) => {
    setSelectedLanguages((current) =>
      current.includes(item) ? current.filter((x) => x !== item) : [...current, item],
    )
  }

  const changeSourceLanguage = (value: string) => {
    setSourceLanguage(value)
    setSelectedLanguages(current => {
      const remaining = current.filter(item => item !== sourceLabels[value])
      return remaining.length ? remaining : [value === 'en' ? '中文' : '英语']
    })
  }

  const startTranslation = async () => {
    if (!file || startDisabledReason) return
    const fingerprint = JSON.stringify([file.id, sourceLanguage, selectedLanguages, pageLimit])
    if (request.current.fingerprint !== fingerprint) request.current = { fingerprint, id: crypto.randomUUID() }
    setSubmitting(true); setError('')
    try {
      const created = await api<Task[]>('/manuals/tasks', { method: 'POST', body: JSON.stringify({ asset_id: file.id, source_language: sourceLanguage, languages: selectedLanguages, request_id: request.current.id, page_limit: pageLimit }) })
      setTasks(current => [...created.map(taskLabel), ...current.filter(task => !created.some(item => item.id === task.id))])
      // Keep the selected file and languages so changing the page count is sufficient for another run.
      request.current = { fingerprint: '', id: '' }
      setToast(`已创建 ${created.length} 个翻译任务`)
      window.setTimeout(() => setToast(''), 3000)
    } catch (error) { setError(errorText(error)) }
    finally { setSubmitting(false) }
  }

  const retryTask = async (task: Task) => {
    try {
      const retried = await api<Task>(`/manuals/tasks/${task.id}/retry`, { method: 'POST' })
      setTasks(current => current.map(item => item.id === task.id ? taskLabel(retried) : item))
    } catch (error) { setError(errorText(error)) }
  }

  const controlTask = async (task: Task, action: 'start' | 'pause') => {
    if (controlling[task.id]) return
    setControlling(current => ({ ...current, [task.id]: true })); setError('')
    try {
      const updated = await api<Task>(`/manuals/tasks/${task.id}/${action}`, { method: 'POST' })
      setTasks(current => current.map(item => item.id === task.id ? taskLabel(updated) : item))
      setToast(updated.state === 'pausing' ? '将在当前模型请求完成后暂停，已完成页会保留' : action === 'pause' ? '任务已暂停' : '任务已加入翻译队列，将按顺序继续处理')
      window.setTimeout(() => setToast(''), 4000)
    } catch (error) { setError(errorText(error)) }
    finally { setControlling(current => ({ ...current, [task.id]: false })) }
  }

  const retranslateTask = async (task: Task) => {
    if (submitting) return
    setSubmitting(true); setError('')
    try {
      const created = await api<Task[]>('/manuals/tasks', { method: 'POST', body: JSON.stringify({
        asset_id: task.asset_id, source_language: task.source_language || 'auto',
        languages: [task.language], request_id: crypto.randomUUID(),
        page_limit: translationPages(task) < task.pages ? translationPages(task) : null,
      }) })
      setTasks(current => [...created.map(taskLabel), ...current])
      setToast('已使用当前模型创建新任务，原译文已保留')
      window.setTimeout(() => setToast(''), 4000)
    } catch (error) { setError(errorText(error)) }
    finally { setSubmitting(false) }
  }

  const filtered = useMemo(
    () =>
      tasks.filter((task) => {
        const keyword = search.trim().toLowerCase()
        const matchesSearch = task.file.toLowerCase().includes(keyword) || task.id.toLowerCase().includes(keyword)
        const stateNames: Record<string, Task['state']> = {
          进行中: 'processing',
          已完成: 'completed',
          排队中: 'queued',
          暂停中: 'pausing',
          已暂停: 'paused',
          失败: 'failed',
        }
        return (
          matchesSearch &&
          (status === '全部状态' || task.state === stateNames[status]) &&
          (language === '全部语言' || task.language === language)
        )
      }),
    [tasks, search, status, language],
  )
  const visibleLanguages = languages.filter((item) =>
    item.toLowerCase().includes(languageSearch.trim().toLowerCase()),
  )

  return (
    <main className="main">
      {toast && (
        <div className="toast">
          <Icon name="check" size={16} />
          {toast}
        </div>
      )}
      <header className="page-header">
        <div>
          <h1>汽车说明书翻译工作台</h1>
          <p>上传说明书并生成保持原版式的多语言译文</p>
        </div>
        <div className="header-chip">
          <span className={`status-dot ${service === '翻译服务运行正常' ? 'green' : 'gray'}`} />
          {service}
        </div>
      </header>

      <section className="card upload-card">
        <div className="section-heading">
          <div>
            <span className="step">1</span>
            <h2>上传说明书</h2>
          </div>
          <span>原始文件不会被修改</span>
        </div>
        <FileDrop file={file} onFile={receiveFile} onRemove={() => setFile(null)} />
        {uploading && <div className="inline-message"><span className="loading-ring tiny" />正在上传并解析 PDF，请稍候…</div>}
        {error && (
          <div className="file-error">
            <Icon name="alert" />
            <div>
              <strong>操作未完成</strong>
              <span>{error}</span>
            </div>
            <button onClick={() => setError('')}>重新选择</button>
          </div>
        )}

        <div className="configuration">
          <div className="config-source">
            <label htmlFor="source-language">
              <span className="step small">2</span>源语言
            </label>
            <select id="source-language" aria-label="源语言" className="detected-language" value={sourceLanguage} onChange={event => changeSourceLanguage(event.target.value)}>
              <option value="auto">自动识别</option>
              <option value="zh">中文（简体）</option><option value="en">英语</option>
              <option value="ja">日语</option><option value="de">德语</option><option value="fr">法语</option>
              <option value="es">西班牙语</option><option value="pt">葡萄牙语</option><option value="ru">俄语</option>
              <option value="ko">韩语</option><option value="ar">阿拉伯语</option>
            </select>
          </div>
          <div className="config-target">
            <label>
              <span className="step small">3</span>目标语言 <small>可多选</small>
            </label>
            <div className="language-picker">
              <div className="language-search">
                <Icon name="search" size={15} />
                <input
                  value={languageSearch}
                  onChange={(event) => setLanguageSearch(event.target.value)}
                  placeholder="搜索目标语言"
                />
                {languageSearch && (
                  <button onClick={() => setLanguageSearch('')} aria-label="清除语言搜索">
                    <Icon name="close" size={13} />
                  </button>
                )}
              </div>
              <div className="language-options">
                {visibleLanguages.map((item) => (
                  <button
                    key={item}
                    className={selectedLanguages.includes(item) ? 'selected' : ''}
                    disabled={item === sourceLabels[sourceLanguage]}
                    onClick={() => toggleLanguage(item)}
                  >
                    <span className="fake-checkbox">
                      {selectedLanguages.includes(item) && <Icon name="check" size={13} />}
                    </span>
                    {item}
                  </button>
                ))}
                {visibleLanguages.length === 0 && (
                  <div className="language-empty">没有匹配的语言</div>
                )}
              </div>
            </div>
            <p>
              每种目标语言将生成一份独立译文
              {selectedLanguages.length > 0 && <span> · 已选择 {selectedLanguages.length} 种</span>}
            </p>
          </div>
          <div className="config-submit">
          <button
            className="primary-button"
            disabled={!!startDisabledReason}
            aria-describedby="start-translation-help"
            onClick={startTranslation}
          >
            {submitting ? '正在创建任务…' : '开始翻译'}
            {selectedLanguages.length > 0 && <span>{selectedLanguages.length}</span>}
          </button>
          <p id="start-translation-help" className="page-limit-summary" role="status">{startDisabledReason || '设置已就绪，点击开始翻译'}</p>
          <fieldset className="page-limit-picker" disabled={!file || submitting || uploading}>
            <legend>翻译页数</legend>
            <label className="page-limit-option"><input type="radio" name="translation-pages" checked={pageMode === 'all'} onChange={() => setPageMode('all')} />全部页</label>
            <div className="page-limit-option">
              <label htmlFor="first-pages"><input id="first-pages" type="radio" name="translation-pages" checked={pageMode === 'first'} onChange={() => setPageMode('first')} />前</label>
              <input id="page-count" className="page-count-input" type="number" aria-label="翻译前几页" aria-describedby={pageLimitError ? 'page-limit-error' : 'page-limit-summary'} aria-invalid={!!pageLimitError} min={1} max={file?.pages} step={1} value={pageCount} onChange={event => { setPageMode('first'); setPageCount(event.target.value) }} />
              <span>页</span>
            </div>
          </fieldset>
          {pageLimitError ? <p id="page-limit-error" className="page-limit-error" role="alert">{pageLimitError}</p> :
            <p id="page-limit-summary" className="page-limit-summary">{file ? `文档共 ${file.pages} 页，本次翻译 ${pageMode === 'all' ? file.pages : selectedPageCount} 页` : '上传 PDF 后可设置翻译页数'}</p>}
          {file && pageMode === 'first' && !pageLimitError && selectedPageCount < file.pages && <p className="page-limit-summary">导出保留完整 PDF，其余页保留原文</p>}
          </div>
        </div>
      </section>

      <section className="card tasks-card">
        <div className="tasks-header">
          <div>
            <h2>翻译任务</h2>
            <span>{tasks.length} 个任务</span>
          </div>
          <div className="filters">
            <div className="search-box">
              <Icon name="search" size={17} />
              <input
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder="搜索文件名或任务 ID"
              />
            </div>
            <div className="select-wrap">
              <select value={language} onChange={(e) => setLanguage(e.target.value)}>
                <option>全部语言</option>
                {languages.map((item) => (
                  <option key={item}>{item}</option>
                ))}
              </select>
            </div>
            <div className="select-wrap">
              <select value={status} onChange={(e) => setStatus(e.target.value)}>
                <option>全部状态</option>
                <option>进行中</option>
                <option>已完成</option>
                <option>排队中</option>
                <option>暂停中</option>
                <option>已暂停</option>
                <option>失败</option>
              </select>
            </div>
          </div>
        </div>
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>任务 ID</th>
                <th>翻译方向</th>
                <th>状态 / 进度</th>
                <th>开始 / 暂停</th>
                <th>版式检查</th>
                <th>质量评分 / 来源</th>
                <th>创建时间</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {filtered.map((task) => (
                <tr key={task.id}>
                  <td>
                    <div className="task-summary">
                      <TaskIdentifier id={task.id} label={false} />
                      <div className="task-filename" title={task.file}>{task.file}{task.demo && <small className="demo-tag">演示</small>}</div>
                      <small className="task-page-scope">{pageScopeLabel(task)}</small>
                    </div>
                  </td>
                  <td>{task.source_language_label || '自动识别'} → {task.language}</td>
                  <td>
                    <StatusBadge task={task} />
                  </td>
                  <td>
                    <div className="queue-controls">
                      <button className="queue-start" disabled={!!controlling[task.id] || !['queued', 'paused', 'failed'].includes(task.state)} onClick={() => { void controlTask(task, 'start') }}>开始</button>
                      <button className="queue-pause" disabled={!!controlling[task.id] || !['queued', 'processing'].includes(task.state)} onClick={() => { void controlTask(task, 'pause') }}>{task.state === 'pausing' ? '暂停中…' : '暂停'}</button>
                    </div>
                  </td>
                  <td>
                    <LayoutStatus
                      value={task.layout}
                      onAdjust={() => onLayout(task)}
                      count={task.layout_issue_count}
                    />
                  </td>
                  <td>
                    {task.score ? (
                      <div className="score">
                        <b>{task.score}</b>
                        <span>/ 100</span>
                        <small>{task.source}</small>
                        <small className="score-method">人工参考逐段对齐</small>
                        <button className="score-reason-link" onClick={() => onOpenEvaluation(task)}>
                          查看未满分原因
                        </button>
                      </div>
                    ) : (
                      <span className="awaiting">{task.evaluations.length ? <button className="score-reason-link" onClick={() => onOpenEvaluation(task)}>查看评估结果</button> : '待评估'}</span>
                    )}
                  </td>
                  <td className="date">{task.created}</td>
                  <td>
                    {task.state === 'completed' ? (
                      <div className="task-actions">
                        <button className="text-action" onClick={() => onOpenResult(task)}>
                          查看译文
                        </button>
                        <button className="text-action" onClick={() => onCompare(task)}>
                          人工对比
                        </button>
                        <button className="text-action" disabled={submitting} onClick={() => retranslateTask(task)}>重新翻译</button>
                        {task.score && (
                          <button className="text-action" onClick={() => onOpenEvaluation(task)}>
                            查看评估
                          </button>
                        )}
                      </div>
                    ) : (
                      <div className="task-actions"><button className="text-action" onClick={() => onOpenResult(task)}>查看译文</button>{task.state === 'failed' && <button className="text-action" title={task.error} onClick={() => retryTask(task)}>重试</button>}</div>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {filtered.length === 0 && (
            <div className="empty">
              <Icon name="search" size={28} />
              <strong>没有匹配的任务</strong>
              <span>调整搜索关键词或筛选条件后重试</span>
            </div>
          )}
        </div>
        <div className="table-note">
          <Icon name="alert" size={15} />
          版式检查与质量评估独立进行；发现版式异常时不会标记为检查通过。
        </div>
        <div className="table-note">暂停会保留已完成页；正在执行的模型请求结束后停止。点击开始后按队列顺序继续处理。</div>
      </section>
    </main>
  )
}

type PendingReference = UploadedFile & {
  id: string
  state: 'uploading' | 'failed'
  error: string
  raw: File
}

export function KnowledgeBase() {
  const [items, setItems] = useState<KbItem[]>([])
  const [sourceItems, setSourceItems] = useState<RagSourceItem[]>([])
  const [selectedSourcePaths, setSelectedSourcePaths] = useState<Set<string>>(new Set())
  const [sourceSummary, setSourceSummary] = useState<Omit<RagSourceScan, 'items'> | null>(null)
  const [sourceBatches, setSourceBatches] = useState<RagSourceBatch[]>([])
  const [batchFileDetails, setBatchFileDetails] = useState<Record<string, RagSourceBatchFile[]>>({})
  const [expandedBatchId, setExpandedBatchId] = useState('')
  const [loadingBatchId, setLoadingBatchId] = useState('')
  const [retryingBatchId, setRetryingBatchId] = useState('')
  const [controllingBatchId, setControllingBatchId] = useState('')
  const [sourceScanRequestId, setSourceScanRequestId] = useState('')
  const [scanningSource, setScanningSource] = useState(false)
  const [savingSourceBatch, setSavingSourceBatch] = useState(false)
  const [uploadingKnowledge, setUploadingKnowledge] = useState(false)
  const [knowledgeUploadMessage, setKnowledgeUploadMessage] = useState('')
  const knowledgeInput = useRef<HTMLInputElement>(null)
  const [sourceScanMessage, setSourceScanMessage] = useState('')
  const [sourceScanError, setSourceScanError] = useState(false)
  const [pending, setPending] = useState<PendingReference[]>([])
  const [query, setQuery] = useState('')
  const [statusFilter, setStatusFilter] = useState('全部状态')
  const [message, setMessage] = useState('')
  const input = useRef<HTMLInputElement>(null)
  const [originals, setOriginals] = useState<Asset[]>([])
  const [languageFilter, setLanguageFilter] = useState('全部语言')
  useEffect(() => {
    let active = true
    Promise.all([api<Asset[]>('/manuals/references'), api<Asset[]>('/manuals/uploads'), api<RagSourceBatch[]>('/knowledge/source-batches')])
      .then(([references, uploads, batches]) => { if (active) { setItems(references.map(kbItem)); setOriginals(uploads); setSourceBatches(batches) } })
      .catch(error => { if (active) setMessage(errorText(error)) })
    return () => { active = false }
  }, [])

  const scanSourceDirectory = async () => {
    if (scanningSource) return
    setScanningSource(true)
    setSourceScanError(false)
    setSourceScanMessage('正在扫描资料目录并计算文件哈希…')
    setSourceScanRequestId('')
    setSourceItems([])
    setSelectedSourcePaths(new Set())
    setSourceSummary(null)
    const requestId = crypto.randomUUID()
    try {
      const result = await api<RagSourceScan>('/knowledge/source-scan', { method: 'POST' })
      setSourceItems(result.items)
      setSelectedSourcePaths(new Set(result.items.map(item => item.path)))
      setSourceScanRequestId(requestId)
      setSourceSummary({ total: result.total, scanned: result.scanned, failed: result.failed, duplicates: result.duplicates })
      setSourceScanMessage(`扫描完成：${result.total} 份支持的资料，${result.failed} 份读取失败，${result.duplicates} 份内容完全重复。`)
    } catch (error) {
      setSourceScanError(true)
      setSourceScanMessage(errorText(error))
    } finally {
      setScanningSource(false)
    }
  }

  const updateSourceMetadata = (path: string, field: keyof Omit<RagSourceMetadata, 'warnings'>, value: string) => {
    setSourceScanRequestId(crypto.randomUUID())
    const warningByField: Record<keyof Omit<RagSourceMetadata, 'warnings'>, string> = {
      product: '未从文件名识别车型代码',
      model_year: '年款未确认；文件日期不能代替年款',
      version: '未识别动力/版本配置',
      market: '未识别市场',
      language: '未识别说明书语言',
      document_date: '',
    }
    setSourceItems(current => current.map(item => {
      if (item.path !== path) return item
      const metadata = { ...item.metadata, [field]: value }
      metadata.warnings = (Object.keys(warningByField) as (keyof typeof warningByField)[])
        .filter(key => warningByField[key] && !metadata[key].trim())
        .map(key => warningByField[key])
      return { ...item, metadata }
    }))
  }

  const selectSourcePath = (path: string, selected: boolean) => {
    setSourceScanRequestId(crypto.randomUUID())
    setSelectedSourcePaths(current => {
      const next = new Set(current)
      if (selected) next.add(path)
      else next.delete(path)
      return next
    })
  }

  const selectAllSourcePaths = (selected: boolean) => {
    setSourceScanRequestId(crypto.randomUUID())
    setSelectedSourcePaths(new Set(selected ? sourceItems.map(item => item.path) : []))
  }

  const saveSourceBatch = async () => {
    const selectedItems = sourceItems.filter(item => selectedSourcePaths.has(item.path))
    if (!selectedItems.length || !sourceScanRequestId || savingSourceBatch) return
    setSavingSourceBatch(true)
    setSourceScanError(false)
    setSourceScanMessage('正在保存校正后的扫描清单…')
    try {
      const batch = await api<RagSourceBatch>('/knowledge/source-batches', {
        method: 'POST',
        body: JSON.stringify({ request_id: sourceScanRequestId, files: selectedItems }),
      })
      setSourceBatches(current => [batch, ...current.filter(item => item.id !== batch.id)])
      setSourceScanMessage(`批次已保存：${batch.total} 份文件，${batch.counts.pending} 份待索引，${batch.counts.duplicate} 份重复跳过，${batch.counts.failed} 份扫描失败。`)
    } catch (error) {
      setSourceScanError(true)
      setSourceScanMessage(errorText(error))
    } finally {
      setSavingSourceBatch(false)
    }
  }

  const uploadKnowledgeFiles = async (files: FileList | File[]) => {
    const selected = Array.from(files).filter((file) => file.name.toLowerCase().endsWith('.pdf'))
    if (!selected.length) {
      setKnowledgeUploadMessage('请选择 PDF 文件')
      return
    }
    setUploadingKnowledge(true)
    setKnowledgeUploadMessage(`正在上传 ${selected.length} 份文件…`)
    const body = new FormData()
    selected.forEach((file) => body.append('files', file))
    try {
      const batch = await api<RagSourceBatch>('/knowledge/batch-upload', { method: 'POST', body })
      setSourceBatches((current) => [batch, ...current.filter((item) => item.id !== batch.id)])
      setExpandedBatchId(batch.id)
      setKnowledgeUploadMessage(`已上传 ${selected.length} 份文件，正在自动解析、分块并入库；进度见下方批次。`)
    } catch (error) {
      setKnowledgeUploadMessage(`上传失败：${errorText(error)}`)
    } finally {
      setUploadingKnowledge(false)
    }
  }

  const refreshSourceBatches = async () => {
    try {
      setSourceBatches(await api<RagSourceBatch[]>('/knowledge/source-batches'))
    } catch (error) {
      setSourceScanError(true)
      setSourceScanMessage(errorText(error))
    }
  }

  const startSourceBatch = async (batchId: string) => {
    try {
      const batch = await api<RagSourceBatch & { files?: RagSourceBatchFile[] }>(`/knowledge/source-batches/${batchId}/start`, { method: 'POST' })
      setSourceBatches(current => [batch, ...current.filter(item => item.id !== batch.id)])
      setSourceScanMessage('批量索引任务已加入后台队列。')
      setSourceScanError(false)
    } catch (error) {
      setSourceScanError(true)
      setSourceScanMessage(errorText(error))
    }
  }

  const retrySourceBatch = async (batchId: string) => {
    if (retryingBatchId) return
    setRetryingBatchId(batchId)
    try {
      const batch = await api<RagSourceBatch & { files?: RagSourceBatchFile[] }>(
        `/knowledge/source-batches/${batchId}/retry`, { method: 'POST' },
      )
      setSourceBatches(current => [batch, ...current.filter(item => item.id !== batch.id)])
      if (batch.files) setBatchFileDetails(current => ({ ...current, [batch.id]: batch.files! }))
      setSourceScanError(false)
      setSourceScanMessage('失败文件已重新加入索引队列；已成功和重复文件会跳过。')
    } catch (error) {
      setSourceScanError(true)
      setSourceScanMessage(errorText(error))
    } finally {
      setRetryingBatchId('')
    }
  }

  const controlSourceBatch = async (batchId: string, action: 'pause' | 'resume') => {
    if (controllingBatchId) return
    setControllingBatchId(batchId)
    try {
      const batch = await api<RagSourceBatch & { files?: RagSourceBatchFile[] }>(
        `/knowledge/source-batches/${batchId}/${action}`, { method: 'POST' },
      )
      setSourceBatches(current => [batch, ...current.filter(item => item.id !== batch.id)])
      if (batch.files) setBatchFileDetails(current => ({ ...current, [batch.id]: batch.files! }))
      setSourceScanError(false)
      setSourceScanMessage(action === 'pause'
        ? batch.status === 'paused' ? '批次已暂停，已完成文件会保留。' : '暂停请求已发送，将在当前安全检查点停止。'
        : '批次已恢复排队，将从未完成文件继续。')
    } catch (error) {
      setSourceScanError(true)
      setSourceScanMessage(errorText(error))
    } finally {
      setControllingBatchId('')
    }
  }

  const toggleBatchDetails = async (batchId: string) => {
    if (expandedBatchId === batchId) { setExpandedBatchId(''); return }
    setExpandedBatchId(batchId)
    if (batchFileDetails[batchId]) return
    setLoadingBatchId(batchId)
    try {
      const detail = await api<RagSourceBatch & { files: RagSourceBatchFile[] }>(`/knowledge/source-batches/${batchId}`)
      setBatchFileDetails(current => ({ ...current, [batchId]: detail.files }))
    } catch (error) {
      setSourceScanError(true)
      setSourceScanMessage(errorText(error))
    } finally {
      setLoadingBatchId('')
    }
  }

  const hasActiveBatch = sourceBatches.some(batch => ['queued', 'running', 'pausing'].includes(batch.status))
  useEffect(() => {
    if (!hasActiveBatch) return
    const poll = async () => {
      try {
        const batches = await api<RagSourceBatch[]>('/knowledge/source-batches')
        setSourceBatches(batches)
        if (expandedBatchId && batches.some(batch => batch.id === expandedBatchId)) {
          const detail = await api<RagSourceBatch & { files: RagSourceBatchFile[] }>(`/knowledge/source-batches/${expandedBatchId}`)
          setBatchFileDetails(current => ({ ...current, [expandedBatchId]: detail.files }))
        }
      } catch { /* A later poll can recover from a transient status request failure. */ }
    }
    const timer = window.setInterval(() => { void poll() }, 2000)
    return () => window.clearInterval(timer)
  }, [hasActiveBatch, expandedBatchId])

  const receiveFiles = async (files: FileList | File[]) => {
    const accepted: PendingReference[] = []
    Array.from(files).forEach((selected) => {
      if (selected.type !== 'application/pdf' && !selected.name.toLowerCase().endsWith('.pdf')) {
        setMessage(`${selected.name} 不是 PDF，已跳过。`)
        return
      }
      if (items.some((item) => item.name === selected.name)) {
        setMessage(`${selected.name} 已有记录，未覆盖现有版本。`)
        return
      }
      if (selected.size > 500 * 1024 * 1024) { setMessage(`${selected.name} 超过 500 MB，已跳过。`); return }
      accepted.push({
        id: crypto.randomUUID(),
        name: selected.name,
        size: formatSize(selected.size),
        pages: 0,
        state: 'uploading',
        error: '',
        raw: selected,
      })
    })
    if (!accepted.length) return
    setPending((current) => [...current, ...accepted])
    setMessage(`正在上传 ${accepted.length} 份参考译文，自动识别并入库…`)
    let failed = 0
    for (const item of accepted) {
      const body = new FormData()
      body.append('file', item.raw)
      try {
        const reference = await api<Asset>('/manuals/references', { method: 'POST', body })
        setItems((current) => [kbItem(reference), ...current])
        setPending((current) => current.filter((entry) => entry.id !== item.id))
      } catch (error) {
        failed++
        setPending((current) => current.map((entry) => entry.id === item.id
          ? { ...entry, state: 'failed', error: errorText(error) } : entry))
      }
    }
    setMessage(failed ? `${failed} 份上传失败，可删除后重试。` : '参考译文已自动识别并入库，无需填写。')
  }

  const filteredItems = items.filter((item) => {
    const matches = `${item.name}${item.product}${item.version}${item.language}`
      .toLowerCase()
      .includes(query.toLowerCase())
    return matches && (statusFilter === '全部状态' || statusFilter === item.status) && (languageFilter === '全部语言' || item.language === languageFilter)
  })
  return (
    <main className="main">
      <header className="page-header">
        <div>
          <h1>知识库</h1>
          <p>上传人工参考译文，用于后续翻译质量对比</p>
        </div>
        <div className="header-stat">
          <Icon name="database" />
          <div>
            <strong>{items.length}</strong>
            <span>份可用参考译文</span>
          </div>
        </div>
      </header>

      <section className="card knowledge-upload-card">
        <div className="section-heading">
          <div>
            <span className="step"><Icon name="upload" size={16} /></span>
            <h2>知识文档入库</h2>
          </div>
        </div>
        <p className="rag-scan-note">拖拽或选择文件即可自动入库：按文件名识别语言、产品/车型、版本和日期，随后解析、分块并写入向量库。版本识别不到时记为“未标注”。</p>
        <div
          className="knowledge-drop"
          onDragOver={(event) => event.preventDefault()}
          onDrop={(event) => {
            event.preventDefault()
            void uploadKnowledgeFiles(event.dataTransfer.files)
          }}
        >
          <input
            ref={knowledgeInput}
            type="file"
            multiple
            accept=".pdf,application/pdf,.docx,.txt,.md"
            onChange={(event) => {
              if (event.target.files) void uploadKnowledgeFiles(event.target.files)
              event.target.value = ''
            }}
          />
          <Icon name="upload" size={16} />
          <span>拖拽或选择文件，自动识别并直接入库，无需填写</span>
          <button className="filter-button" disabled={uploadingKnowledge} onClick={() => knowledgeInput.current?.click()}>
            {uploadingKnowledge ? '正在上传…' : '选择文件'}
          </button>
        </div>
        {knowledgeUploadMessage && <div className="inline-message rag-scan-message">
          <Icon name={knowledgeUploadMessage.includes('失败') ? 'alert' : uploadingKnowledge ? 'clock' : 'check'} size={15} />
          {knowledgeUploadMessage}
        </div>}
      </section>

      <section className="card rag-source-scan">
        <div className="section-heading">
          <div>
            <span className="step"><Icon name="database" size={16} /></span>
            <h2>批量资料索引准备</h2>
          </div>
          <div className="rag-scan-actions">
            <button className="filter-button" onClick={refreshSourceBatches}>刷新已保存批次</button>
            <button className="primary-button" onClick={scanSourceDirectory} disabled={scanningSource || savingSourceBatch}>
              {scanningSource ? '正在扫描…' : '扫描资料目录'}
            </button>
          </div>
        </div>
        <p className="rag-scan-note">扫描结果可校正后启动逐文件索引；XML 暂不纳入。成功表示向量已写入 Milvus；批量资料先保持“已索引”状态，完成车型/市场适用过滤后再开放给翻译检索。重新扫描会重置本次校正。</p>
        {sourceScanMessage && <div className={`inline-message rag-scan-message ${sourceScanError ? 'error' : ''}`}>
          <Icon name={sourceScanError ? 'alert' : scanningSource ? 'clock' : 'check'} size={15} />
          {sourceScanMessage}
        </div>}
        {sourceSummary && <div className="rag-scan-summary">
          共 {sourceSummary.total} 份支持的资料 · 已读取 {sourceSummary.scanned} 份 · 读取失败 {sourceSummary.failed} 份 · 完全重复 {sourceSummary.duplicates} 份
        </div>}
        {sourceItems.length > 0 && <div className="rag-manifest-actions">
          <span>已选择 {selectedSourcePaths.size} / {sourceItems.length} 份；未选文件不会进入本批次</span>
          <div className="rag-selection-controls">
            <button className="filter-button" onClick={() => selectAllSourcePaths(true)} disabled={savingSourceBatch}>全选</button>
            <button className="filter-button" onClick={() => selectAllSourcePaths(false)} disabled={savingSourceBatch}>全不选</button>
            <button className="primary-button" onClick={saveSourceBatch}
              disabled={savingSourceBatch || scanningSource || selectedSourcePaths.size === 0}>
              {savingSourceBatch ? '正在保存…' : `保存已选 ${selectedSourcePaths.size} 份`}
            </button>
          </div>
        </div>}
        {sourceItems.length > 0 && <div className="table-wrap rag-source-table-wrap">
          <table className="rag-source-table">
            <thead><tr><th>选</th><th>资料文件 / SHA-256</th><th>车型</th><th>年款</th><th>版本</th><th>市场</th><th>语言</th><th>扫描状态</th></tr></thead>
            <tbody>{sourceItems.map(item => <tr key={item.path}>
              <td><input className="rag-source-select" type="checkbox" aria-label={`选择 ${item.name}`}
                checked={selectedSourcePaths.has(item.path)} disabled={savingSourceBatch}
                onChange={event => selectSourcePath(item.path, event.target.checked)} /></td>
              <td>
                <strong className="rag-source-name" title={item.path}>{item.path}</strong>
                {item.size_bytes > 0 && <small className="rag-source-date">{sizeLabel(item.size_bytes)}</small>}
                <small className="rag-source-hash" title={item.sha256}>{item.sha256 ? `SHA-256 ${item.sha256}` : item.scan_error}</small>
                {item.metadata.document_date && <small className="rag-source-date">文件日期 {item.metadata.document_date}</small>}
                {item.metadata.warnings.length > 0 && <details className="rag-source-warnings"><summary>有待确认字段</summary>{item.metadata.warnings.join('；')}</details>}
              </td>
              {(['product', 'model_year', 'version', 'market', 'language'] as const).map(field => <td key={field}>
                <input aria-label={`${item.name} ${field}`} value={item.metadata[field]}
                  onChange={event => updateSourceMetadata(item.path, field, event.target.value)} />
              </td>)}
              <td>{item.scan_error ? '读取失败' : item.duplicate_of ? <span title={`与 ${item.duplicate_of} 内容相同`}>完全重复</span> : '待索引'}</td>
            </tr>)}</tbody>
          </table>
        </div>}
        {sourceBatches.length > 0 && <div className="rag-batch-list">
          <div className="rag-batch-heading"><strong>批量索引任务</strong><span>逐文件处理；单份失败不会阻断其他文件，暂停在安全检查点生效</span></div>
          {sourceBatches.map(batch => <div className="rag-batch-entry" key={batch.id}>
            <div className="rag-batch-row">
              <code>{batch.id}</code>
              <span title={batch.error || batch.stage}>{batch.status === 'prepared' ? '待启动' : batch.status === 'queued' ? '排队中' : batch.status === 'running' ? `索引中 · ${batch.stage}` : batch.status === 'pausing' ? '暂停中 · 等待当前操作结束' : batch.status === 'paused' ? '已暂停' : batch.status === 'succeeded' ? '已完成' : '存在失败'}</span>
              <span>{batch.completed} / {batch.total} 已处理</span>
              <small>已索引 {batch.counts.indexed ?? 0} · 待处理 {batch.counts.pending} · 重复 {batch.counts.duplicate} · 失败 {(batch.counts.failed ?? 0) + (batch.counts.scan_failed ?? 0)}</small>
              {batch.status === 'prepared' && <button className="text-action" onClick={() => startSourceBatch(batch.id)}>启动索引</button>}
              {(batch.status === 'queued' || batch.status === 'running') && <button className="text-action" disabled={!!controllingBatchId} onClick={() => controlSourceBatch(batch.id, 'pause')}>{controllingBatchId === batch.id ? '处理中…' : '暂停批次'}</button>}
              {batch.status === 'pausing' && <button className="text-action" disabled>暂停中…</button>}
              {batch.status === 'paused' && <button className="text-action" disabled={!!controllingBatchId} onClick={() => controlSourceBatch(batch.id, 'resume')}>{controllingBatchId === batch.id ? '处理中…' : '继续批次'}</button>}
              {batch.status === 'failed' && ((batch.counts.failed ?? 0) + (batch.counts.pending ?? 0) + (batch.counts.indexing ?? 0) > 0) &&
                <button className="text-action" disabled={!!retryingBatchId} onClick={() => retrySourceBatch(batch.id)}>
                  {retryingBatchId === batch.id ? '重新排队…' : '重试可恢复文件'}
                </button>}
              {batch.status === 'failed' && !((batch.counts.failed ?? 0) + (batch.counts.pending ?? 0) + (batch.counts.indexing ?? 0)) &&
                (batch.counts.scan_failed ?? 0) > 0 && <small>扫描失败项需重新扫描后另存批次</small>}
              <button className="text-action" onClick={() => toggleBatchDetails(batch.id)}>
                {loadingBatchId === batch.id ? '读取中…' : expandedBatchId === batch.id ? '收起文件' : '查看文件'}
              </button>
            </div>
            {expandedBatchId === batch.id && batchFileDetails[batch.id] && <div className="rag-batch-files">
              {batchFileDetails[batch.id].map(file => <div key={file.path}>
                <span title={file.path}>{file.path}</span>
                <span>{file.status === 'pending' ? '待索引' : file.status === 'indexing' ? (file.stage || '处理中') : file.status === 'indexed' ? (file.chunk_count == null ? '已索引（已有索引）' : `已索引（${file.chunk_count} 条）`) : file.status === 'duplicate' ? `重复（${file.duplicate_of}）` : file.status === 'scan_failed' ? '扫描失败' : '索引失败'}</span>
                <div>
                  {file.status === 'indexing' && file.progress && <small>{file.progress.stage}：{file.progress.completed}{file.progress.total ? ` / ${file.progress.total}` : ' 条'}</small>}
                  <RagTimingView timing={file.timing} />
                </div>
                {file.error && <small>{file.error}</small>}
              </div>)}
            </div>}
          </div>)}
        </div>}
      </section>

      <section className="card kb-upload">
        <div className="section-heading">
          <div>
            <span className="step">
              <Icon name="plus" size={17} />
            </span>
            <h2>上传参考译文（自动识别并入库）</h2>
          </div>
          <span>支持多选；上传后自动识别并解析入库，不需要填写</span>
        </div>
        <div
          className="drop-zone kb-multi-drop"
          onClick={() => input.current?.click()}
          onDragOver={(event) => event.preventDefault()}
          onDrop={(event) => {
            event.preventDefault()
            receiveFiles(event.dataTransfer.files)
          }}
        >
          <input
            ref={input}
            type="file"
            multiple
            accept=".pdf,application/pdf"
            onChange={(event) => event.target.files && receiveFiles(event.target.files)}
          />
          <div className="upload-symbol">
            <Icon name="upload" size={22} />
          </div>
          <div>
            <p>
              拖拽参考 PDF 到这里，或 <button>选择本地文件</button>
            </p>
            <span>文件不会仅因上传就自动视为可信人工译文</span>
          </div>
        </div>
        {message && (
          <div
            className={
              message.includes('跳过') || message.includes('未覆盖')
                ? 'inline-message error'
                : 'inline-message'
            }
          >
            <Icon
              name={message.includes('跳过') || message.includes('未覆盖') ? 'alert' : 'check'}
              size={16}
            />
            {message}
          </div>
        )}
        {pending.length > 0 && (
          <div className="pending-library">
            <div className="pending-title">
              <div>
                <strong>正在处理</strong>
                <span>{pending.length} 份文件</span>
              </div>
            </div>
            {pending.map((item) => (
              <div className="pending-row" key={item.id}>
                <div className="pending-file">
                  <div className="file-icon">
                    <Icon name="file" size={19} />
                  </div>
                  <div>
                    <strong>{item.name}</strong>
                    <span>{item.size}</span>
                    {item.error && <span className="pending-warning">{item.error}</span>}
                  </div>
                </div>
                <div className={item.state === 'failed' ? 'kb-state missing' : 'kb-state ready'}>
                  <Icon name={item.state === 'failed' ? 'alert' : 'clock'} size={13} />
                  {item.state === 'failed' ? '上传失败' : '上传解析中'}
                </div>
                <button
                  className="icon-button"
                  onClick={() =>
                    setPending((current) => current.filter((entry) => entry.id !== item.id))
                  }
                >
                  <Icon name="trash" size={16} />
                </button>
              </div>
            ))}
            <p className="pending-note">
              上传后自动按文件名识别语言、车型和版本并入库，不需要填写。
            </p>
          </div>
        )}
      </section>

      <section className="card knowledge-list">
        <div className="tasks-header">
          <div>
            <h2>知识库文档</h2>
            <span>{items.length} 份文件</span>
          </div>
          <div className="filters">
            <div className="search-box kb-search">
              <Icon name="search" size={17} />
              <input
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="搜索文件名、产品或版本"
              />
            </div>
            <div className="select-wrap">
              <select value={languageFilter} onChange={event => setLanguageFilter(event.target.value)}>
                <option>全部语言</option>
                {languages.map((item) => (
                  <option key={item}>{item}</option>
                ))}
              </select>
            </div>
            <div className="select-wrap">
              <select value={statusFilter} onChange={(e) => setStatusFilter(e.target.value)}>
                <option>全部状态</option>
                <option>待补充</option>
                <option>解析中</option>
                <option>可用于评估</option>
                <option>入库失败</option>
              </select>
            </div>
          </div>
        </div>
        <div className="table-wrap">
          <table className="kb-table">
            <thead>
              <tr>
                <th>文件名</th>
                <th>产品 / 车型</th>
                <th>语言</th>
                <th>内容版本</th>
                <th>关联原文</th>
                <th>入库状态</th>
                <th>上传时间</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {filteredItems.map((item) => (
                <tr key={item.id}>
                  <td>
                    <div className="table-file">
                      <span>
                        <Icon name="file" size={17} />
                      </span>
                      <strong>{item.name}</strong>
                    </div>
                  </td>
                  <td>
                    <span className="product-tag">{item.product}</span>
                  </td>
                  <td>{item.language}</td>
                  <td>{item.version}</td>
                  <td className="linked-original">{originals.find(asset => asset.id === item.original)?.name || '关联原文'}</td>
                  <td>
                    <span
                      className={`kb-state ${item.status === '可用于评估' ? 'ready' : 'parsing'}`}
                    >
                      {item.status === '可用于评估' ? (
                        <Icon name="check" size={13} />
                      ) : (
                        <span className="loading-ring tiny" />
                      )}
                      {item.status}
                    </span>
                  </td>
                  <td className="date">{item.updated}</td>
                  <td>
                    <a className="text-action" href={`/api/manuals/assets/${item.id}/pdf`} target="_blank" rel="noreferrer">查看文档</a>
                    <button className="more-button" aria-label="文档信息" onClick={() => setMessage(`${item.name} · ${item.pages} 页 · ${item.language} · 版本 ${item.version}`)}>
                      <Icon name="more" />
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <div className="reference-rule">
          <div className="rule-icon">
            <Icon name="database" />
          </div>
          <div>
            <strong>知识库更新不会自动重算历史评分</strong>
            <p>重新评估时记录实际使用的知识库文档和版本；无适用参考时继续自动评估。</p>
          </div>
        </div>
      </section>
    </main>
  )
}

