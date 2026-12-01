import assert from 'node:assert/strict'
import { after, afterEach, beforeEach, test } from 'node:test'
import React from 'react'
import { JSDOM } from 'jsdom'

const dom = new JSDOM('<!doctype html><html><body></body></html>', { url: 'http://localhost:3000', pretendToBeVisual: true })
globalThis.window = dom.window
globalThis.document = dom.window.document
Object.defineProperty(globalThis, 'navigator', { configurable: true, value: dom.window.navigator })
for (const key of ['HTMLElement', 'HTMLInputElement', 'HTMLSelectElement', 'Node', 'MutationObserver', 'File', 'FormData']) globalThis[key] = dom.window[key]
globalThis.getComputedStyle = dom.window.getComputedStyle.bind(dom.window)
globalThis.requestAnimationFrame = dom.window.requestAnimationFrame.bind(dom.window)
globalThis.IS_REACT_ACT_ENVIRONMENT = true

const { cleanup, render, waitFor } = await import('@testing-library/react')
const { KnowledgeBase } = await import('../app/workspace.tsx')
const originalFetch = globalThis.fetch
const originalInterval = window.setInterval.bind(window)
let requests

beforeEach(() => {
  requests = []
  window.setInterval = () => 0
  globalThis.fetch = async (input, options = {}) => {
    const path = new URL(input, 'http://localhost:3000').pathname
    requests.push({ path, method: options.method || 'GET' })
    return Response.json([])
  }
})
afterEach(() => { cleanup(); globalThis.fetch = originalFetch; window.setInterval = originalInterval })
after(() => dom.window.close())

test('knowledge page is limited to RAG ingestion without a reference library', async () => {
  const { container } = render(React.createElement(KnowledgeBase))

  await waitFor(() => assert.ok(requests.some((item) => item.path === '/api/knowledge/source-batches')))
  assert.ok(container.textContent.includes('知识文档入库'))
  assert.ok(container.textContent.includes('批量资料索引准备'))
  assert.equal(container.textContent.includes('人工参考译文库'), false)
  assert.equal(container.textContent.includes('查看文档'), false)
  assert.equal(requests.some((item) => item.path.startsWith('/api/manuals/references')), false)
  assert.equal(requests.some((item) => item.path === '/api/manuals/uploads'), false)
})
