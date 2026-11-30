'use client'

import { useEffect, useState } from 'react'

export function TaskIdentifier({ id, label = true }: { id: string; label?: boolean }) {
  const [status, setStatus] = useState('')

  useEffect(() => {
    if (!status) return
    const timer = window.setTimeout(() => setStatus(''), 3000)
    return () => window.clearTimeout(timer)
  }, [status])

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(id)
      setStatus('已复制')
    } catch {
      setStatus('复制失败，请选择 ID 手动复制')
    }
  }

  return <span className="task-identifier">
    {label && <span>任务 ID：</span>}
    <code>{id}</code>
    <button type="button" aria-label={`复制任务 ID ${id}`} onClick={() => { void copy() }}>复制</button>
    {status && <span className="task-id-status" role="status">{status}</span>}
  </span>
}
