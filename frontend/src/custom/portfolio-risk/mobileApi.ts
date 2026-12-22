import { request } from '@/lib/api'

const root = '/api/custom/portfolio-risk'
export type SignalKind = 'risk' | 'movement' | 'strategy'
export type MobileSignal = {
  id: string
  kind: SignalKind
  symbol: string
  name?: string
  title: string
  note: string
  urgent?: boolean
  occurred_at: string
  delivery: string
  read: boolean
  strategy_id?: string
}
export type Preferences = Record<`${SignalKind}_push`, boolean>
export type SelectionBatch = {
  batch_id: string
  as_of: string
  generated_at: string
  rules: string
  version: string
  run_id: string | null
  picks: { symbol: string; name: string; score: number | null; reason: string }[]
}
export type MobileStrategy = { id: string; name: string; group: 'trend' | 'reversal' | 'breakout'; latest: SelectionBatch | null }
export type ModelDraft = { base_url: string; model: string; api_key?: string }
export type ModelStatus = { configured: boolean; base_url: string; model: string; allowed_hosts: string[] }
export type AnalysisTopic = 'risk' | 'trend' | 'selection'
export type AnalysisAsk = { symbol: string; topic: AnalysisTopic; strategy_id?: string; batch_id?: string; signal_id?: string }
export type AnalysisReport = {
  id: string
  created_at: string
  symbol: string
  name: string
  topic: AnalysisTopic
  analysis: string
  model: string
  sources: { label: string; at: string | null }[]
}
export type TaskRequest = { kind: 'review' } | { kind: 'analysis'; ask: AnalysisAsk }
type TaskState = 'queued' | 'running' | 'succeeded' | 'failed'
type TaskBase = {
  id: string
  status: TaskState
  message: string
  created_at: string
  started_at: string | null
  finished_at: string | null
}
type TaskStock = { symbol: string; name: string | null; note: string }
export type MobileTask = TaskBase & (
  | { kind: 'review'; result: { checked_at: string; rows: (TaskStock & { label: string; as_of: string | null })[] } | null }
  | { kind: 'analysis'; symbol: string; topic: AnalysisTopic; result: { report_id: string; name: string } | null }
  | { kind: 'daily_indicators'; schedule_day: string; result: { as_of: string; updated: number; missing: TaskStock[] } | null }
)

export const mobileKeys = {
  signals: ['portfolio-mobile', 'signals'] as const,
  preferences: ['portfolio-mobile', 'preferences'] as const,
  selections: ['portfolio-mobile', 'selections'] as const,
  model: ['portfolio-mobile', 'model'] as const,
  reports: ['portfolio-mobile', 'reports'] as const,
  tasks: ['portfolio-mobile', 'tasks'] as const,
  submitTask: ['portfolio-mobile', 'submit-task'] as const,
}

const json = (method: 'POST' | 'PUT', body: unknown) => ({ method, body: JSON.stringify(body), quiet: true })
export const mobileApi = {
  signals: () => request<{ signals: MobileSignal[]; minute_status: string }>(root + '/signals', { quiet: true, cache: 'no-store' }),
  read: (ids: string[]) => request(root + '/signals/read', json('POST', { ids })),
  prefs: () => request<{ preferences: Preferences; channel: string }>(root + '/signals/preferences', { quiet: true }),
  savePrefs: (prefs: Preferences) => request<{ preferences: Preferences; channel: string }>(root + '/signals/preferences', json('PUT', prefs)),
  selections: () => request<{ strategies: MobileStrategy[] }>(root + '/selections', { quiet: true, cache: 'no-store' }),
  publishSelections: () => request<{
    as_of: string; outcomes: Record<string, string>; failures: Record<string, string>; labels: Record<string, string>
  }>(root + '/selections/publish', { ...json('POST', {}), timeoutMs: 240_000 }),
  publishIndicators: () => request<{ as_of: string; received: number; skipped: string[] }>(
    root + '/ai/indicators/publish', { ...json('POST', {}), timeoutMs: 120_000 },
  ),
  model: () => request<ModelStatus>(root + '/ai/config', { quiet: true, cache: 'no-store' }),
  saveModel: (draft: ModelDraft) => request<ModelStatus>(root + '/ai/config', json('PUT', draft)),
  testModel: (draft: ModelDraft) => request<{ ok: boolean }>(root + '/ai/test', { ...json('POST', draft), timeoutMs: 35_000 }),
  reports: (before: string | null) => request<{ reports: AnalysisReport[]; next_cursor: string | null }>(
    root + '/ai/reports' + (before ? '?before=' + encodeURIComponent(before) : ''), { quiet: true, cache: 'no-store' },
  ),
  report: (id: string) => request<AnalysisReport>(root + '/ai/reports/' + encodeURIComponent(id), { quiet: true, cache: 'no-store' }),
  tasks: () => request<{ tasks: MobileTask[] }>(root + '/tasks', { quiet: true, cache: 'no-store' }),
  submitTask: (task: TaskRequest) => request<MobileTask>(root + '/tasks', json('POST', task)),
}

export const mobileTime = new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', dateStyle: 'short', timeStyle: 'short' })
export const mobileError = (error: unknown) => error instanceof Error ? error.message : '请求失败，请重试'
