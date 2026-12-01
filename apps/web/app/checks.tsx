import { Issue } from './api'

export function CheckIssues({ issues, onLocate }: { issues: Issue[]; onLocate?: (page: number) => void }) {
  return <div className="check-issue-list" aria-label="版式检查记录">
    {issues.map(issue => <details key={issue.id} className="check-issue">
      <summary>第 {issue.page} 页 · {issue.origin ? `${issue.origin} · ` : '规则 · '}{issue.tier ? `${issue.tier}级 · ` : ''}{issue.type} · {issue.title}{issue.status === 'pending' && ' · 待复核'}</summary>
      <p>{issue.explanation}</p>
      {issue.retry_count !== undefined && <p>已尝试自动修正 {issue.retry_count} 次</p>}
      <div className="check-excerpts"><div><strong>原文</strong><p>{issue.source || '（无）'}</p></div><span aria-label="对应译文">→</span><div><strong>译文</strong><p>{issue.machine || '（空）'}</p></div></div>
      {issue.last_candidate && issue.last_candidate !== issue.machine && <details><summary>最后一次修正候选（未采用）</summary><p>{issue.last_candidate}</p></details>}
      {onLocate && <button className="text-action" onClick={() => onLocate(issue.page)}>定位第 {issue.page} 页</button>}
    </details>)}
  </div>
}
