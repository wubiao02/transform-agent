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

const { cleanup, fireEvent, render, waitFor } = await import('@testing-library/react')
const { KnowledgeBase } = await import('../app/workspace.tsx')
const originalFetch = globalThis.fetch
const originalInterval = window.setInterval.bind(window)
let requests

beforeEach(() => {
  requests = []
  window.setInterval = () => 0
  globalThis.fetch = async (input, options = {}) => {
    const path = new URL(input, 'http://localhost:3000').pathname
    const method = options.method || 'GET'
    requests.push({ path, method })
    if (path === '/api/health') return Response.json({ model_provider: 'ollama', model_name: 'qwen3.5:4b' })
    if (path === '/api/manuals/references' && method === 'POST') {
      return Response.json({ id: 'ref-1', name: 'N80KS-E02西班牙语20260922.pdf', pages: 1, size_bytes: 1,
        language: '西班牙语', product: 'N80KS-E02', version: '未标注', original_id: '', created_at: 1, status: 'ready' })
    }
    return Response.json([])
  }
})
afterEach(() => { cleanup(); globalThis.fetch = originalFetch; window.setInterval = originalInterval })
after(() => dom.window.close())

test('uploading a reference posts it automatically without filling metadata', async () => {
  const { container } = render(React.createElement(KnowledgeBase))
  const input = container.querySelector('input[accept=".pdf,application/pdf"]')
  fireEvent.change(input, {
    target: { files: [new File(['synthetic PDF'], 'N80KS-E02西班牙语20260922.pdf', { type: 'application/pdf' })] },
  })
  await waitFor(() => assert.ok(requests.some((item) => item.path === '/api/manuals/references' && item.method === 'POST')))
})
