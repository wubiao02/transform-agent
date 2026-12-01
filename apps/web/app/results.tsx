'use client'

import { UIEvent, useEffect, useRef, useState } from 'react'
import { Icon } from './prototype'
import { api, dateLabel, errorText, Evaluation, Issue, Task, pageScopeLabel, translationPages } from './api'
import { CheckIssues } from './checks'
import { TaskIdentifier } from './task-id'

export function TranslationResult({ task: initialTask, initialPage, onBack, onCompare, onEvaluate, onLayout }: {
  task: Task; initialPage: number; onBack: () => void; onCompare: () => void; onEvaluate: () => void; onLayout: (task: Task) => void
}) {
  const [task, setTask] = useState(initialTask)
  const [error, setError] = useState('')
  const [showChecks, setShowChecks] = useState(false)
  const [showRuleChecks, setShowRuleChecks] = useState(false)
  const [synced, setSynced] = useState(true)
  const [zoom, setZoom] = useState(90)
  const [pages, setPages] = useState({ source: initialPage, translation: initialPage })
  const [mobilePane, setMobilePane] = useState<'source' | 'translation'>('source')
  const [imageVersion] = useState(() => Date.now())
  const [imageErrors, setImageErrors] = useState<Record<string, boolean>>({})
  const left = useRef<HTMLDivElement>(null)
  const right = useRef<HTMLDivElement>(null)
  const locking = useRef(false)

  useEffect(() => {
    const controller = new AbortController()
    const load = () => api<Task>(`/manuals/tasks/${initialTask.id}`, { signal: controller.signal })
      .then(setTask).catch(error => { if (!controller.signal.aborted) setError(errorText(error)) })
    void load()
    const interval = window.setInterval(load, 3000)
    return () => { controller.abort(); window.clearInterval(interval) }
  }, [initialTask.id])

  const syncScroll = (source: 'left' | 'right', event: UIEvent<HTMLDivElement>) => {
    if (!synced || locking.current) return
    const from = event.currentTarget
    const target = source === 'left' ? right.current : left.current
    if (!target) return
    locking.current = true
    target.scrollTop = from.scrollTop / Math.max(1, from.scrollHeight - from.clientHeight) * (target.scrollHeight - target.clientHeight)
    requestAnimationFrame(() => { locking.current = false })
  }
  const changePage = (pane: 'source' | 'translation', number: number) => {
    const next = Math.max(1, Math.min(task.pages, number))
    setPages(current => synced ? { source: next, translation: next } : { ...current, [pane]: next })
    if (left.current) left.current.scrollTop = 0
    if (right.current) right.current.scrollTop = 0
  }
  const complete = task.state === 'completed'
  const stateLabel = complete ? '翻译完成' : task.state === 'failed' ? '翻译失败' : task.state === 'paused' ? '已暂停' : task.state === 'pausing' ? '暂停中' : task.state === 'queued' ? '排队中' : `${task.progress}%`

  return <main className="main reader-main">
    <header className="result-header">
      <button className="back-button" onClick={onBack}><Icon name="back" size={17} />返回任务列表</button>
      <div className="result-title"><div><h1>{task.file}</h1><span className="complete-pill"><Icon name={complete ? 'check' : 'clock'} size={12} />{stateLabel}</span></div><p>创建于 {dateLabel(task.created_at)} · {task.demo ? '演示译文' : task.model_provider === 'ollama' ? `本地 Ollama · ${task.model_name}` : '机器译文'} · {pageScopeLabel(task)}</p><TaskIdentifier id={task.id} /></div>
      <span className="language-switch">{task.source_language_label || '自动识别'} → {task.language}</span>
      <button className="secondary-button" disabled={!complete} onClick={onCompare}>上传人工译文</button>
      {complete ? <a className="primary-button" href={`/api/manuals/tasks/${task.id}/download`}><Icon name="download" size={16} />下载译文</a> : <button className="primary-button" disabled><Icon name="download" size={16} />下载译文</button>}
    </header>
    <div className="reader-toolbar">
      <div className="toolbar-group"><button className={synced ? 'toggle-control active' : 'toggle-control'} onClick={() => { setSynced(!synced); if (!synced) setPages({ source: pages.source, translation: pages.source }) }}><span />同步滚动</button>{!synced && <button className="restore-sync" onClick={() => { setSynced(true); setPages({ source: pages.source, translation: pages.source }) }}><Icon name="link" size={14} />恢复同步</button>}</div>
      <div className="mobile-pane-switch"><button className={mobilePane === 'source' ? 'active' : ''} onClick={() => setMobilePane('source')}>原文</button><button className={mobilePane === 'translation' ? 'active' : ''} onClick={() => setMobilePane('translation')}>译文</button></div>
      <div className="toolbar-group"><button onClick={() => setZoom(100)}>适合宽度</button><button aria-label="缩小" onClick={() => setZoom(Math.max(60, zoom - 10))}><Icon name="zoomOut" size={16} /></button><span className="zoom-value">{zoom}%</span><button aria-label="放大" onClick={() => setZoom(Math.min(130, zoom + 10))}><Icon name="zoomIn" size={16} /></button></div>
    </div>
    {error && <div className="validation-error" role="alert">{error}</div>}
    {!complete && <div className="live-preview-status" role="status">已处理 {task.completed_pages ?? 0} / {translationPages(task)} 页，完成一页即可查看一页。当前页面会自动更新，整份 PDF 完成后可下载。</div>}
    {task.state === 'failed' && <div className="validation-error" role="alert">{task.error} 已完成的页面仍可查看。</div>}
    {translationPages(task) < task.pages && <div className="layout-alert"><Icon name="file" size={17} /><span>本任务仅翻译前 {translationPages(task)} 页；导出保留完整 {task.pages} 页，其余页面保留原文。</span></div>}
    {task.demo && <div className="layout-alert"><Icon name="alert" size={17} /><span>当前使用演示模型，未配置的文本会原样标注；此文件不能作为正式译文交付。</span></div>}
    {task.layout_issue_count > 0 && <div className="layout-alert"><div><Icon name="alert" size={17} /><span><strong>版式检查：{task.layout_issue_count} 项记录</strong>等价数量表达及修正后通过验证的段落不列出。这里只保留需人工判断的数字、译文及文本框问题；展开可查看原因和修正次数。</span></div><div className="layout-alert-actions"><button aria-expanded={showChecks} onClick={() => setShowChecks(!showChecks)}>{showChecks ? '收起检查记录' : '查看检查记录'}</button><button className="layout-adjust-button" disabled={!complete} onClick={() => onLayout(task)}>版式调整</button></div></div>}
    {showChecks && <CheckIssues issues={task.layout_issues || []} onLocate={page => changePage('source', page)} />}
    {(task.quality_issues?.length ?? 0) > 0 && <div className="layout-alert"><div><Icon name="alert" size={17} /><span><strong>规则检查：{task.quality_issues?.length} 项</strong>按词/单元/页面维度识别，只发现问题、不改译文，处理后需人工复核。</span></div><div className="layout-alert-actions"><button aria-expanded={showRuleChecks} onClick={() => setShowRuleChecks(!showRuleChecks)}>{showRuleChecks ? '收起规则记录' : '查看规则记录'}</button></div></div>}
    {showRuleChecks && <CheckIssues issues={task.quality_issues || []} onLocate={page => changePage('source', page)} />}
    {task.semantic_sampling && <div className="layout-alert"><Icon name="file" size={17} /><span>语义抽检：{task.semantic_sampling.status === 'succeeded' ? `已完成${Number(task.semantic_sampling.result?.added || 0) ? `，追加 ${task.semantic_sampling.result.added} 条` : ''}（结果在规则检查中，为抽样、非全量）` : task.semantic_sampling.status === 'failed' ? '失败，不影响成品与下载' : '进行中，不影响成品与下载'}</span></div>}
    <section className="reader-grid">
      {(['source', 'translation'] as const).map(pane => {
        const page = pages[pane]
        const pageKey = `${pane}-${page}-${complete ? 'final' : 'saved'}`
        const record = task.pages_data?.find(record => record.page === page)
        const untranslated = page > translationPages(task)
        const ready = pane === 'source' || untranslated || complete || !!record
        return <div key={pane} className={`reader-pane ${mobilePane !== pane ? 'mobile-hidden' : ''}`}>
          <div className="pane-heading"><strong>{pane === 'source' ? '原文' : page > translationPages(task) ? '原文（本页未翻译）' : '译文'}</strong><div><button aria-label="上一页" disabled={page <= 1} onClick={() => changePage(pane, page - 1)}>‹</button><span><b>{page}</b> / {task.pages}</span><button aria-label="下一页" disabled={page >= task.pages} onClick={() => changePage(pane, page + 1)}>›</button></div></div>
          <div className="document-scroll" ref={pane === 'source' ? left : right} onScroll={event => syncScroll(pane === 'source' ? 'left' : 'right', event)}>
            {!ready ? <div className="reader-state"><Icon name={task.state === 'failed' ? 'alert' : 'clock'} size={28} /><strong>第 {page} 页尚未完成翻译</strong><span>{task.state === 'failed' ? '任务已停止，已完成页仍可查看。返回任务列表点击开始可重试。' : task.state === 'queued' ? '任务已进入队列，等待处理。本页翻译完成后会自动显示。' : task.state === 'paused' ? '任务已暂停，返回任务列表点击开始可继续。' : task.state === 'pausing' ? '等待当前模型请求结束后暂停。' : '正在翻译或等待处理，本页完成后会自动显示。'}</span></div> : <div style={{ width: `${zoom}%` }}>
              {/* PDF pages are user-provided dynamic content, rendered by the backend. */}
              {/* eslint-disable-next-line @next/next/no-img-element */}
              <img key={pageKey} className="document-image" src={`/api/manuals/tasks/${task.id}/pages/${page}?translated=${pane === 'translation'}&v=${imageVersion}-${complete ? 'final' : 'saved'}`} alt={`${pane === 'source' || untranslated ? '原文' : '译文'}第 ${page} 页`} onError={() => setImageErrors(current => ({ ...current, [pageKey]: true }))} />
              {imageErrors[pageKey] && <p className="validation-error">页面预览加载失败，请刷新或下载 PDF 查看。</p>}
              {record?.structure && pane === 'source' && <div className="live-paragraphs"><details><summary>原文结构核对{record.blocks.some(block => block.structure_notes?.length) ? '（有待复核项）' : ''}</summary><p>已关联 {record.structure.coverage.assigned_count} / {record.structure.coverage.original_count} 条识别原文。此项检查内容归属，不代表页面文字完整或译文准确度。</p>{record.blocks.filter(block => block.structure_notes?.length).map(block => <p key={block.unit_id}><strong>{block.source.slice(0, 60)}</strong>：{block.structure_notes?.join('；')}</p>)}{record.blocks.flatMap((block, index) => (block.ocr_evidence || []).map((evidence, evidenceIndex) => <p key={`ocr-${index}-${evidenceIndex}`}><strong>OCR {evidence.confidence.toFixed(1)}%</strong>{evidence.duplicate ? '（与文字层去重）' : ''}：{evidence.text}</p>))}</details></div>}
              {record && <div className="live-paragraphs"><details><summary>查看第 {page} 页完整段落{pane === 'translation' ? '译文' : '原文'}</summary>{record.blocks.map((block, index) => <p key={index}>{pane === 'source' ? block.source : block.text}</p>)}</details></div>}
            </div>}
          </div>
        </div>
      })}
    </section>
    <div className="reader-footnote"><span>{synced ? '按原始页码同步定位；文本框容纳异常单独列出' : '同步已关闭，两侧可独立翻页和滚动'}</span>{complete && <button className="text-action" onClick={onEvaluate}>查看规则检查与参考对比</button>}</div>
  </main>
}

export function EvaluationScreen({ task, evaluation, onChange, onBack, onResult, onReevaluate }: {
  task: Task; evaluation: Evaluation; onChange: (evaluation: Evaluation) => void; onBack: () => void;
  onResult: (page: number) => void; onReevaluate: () => void
}) {
  const [filter, setFilter] = useState('全部')
  const [selectedId, setSelectedId] = useState(evaluation.issues[0]?.id || '')
  const [history, setHistory] = useState<Evaluation[]>([evaluation])
  const [error, setError] = useState('')
  const [saving, setSaving] = useState(false)
  useEffect(() => {
    api<Task>(`/manuals/tasks/${task.id}`).then(task => setHistory(task.evaluations)).catch(error => setError(errorText(error)))
  }, [task.id, evaluation.id])
  const issues = evaluation.issues
  const visible = issues.filter(issue => filter === '全部' || issue.type === filter || issue.level === filter)
  const selected = visible.find(issue => issue.id === selectedId) || visible[0]
  const noReference = !evaluation.reference_id
  const metrics = evaluation.metrics
  const accuracyLabel = metrics?.accuracy_status === 'no_reference' || noReference
    ? 'N/A' : metrics?.accuracy_status === 'unavailable' ? 'N/A' : metrics?.accuracy ?? '—'
  const accuracyStatusLabel = metrics?.accuracy_status === 'no_reference' || noReference
    ? '无适用人工参考译文' : metrics?.accuracy_status === 'unavailable'
      ? '字符分母缺失或为零，无法计算' : metrics?.accuracy_status === 'provisional'
        ? metrics.candidate_set_complete
          ? '暂定：已发现候选全扣估算，不是全文真实准确率'
          : '暂定：候选集不完整（语义复核未完成或候选被截断）'
        : '候选完整且复核完成；仍是参考对照估算'
  const scoreLabel = metrics?.score ?? '—'
  const breakdown = metrics?.score_breakdown
  const review = async (issue: Issue, decision: string) => {
    setSaving(true); setError('')
    try { onChange(await api<Evaluation>(`/manuals/tasks/${task.id}/review`, { method: 'POST', body: JSON.stringify({ evaluation_id: evaluation.id, issue_id: issue.id, decision: decision === '非问题' ? '忽略' : decision }) })) }
    catch (error) { setError(errorText(error)) }
    finally { setSaving(false) }
  }
  return <main className="main evaluation-main">
    <header className="result-header evaluation-header"><button className="back-button" onClick={onBack}><Icon name="back" size={17} />返回任务</button><div className="result-title"><div><h1>{task.file}</h1><span className="language-pill">{task.language}</span></div><p>对比检查 · {dateLabel(evaluation.created_at)}</p><TaskIdentifier id={task.id} /></div>
      <select aria-label="评估版本" value={evaluation.id} onChange={event => { const selected = history.find(report => report.id === event.target.value); if (selected) onChange(selected) }}>{history.some(report => report.id === evaluation.id) ? history.map((report, index) => <option value={report.id} key={report.id}>评估 v{index + 1} · {report.reference_id ? '人工参考' : '规则检查'}</option>) : <option value={evaluation.id}>最新评估</option>}</select>
      <button className="secondary-button" onClick={() => onResult(1)}>查看双栏文档</button>
    </header>
    {translationPages(task) < task.pages && <div className="layout-alert"><Icon name="file" size={17} /><span>仅检查前 {translationPages(task)} 页（文档共 {task.pages} 页）；其余页未翻译，不参与参考对比。参考译文会按页面内容自动对应，无需与原文页码完全一致。</span></div>}
    <section className="summary-grid"><div className="score-summary"><span>参考对照估算（字符加权）</span><strong>{accuracyLabel}{metrics?.accuracy !== null && metrics?.accuracy !== undefined && metrics?.accuracy_status !== 'no_reference' && <small>%</small>}</strong><em>{accuracyStatusLabel}</em><em>{metrics?.accuracy !== null && metrics?.accuracy !== undefined ? `候选全扣 ${metrics.accuracy}% · 未决候选不扣 ${metrics.accuracy_upper ?? 'N/A'}%（非统计置信上界）` : '主指标 N/A'}</em><em>{metrics ? `问题字符 ${metrics.problem_chars} / 总字符 ${metrics.total_chars} · 问题段 ${metrics.problem_segments} / ${metrics.total_segments}` : '—'}</em><em>{metrics ? `段落等权候选全扣 ${metrics.accuracy_segments ?? 'N/A'}% · 未决不扣 ${metrics.accuracy_segments_upper ?? 'N/A'}% · 复核覆盖 ${metrics.review_coverage}%` : ''}</em></div><div className="summary-item score-card"><span>评分（独立于准确率）</span><strong className="score-value">{scoreLabel}{metrics?.score !== null && metrics?.score !== undefined && <small>/100</small>}</strong><small>{`100 − S1 ${breakdown?.S1 ?? 0} − S2 ${breakdown?.S2 ?? 0} = ${scoreLabel}`}</small><small>{`S1 ${breakdown?.S1 ?? 0} 段 · S2 ${breakdown?.S2 ?? 0} 段 · S3 ${breakdown?.S3 ?? 0} 段（S3 不扣分）`}</small></div><div className="summary-item"><span>参考来源</span><strong>{noReference ? '无人工参考' : '人工参考文档'}</strong><small>{evaluation.reference_name || '仅执行确定性规则检查'}</small></div><div className="summary-item"><span>机器段落对齐覆盖</span><strong>{evaluation.alignment ? `${evaluation.alignment.coverage}%` : '—'}</strong><small>{evaluation.alignment ? `已对齐 ${evaluation.alignment.matched}/${evaluation.alignment.machine_segments} 段 · 未对齐 ${evaluation.alignment.unmatched_machine} 段 · 参考侧独有候选 ${metrics?.missing_segments ?? 0} 段` : '无人工参考'}</small><small>{evaluation.page_alignment ? `页级对应 ${evaluation.page_alignment.matched_pages}/${evaluation.page_alignment.machine_pages} 页` : ''}</small></div><div className="summary-item"><span>复核进度</span><strong>{metrics ? `覆盖 ${metrics.review_coverage}%` : '—'}</strong><small>{metrics ? `确认 ${metrics.confirmed} · 忽略 ${metrics.ignored} · 待复核 ${metrics.pending}` : '无评估记录'}</small><small>{metrics ? `已复核 ${metrics.review_units_processed}/${metrics.review_units_total} 单元${evaluation.issues_truncated ? ' · 有候选未展示' : ''}` : ''}</small></div><div className="summary-item"><span>版式结果</span><strong className={task.layout_issue_count ? 'warning-text' : ''}>{task.layout_issue_count ? `${task.layout_issue_count} 项检查记录` : '未发现文本框溢出'}</strong><small>未执行图像位置和表格语义检查</small></div></section>
    <div className="source-banner"><Icon name={noReference ? 'alert' : 'file'} size={18} /><div><strong>{noReference ? '未使用人工参考译文' : '人工参考译文'}</strong><span>{noReference ? '检查数字、占位符和指定术语；未检测全部语义错误。' : `${evaluation.reference_name} · ${evaluation.reference_version || '本次上传'} · ${dateLabel(evaluation.created_at)}${evaluation.page_alignment ? ` · 参考 ${evaluation.page_alignment.reference_pages} 页，自动对应 ${evaluation.page_alignment.matched_pages} 页${evaluation.page_alignment.reference_only_pages.length ? `，${evaluation.page_alignment.reference_only_pages.length} 页未对应` : ''}` : ''}`}</span></div></div>
    <section className="score-explanation-card"><div className="score-method-block"><span>当前检查方法</span><strong>{evaluation.method}</strong>{!noReference && evaluation.semantic_review && <p>参考对比不再按段落一一配对：页相似度低于 {Math.round((evaluation.semantic_review.threshold ?? 0.6) * 100)}% 的页面才调用模型，按原文判断意思是否一致；措辞、分段、长度和字符相似度差异不计为问题。{evaluation.semantic_review.reviewed_pages ? `本次已复核 ${evaluation.semantic_review.reviewed_pages}/${evaluation.semantic_review.candidate_pages} 个可疑页。` : ''}{evaluation.semantic_review.status === 'unavailable' ? '当前为演示模式，未执行参考语义复核。' : ''}{evaluation.semantic_review.status === 'failed' ? '参考语义复核未完成，结果仅含规则检查。' : ''}{evaluation.semantic_review.skipped_pages ? `另有 ${evaluation.semantic_review.skipped_pages} 个可疑页超出本次复核上限。` : ''}</p>}<p>字符加权主值按所有未忽略候选全扣，未决项、候选截断或可疑页语义复核未完成时标为暂定；“未决候选不扣”仅是候选估算上限，不是统计置信上界。字符分母不完整、为空或没有适用参考时显示 N/A。评分单独按 S1/S2/S3 问题段计数，不合成准确率。{evaluation.issues_truncated ? `另有 ${evaluation.issues_truncated} 项候选因数量上限未展示。` : ''}</p><p>分项指标：人工语义正确率、完整性、术语符合率、数字事实一致率、术语一致性及抽样置信区间在缺少相应人工样本/数据时标为 N/A，不推算。参考文本相似度仅为已对齐段落字符 Dice 均值，不代表语义正确率。</p>{metrics?.component_metrics?.reference_text_similarity && <p>参考文本相似度：{metrics.component_metrics.reference_text_similarity.value === null ? 'N/A' : `${metrics.component_metrics.reference_text_similarity.value}%`}（n={metrics.component_metrics.reference_text_similarity.sample_size} 段）{metrics.component_metrics.candidate_confirmation_rate.by_type.length ? ` · 候选确认率：${metrics.component_metrics.candidate_confirmation_rate.by_type.map(item => `${item.type} ${item.rate}%（${item.confirmed}/${item.decided}）`).join('；')}，仅指已裁定候选` : ''}</p>}</div><div className="score-deductions"><div className="deduction-heading"><div><span>检查结果</span><strong>{issues.length} 项待核对记录</strong></div><button onClick={() => onResult(selected?.page || 1)}><Icon name="target" size={15} />定位当前问题</button></div><div className="deduction-items">{issues.slice(0, 3).map((issue, index) => <div key={issue.id}><span className="deduction-index">{index + 1}</span><p><strong>{issue.type}</strong>{issue.title}</p><b>待复核</b></div>)}{!issues.length && <p>当前规则未发现异常，仍需人工审校。</p>}</div></div></section>
    {error && <div className="validation-error review-message" role="alert">{error}</div>}
    <section className="assessment-layout"><aside className="issue-panel"><div className="issue-panel-head"><div><strong>问题列表</strong><span>{issues.length}{evaluation.issues_truncated ? `+${evaluation.issues_truncated}` : ''}</span></div><div className="issue-filters">{['全部', 'S1', 'S2', 'S3', ...new Set(issues.map(issue => issue.type))].map(item => <button key={item} className={filter === item ? 'active' : ''} onClick={() => setFilter(item)}>{item}{item === 'S1' || item === 'S2' || item === 'S3' ? ` ${issues.filter(issue => issue.level === item).length}` : ''}</button>)}</div></div><div className="issue-list">{visible.map(issue => <button key={issue.id} className={selected?.id === issue.id ? 'issue-card selected' : 'issue-card'} onClick={() => setSelectedId(issue.id)}><div><span className={`issue-type type-${issue.type}`}>{issue.type}</span><span className={`issue-level ${issue.level?.toLowerCase() || ''}`}>{issue.level || '—'}</span><span className="review-state">{evaluation.reviews[issue.id] || '待复核'}</span></div><strong>{issue.title}</strong><small>原文第 {issue.page} 页{issue.segment !== null && issue.segment !== undefined ? ` · 第 ${issue.segment + 1} 段` : ''}</small></button>)}{!visible.length && <div className="no-issues"><Icon name="check" size={24} /><strong>已检查范围内未发现问题</strong><span>这不代表译文绝对正确</span></div>}</div></aside>
      <div className="issue-detail">{selected ? <><div className="detail-head"><div><span className={`issue-type type-${selected.type}`}>{selected.type}</span><span className={`issue-level ${selected.level?.toLowerCase() || ''}`}>{selected.level || '—'}</span><h2>{selected.title}</h2><p>原文第 {selected.page} 页{selected.reference_page ? ` · 参考第 ${selected.reference_page} 页` : ''}</p></div><button className="locate-button" onClick={() => onResult(selected.page)}><Icon name="target" size={15} />在文档中定位</button></div><div className="difference-note"><Icon name="alert" size={17} /><div><strong>差异解释</strong><p>{selected.explanation}</p></div></div><div className="excerpt-block source"><label>原文</label><p>{selected.source || '（无对应原文段落）'}</p></div><div className="excerpt-block machine"><label>机器译文</label><p>{selected.machine}</p></div>{selected.human && <div className="excerpt-block human"><label>人工参考</label><p>{selected.human}</p></div>}<div className="review-actions"><span>复核结论保存在当前评估版本中</span><div>{['非问题', '待复核', '确认问题'].map(item => <button key={item} disabled={saving} className={evaluation.reviews[selected.id] === (item === '非问题' ? '忽略' : item) ? 'active' : ''} onClick={() => { void review(selected, item) }}>{item === '确认问题' && <Icon name="check" size={14} />}{item}</button>)}</div></div></> : <div className="no-issues"><Icon name="check" size={28} /><strong>没有匹配的问题</strong><span>可以在双栏文档中继续人工审校。</span></div>}</div>
    </section><p className="score-policy">复核结论会实时计入准确率，规则结果本身不会被改写。<button className="text-action" onClick={onReevaluate}>使用最新知识库重新检查</button></p>
  </main>
}
