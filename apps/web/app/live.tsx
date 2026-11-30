'use client'

import { FormEvent, useEffect, useRef, useState } from 'react'
import { Icon } from './prototype'
import { Workspace, KnowledgeBase } from './workspace'
import { LayoutAdjustmentModal, ReferenceModal } from './dialogs'
import { TranslationResult, EvaluationScreen } from './results'
import { api, APIError, errorText, Evaluation, EvaluationJob, Task } from './api'

type User = { id: string; email: string; name: string; role: string }
type Page = 'workspace' | 'knowledge' | 'result' | 'evaluation'

function Login({ onLogin }: { onLogin: (user: User) => void }) {
  const [email, setEmail] = useState('admin@example.com')
  const [password, setPassword] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const submit = async (event: FormEvent) => {
    event.preventDefault(); setBusy(true); setError('')
    try { onLogin(await api<User>('/auth/login', { method: 'POST', body: JSON.stringify({ email, password }) })) }
    catch (error) { setError(errorText(error)) }
    finally { setBusy(false) }
  }
  return <main className="auth-page"><form className="card auth-card" onSubmit={submit}>
    <div className="auth-brand"><div className="brand-mark"><Icon name="translate" size={22} /></div><div><h1>AutoLingua</h1><p>文档智能翻译</p></div></div>
    <label>邮箱<input type="email" autoComplete="username" required value={email} onChange={e => setEmail(e.target.value)} /></label>
    <label>密码<input type="password" autoComplete="current-password" required value={password} onChange={e => setPassword(e.target.value)} /></label>
    {error && <p className="auth-error" role="alert">{error}</p>}
    <button className="primary-button" disabled={busy}>{busy ? '正在登录…' : '登录工作台'}</button>
    <p className="auth-help">请使用管理员分配的账号登录。</p>
  </form></main>
}

export default function LiveApp() {
  const [user, setUser] = useState<User | null>(null)
  const [initializing, setInitializing] = useState(true)
  const [page, setPage] = useState<Page>('workspace')
  const [task, setTask] = useState<Task | null>(null)
  const [evaluation, setEvaluation] = useState<Evaluation | null>(null)
  const [comparison, setComparison] = useState<Task | null>(null)
  const [layout, setLayout] = useState<Task | null>(null)
  const [busy, setBusy] = useState(false)
  const [evaluationJob, setEvaluationJob] = useState<EvaluationJob | null>(null)
  const [notice, setNotice] = useState('')
  const [resultPage, setResultPage] = useState(1)
  const workspaceScroll = useRef(0)
  const [revision, setRevision] = useState(0)

  useEffect(() => {
    let active = true
    api<User>('/auth/me').then(user => { if (active) setUser(user) })
      .catch(error => { if (active && !(error instanceof APIError && error.status === 401)) setNotice(errorText(error)) })
      .finally(() => { if (active) setInitializing(false) })
    const expired = () => { setUser(null); setTask(null); setComparison(null); setLayout(null); setPage('workspace') }
    window.addEventListener('session-expired', expired)
    return () => { active = false; window.removeEventListener('session-expired', expired) }
  }, [])

  const openResult = (selected: Task, atPage = 1) => {
    if (page === 'workspace') workspaceScroll.current = window.scrollY
    setTask(selected); setResultPage(atPage); setPage('result'); window.scrollTo(0, 0)
  }
  const back = () => { setPage('workspace'); requestAnimationFrame(() => window.scrollTo(0, workspaceScroll.current)) }
  const waitForEvaluation = async (taskId: string, job: EvaluationJob) => {
    const deadline = Date.now() + 10 * 60 * 1000
    let current = job
    while (current.status === 'queued' || current.status === 'running') {
      setEvaluationJob(current)
      if (Date.now() > deadline) throw new Error('评估仍在后台运行，请稍后重新打开评估结果')
      await new Promise(resolve => window.setTimeout(resolve, 1500))
      current = await api<EvaluationJob>(`/manuals/tasks/${taskId}/evaluate/${job.id}`)
    }
    setEvaluationJob(null)
    if (current.status === 'failed') throw new Error(current.error || '评估失败，请重试')
    if (!current.evaluation) throw new Error('评估结果已丢失，请重新发起评估')
    return current.evaluation
  }
  const runEvaluation = async (taskId: string, referenceId?: string) => {
    const job = await api<EvaluationJob>(`/manuals/tasks/${taskId}/evaluate`,
      { method: 'POST', body: JSON.stringify({ reference_id: referenceId || null }) })
    return waitForEvaluation(taskId, job)
  }
  const openEvaluation = async (selected: Task, referenceId?: string) => {
    setBusy(true); setNotice('')
    try {
      const latest = await api<Task>(`/manuals/tasks/${selected.id}`)
      const report = !referenceId && latest.evaluations.length
        ? latest.evaluations[latest.evaluations.length - 1]
        : await runEvaluation(selected.id, referenceId)
      setTask(latest); setEvaluation(report); setComparison(null); setPage('evaluation'); window.scrollTo(0, 0)
    } catch (error) { setNotice(errorText(error)); if (referenceId) throw error }
    finally { setBusy(false); setEvaluationJob(null) }
  }
  const reevaluate = async (selected: Task) => {
    if (busy) return
    setBusy(true); setNotice('')
    try {
      const latest = await api<Task>(`/manuals/tasks/${selected.id}`)
      setTask(latest)
      setEvaluation(await runEvaluation(selected.id))
    } catch (error) { setNotice(errorText(error)) }
    finally { setBusy(false); setEvaluationJob(null) }
  }
  const logout = async () => {
    try { await api('/auth/logout', { method: 'POST' }); setUser(null); setTask(null); setPage('workspace') }
    catch (error) { setNotice(errorText(error)) }
  }

  if (initializing) return <main className="auth-page"><div className="reader-state"><span className="loading-ring" />正在连接工作台…</div></main>
  if (!user) return <><Login onLogin={value => { setNotice(''); setUser(value) }} />{notice && <div className="app-notice" role="alert">{notice}<button onClick={() => setNotice('')}>关闭</button></div>}</>

  return <div className="app-shell">
    <aside className="sidebar">
      <div className="brand"><div className="brand-mark"><Icon name="translate" size={20} /></div><div><strong>AutoLingua</strong><span>文档智能翻译</span></div></div>
      <nav><button className={page !== 'knowledge' ? 'active' : ''} onClick={back}><Icon name="translate" />翻译工作台</button><button className={page === 'knowledge' ? 'active' : ''} onClick={() => setPage('knowledge')}><Icon name="book" />知识库</button></nav>
      <div className="side-footer"><div className="avatar">{user.name.slice(0, 1)}</div><div><strong>{user.name}</strong><span>{user.role === 'admin' ? '管理员' : '团队成员'}</span></div><button className="account-logout" onClick={logout}>退出</button></div>
    </aside>
    <div className={page === 'workspace' ? 'page-stage' : 'page-stage hidden'}><Workspace onOpenResult={openResult} onCompare={setComparison} onOpenEvaluation={selected => { void openEvaluation(selected) }} onLayout={setLayout} /></div>
    {page === 'knowledge' && <div className="page-stage"><KnowledgeBase /></div>}
    {page === 'result' && task && <div className="page-stage"><TranslationResult key={`${task.id}-${revision}`} task={task} initialPage={resultPage} onBack={back} onCompare={() => setComparison(task)} onEvaluate={() => { void openEvaluation(task) }} onLayout={setLayout} /></div>}
    {page === 'evaluation' && task && evaluation && <div className="page-stage"><EvaluationScreen task={task} evaluation={evaluation} onChange={setEvaluation} onBack={back} onResult={page => openResult(task, page)} onReevaluate={() => { void reevaluate(task) }} /></div>}
    {comparison && <ReferenceModal task={comparison} onClose={() => setComparison(null)} onStart={id => openEvaluation(comparison, id)} />}
    {layout && <LayoutAdjustmentModal task={layout} onClose={() => setLayout(null)} onApplied={updated => { setLayout(null); setTask(updated); setRevision(value => value + 1); setNotice(updated.layout_issue_count ? `版式已重新生成，保留 ${updated.layout_issue_count} 项检查记录，请复核。` : '版式已重新生成，译文文字保持不变。') }} />}
    {busy && <div className="active-request" role="status"><span className="loading-ring" />{evaluationJob ? `${evaluationJob.stage || '正在生成检查结果'} · ${evaluationJob.progress}%` : '正在读取参考并生成检查结果…'}</div>}
    {notice && <div className="app-notice" role="alert">{notice}<button onClick={() => setNotice('')}>关闭</button></div>}
  </div>
}
