import { request, type Lot, type StrategyBacktestResult } from '@/lib/api'

export type Row = {
  lot: Lot
  name: string
  state: string
  label: string
  note: string
  phase: string
  price: number | null
  peak: number | null
  line: number | null
  next_line: number | null
  profit: number | null
  giveback: number | null
  ma20: number | null
  atr: number | null
  restricted: boolean
  as_of: string | null
  reference?: Pick<Row, 'as_of' | 'price' | 'profit' | 'line' | 'ma20' | 'peak' | 'atr' | 'giveback'>
}
type Event = {
  at: string
  symbol: string
  label: string
  note: string
  state: string
  delivery: string
  id: string
}
export type ExitRule = 'ma' | 'stop' | 'stop_ma' | 'atr' | 'confirmed'
export type Comparison = {
  version: 'paired-close-v1'
  start: string
  end: string
  bars: number
  adjusted: boolean
  digest: string
  groups: {
    group: 'top' | 'early' | 'recent' | 'spread' | 'single'
    start: string
    end: string
    trades: number
    winners: number
    blocked: number
    unfunded: number
    skipped: number
    accounts: number
    scores: {
      rule: ExitRule
      drawdown: number
      worst: number
      gain: number
      giveback: number | null
      tail: number | null
      lost: number
      early: number
      recovered: number
      follow: number
      delayed: number
      days: number
      better: number
    }[]
  }[]
}
export type Selector = 'v1' | 'covered' | 'sector' | 'trend' | 'cool' | 'both' | 'matched' | 'v2'
export type Selection = {
  version: 'swing-selection-v2'
  end: string
  digest: string
  industry_digest: string
  sources: string[]
  coverage: number
  eligible: number
  picks: { symbol: string; sector: string; efficiency: number; premium: number; excess: number }[]
  groups: {
    group: 'main' | 'early' | 'late' | 'ma' | 'single'
    first: string
    last: string
    accounts: number
    rows: {
      rule: Selector
      gain: number
      drawdown: number
      worst: number
      trades: number
      invested: number
      better: number
      up: number
      safer: number
      pending: number
    }[]
  }[]
}
export type Gate = 'A' | 'B' | 'C' | 'D'
export type MarketStudy = {
  version: 'swing-market-v1'
  end: string
  digest: string
  industry_digest: string
  index_digest: string
  index_close: number
  index_ma: number
  width: number
  stocks: number
  groups: {
    group: Selection['groups'][number]['group']
    first: string
    last: string
    accounts: number
    rounds: number
    rows: (Omit<Selection['groups'][number]['rows'][number], 'rule'> & {
      rule: Gate
      allowed: number
      active: number
      active_gain: number | null
      active_dd: number | null
    })[]
  }[]
}
export type Report = {
  market?: MarketStudy | null
  selection?: Selection | null
  comparison?: Comparison | null
  baseline?: {
    run_id: string
    start: string
    end: string
    trades: number
    total_return: number
    max_drawdown: number
    win_rate: number
    checked: boolean
  } | null
  strategy: string
  as_of: string
  generated: string
  universe: number
  eligible: number
  candidates: { symbol: string; close: number; ma20: number; momentum: number; amount: number }[]
  study: {
    days: number
    rank_ic: number | null
    samples: number
    mean_return: number | null
    observations: number
  }[]
}
export type Overview = {
  storage?: 'mysql' | 'file'
  mode: 'local' | 'cloud'
  rows: Row[]
  events: Event[]
  checked_at: string | null
  issue: string
  channel: string
  report_error?: string
  research: { report: Report; expired: boolean; until: string } | null
}
export type CloudRunSummary = {
  run_id: string
  strategy_id: string
  created_at: string
  summary: { total_return: number | null; max_drawdown: number | null; n_trades: number | null }
}

export type CloudRun = Pick<StrategyBacktestResult, 'run_id'> & Partial<Pick<
  StrategyBacktestResult, 'config' | 'stats' | 'strategy_info' | 'equity_curve' | 'drawdown_curve' | 'trades'
>>

const root = '/api/custom/portfolio-risk'
export const riskApi = {
  history: () => request<{ runs: CloudRunSummary[] }>(root + '/runs', { quiet: true, cache: 'no-store' }),
  run: (id: string, signal?: AbortSignal) =>
    request<CloudRun>(root + '/runs/' + encodeURIComponent(id), { quiet: true, cache: 'no-store', signal }),
  overview: () => request<Overview>(root, { quiet: true, cache: 'no-store', timeoutMs: 8000 }),
  backtest: (start: string, end: string) =>
    request<StrategyBacktestResult>('/api/backtest/strategy/run', {
      method: 'POST',
      quiet: true,
      timeoutMs: 300000,
      body: JSON.stringify({
        strategy_id: 'custom_swing_ma20_v1',
        start,
        end,
        asset_type: 'stock',
        audit_future_leak: true,
        entry_fill: 'open_t+1',
        exit_fill: 'open_t+1',
        initial_capital: 100000,
        max_positions: 5,
        commission_pct: 0.0002,
        stamp_tax_pct: 0.0005,
        slippage_bps: 5,
        mode: 'position',
        price_basis: 'qfq',
      }),
    }),
  attach: (id: string) =>
    request(root + '/baseline/' + encodeURIComponent(id), { method: 'POST', quiet: true }),
  market: () => request<MarketStudy>(root + '/market', { method: 'POST', quiet: true, timeoutMs: 240000 }),
  selection: () =>
    request<Selection>(root + '/selection', { method: 'POST', quiet: true, timeoutMs: 240000 }),
  compare: () => request<Comparison>(root + '/compare', { method: 'POST', quiet: true, timeoutMs: 180000 }),
  scan: () => request<Report>(root + '/scan', { method: 'POST', quiet: true, timeoutMs: 120000 }),
  upload: (body: string) =>
    request<{ updated: boolean }>(root + '/report', { method: 'POST', quiet: true, body }),
}
