'use client'

import { DragEvent, ReactNode, UIEvent, useEffect, useMemo, useRef, useState } from 'react'

type Page = 'workspace' | 'knowledge' | 'result' | 'evaluation'
type UploadedFile = { name: string; size: string; pages: number }
type Task = {
  id: number
  file: string
  language: string
  state: 'processing' | 'completed' | 'queued' | 'failed'
  progress: number
  layout: 'passed' | 'warning' | 'pending'
  score?: number
  source?: string
  created: string
}

const languages = [
  '中文',
  '英语',
  '西班牙语',
  '西班牙语（欧洲）',
  '西班牙语（拉美）',
  '葡萄牙语',
  '葡萄牙语（欧洲）',
  '葡萄牙语（巴西）',
  '德语',
  '法语',
  '意大利语',
  '荷兰语',
  '瑞典语',
  '挪威语',
  '波兰语',
  '捷克语',
  '斯洛伐克语',
  '斯洛文尼亚语',
  '匈牙利语',
  '保加利亚语',
  '克罗地亚语',
  '塞尔维亚语',
  '希腊语',
  '希伯来语',
  '阿拉伯语',
  '俄语',
  '泰语',
  '印尼语',
  '马来语',
]

const initialTasks: Task[] = [
  {
    id: 1,
    file: 'AURORA_X7_用户手册_v3.2.pdf',
    language: '英语',
    state: 'processing',
    progress: 68,
    layout: 'pending',
    created: '今天 10:24',
  },
  {
    id: 2,
    file: 'NEO_S5_车主手册_2024.pdf',
    language: '德语',
    state: 'completed',
    progress: 100,
    layout: 'passed',
    score: 94,
    source: '本次上传的人工译文',
    created: '昨天 16:08',
  },
  {
    id: 3,
    file: 'NEO_S5_车主手册_2024.pdf',
    language: '法语',
    state: 'completed',
    progress: 100,
    layout: 'warning',
    score: 87,
    source: '知识库 · 匹配版本',
    created: '昨天 16:08',
  },
  {
    id: 4,
    file: 'CARGO_E2_维修手册.pdf',
    language: '日语',
    state: 'queued',
    progress: 0,
    layout: 'pending',
    created: '05-18 09:40',
  },
]

type KbItem = {
  id: number
  name: string
  product: string
  version: string
  language: string
  pages: number
  updated: string
  status: '解析中' | '可用于评估' | '入库失败'
}

const kbInitial: KbItem[] = [
  {
    id: 1,
    name: 'NEO_S5_车主手册_人工译文.pdf',
    product: 'NEO S5',
    version: '2024.1',
    language: '德语',
    pages: 186,
    updated: '2025-05-19',
    status: '可用于评估',
  },
  {
    id: 2,
    name: 'AURORA_X7_Owners_Manual_EN.pdf',
    product: 'AURORA X7',
    version: '3.2',
    language: '英语',
    pages: 224,
    updated: '2025-05-16',
    status: '可用于评估',
  },
  {
    id: 3,
    name: 'CARGO_E2_维修手册_日本語.pdf',
    product: 'CARGO E2',
    version: '2.0',
    language: '日语',
    pages: 142,
    updated: '2025-05-12',
    status: '可用于评估',
  },
]

function Icon({
  name,
  size = 18,
  className = '',
}: {
  name: string
  size?: number
  className?: string
}) {
  const paths: Record<string, ReactNode> = {
    translate: (
      <>
        <path d="M5 8l4 4m-5 0 4-4 2-3M3 5h8M7 3v2m5 14 4-10 4 10m-6.8-3h5.6" />
      </>
    ),
    book: (
      <>
        <path d="M4 5.5A2.5 2.5 0 016.5 3H11v16H6.5A2.5 2.5 0 004 21V5.5zM20 5.5A2.5 2.5 0 0017.5 3H13v16h4.5A2.5 2.5 0 0120 21V5.5z" />
      </>
    ),
    upload: (
      <>
        <path d="M12 16V4m0 0L7 9m5-5 5 5" />
        <path d="M5 14v5h14v-5" />
      </>
    ),
    file: (
      <>
        <path d="M6 2.8h8l4 4V21H6z" />
        <path d="M14 3v5h4M9 13h6M9 17h4" />
      </>
    ),
    search: (
      <>
        <circle cx="11" cy="11" r="7" />
        <path d="M20 20l-4-4" />
      </>
    ),
    chevron: <path d="M9 6l6 6-6 6" />,
    close: (
      <>
        <path d="M6 6l12 12M18 6L6 18" />
      </>
    ),
    check: <path d="M5 12l4 4L19 6" />,
    alert: (
      <>
        <path d="M12 4L3 20h18L12 4z" />
        <path d="M12 9v5m0 3h.01" />
      </>
    ),
    clock: (
      <>
        <circle cx="12" cy="12" r="9" />
        <path d="M12 7v5l3 2" />
      </>
    ),
    more: (
      <>
        <circle cx="5" cy="12" r="1" fill="currentColor" stroke="none" />
        <circle cx="12" cy="12" r="1" fill="currentColor" stroke="none" />
        <circle cx="19" cy="12" r="1" fill="currentColor" stroke="none" />
      </>
    ),
    database: (
      <>
        <ellipse cx="12" cy="5" rx="8" ry="3" />
        <path d="M4 5v6c0 1.7 3.6 3 8 3s8-1.3 8-3V5M4 11v6c0 1.7 3.6 3 8 3s8-1.3 8-3v-6" />
      </>
    ),
    filter: <path d="M4 5h16l-6 7v6l-4 2v-8L4 5z" />,
    trash: (
      <>
        <path d="M4 7h16M9 7V4h6v3m3 0-1 14H7L6 7M10 11v6m4-6v6" />
      </>
    ),
    plus: <path d="M12 5v14M5 12h14" />,
    back: <path d="M19 12H5m6-6-6 6 6 6" />,
    download: (
      <>
        <path d="M12 3v12m0 0 5-5m-5 5-5-5" />
        <path d="M5 20h14" />
      </>
    ),
    zoomIn: (
      <>
        <circle cx="10.5" cy="10.5" r="6.5" />
        <path d="M15.5 15.5L21 21M10.5 7.5v6m-3-3h6" />
      </>
    ),
    zoomOut: (
      <>
        <circle cx="10.5" cy="10.5" r="6.5" />
        <path d="M15.5 15.5L21 21M7.5 10.5h6" />
      </>
    ),
    link: (
      <>
        <path d="M10 13a5 5 0 007.5.5l2-2a5 5 0 00-7-7l-1.2 1.2" />
        <path d="M14 11a5 5 0 00-7.5-.5l-2 2a5 5 0 007 7l1.2-1.2" />
      </>
    ),
    target: (
      <>
        <circle cx="12" cy="12" r="8" />
        <circle cx="12" cy="12" r="3" />
      </>
    ),
    lock: (
      <>
        <rect x="5" y="10" width="14" height="11" rx="2" />
        <path d="M8 10V7a4 4 0 018 0v3M12 14v3" />
      </>
    ),
  }
  return (
    <svg
      aria-hidden="true"
      className={className}
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.8"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      {paths[name]}
    </svg>
  )
}

function formatSize(bytes: number) {
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`
}

function FileDrop({
  file,
  onFile,
  onRemove,
  compact = false,
}: {
  file: UploadedFile | null
  onFile: (file: File) => void
  onRemove: () => void
  compact?: boolean
}) {
  const input = useRef<HTMLInputElement>(null)
  const [dragging, setDragging] = useState(false)

  const drop = (event: DragEvent) => {
    event.preventDefault()
    setDragging(false)
    const selected = event.dataTransfer.files[0]
    if (selected) onFile(selected)
  }

  if (file) {
    return (
      <div className="uploaded-file">
        <div className="file-icon">
          <Icon name="file" size={22} />
        </div>
        <div className="file-info">
          <strong>{file.name}</strong>
          <span>
            {file.size} · {file.pages} 页 · PDF
          </span>
        </div>
        <span className="valid-mark">
          <Icon name="check" size={14} /> 文件可用
        </span>
        <button className="icon-button" onClick={onRemove} aria-label="移除文件">
          <Icon name="trash" />
        </button>
      </div>
    )
  }

  return (
    <div
      className={`drop-zone ${compact ? 'compact' : ''} ${dragging ? 'dragging' : ''}`}
      onDragEnter={(e) => {
        e.preventDefault()
        setDragging(true)
      }}
      onDragOver={(e) => e.preventDefault()}
      onDragLeave={() => setDragging(false)}
      onDrop={drop}
      onClick={() => input.current?.click()}
    >
      <input
        ref={input}
        type="file"
        accept=".pdf,application/pdf"
        onChange={(e) => e.target.files?.[0] && onFile(e.target.files[0])}
      />
      <div className="upload-symbol">
        <Icon name="upload" size={22} />
      </div>
      <div>
        <p>
          拖拽 PDF 到这里，或 <button type="button">选择本地文件</button>
        </p>
        <span>仅支持 PDF，单个文件不超过 500 MB</span>
      </div>
    </div>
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
      </div>
    )
  }
  const labels = {
    completed: ['green', '已完成'],
    queued: ['gray', '排队中'],
    failed: ['red', '失败'],
  } as const
  return (
    <span className="plain-status">
      <span className={`status-dot ${labels[task.state][0]}`} />
      {labels[task.state][1]}
    </span>
  )
}

function LayoutStatus({ value, onAdjust }: { value: Task['layout']; onAdjust?: () => void }) {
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
          发现 3 处异常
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

function Sidebar({ page, setPage }: { page: Page; setPage: (page: Page) => void }) {
  return (
    <aside className="sidebar">
      <div className="brand">
        <div className="brand-mark">
          <Icon name="translate" size={20} />
        </div>
        <div>
          <strong>AutoLingua</strong>
          <span>文档智能翻译</span>
        </div>
      </div>
      <nav>
        <button
          className={page !== 'knowledge' ? 'active' : ''}
          onClick={() => setPage('workspace')}
        >
          <Icon name="translate" />
          翻译工作台
        </button>
        <button
          className={page === 'knowledge' ? 'active' : ''}
          onClick={() => setPage('knowledge')}
        >
          <Icon name="book" />
          知识库
        </button>
      </nav>
      <div className="side-footer">
        <div className="avatar">林</div>
        <div>
          <strong>林知远</strong>
          <span>产品文档组</span>
        </div>
        <Icon name="chevron" size={15} />
      </div>
    </aside>
  )
}

function Workspace({
  onOpenResult,
  onCompare,
  onOpenEvaluation,
}: {
  onOpenResult: () => void
  onCompare: () => void
  onOpenEvaluation: () => void
}) {
  const [file, setFile] = useState<UploadedFile | null>(null)
  const [error, setError] = useState('')
  const [selectedLanguages, setSelectedLanguages] = useState<string[]>([])
  const [languageSearch, setLanguageSearch] = useState('')
  const [tasks, setTasks] = useState(initialTasks)
  const [search, setSearch] = useState('')
  const [status, setStatus] = useState('全部状态')
  const [language, setLanguage] = useState('全部语言')
  const [toast, setToast] = useState('')
  const [showLayoutAdjustment, setShowLayoutAdjustment] = useState(false)

  const receiveFile = (selected: File) => {
    if (selected.type !== 'application/pdf' && !selected.name.toLowerCase().endsWith('.pdf')) {
      setError('不支持的文件格式，请选择 PDF 文件。')
      setFile(null)
      return
    }
    if (selected.size > 500 * 1024 * 1024) {
      setError('文件超过 500 MB，无法上传。请压缩文件后重新选择。')
      setFile(null)
      return
    }
    setError('')
    setFile({
      name: selected.name,
      size: formatSize(selected.size),
      pages: Math.max(12, Math.round(selected.size / 42000)),
    })
  }

  const toggleLanguage = (item: string) => {
    setSelectedLanguages((current) =>
      current.includes(item) ? current.filter((x) => x !== item) : [...current, item],
    )
  }

  const startTranslation = () => {
    if (!file || !selectedLanguages.length) return
    const now = new Date()
    const created = `今天 ${String(now.getHours()).padStart(2, '0')}:${String(now.getMinutes()).padStart(2, '0')}`
    const newTasks = selectedLanguages.map((item, index): Task => ({
      id: Date.now() + index,
      file: file.name,
      language: item,
      state: 'queued',
      progress: 0,
      layout: 'pending',
      created,
    }))
    setTasks([...newTasks, ...tasks])
    setFile(null)
    setSelectedLanguages([])
    setToast(`已创建 ${newTasks.length} 个翻译任务`)
    window.setTimeout(() => setToast(''), 2600)
  }

  const filtered = useMemo(
    () =>
      tasks.filter((task) => {
        const matchesSearch = task.file.toLowerCase().includes(search.toLowerCase())
        const stateNames: Record<string, Task['state']> = {
          进行中: 'processing',
          已完成: 'completed',
          排队中: 'queued',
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
          <span className="status-dot green" />
          翻译服务运行正常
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
        {error && (
          <div className="file-error">
            <Icon name="alert" />
            <div>
              <strong>文件无法上传</strong>
              <span>{error}</span>
            </div>
            <button onClick={() => setError('')}>重新选择</button>
          </div>
        )}

        <div className="configuration">
          <div className="config-source">
            <label>
              <span className="step small">2</span>源语言
            </label>
            <div className="detected-language">
              <span>中文（简体）</span>
              <em>自动识别</em>
            </div>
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
          <button
            className="primary-button"
            disabled={!file || selectedLanguages.length === 0}
            onClick={startTranslation}
          >
            开始翻译
            {selectedLanguages.length > 0 && <span>{selectedLanguages.length}</span>}
          </button>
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
                placeholder="搜索文件名"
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
                <option>失败</option>
              </select>
            </div>
          </div>
        </div>
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>文件名</th>
                <th>目标语言</th>
                <th>状态 / 进度</th>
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
                    <div className="table-file">
                      <span>
                        <Icon name="file" size={17} />
                      </span>
                      <strong title={task.file}>{task.file}</strong>
                    </div>
                  </td>
                  <td>{task.language}</td>
                  <td>
                    <StatusBadge task={task} />
                  </td>
                  <td>
                    <LayoutStatus
                      value={task.layout}
                      onAdjust={() => setShowLayoutAdjustment(true)}
                    />
                  </td>
                  <td>
                    {task.score ? (
                      <div className="score">
                        <b>{task.score}</b>
                        <span>/ 100</span>
                        <small>{task.source}</small>
                        <small className="score-method">人工参考逐段对齐</small>
                        <button className="score-reason-link" onClick={onOpenEvaluation}>
                          查看未满分原因
                        </button>
                      </div>
                    ) : (
                      <span className="awaiting">待评估</span>
                    )}
                  </td>
                  <td className="date">{task.created}</td>
                  <td>
                    {task.state === 'completed' ? (
                      <div className="task-actions">
                        <button className="text-action" onClick={onOpenResult}>
                          查看译文
                        </button>
                        <button className="text-action" onClick={onCompare}>
                          人工对比
                        </button>
                        {task.score && (
                          <button className="text-action" onClick={onOpenEvaluation}>
                            查看评估
                          </button>
                        )}
                      </div>
                    ) : (
                      <button className="text-action" disabled>
                        查看详情
                      </button>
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
      </section>
      {showLayoutAdjustment && (
        <LayoutAdjustmentModal
          onClose={() => setShowLayoutAdjustment(false)}
          onApplied={() => {
            setShowLayoutAdjustment(false)
            setToast('已提交版式调整，译文内容保持不变')
            window.setTimeout(() => setToast(''), 2600)
          }}
        />
      )}
    </main>
  )
}

type PendingReference = UploadedFile & {
  id: number
  language: string
  product: string
  version: string
  original: string
}

function KnowledgeBase() {
  const [items, setItems] = useState(kbInitial)
  const [pending, setPending] = useState<PendingReference[]>([])
  const [query, setQuery] = useState('')
  const [statusFilter, setStatusFilter] = useState('全部状态')
  const [message, setMessage] = useState('')
  const input = useRef<HTMLInputElement>(null)

  const receiveFiles = (files: FileList | File[]) => {
    const accepted: PendingReference[] = []
    Array.from(files).forEach((selected, index) => {
      if (selected.type !== 'application/pdf' && !selected.name.toLowerCase().endsWith('.pdf')) {
        setMessage(`${selected.name} 不是 PDF，已跳过。`)
        return
      }
      if (items.some((item) => item.name === selected.name)) {
        setMessage(`${selected.name} 已有记录，未覆盖现有版本。`)
        return
      }
      accepted.push({
        id: Date.now() + index,
        name: selected.name,
        size: formatSize(selected.size),
        pages: Math.max(8, Math.round(selected.size / 42000)),
        language: '英语',
        product: '',
        version: '',
        original: '',
      })
    })
    setPending((current) => [...current, ...accepted])
  }

  const updatePending = (id: number, field: keyof PendingReference, value: string) => {
    setPending((current) =>
      current.map((item) => (item.id === id ? { ...item, [field]: value } : item)),
    )
  }

  const saveReferences = () => {
    const ready = pending.filter((item) => item.product && item.version && item.original)
    if (!ready.length) return
    const savedIds = ready.map((item) => item.id)
    setItems([
      ...ready.map((item) => ({
        id: item.id,
        name: item.name,
        product: item.product,
        version: item.version,
        language: item.language,
        pages: item.pages,
        updated: new Date().toISOString().slice(0, 10),
        status: '解析中' as const,
      })),
      ...items,
    ])
    setPending((current) => current.filter((item) => !ready.includes(item)))
    setMessage(`${ready.length} 份文档已保存，正在解析与建立索引。`)
    window.setTimeout(() => {
      setItems((current) =>
        current.map((item) =>
          savedIds.includes(item.id) ? { ...item, status: '可用于评估' } : item,
        ),
      )
      setMessage(`${ready.length} 份文档解析完成，现在可用于后续评估。`)
    }, 2200)
  }

  const filteredItems = items.filter((item) => {
    const matches = `${item.name}${item.product}${item.version}${item.language}`
      .toLowerCase()
      .includes(query.toLowerCase())
    return matches && (statusFilter === '全部状态' || statusFilter === item.status)
  })
  const allReady =
    pending.length > 0 && pending.every((item) => item.product && item.version && item.original)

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

      <section className="card kb-upload">
        <div className="section-heading">
          <div>
            <span className="step">
              <Icon name="plus" size={17} />
            </span>
            <h2>上传参考译文</h2>
          </div>
          <span>支持多选；上传后需确认匹配信息才能入库</span>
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
                <strong>待入库文档</strong>
                <span>{pending.length} 份文件</span>
              </div>
              <button className="primary-button" disabled={!allReady} onClick={saveReferences}>
                保存并入库
              </button>
            </div>
            {pending.map((item) => {
              const complete = item.product && item.version && item.original
              return (
                <div className="pending-row" key={item.id}>
                  <div className="pending-file">
                    <div className="file-icon">
                      <Icon name="file" size={19} />
                    </div>
                    <div>
                      <strong>{item.name}</strong>
                      <span>
                        {item.size} · {item.pages} 页
                      </span>
                    </div>
                  </div>
                  <label>
                    识别语言
                    <select
                      value={item.language}
                      onChange={(e) => updatePending(item.id, 'language', e.target.value)}
                    >
                      {languages.map((option) => (
                        <option key={option}>{option}</option>
                      ))}
                    </select>
                  </label>
                  <label>
                    产品 / 车型
                    <input
                      value={item.product}
                      onChange={(e) => updatePending(item.id, 'product', e.target.value)}
                      placeholder="必填"
                    />
                  </label>
                  <label>
                    内容版本
                    <input
                      value={item.version}
                      onChange={(e) => updatePending(item.id, 'version', e.target.value)}
                      placeholder="必填"
                    />
                  </label>
                  <label>
                    关联原说明书
                    <select
                      value={item.original}
                      onChange={(e) => updatePending(item.id, 'original', e.target.value)}
                    >
                      <option value="">请选择</option>
                      <option>AURORA_X7_用户手册_v3.2.pdf</option>
                      <option>NEO_S5_车主手册_2024.pdf</option>
                    </select>
                  </label>
                  <div className={complete ? 'kb-state ready' : 'kb-state missing'}>
                    {complete ? <Icon name="check" size={13} /> : <Icon name="alert" size={13} />}
                    {complete ? '校验通过' : '待补充'}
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
              )
            })}
            <p className="pending-note">
              文档用途默认为“人工参考译文”。保存后将执行解析与索引，成功后才可用于评估。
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
              <select>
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
                  <td className="linked-original">{item.product.replace(' ', '_')}_用户手册.pdf</td>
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
                    <button className="text-action">查看文档</button>
                    <button className="more-button">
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

function ReferenceModal({ onClose, onStart }: { onClose: () => void; onStart: () => void }) {
  const [file, setFile] = useState<UploadedFile | null>(null)
  const [error, setError] = useState('')
  const receive = (selected: File) => {
    if (selected.type !== 'application/pdf' && !selected.name.toLowerCase().endsWith('.pdf')) {
      setError('文件格式不支持，请上传 PDF。')
      setFile(null)
      return
    }
    if (selected.name.includes('中文') || selected.name.toLowerCase().includes('_zh')) {
      setError('检测语言为中文，与当前目标语言“德语”不一致。')
      setFile({
        name: selected.name,
        size: formatSize(selected.size),
        pages: Math.max(8, Math.round(selected.size / 42000)),
      })
      return
    }
    setError('')
    setFile({
      name: selected.name,
      size: formatSize(selected.size),
      pages: Math.max(8, Math.round(selected.size / 42000)),
    })
  }
  return (
    <div className="modal-backdrop" onMouseDown={onClose}>
      <div className="modal" onMouseDown={(event) => event.stopPropagation()}>
        <div className="modal-header">
          <div>
            <h2>上传人工参考译文</h2>
            <p>新参考将生成新的评估版本，历史结果会保留</p>
          </div>
          <button className="icon-button" onClick={onClose}>
            <Icon name="close" />
          </button>
        </div>
        <div className="comparison-context">
          <div>
            <span>当前原文件</span>
            <strong>NEO_S5_车主手册_2024.pdf</strong>
          </div>
          <div>
            <span>目标语言</span>
            <strong>德语</strong>
          </div>
          <div>
            <span>机器译文版本</span>
            <strong>v1.2 · 2025-05-19</strong>
          </div>
        </div>
        <FileDrop file={file} onFile={receive} onRemove={() => setFile(null)} />
        {file && !error && (
          <div className="validation-success">
            <Icon name="check" size={16} />
            语言校验通过：德语 · 共 {file.pages} 页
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
          人工译文可以与原文分页不同，系统将按内容对齐评估。上传文件默认不会加入共享知识库。
        </div>
        <div className="modal-footer">
          <button className="secondary-button" onClick={onClose}>
            取消
          </button>
          <button className="primary-button" disabled={!file || !!error} onClick={onStart}>
            开始对比
          </button>
        </div>
      </div>
    </div>
  )
}

function LayoutAdjustmentModal({
  onClose,
  onApplied,
}: {
  onClose: () => void
  onApplied: () => void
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

  const apply = () => {
    if (!selectedCount) return
    setProcessing(true)
    window.setTimeout(onApplied, 1400)
  }

  return (
    <div className="modal-backdrop" onMouseDown={processing ? undefined : onClose}>
      <div className="modal layout-adjust-modal" onMouseDown={(event) => event.stopPropagation()}>
        <div className="modal-header">
          <div>
            <h2>版式调整</h2>
            <p>放宽排版参数以修复 3 处异常</p>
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
          <span>文字溢出 1 处</span>
          <span>图文偏移 1 处</span>
          <span>表格内容重叠 1 处</span>
        </div>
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

function DocumentPage({
  translated = false,
  issue = false,
  deductions = false,
}: {
  translated?: boolean
  issue?: boolean
  deductions?: boolean
}) {
  return (
    <article className="document-page">
      <div className="doc-brand">NEO</div>
      <h3>{translated ? 'SICHERHEIT UND FAHRBETRIEB' : '安全与驾驶'}</h3>
      <div className="doc-rule" />
      <h4>{translated ? '2.3 Fahrerassistenzsystem' : '2.3 驾驶辅助系统'}</h4>
      <p>
        {translated
          ? 'Das Fahrerassistenzsystem unterstützt Sie bei langen Fahrten. Es ersetzt jedoch nicht die Aufmerksamkeit des Fahrers.'
          : '驾驶辅助系统可在长途驾驶过程中为您提供支持，但不能替代驾驶员的持续观察与判断。'}
      </p>
      <div className="manual-figure">
        <div className="car-shape">
          <span />
          <i />
        </div>
        <div className="sensor-lines">
          <i />
          <i />
          <i />
        </div>
      </div>
      <div className={issue ? 'doc-callout issue-highlight' : 'doc-callout'}>
        {deductions && <span className="deduction-pin">1</span>}
        <Icon name="alert" size={17} />
        <p>
          <b>{translated ? 'WARNUNG' : '警告'}</b>
          {translated
            ? ' Halten Sie stets einen sicheren Abstand zum vorausfahrenden Fahrzeug.'
            : ' 请始终与前方车辆保持安全距离，并根据道路情况及时接管车辆。'}
        </p>
      </div>
      <h4 className={deductions ? 'deduction-anchor terminology' : ''}>
        {deductions && <span className="deduction-pin">2</span>}
        {translated ? 'Aktivierungsbedingungen' : '启用条件'}
      </h4>
      <ul className={deductions ? 'deduction-anchor unit' : ''}>
        {deductions && <span className="deduction-pin">3</span>}
        <li>
          {translated
            ? 'Die Fahrzeuggeschwindigkeit beträgt 30–120 km/h.'
            : '车辆速度处于 30–120 km/h 范围内。'}
        </li>
        <li>{translated ? 'Die Fahrertür ist geschlossen.' : '驾驶员侧车门已关闭。'}</li>
        <li>{translated ? 'Der Sicherheitsgurt ist angelegt.' : '驾驶员安全带已系好。'}</li>
      </ul>
      <footer>NEO S5 · {translated ? 'Benutzerhandbuch' : '车主手册'}</footer>
    </article>
  )
}

function TranslationResult({
  onBack,
  onEvaluation,
  deductionFocusRun,
}: {
  onBack: () => void
  onEvaluation: () => void
  deductionFocusRun: number
}) {
  const [synced, setSynced] = useState(true)
  const [zoom, setZoom] = useState(90)
  const [showModal, setShowModal] = useState(false)
  const [showLayoutAdjustment, setShowLayoutAdjustment] = useState(false)
  const [layoutToast, setLayoutToast] = useState(false)
  const [issueFocused, setIssueFocused] = useState(false)
  const [deductionMode, setDeductionMode] = useState(false)
  const [activeDeduction, setActiveDeduction] = useState(1)
  const [mobilePane, setMobilePane] = useState<'source' | 'translation'>('source')
  const left = useRef<HTMLDivElement>(null)
  const right = useRef<HTMLDivElement>(null)
  const locking = useRef(false)

  const syncScroll = (source: 'left' | 'right', event: UIEvent<HTMLDivElement>) => {
    if (!synced || locking.current) return
    const from = event.currentTarget
    const target = source === 'left' ? right.current : left.current
    if (!target) return
    locking.current = true
    const progress = from.scrollTop / Math.max(1, from.scrollHeight - from.clientHeight)
    target.scrollTop = progress * (target.scrollHeight - target.clientHeight)
    window.setTimeout(() => (locking.current = false), 30)
  }

  const locateIssue = () => {
    setIssueFocused(true)
    if (left.current) left.current.scrollTop = 270
    if (right.current) right.current.scrollTop = 270
  }

  useEffect(() => {
    if (!deductionFocusRun) return
    setDeductionMode(true)
    setIssueFocused(true)
    setActiveDeduction(1)
    window.setTimeout(() => {
      if (left.current) left.current.scrollTop = 250
      if (right.current) right.current.scrollTop = 250
    }, 50)
  }, [deductionFocusRun])

  const locateDeduction = (index: number) => {
    setActiveDeduction(index)
    const positions = [250, 760, 920]
    if (left.current) left.current.scrollTop = positions[index - 1]
    if (right.current) right.current.scrollTop = positions[index - 1]
  }

  return (
    <main className="main reader-main">
      <header className="result-header">
        <button className="back-button" onClick={onBack}>
          <Icon name="back" size={17} />
          返回任务列表
        </button>
        <div className="result-title">
          <div>
            <h1>NEO_S5_车主手册_2024.pdf</h1>
            <span className="complete-pill">
              <Icon name="check" size={12} />
              翻译完成
            </span>
          </div>
          <p>创建于昨天 16:08 · 机器译文 v1.2</p>
        </div>
        <select className="language-switch">
          <option>德语</option>
          <option>法语</option>
        </select>
        <button className="secondary-button" onClick={() => setShowModal(true)}>
          上传人工译文
        </button>
        <button className="primary-button">
          <Icon name="download" size={16} />
          下载译文
        </button>
      </header>

      <div className="reader-toolbar">
        <div className="toolbar-group">
          <button
            className={synced ? 'toggle-control active' : 'toggle-control'}
            onClick={() => setSynced(!synced)}
          >
            <span />
            同步滚动
          </button>
          {!synced && (
            <button className="restore-sync" onClick={() => setSynced(true)}>
              <Icon name="link" size={14} />
              恢复同步
            </button>
          )}
        </div>
        <div className="mobile-pane-switch">
          <button
            className={mobilePane === 'source' ? 'active' : ''}
            onClick={() => setMobilePane('source')}
          >
            原文
          </button>
          <button
            className={mobilePane === 'translation' ? 'active' : ''}
            onClick={() => setMobilePane('translation')}
          >
            译文
          </button>
        </div>
        <div className="toolbar-group">
          <button>适合宽度</button>
          <button onClick={() => setZoom(Math.max(60, zoom - 10))}>
            <Icon name="zoomOut" size={16} />
          </button>
          <span className="zoom-value">{zoom}%</span>
          <button onClick={() => setZoom(Math.min(130, zoom + 10))}>
            <Icon name="zoomIn" size={16} />
          </button>
        </div>
      </div>

      <div className="layout-alert">
        <div>
          <Icon name="alert" size={17} />
          <span>
            <strong>发现 3 处版式问题</strong>译文第 42 页存在文字溢出，另有 2 处图文偏移
          </span>
        </div>
        <div className="layout-alert-actions">
          <button onClick={locateIssue}>查看问题</button>
          <button className="layout-adjust-button" onClick={() => setShowLayoutAdjustment(true)}>
            版式调整
          </button>
        </div>
      </div>
      {deductionMode && (
        <div className="deduction-navigator">
          <div>
            <Icon name="target" size={17} />
            <span>
              <strong>正在定位未满分位置</strong>3 个扣分问题已在原文和译文中同步标记
            </span>
          </div>
          <div className="deduction-nav-actions">
            {[
              ['1', '漏译'],
              ['2', '术语'],
              ['3', '数字单位'],
            ].map(([number, label]) => (
              <button
                key={number}
                className={activeDeduction === Number(number) ? 'active' : ''}
                onClick={() => locateDeduction(Number(number))}
              >
                {number} · {label}
              </button>
            ))}
            <button className="close-deductions" onClick={() => setDeductionMode(false)}>
              <Icon name="close" size={14} />
            </button>
          </div>
        </div>
      )}

      <section className="reader-grid">
        <div className={`reader-pane ${mobilePane !== 'source' ? 'mobile-hidden' : ''}`}>
          <div className="pane-heading">
            <strong>原文</strong>
            <div>
              <button>‹</button>
              <span>
                <b>42</b> / 186
              </span>
              <button>›</button>
            </div>
          </div>
          <div className="document-scroll" ref={left} onScroll={(e) => syncScroll('left', e)}>
            <div style={{ width: `${zoom}%` }}>
              <DocumentPage issue={issueFocused} deductions={deductionMode} />
              <DocumentPage />
            </div>
            <div className="page-loading">
              <span className="loading-ring" />
              正在加载下一页…
            </div>
          </div>
        </div>
        <div className={`reader-pane ${mobilePane !== 'translation' ? 'mobile-hidden' : ''}`}>
          <div className="pane-heading">
            <strong>译文</strong>
            <div>
              <button>‹</button>
              <span>
                <b>44</b> / 190
              </span>
              <button>›</button>
            </div>
          </div>
          <div className="document-scroll" ref={right} onScroll={(e) => syncScroll('right', e)}>
            <div style={{ width: `${zoom}%` }}>
              <DocumentPage translated issue={issueFocused} deductions={deductionMode} />
              <div className="mapping-missing">
                <Icon name="link" size={22} />
                <strong>此处暂无对应内容</strong>
                <span>继续滚动可查看后续已匹配内容，不会跳转到错误位置。</span>
              </div>
              <DocumentPage translated />
            </div>
          </div>
        </div>
      </section>
      <div className="reader-footnote">
        {synced ? '已按对应内容同步定位，左右分页可能不同' : '同步已关闭，两侧可独立滚动'}
      </div>
      {showModal && (
        <ReferenceModal
          onClose={() => setShowModal(false)}
          onStart={() => {
            setShowModal(false)
            onEvaluation()
          }}
        />
      )}
      {showLayoutAdjustment && (
        <LayoutAdjustmentModal
          onClose={() => setShowLayoutAdjustment(false)}
          onApplied={() => {
            setShowLayoutAdjustment(false)
            setLayoutToast(true)
            window.setTimeout(() => setLayoutToast(false), 2600)
          }}
        />
      )}
      {layoutToast && (
        <div className="toast">
          <Icon name="lock" size={16} />
          版式调整已提交，译文内容保持锁定
        </div>
      )}
    </main>
  )
}

const issues = [
  {
    id: 1,
    type: '漏译',
    severity: '严重',
    location: '原文第 42 页 · 段落 3',
    title: '安全警告中的接管要求未完整翻译',
    explanation: '机器译文遗漏了“根据道路情况及时接管车辆”，可能影响安全操作理解。',
    source: '请始终与前方车辆保持安全距离，并根据道路情况及时接管车辆。',
    machine: 'Halten Sie stets einen sicheren Abstand zum vorausfahrenden Fahrzeug.',
    human:
      'Halten Sie stets einen sicheren Abstand zum vorausfahrenden Fahrzeug und übernehmen Sie die Kontrolle entsprechend der Straßensituation.',
  },
  {
    id: 2,
    type: '术语',
    severity: '一般',
    location: '原文第 68 页 · 表格 2',
    title: '“能量回收”术语与项目词库不一致',
    explanation: '建议使用项目指定术语 Rekuperation，当前译法不影响基本理解。',
    source: '能量回收强度可设置为三个等级。',
    machine: 'Die Energierückgewinnung kann in drei Stufen eingestellt werden.',
    human: 'Die Rekuperation kann auf drei Stufen eingestellt werden.',
  },
  {
    id: 3,
    type: '数字单位',
    severity: '一般',
    location: '原文第 103 页 · 段落 1',
    title: '充电功率单位前后空格不规范',
    explanation: '数值与单位之间应保留空格，以符合目标语言排版规范。',
    source: '最大充电功率为 150kW。',
    machine: 'Die maximale Ladeleistung beträgt 150kW.',
    human: 'Die maximale Ladeleistung beträgt 150 kW.',
  },
]

function Evaluation({
  onBack,
  onResult,
  onLocateDeductions,
  processingRun,
}: {
  onBack: () => void
  onResult: () => void
  onLocateDeductions: () => void
  processingRun: number
}) {
  const [filter, setFilter] = useState('全部')
  const [selected, setSelected] = useState(issues[0])
  const [reviews, setReviews] = useState<Record<number, string>>({})
  const [version, setVersion] = useState('评估 v2 · 人工参考')
  const [processing, setProcessing] = useState(false)
  const [compareProgress, setCompareProgress] = useState(0)
  const noReference = version.includes('自动评估')
  const visible = issues.filter((issue) => filter === '全部' || issue.type === filter)

  useEffect(() => {
    if (!processingRun) return
    setProcessing(true)
    setCompareProgress(12)
    const alignment = window.setTimeout(() => setCompareProgress(58), 550)
    const evaluation = window.setTimeout(() => setCompareProgress(86), 1250)
    const finish = window.setTimeout(() => {
      setCompareProgress(100)
      setProcessing(false)
    }, 2200)
    return () => {
      window.clearTimeout(alignment)
      window.clearTimeout(evaluation)
      window.clearTimeout(finish)
    }
  }, [processingRun])

  if (processing) {
    return (
      <main className="main evaluation-main">
        <header className="result-header evaluation-header">
          <button className="back-button" onClick={onBack}>
            <Icon name="back" size={17} />
            返回任务
          </button>
          <div className="result-title">
            <div>
              <h1>NEO_S5_车主手册_2024.pdf</h1>
              <span className="language-pill">德语</span>
            </div>
            <p>正在生成新评估版本</p>
          </div>
        </header>
        <section className="comparison-progress-card">
          <div className="comparison-spinner">
            <Icon name="translate" size={28} />
          </div>
          <h2>正在对齐并评估译文</h2>
          <p>人工译文与原文分页可以不同，系统正在按对应内容建立映射。</p>
          <div className="large-progress">
            <span style={{ width: `${compareProgress}%` }} />
          </div>
          <strong>{compareProgress}%</strong>
          <div className="progress-stages">
            <span className="done">
              <Icon name="check" size={14} />
              文件校验
            </span>
            <i />
            <span className={compareProgress >= 58 ? 'done' : 'active'}>
              {compareProgress >= 58 ? <Icon name="check" size={14} /> : <span />}
              内容对齐
            </span>
            <i />
            <span className={compareProgress >= 86 ? 'active' : ''}>
              <span />
              质量评估
            </span>
          </div>
          <small>可以离开此页面，任务将在后台继续处理。</small>
        </section>
      </main>
    )
  }

  return (
    <main className="main evaluation-main">
      <header className="result-header evaluation-header">
        <button className="back-button" onClick={onBack}>
          <Icon name="back" size={17} />
          返回任务
        </button>
        <div className="result-title">
          <div>
            <h1>NEO_S5_车主手册_2024.pdf</h1>
            <span className="language-pill">德语</span>
          </div>
          <p>对比评估 · 机器译文 v1.2</p>
        </div>
        <select value={version} onChange={(e) => setVersion(e.target.value)}>
          <option>评估 v2 · 人工参考</option>
          <option>评估 v1 · 自动评估</option>
        </select>
        <button className="secondary-button" onClick={onResult}>
          查看双栏文档
        </button>
      </header>

      <section className="summary-grid">
        <div className="score-summary">
          <span>质量评分</span>
          <strong>
            {noReference ? '89' : '94'}
            <small>/100</small>
          </strong>
          <em>较上一版本 +5</em>
        </div>
        <div className="summary-item">
          <span>参考来源</span>
          <strong>{noReference ? '无人工参考' : '本次上传'}</strong>
          <small>{noReference ? '自动质量评估' : 'NEO_S5_人工译文_DE.pdf'}</small>
        </div>
        <div className="summary-item">
          <span>对齐覆盖率</span>
          <strong>{noReference ? '—' : '96.8%'}</strong>
          <small>{noReference ? '未执行人工对齐' : '182 / 188 个内容段'}</small>
        </div>
        <div className="summary-item">
          <span>待复核问题</span>
          <strong>3</strong>
          <small>1 严重 · 2 一般</small>
        </div>
        <div className="summary-item">
          <span>版式结果</span>
          <strong className="warning-text">3 处异常</strong>
          <small>与质量评分独立</small>
        </div>
      </section>

      <div className="source-banner">
        <Icon name={noReference ? 'alert' : 'file'} size={18} />
        <div>
          <strong>
            {noReference ? '未使用人工参考译文，本结果为自动质量评估' : '人工参考译文'}
          </strong>
          <span>
            {noReference
              ? '判断依据来自术语库、数字一致性、语义完整度及语言规范。'
              : 'NEO_S5_人工译文_DE.pdf · 192 页 · 上传于今天 11:32'}
          </span>
        </div>
      </div>
      <section className="score-explanation-card">
        <div className="score-method-block">
          <span>评分对比方法</span>
          <strong>{noReference ? '自动质量规则综合评估' : '人工参考译文逐段对齐对比'}</strong>
          <p>
            {noReference
              ? '基于语义完整度、术语库、数字单位一致性与目标语言规范进行检测。'
              : '按对应内容对齐原文、机器译文和人工参考，不要求三份文档页码一致。'}
          </p>
        </div>
        <div className="score-deductions">
          <div className="deduction-heading">
            <div>
              <span>未获得满分的原因</span>
              <strong>共扣 6 分</strong>
            </div>
            <button onClick={onLocateDeductions}>
              <Icon name="target" size={15} />
              一键定位全部扣分位置
            </button>
          </div>
          <div className="deduction-items">
            <div>
              <span className="deduction-index">1</span>
              <p>
                <strong>漏译</strong>
                安全警告缺少“及时接管车辆”
              </p>
              <b>-3</b>
            </div>
            <div>
              <span className="deduction-index">2</span>
              <p>
                <strong>术语</strong>
                “能量回收”未使用项目指定术语
              </p>
              <b>-2</b>
            </div>
            <div>
              <span className="deduction-index">3</span>
              <p>
                <strong>数字单位</strong>
                150 kW 的单位空格不规范
              </p>
              <b>-1</b>
            </div>
          </div>
        </div>
      </section>

      <section className="assessment-layout">
        <aside className="issue-panel">
          <div className="issue-panel-head">
            <div>
              <strong>问题列表</strong>
              <span>{issues.length}</span>
            </div>
            <div className="issue-filters">
              {['全部', '漏译', '语义', '术语', '数字单位'].map((item) => (
                <button
                  className={filter === item ? 'active' : ''}
                  onClick={() => setFilter(item)}
                  key={item}
                >
                  {item}
                </button>
              ))}
            </div>
          </div>
          <div className="issue-list">
            {visible.map((issue) => (
              <button
                key={issue.id}
                className={selected.id === issue.id ? 'issue-card selected' : 'issue-card'}
                onClick={() => setSelected(issue)}
              >
                <div>
                  <span className={`issue-type type-${issue.type}`}>{issue.type}</span>
                  <span className={issue.severity === '严重' ? 'severity high' : 'severity'}>
                    {issue.severity}
                  </span>
                  <span className="review-state">{reviews[issue.id] || '待复核'}</span>
                </div>
                <strong>{issue.title}</strong>
                <small>{issue.location}</small>
              </button>
            ))}
            {visible.length === 0 && (
              <div className="no-issues">
                <Icon name="check" size={24} />
                <strong>已评估范围内未发现问题</strong>
                <span>这不代表译文绝对正确</span>
              </div>
            )}
          </div>
        </aside>
        <div className="issue-detail">
          <div className="detail-head">
            <div>
              <span className={`issue-type type-${selected.type}`}>{selected.type}</span>
              <h2>{selected.title}</h2>
              <p>{selected.location}</p>
            </div>
            <button className="locate-button" onClick={onResult}>
              <Icon name="target" size={15} />
              在文档中定位
            </button>
          </div>
          <div className="difference-note">
            <Icon name="alert" size={17} />
            <div>
              <strong>差异解释</strong>
              <p>{selected.explanation}</p>
            </div>
          </div>
          <div className="excerpt-block source">
            <label>原文</label>
            <p>{selected.source}</p>
          </div>
          <div className="excerpt-block machine">
            <label>机器译文</label>
            <p>{selected.machine}</p>
            <mark>{selected.id === 1 ? '缺少对应内容' : '建议复核高亮内容'}</mark>
          </div>
          {!noReference ? (
            <div className="excerpt-block human">
              <label>人工参考</label>
              <p>{selected.human}</p>
            </div>
          ) : (
            <div className="judgement-basis">
              <strong>判断依据</strong>
              <p>原文语义覆盖检测、安全信息完整性规则与目标语言表达规范。</p>
            </div>
          )}
          <div className="review-actions">
            <span>复核结论将保留在当前评估版本中</span>
            <div>
              {['非问题', '待复核', '确认问题'].map((item) => (
                <button
                  key={item}
                  className={reviews[selected.id] === item ? 'active' : ''}
                  onClick={() => setReviews({ ...reviews, [selected.id]: item })}
                >
                  {item === '确认问题' && <Icon name="check" size={14} />}
                  {item}
                </button>
              ))}
            </div>
          </div>
        </div>
      </section>
      <p className="score-policy">复核操作暂不自动重算质量评分；是否重算由后续评分方案定义。</p>
    </main>
  )
}

export default function App() {
  const [page, setPage] = useState<Page>('workspace')
  const [showWorkspaceCompare, setShowWorkspaceCompare] = useState(false)
  const [processingRun, setProcessingRun] = useState(0)
  const [deductionFocusRun, setDeductionFocusRun] = useState(0)
  const workspaceScroll = useRef(0)

  const leaveWorkspace = (destination: Page) => {
    workspaceScroll.current = window.scrollY
    setPage(destination)
    window.scrollTo(0, 0)
  }

  const returnToWorkspace = () => {
    setPage('workspace')
    window.requestAnimationFrame(() => window.scrollTo(0, workspaceScroll.current))
  }

  const startComparison = () => {
    setShowWorkspaceCompare(false)
    setProcessingRun((current) => current + 1)
    setPage('evaluation')
    window.scrollTo(0, 0)
  }

  return (
    <div className="app-shell">
      <Sidebar page={page} setPage={setPage} />
      <div className={page === 'workspace' ? 'page-stage' : 'page-stage hidden'}>
        <Workspace
          onOpenResult={() => leaveWorkspace('result')}
          onCompare={() => {
            workspaceScroll.current = window.scrollY
            setShowWorkspaceCompare(true)
          }}
          onOpenEvaluation={() => leaveWorkspace('evaluation')}
        />
      </div>
      <div className={page === 'knowledge' ? 'page-stage' : 'page-stage hidden'}>
        <KnowledgeBase />
      </div>
      <div className={page === 'result' ? 'page-stage' : 'page-stage hidden'}>
        <TranslationResult
          onBack={returnToWorkspace}
          deductionFocusRun={deductionFocusRun}
          onEvaluation={() => {
            setProcessingRun((current) => current + 1)
            setPage('evaluation')
          }}
        />
      </div>
      <div className={page === 'evaluation' ? 'page-stage' : 'page-stage hidden'}>
        <Evaluation
          onBack={returnToWorkspace}
          onResult={() => setPage('result')}
          onLocateDeductions={() => {
            setDeductionFocusRun((current) => current + 1)
            setPage('result')
            window.scrollTo(0, 0)
          }}
          processingRun={processingRun}
        />
      </div>
      {showWorkspaceCompare && (
        <ReferenceModal onClose={() => setShowWorkspaceCompare(false)} onStart={startComparison} />
      )}
    </div>
  )
}

export { Icon, FileDrop, languages };
