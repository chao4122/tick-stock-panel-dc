// @vitest-environment jsdom
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { expect, it, vi } from 'vitest'
import { QK } from '@/lib/queryKeys'
import Page from './Page'
import { PublishSelections } from './MobileStrategies'
import { riskApi, type Overview, type Row } from './api'
import { mobileApi, mobileKeys, type AnalysisReport, type MobileSignal, type MobileTask, type TradeBook } from './mobileApi'

const row: Row = {
  lot: { id: 'fixed', symbol: '300570.SZ', qty: 100, cost_price: 100, stop_pct: 8, target_pct: 0, lead_days: 1 },
  name: '测试标的', state: 'missing', label: '待核验', note: '等待收盘日线', phase: 'pending',
  price: null, peak: null, line: null, next_line: null, profit: null, giveback: null, ma20: null,
  atr: null, restricted: false, as_of: null,
}

it('手机交易提醒打开实际成交登记，并保留真实股数与信号来源', async () => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  const host = document.createElement('div')
  const root = createRoot(host)
  const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity } } })
  const overview: Overview = {
    mode: 'cloud', storage: 'mysql', channel: '飞书', checked_at: null, issue: '', events: [], research: null, rows: [row],
  }
  const book: TradeBook = {
    revision: 14, config: null, watch: [], cycles: [], fills: [],
    positions: [{ symbol: row.lot.symbol, qty: 100, sellable: 100, cost: 100 }],
  }
  const signal: MobileSignal = {
    id: 'mobile:41', kind: 'trade', action: 'reduce', title: '减仓提醒', note: '建议 100 股',
    symbol: row.lot.symbol, read: true, delivery: '已投递', qty: 100, occurred_at: '2026-12-21T15:35:00+08:00',
  }
  client.setQueryData(QK.portfolioRisk, overview)
  client.setQueryData(mobileKeys.trades, book)
  client.setQueryData(mobileKeys.signals, { signals: [signal], minute_status: '' })
  vi.spyOn(riskApi, 'overview').mockResolvedValue(overview)
  vi.spyOn(mobileApi, 'trades').mockResolvedValue(book)
  vi.spyOn(mobileApi, 'signals').mockResolvedValue({ signals: [signal], minute_status: '' })
  const record = vi.spyOn(mobileApi, 'recordFill').mockResolvedValue({})
  const click = (title: string) => act(async () => {
    const button = [...host.querySelectorAll<HTMLButtonElement>('button')].find(el => el.textContent?.trim() === title)
    expect(button).toBeTruthy()
    button?.click()
  })
  try {
    await act(async () => root.render(<QueryClientProvider client={client}><Page standalone /></QueryClientProvider>))
    await click('持仓生命周期')
    expect(host.querySelector('section[aria-label="持仓生命周期"]')?.textContent).toContain('现有持仓')
    await click('信号提醒')
    await click('交易提醒')
    await click('登记实际成交')
    const form = host.querySelector('form')!
    await act(async () => {
      const priceField = form.elements.namedItem('price') as HTMLInputElement
      const quantityField = form.elements.namedItem('qty') as HTMLInputElement
      priceField.value = '95'
      quantityField.value = '50'
      form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }))
    })
    expect(record).toHaveBeenCalledWith(expect.objectContaining({
      symbol: row.lot.symbol, side: 'sell', qty: 50, price: '95', signal_id: '41', revision: 14,
    }))
  } finally {
    act(() => root.unmount())
    client.clear()
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
  }
})

it('用独立入口同步 PC 日线指标并显示结果', async () => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  const host = document.createElement('div')
  const root = createRoot(host)
  const client = new QueryClient()
  const sync = vi.spyOn(mobileApi, 'publishIndicators').mockResolvedValue({
    as_of: '2026-12-21', received: 2, skipped: ['600002.SH'],
  })
  try {
    await act(async () => root.render(<QueryClientProvider client={client}><PublishSelections /></QueryClientProvider>))
    await act(async () => {
      [...host.querySelectorAll('button')].find(button => button.textContent === '同步 AI 日线指标')?.click()
    })
    await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)) })
    expect(sync).toHaveBeenCalledTimes(1)
    expect(host.querySelector('[role="status"]')?.textContent).toContain('已同步 2 只 · 1 只日线不足')
  } finally {
    act(() => root.unmount())
    client.clear()
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
  }
})

it('在手机持仓卡片展示可用的保护价，并标明价格类型', async () => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  const host = document.createElement('div')
  const root = createRoot(host)
  const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity } } })
  const data: Overview = {
    mode: 'cloud', storage: 'mysql', channel: '未开启', checked_at: null, issue: '', events: [], research: null,
    rows: [
      row,
      {
        ...row,
        lot: { ...row.lot, id: 'pending-reference' },
        reference: {
          as_of: '2026-12-17T14:59:45+08:00', price: 105, profit: 5, line: 104,
          ma20: 101, peak: 110, atr: 3, giveback: 5,
        },
      },
      { ...row, state: 'normal', label: '观察中', phase: 'live', line: 108.5, lot: { ...row.lot, id: 'trailing' } },
      { ...row, lot: { ...row.lot, id: 'no-stop', stop_pct: 0, target_pct: 10 } },
    ],
  }
  client.setQueryData(QK.portfolioRisk, data)
  client.setQueryData(mobileKeys.signals, { signals: [] })

  try {
    await act(async () => root.render(<QueryClientProvider client={client}><Page standalone /></QueryClientProvider>))
    expect(host.querySelector('.pr-mobile')).toBeTruthy()
    const [fixed, pending, trailing, missing] = [...host.querySelectorAll('.pr-position')]
    expect(fixed.querySelector('.pr-metrics')?.textContent).toContain('止损参考价92.00')
    const stopDetail = [...fixed.querySelectorAll('dt')].find(term => term.textContent === '止损参考价')
    expect(stopDetail?.nextElementSibling?.textContent).toBe('92.00')
    expect(pending.querySelector('.pr-metrics')?.textContent).toContain('参考价105.00')
    expect(pending.querySelector('.pr-metrics')?.textContent).toContain('成本收益+5.00%')
    expect(pending.querySelector('.pr-metrics')?.textContent).toContain('浮盈保护线104.00')
    expect(pending.querySelector('.pr-metrics')?.textContent).toContain('MA20101.00')
    expect(pending.textContent).toContain('参考行情 · 2026-12-17 14:59:45')
    expect(pending.textContent).toContain('等待收盘日线')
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
    const signals = host.querySelector('section[aria-label="信号提醒"]')
    expect(signals?.querySelector('[aria-label="信号分类"]')).toBeTruthy()
    expect(signals?.querySelector('h2')).toBeNull()
  } finally {
    act(() => root.unmount())
    client.clear()
    vi.unstubAllGlobals()
  }
})

it('通过手机导航切换策略选股和 AI 分析，并打开模型配置', async () => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  const host = document.createElement('div')
  const root = createRoot(host)
  const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity } } })
  const data: Overview = {
    mode: 'cloud', storage: 'mysql', channel: '未开启', checked_at: null, issue: '', events: [], research: null, rows: [row],
  }
  client.setQueryData(QK.portfolioRisk, data)
  client.setQueryData(mobileKeys.signals, { signals: [] })
  client.setQueryData(mobileKeys.selections, { strategies: [] })
  client.setQueryData(mobileKeys.model, { configured: true, model: 'test-model', base_url: '', allowed_hosts: [] })
  client.setQueryData(mobileKeys.reports, { pages: [{ reports: [], next_cursor: null }], pageParams: [null] })

  try {
    await act(async () => root.render(<QueryClientProvider client={client}><Page standalone /></QueryClientProvider>))
    const tabs = [...host.querySelectorAll<HTMLButtonElement>('nav button')]
    const openTab = (name: string) => act(async () => tabs.find((tab) => tab.textContent?.trim() === name)?.click())

    await openTab('策略选股')
    const strategies = host.querySelector('section[aria-label="策略选股"]')
    expect(strategies?.querySelector('[aria-label="策略分类"]')).toBeTruthy()
    expect(strategies?.querySelector('h2')).toBeNull()

    await openTab('AI 分析')
    const ai = host.querySelector('section[aria-label="AI 分析"]')
    expect(ai?.querySelector('h2')).toBeNull()
    const setup = ai?.querySelector<HTMLButtonElement>('header button')
    expect(setup?.textContent?.trim()).toBe('模型配置')
    expect(setup?.getAttribute('aria-expanded')).toBe('false')
    await act(async () => setup?.click())
    expect(setup?.getAttribute('aria-expanded')).toBe('true')
    expect(ai?.querySelector('input[type="url"]')).toBeTruthy()
  } finally {
    act(() => root.unmount())
    client.clear()
    vi.unstubAllGlobals()
  }
})

it('切换手机页签后可以找回每次生成的报告并按 Markdown 阅读', async () => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  const host = document.createElement('div')
  const root = createRoot(host)
  const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity } } })
  const data: Overview = {
    mode: 'cloud', storage: 'mysql', channel: '未开启', checked_at: null, issue: '', events: [], research: null, rows: [row],
  }
  client.setQueryData(QK.portfolioRisk, data)
  client.setQueryData(mobileKeys.signals, { signals: [] })
  client.setQueryData(mobileKeys.selections, { strategies: [] })
  client.setQueryData(mobileKeys.model, { configured: true, model: 'test-model', base_url: '', allowed_hosts: [] })

  const saved: AnalysisReport[] = []
  const loadReports = vi.spyOn(mobileApi, 'reports').mockImplementation(async () => ({ reports: [...saved], next_cursor: null }))
  let finish: (() => void) | undefined
  const tasks: MobileTask[] = []
  vi.spyOn(mobileApi, 'tasks').mockImplementation(async () => ({ tasks: [...tasks] }))
  vi.spyOn(mobileApi, 'report').mockImplementation(async id => saved.find(report => report.id === id)!)
  const analyze = vi.spyOn(mobileApi, 'submitTask').mockImplementation(async (request) => {
    const created_at = '2026-12-21T15:35:00+08:00'
    if (request.kind === 'review') {
      const review: MobileTask = { id: 'review', kind: 'review', status: 'succeeded', created_at,
        started_at: created_at, finished_at: created_at, message: '',
        result: { checked_at: created_at, rows: [{ symbol: row.lot.symbol, name: row.name, label: '观察中', as_of: created_at, note: '复核完成' }] } }
      tasks.unshift(review)
      return review
    }
    const { ask } = request
    const task: MobileTask = { id: String(tasks.length + 1), kind: 'analysis', symbol: ask.symbol, topic: ask.topic,
      status: 'running', created_at, started_at: created_at, finished_at: null, message: '', result: null }
    tasks.unshift(task)
    finish = () => {
      const report: AnalysisReport = {
        id: task.id, created_at,
        symbol: ask.symbol, topic: ask.topic, name: row.name, model: 'test-model', sources: [],
        analysis: '**核心结论**\n> 等待复核\n### 关键依据\n- **重点数据**已校验\n- **',
        metrics: [{ title: 'PC 收盘日线指标（前复权）', at: '2026-12-21',
          rows: [{ label: 'RSI(14)', value: '58.23' }] }],
      }
      saved.unshift(report)
      tasks[tasks.indexOf(task)] = { ...task, status: 'succeeded', finished_at: created_at, result: { report_id: report.id, name: report.name } }
    }
    return task
  })
  const settle = () => act(async () => { await new Promise(resolve => setTimeout(resolve, 0)) })

  try {
    await act(async () => root.render(<QueryClientProvider client={client}><Page standalone /></QueryClientProvider>))
    const openTab = (name: string) => act(async () => {
      [...host.querySelectorAll<HTMLButtonElement>('nav button')].find(tab => tab.textContent?.trim() === name)?.click()
    })
    const generate = () => act(async () => {
      const submit = host.querySelector<HTMLButtonElement>('button[type="submit"]')
      expect(submit?.disabled).toBe(false)
      submit?.form?.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }))
    })
    await openTab('AI 分析')
    await generate()
    expect(analyze).toHaveBeenCalledTimes(1)
    await openTab('信号提醒')
    await act(async () => finish?.())
    await openTab('任务')
    await settle()
    const taskCenter = host.querySelector('section[aria-label="任务中心"]')
    expect(taskCenter?.querySelector('header h2')).toBeNull()
    expect(taskCenter?.querySelector('button[aria-label="刷新任务"]')).not.toBeNull()
    const press = (name: string) => act(async () => {
      [...(taskCenter?.querySelectorAll('button') ?? [])].find(b => b.textContent?.trim() === name)?.click()
    })
    expect(taskCenter?.textContent).toContain('已完成')
    await press('查看报告')
    await settle()
    expect(taskCenter?.querySelector('.pr-ai-answer h3')?.textContent).toBe('核心结论')
    expect(taskCenter?.querySelector('.pr-report-metrics dd')?.textContent).toBe('58.23')
    expect(taskCenter?.querySelector('.pr-ai-answer')?.textContent).not.toContain('**')
    await press('一键复核持仓')
    await settle()
    expect(taskCenter?.textContent).toContain('复核完成')
    await openTab('AI 分析')
    await settle()
    expect(host.querySelector('details[open] .pr-ai-answer h3')?.textContent).toBe('核心结论')
    expect(host.querySelector('.pr-ai-answer blockquote')?.textContent).toBe('等待复核')
    expect(host.querySelector('.pr-ai-answer li strong')?.textContent).toBe('重点数据')

    await act(async () => {
      [...host.querySelectorAll('button')].find(b => b.textContent === '趋势观察')?.click()
    })
    await generate()
    await settle()
    await openTab('信号提醒')
    await act(async () => finish?.())
    await openTab('AI 分析')
    await settle()
    const titles = [...host.querySelectorAll('details.pr-ai-report summary strong')].map(item => item.textContent)
    expect(titles).toEqual(['测试标的 · 300570.SZ · 趋势观察', '测试标的 · 300570.SZ · 风险体检'])
    expect(loadReports).toHaveBeenCalled()
  } finally {
    act(() => root.unmount())
    client.clear()
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
  }
})
