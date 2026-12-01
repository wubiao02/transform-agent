export type Asset = {
  id: string; name: string; pages: number; size_bytes: number; language: string;
  product: string; version: string; original_id: string; created_at: number; status: string;
  kind?: 'source' | 'reference' | 'comparison';
}
export type UploadedFile = { id: string; name: string; size: string; pages: number }
export type Issue = { id: string; page: number; tier?: string; status?: string; origin?: string; type: string; severity: string; level?: 'S1' | 'S2' | 'S3'; title: string; explanation: string; source: string; machine: string; human: string; segment?: number | null; reference_page?: number | null; machine_chars?: number; human_chars?: number; retry_count?: number; original_machine?: string; last_candidate?: string }
export type Alignment = { machine_segments: number; reference_segments: number; matched: number; unmatched_machine: number; unmatched_reference: number; coverage: number; similarity: number }
export type EvaluationPage = Alignment & { page: number; flagged: number; reference_page?: number | null; unaligned_machine_segments?: number[]; segment_lengths?: number[] }
export type PageAlignment = { machine_pages: number; reference_pages: number; matched_pages: number; reference_only_pages: number[] }
export type EvaluationMetrics = {
  total_segments: number; machine_segments: number; aligned_segments: number; unaligned_segments: number;
  problem_segments: number; verified_segments: number; missing_segments: number;
  pending_segments: number; pending_missing: number;
  confirmed: number; ignored: number; pending: number;
  review_coverage: number; review_units_processed: number; review_units_total: number;
  provisional: boolean; accuracy_final: boolean; candidate_set_complete: boolean;
  accuracy_status: 'no_reference' | 'unavailable' | 'provisional' | 'final';
  accuracy_unavailable_reason: string | null;
  accuracy: number | null; accuracy_upper: number | null;
  accuracy_chars: number | null; accuracy_chars_upper: number | null;
  accuracy_segments: number | null; accuracy_segments_upper: number | null;
  total_chars: number; problem_chars: number;
  score: number | null; score_min: number | null;
  score_breakdown: { S1: number; S2: number; S3: number };
  component_metrics: {
    human_semantic_accuracy: { value: number | null; status: 'unavailable'; reason: string };
    completeness: { value: number | null; status: 'unavailable'; reason: string };
    terminology_compliance: { value: number | null; status: 'unavailable'; reason: string };
    numeric_consistency: { value: number | null; status: 'unavailable'; reason: string };
    terminology_consistency: { value: number | null; status: 'unavailable'; reason: string };
    reference_text_similarity: { value: number | null; status: 'available' | 'unavailable'; sample_size: number; reason: string | null };
    candidate_confirmation_rate: { by_type: { type: string; confirmed: number; ignored: number; decided: number; rate: number }[]; status: 'available' | 'unavailable'; reason: string | null };
    sampling_confidence_interval: { value: number | null; status: 'unavailable'; reason: string };
  };
  problems: { page: number | null; segment: number | null; level: 'S1' | 'S2' | 'S3'; types: string[]; issue_ids: string[]; source: string; machine: string }[];
}
export type Evaluation = {
  id: string; created_at: number; reference_id: string | null; reference_name: string | null;
  reference_version: string | null; score: number | null; similarity: number | null; method: string;
  issues: Issue[]; reviews: Record<string, string>; alignment?: Alignment | null;
  pages?: EvaluationPage[]; page_alignment?: PageAlignment | null;
  reference_flagged?: number; issues_truncated?: number; metrics?: EvaluationMetrics;
  semantic_review?: { status: string; threshold: number; candidate_pages: number; reviewed_pages: number; failed_pages: number; skipped_pages: number; error: string } | null;
}
export type EvaluationJob = {
  id: string; status: 'queued' | 'running' | 'succeeded' | 'failed';
  progress: number; stage: string; error: string; evaluation_id?: string | null;
  evaluation?: Evaluation | null;
}
export type Task = {
  id: string; file: string; language: string; state: 'processing' | 'completed' | 'queued' | 'failed' | 'pausing' | 'paused';
  progress: number; pages: number; layout: 'passed' | 'warning' | 'pending'; layout_issue_count: number;
  translation_pages: number; completed_pages: number;
  score: number | null; source?: string; created: string; created_at: number; error: string; asset_id: string;
  demo: boolean; evaluations: Evaluation[]; layout_issues?: Issue[]; quality_issues?: Issue[];
  semantic_sampling?: { status: string; result: Record<string, unknown> } | null;
  source_language: string; source_language_label: string; model_provider: string; model_name: string;
  pages_data?: {
    page: number;
    blocks: { source: string; text: string; unit_id?: string; role?: string; structure_notes?: string[];
      ocr_evidence?: { engine: string; language: string; confidence: number; text: string; duplicate: boolean }[] }[];
    structure?: { version: number; coverage: { original_count: number; assigned_count: number; status: string } };
  }[];
}
export class APIError extends Error {
  constructor(public status: number, message: string) { super(message) }
}
export async function api<T>(path: string, options: RequestInit = {}): Promise<T> {
  const response = await fetch(`/api${path}`, { credentials: 'same-origin', cache: 'no-store', ...options,
    headers: { ...(options.body instanceof FormData ? {} : { 'Content-Type': 'application/json' }), ...options.headers } })
  if (!response.ok) {
    const data = await response.json().catch(() => ({}))
    if (response.status === 401 && path !== '/auth/login') window.dispatchEvent(new Event('session-expired'))
    throw new APIError(response.status, typeof data.detail === 'string' ? data.detail : `请求失败（${response.status}）`)
  }
  return response.status === 204 ? undefined as T : response.json()
}
export function dateLabel(timestamp: number) {
  return new Intl.DateTimeFormat('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' }).format(new Date(timestamp * 1000))
}
export function sizeLabel(bytes: number) { return `${(bytes / 1024 / 1024).toFixed(1)} MB` }
export function taskLabel(task: Task): Task { return { ...task, created: dateLabel(task.created_at) } }
export function translationPages(task: Task) { return task.translation_pages ?? task.pages }
export function pageScopeLabel(task: Task) {
  return translationPages(task) < task.pages ? `前 ${translationPages(task)} 页 / 共 ${task.pages} 页` : `全部 ${task.pages} 页`
}
export async function uploadPDF(file: File): Promise<UploadedFile> {
  if (!file.name.toLowerCase().endsWith('.pdf')) throw new Error('不支持的文件格式，请选择 PDF 文件。')
  if (file.size > 500 * 1024 * 1024) throw new Error('文件超过 500 MB，请压缩后重试。')
  const body = new FormData(); body.append('file', file)
  const asset = await api<Asset>('/manuals/uploads', { method: 'POST', body })
  return { ...asset, size: sizeLabel(asset.size_bytes) }
}
export function errorText(error: unknown) { return error instanceof Error ? error.message : '操作失败，请重试' }
