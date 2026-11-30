import assert from 'node:assert/strict'
import { after, afterEach, beforeEach, test } from 'node:test'
import React from 'react'
import { JSDOM } from 'jsdom'

const dom = new JSDOM('<!doctype html><html><body></body></html>', { url: 'http://localhost:3000', pretendToBeVisual: true })
globalThis.window = dom.window
globalThis.document = dom.window.document
Object.defineProperty(globalThis, 'navigator', { configurable: true, value: dom.window.navigator })
for (const key of ['HTMLElement', 'HTMLInputElement', 'Node', 'MutationObserver']) globalThis[key] = dom.window[key]
globalThis.getComputedStyle = dom.window.getComputedStyle.bind(dom.window)
globalThis.requestAnimationFrame = dom.window.requestAnimationFrame.bind(dom.window)
globalThis.IS_REACT_ACT_ENVIRONMENT = true

const { act, cleanup, fireEvent, render, screen, waitFor, within } = await import('@testing-library/react')
const { Workspace } = await import('../app/workspace.tsx')
const { TranslationResult, EvaluationScreen } = await import('../app/results.tsx')
const originalFetch = globalThis.fetch
const originalInterval = window.setInterval.bind(window)
let requests, tasks, polling
const asset = { id: 'uploaded-pdf', name: 'button-check.pdf', size_bytes: 100, pages: 10 }
const makeTask = (id, state, extra = {}) => ({
  id, state, file: `${id}.pdf`, language: '英语', source_language: 'zh', source_language_label: '中文',
  progress: 0, pages: 10, translation_pages: 10, completed_pages: 0, layout: 'pending', layout_issue_count: 0,
  score: null, created_at: 1, error: '', asset_id: asset.id, demo: false, evaluations: [], ...extra,
})

beforeEach(() => {
  requests = []
  polling = []
  window.setInterval = (callback, ...args) => { polling.push(callback); return originalInterval(callback, ...args) }
  tasks = [makeTask('queued-task', 'queued'), makeTask('running-task', 'processing')]
  globalThis.fetch = async (input, options = {}) => {
    const path = new URL(input, 'http://localhost:3000').pathname
    const method = options.method || 'GET'
    requests.push({ path, method, body: typeof options.body === 'string' ? JSON.parse(options.body) : null })
    if (path === '/api/health') return Response.json({ model_provider: 'ollama', model_name: 'qwen3.5:4b' })
    if (path === '/api/manuals/uploads') return Response.json(asset)
    if (path === '/api/manuals/tasks' && method === 'GET') return Response.json(tasks)
    if (/^\/api\/manuals\/tasks\/[^/]+$/.test(path) && method === 'GET') return Response.json(tasks.find(item => item.id === path.split('/').at(-1)))
    if (path === '/api/manuals/tasks' && method === 'POST') {
      const body = JSON.parse(options.body)
      const task = makeTask(`created-${requests.length}`, 'queued', {
        file: asset.name, translation_pages: body.page_limit ?? 10,
      })
      tasks = [task, ...tasks]
      return Response.json([task])
    }
    if (/\/api\/manuals\/tasks\/[^/]+\/(pause|start)$/.test(path)) {
      const id = path.split('/').at(-2)
      const task = tasks.find(item => item.id === id)
      const updated = { ...task, state: path.endsWith('/start') ? 'queued' : task.state === 'processing' ? 'pausing' : 'paused' }
      tasks = tasks.map(item => item.id === id ? updated : item)
      return Response.json(updated)
    }
    throw new Error(`Unexpected request: ${method} ${path}`)
  }
})
afterEach(() => { cleanup(); globalThis.fetch = originalFetch; window.setInterval = originalInterval })
after(() => dom.window.close())

function mount() {
  return render(React.createElement(Workspace, {
    onOpenResult() {}, onCompare() {}, onOpenEvaluation() {}, onLayout() {},
  }))
}
async function upload(container) {
  fireEvent.change(container.querySelector('input[type=file]'), {
    target: { files: [new File(['synthetic PDF'], 'button-check.pdf', { type: 'application/pdf' })] },
  })
  await waitFor(() => assert.equal(screen.getByRole('button', { name: /^开始翻译/ }).disabled, false))
}

test('typing a page count enables start and submitting retains file and language for another run', async () => {
  const { container } = mount()
  assert.equal(screen.getByRole('button', { name: /^开始翻译/ }).disabled, true)
  assert.ok(screen.getByText('请先上传 PDF 文件'))
  await upload(container)
  fireEvent.change(screen.getByRole('spinbutton', { name: '翻译前几页' }), { target: { value: '3' } })
  assert.equal(screen.getByRole('radio', { name: '前' }).checked, true)
  assert.equal(screen.getByRole('button', { name: /^开始翻译/ }).disabled, false)
  fireEvent.click(screen.getByRole('button', { name: /^开始翻译/ }))
  await waitFor(() => assert.equal(requests.filter(r => r.path === '/api/manuals/tasks' && r.method === 'POST').length, 1))
  await waitFor(() => assert.equal(screen.getByRole('button', { name: /^开始翻译/ }).disabled, false))
  assert.ok(screen.getAllByText('button-check.pdf').length)
  assert.equal(screen.getByRole('button', { name: '英语', exact: true }).className, 'selected')
  fireEvent.change(screen.getByRole('spinbutton', { name: '翻译前几页' }), { target: { value: '4' } })
  fireEvent.click(screen.getByRole('button', { name: /^开始翻译/ }))
  await waitFor(() => assert.equal(requests.filter(r => r.path === '/api/manuals/tasks' && r.method === 'POST').length, 2))
  const submissions = requests.filter(r => r.path === '/api/manuals/tasks' && r.method === 'POST')
  assert.deepEqual(submissions.map(r => r.body.page_limit), [3, 4])
  assert.deepEqual(submissions[0].body.languages, ['英语'])
  assert.notEqual(submissions[0].body.request_id, submissions[1].body.request_id)
})

test('invalid page counts or missing languages explain why start is disabled', async () => {
  const { container } = mount()
  await upload(container)
  for (const value of ['11', '0', '']) {
    fireEvent.change(screen.getByRole('spinbutton', { name: '翻译前几页' }), { target: { value } })
    assert.equal(screen.getByRole('button', { name: /^开始翻译/ }).disabled, true)
    assert.ok(screen.getByRole('alert').textContent.includes('1～10'))
  }
  fireEvent.change(screen.getByRole('spinbutton', { name: '翻译前几页' }), { target: { value: '2' } })
  fireEvent.click(screen.getByRole('button', { name: '英语', exact: true }))
  assert.equal(screen.getByRole('button', { name: /^开始翻译/ }).disabled, true)
  assert.ok(screen.getByText('请至少选择一种目标语言'))
  fireEvent.click(screen.getByRole('button', { name: '英语', exact: true }))
  assert.equal(screen.getByRole('button', { name: /^开始翻译/ }).disabled, false)
  fireEvent.change(screen.getByRole('combobox', { name: '源语言' }), { target: { value: 'en' } })
  assert.equal(screen.getByRole('button', { name: '英语', exact: true }).disabled, true)
  assert.equal(screen.getByRole('button', { name: '中文', exact: true }).className, 'selected')
  assert.equal(screen.getByRole('button', { name: /^开始翻译/ }).disabled, false)
})

test('queue controls pause queued tasks and resume them without creating another task', async () => {
  mount()
  const name = await screen.findByText('queued-task.pdf')
  const row = within(name.closest('tr'))
  assert.ok(screen.getByRole('columnheader', { name: '开始 / 暂停' }))
  fireEvent.click(row.getByRole('button', { name: '暂停', exact: true }))
  await waitFor(() => assert.ok(row.getByText('已暂停')))
  assert.equal(row.getByRole('button', { name: '暂停', exact: true }).disabled, true)
  assert.equal(row.getByRole('button', { name: '开始', exact: true }).disabled, false)
  fireEvent.click(row.getByRole('button', { name: '开始', exact: true }))
  await waitFor(() => assert.ok(row.getByText('排队中')))
  assert.equal(requests.filter(r => r.method === 'POST' && r.path === '/api/manuals/tasks').length, 0)
  const active = within(screen.getByText('running-task.pdf').closest('tr'))
  assert.equal(active.getByRole('button', { name: '开始', exact: true }).disabled, true)
  fireEvent.click(active.getByRole('button', { name: '暂停', exact: true }))
  await waitFor(() => assert.ok(active.getByText('暂停中')))
  assert.equal(active.getByRole('button', { name: '暂停中…' }).disabled, true)
})

function mountResult(task, initialPage = 1) {
  return render(React.createElement(TranslationResult, {
    task, initialPage, onBack() {}, onCompare() {}, onEvaluate() {}, onLayout() {},
  }))
}
function savedPage(page) { return { page, blocks: [{ source: `Source ${page}`, text: `Translation ${page}` }] } }

test('translated pages appear while running and a waiting page updates without reopening the viewer', async () => {
  tasks = [makeTask('progressive', 'processing', { pages: 3, translation_pages: 3, completed_pages: 1, progress: 33, pages_data: [savedPage(1)] })]
  const { container } = mountResult(tasks[0])
  assert.ok(screen.getByAltText('译文第 1 页'))
  assert.equal(screen.getByRole('button', { name: /下载译文/ }).disabled, true)
  const right = within(container.querySelectorAll('.reader-pane')[1])
  fireEvent.click(right.getByRole('button', { name: '下一页' }))
  assert.ok(screen.getByText('第 2 页尚未完成翻译'))
  assert.equal(screen.queryByAltText('译文第 2 页'), null)
  tasks[0] = { ...tasks[0], completed_pages: 2, progress: 66, pages_data: [savedPage(1), savedPage(2)] }
  await act(async () => { await polling[0]() })
  assert.ok(screen.getByAltText('译文第 2 页'))
  assert.equal(screen.queryByText('第 2 页尚未完成翻译'), null)
  fireEvent.click(right.getByRole('button', { name: '下一页' }))
  assert.ok(screen.getByText('第 3 页尚未完成翻译'))
  tasks[0] = { ...tasks[0], completed_pages: 3, progress: 99, pages_data: [savedPage(1), savedPage(2), savedPage(3)] }
  await act(async () => { await polling[0]() })
  assert.ok(screen.getByAltText('译文第 3 页').src.includes('-saved'))
  assert.equal(screen.getByRole('button', { name: /下载译文/ }).disabled, true)
  tasks[0] = { ...tasks[0], state: 'completed', progress: 100 }
  await act(async () => { await polling[0]() })
  assert.ok(screen.getByAltText('译文第 3 页').src.includes('-final'))
  assert.ok(screen.getByRole('link', { name: /下载译文/ }))
})

function sampleEvaluation(overrides = {}) {
  return {
    id: 'evaluation-1', created_at: 1, reference_id: 'reference-1', reference_name: 'reference.pdf',
    reference_version: 'v1', score: 99, similarity: 92.5, method: 'reference check',
    issues: [], reviews: {}, alignment: { machine_segments: 2, reference_segments: 2,
      matched: 1, unmatched_machine: 1, unmatched_reference: 1, coverage: 50, similarity: 92.5 },
    page_alignment: { machine_pages: 1, reference_pages: 1, matched_pages: 1, reference_only_pages: [] },
    metrics: {
      total_segments: 3, machine_segments: 2, aligned_segments: 1, unaligned_segments: 1, problem_segments: 2,
      verified_segments: 1, missing_segments: 1, pending_segments: 1, pending_missing: 1,
      confirmed: 0, ignored: 0, pending: 2, review_coverage: 0, review_units_processed: 0,
      review_units_total: 2, provisional: true, accuracy_final: false, candidate_set_complete: true,
      accuracy_status: 'provisional',
      accuracy_unavailable_reason: null, accuracy: 50, accuracy_upper: 100,
      accuracy_chars: 50, accuracy_chars_upper: 100, accuracy_segments: 33.3, accuracy_segments_upper: 100,
      total_chars: 20, problem_chars: 10, score: 99, score_min: 99,
      score_breakdown: { S1: 1, S2: 0, S3: 0 },
      component_metrics: {
        human_semantic_accuracy: { value: null, status: 'unavailable', reason: 'no blind sample' },
        completeness: { value: null, status: 'unavailable', reason: 'no manual units' },
        terminology_compliance: { value: null, status: 'unavailable', reason: 'no glossary' },
        numeric_consistency: { value: null, status: 'unavailable', reason: 'no fact audit' },
        terminology_consistency: { value: null, status: 'unavailable', reason: 'no concept groups' },
        reference_text_similarity: { value: 92.5, status: 'available', sample_size: 1, reason: null },
        candidate_confirmation_rate: { by_type: [], status: 'unavailable', reason: 'no reviewed candidates' },
        sampling_confidence_interval: { value: null, status: 'unavailable', reason: 'no sample' },
      },
    },
    ...overrides,
  }
}

function mountEvaluation(evaluation) {
  const task = makeTask('metric-task', 'completed', { evaluations: [evaluation] })
  tasks = [task]
  return render(React.createElement(EvaluationScreen, {
    task, evaluation, onChange() {}, onBack() {}, onResult() {}, onReevaluate() {},
  }))
}

test('evaluation screen labels the estimate and pending-candidate upper rate', async () => {
  mountEvaluation(sampleEvaluation())
  await waitFor(() => assert.ok(requests.some(request => request.path === '/api/manuals/tasks/metric-task')))
  assert.ok(screen.getByText('暂定：已发现候选全扣估算，不是全文真实准确率'))
  assert.ok(screen.getByText(/候选全扣 50% · 未决候选不扣 100%（非统计置信上界）/))
  assert.ok(screen.getByText(/段落等权候选全扣 33.3% · 未决不扣 100%/))
  assert.ok(screen.getByText(/参考侧独有候选 1 段/))
  assert.ok(screen.getByText(/机器段落对齐覆盖/))
  assert.ok(screen.getByText(/人工语义正确率、完整性、术语符合率/))
})

test('evaluation screen renders reference accuracy as N/A without a reference', async () => {
  const evaluation = sampleEvaluation({
    reference_id: null,
    metrics: {
      ...sampleEvaluation().metrics, accuracy_status: 'no_reference', accuracy_final: false,
      accuracy: null, accuracy_upper: null, accuracy_chars: null, accuracy_chars_upper: null,
      accuracy_segments: null, accuracy_segments_upper: null,
    },
  })
  mountEvaluation(evaluation)
  await waitFor(() => assert.ok(requests.some(request => request.path === '/api/manuals/tasks/metric-task')))
  assert.ok(screen.getByText('N/A', { selector: 'strong' }))
  assert.ok(screen.getByText('无适用人工参考译文'))
  assert.ok(screen.getByText('主指标 N/A'))
})

test('evaluation screen explains an incomplete semantic candidate set', async () => {
  const evaluation = sampleEvaluation({
    metrics: { ...sampleEvaluation().metrics, candidate_set_complete: false,
      accuracy_upper: null, accuracy_segments_upper: null },
  })
  mountEvaluation(evaluation)
  await waitFor(() => assert.ok(requests.some(request => request.path === '/api/manuals/tasks/metric-task')))
  assert.ok(screen.getByText('暂定：候选集不完整（语义复核未完成或候选被截断）'))
})

for (const state of ['paused', 'pausing', 'failed']) {
  test(`saved pages remain visible when task is ${state}`, async () => {
    tasks = [makeTask('saved-preview', state, { pages: 3, translation_pages: 3, completed_pages: 1, error: state === 'failed' ? 'Model timeout' : '', pages_data: [savedPage(1)] })]
    const { container } = mountResult(tasks[0])
    assert.ok(screen.getByAltText('译文第 1 页'))
    fireEvent.click(within(container.querySelectorAll('.reader-pane')[1]).getByRole('button', { name: '下一页' }))
    assert.ok(screen.getByText('第 2 页尚未完成翻译'))
    assert.equal(screen.queryByAltText('译文第 2 页'), null)
    await waitFor(() => assert.ok(requests.some(r => r.path === '/api/manuals/tasks/saved-preview')))
  })
}

test('unselected pages show original content while selected pages are still queued', async () => {
  tasks = [makeTask('partial-preview', 'queued', { pages: 3, translation_pages: 1, pages_data: [] })]
  mountResult(tasks[0], 2)
  assert.equal(screen.getAllByAltText('原文第 2 页').length, 2)
  assert.ok(screen.getByText('原文（本页未翻译）'))
  await waitFor(() => assert.ok(requests.some(r => r.path === '/api/manuals/tasks/partial-preview')))
})

test('unfinished tasks expose view translation separately from retry', async () => {
  tasks = [makeTask('failed-preview', 'failed', { completed_pages: 1 })]
  const opened = []
  render(React.createElement(Workspace, {
    onOpenResult(task) { opened.push(task.id) }, onCompare() {}, onOpenEvaluation() {}, onLayout() {},
  }))
  const row = within((await screen.findByText('failed-preview.pdf')).closest('tr'))
  fireEvent.click(row.getByRole('button', { name: '查看译文', exact: true }))
  assert.deepEqual(opened, ['failed-preview'])
  assert.ok(row.getByRole('button', { name: '重试', exact: true }))
})

test('layout checks show only unresolved numeric differences and retry evidence while processing', async () => {
  const issue = { id: 'numeric-1-0', page: 1, type: '数字单位', severity: '待复核',
    title: '数字修正后仍需人工复核', explanation: '两次修正后仍无法确认正确；保留初译。',
    source: '长按2秒', machine: 'Hold for 3 seconds.', human: '', retry_count: 2, last_candidate: 'Hold for 4 seconds.' }
  tasks = [makeTask('numeric-review', 'processing', { completed_pages: 1, pages_data: [savedPage(1)],
    layout: 'warning', layout_issue_count: 1, layout_issues: [issue] })]
  mountResult(tasks[0])
  fireEvent.click(screen.getByRole('button', { name: '查看检查记录' }))
  const records = screen.getByLabelText('版式检查记录')
  assert.ok(within(records).getByText(/数字修正后仍需人工复核/))
  fireEvent.click(records.querySelector('summary'))
  assert.ok(within(records).getByText('长按2秒'))
  assert.ok(within(records).getByText('Hold for 3 seconds.'))
  assert.ok(within(records).getByText('已尝试自动修正 2 次'))
  assert.ok(within(records).getByText('最后一次修正候选（未采用）'))
  assert.equal(screen.getByRole('button', { name: '版式调整' }).disabled, true)
  await waitFor(() => assert.ok(requests.some(r => r.path === '/api/manuals/tasks/numeric-review')))
})
