// @vitest-environment jsdom
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { expect, it, vi } from 'vitest'
import { QK } from '@/lib/queryKeys'
import Page from './Page'
import type { Overview, Row } from './api'
import { mobileKeys, type MobileSignal } from './mobileApi'

const row: Row = {
  lot: { id: 'fixed', symbol: '300570.SZ', qty: 100, cost_price: 100, stop_pct: 8, target_pct: 0, lead_days: 1 },
  name: '测试标的', state: 'missing', label: '待核验', note: '等待收盘日线', phase: 'pending',
  price: null, peak: null, line: null, next_line: null, profit: null, giveback: null, ma20: null,
  atr: null, restricted: false, as_of: null,
}

it('在手机持仓卡片展示可用的保护价，并标明价格类型', async () => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  const host = document.createElement('div')
  const root = createRoot(host)
  const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity } } })
  const data: Overview = {
    mode: 'cloud', storage: 'mysql', channel: '未开启', checked_at: null, issue: '', events: [], research: null,
    rows: [
      row,
      { ...row, state: 'normal', label: '观察中', phase: 'live', line: 108.5, lot: { ...row.lot, id: 'trailing' } },
      { ...row, lot: { ...row.lot, id: 'no-stop', stop_pct: 0, target_pct: 10 } },
    ],
  }
  client.setQueryData(QK.portfolioRisk, data)
  client.setQueryData(mobileKeys.signals, { signals: [] })

  try {
    await act(async () => root.render(<QueryClientProvider client={client}><Page standalone /></QueryClientProvider>))
    expect(host.querySelector('.pr-mobile')).toBeTruthy()
    const [fixed, trailing, missing] = [...host.querySelectorAll('.pr-position')]
    expect(fixed.querySelector('.pr-metrics')?.textContent).toContain('止损参考价92.00')
    const stopDetail = [...fixed.querySelectorAll('dt')].find(term => term.textContent === '止损参考价')
    expect(stopDetail?.nextElementSibling?.textContent).toBe('92.00')
    expect(trailing.querySelector('.pr-metrics')?.textContent).toContain('浮盈保护线108.50')
    expect(missing.querySelector('.pr-metrics')?.textContent).toContain('浮盈保护线—')
  } finally {
    act(() => root.unmount())
    client.clear()
    vi.unstubAllGlobals()
  }
})

it.each([{ rows: [] }, { rows: [row] }])('在风险概览提供信号提醒入口', async ({ rows }) => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  const host = document.createElement('div')
  const root = createRoot(host)
  const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity } } })
  const data: Overview = {
    mode: 'cloud', storage: 'mysql', channel: '飞书', checked_at: null, issue: '', events: [], research: null, rows,
  }
  const signal: MobileSignal = {
    id: 'risk:1', kind: 'risk', symbol: row.lot.symbol, title: '测试信号', note: '等待复核',
    occurred_at: '2026-12-17T10:00:00+08:00', delivery: '仅站内', read: false,
  }
  client.setQueryData(QK.portfolioRisk, data)
  client.setQueryData(mobileKeys.signals, { signals: rows.length ? [signal] : [] })

  try {
    await act(async () => root.render(<QueryClientProvider client={client}><Page standalone /></QueryClientProvider>))
    expect(host.textContent).not.toMatch(/外部通知|预警演练|体验一次预警/)
    const shortcut = host.querySelector<HTMLButtonElement>('.pr-summary .pr-foot button')
    expect(shortcut?.textContent).toBe(rows.length ? '信号提醒 · 1 条未读' : '信号提醒')
    if (!rows.length) {
      expect(host.querySelector('.pr-empty button')?.textContent).toBe('登记持仓')
    }
    await act(async () => shortcut?.click())
    expect(host.querySelector('#pr-signals-title')?.textContent).toBe('信号提醒')
  } finally {
    act(() => root.unmount())
    client.clear()
    vi.unstubAllGlobals()
  }
})
