// @vitest-environment jsdom
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import CloudHistory from './CloudHistory'
import type { CloudRun } from './api'

vi.mock('./RunChart', () => ({
  default: ({ run }: { run: CloudRun }) => (
    <div>{run.equity_curve?.length ?? 0} 个净值点，{run.drawdown_curve?.length ?? 0} 个回撤点</div>
  ),
}))

const path = '/api/custom/portfolio-risk/runs'
const first = {
  run_id: '02924d36a2', strategy_id: 'custom_swing_ma20_v1', created_at: '2026-12-17T18:02:00+08:00',
  summary: { total_return: -0.3579, max_drawdown: -0.4115, n_trades: 21 },
}
const archived = {
  run_id: first.run_id,
  config: { start: '2026-10-14', end: '2026-12-17' },
  equity_curve: [{ date: '2026-10-15', value: 100000 }, { date: '2026-10-16', value: 98000 }],
  drawdown_curve: [{ date: '2026-10-15', value: 0 }, { date: '2026-10-16', value: -0.02 }],
  trades: Array.from({ length: 21 }, (_, i) => ({
    symbol: '688368.SH', name: '测试标的' + (i + 1),
    entry_date: '2026-10-15', entry_fill_time: '09:30',
    exit_date: '2026-10-16', exit_fill_time: '09:30',
    entry_price: 89.30, exit_price: 89, shares: 100, pnl_pct: -0.0034,
    pnl_amount: -30, exit_reason: 'signal', duration: 1,
  })),
} satisfies CloudRun

let root: Root
let host: HTMLDivElement
let client: QueryClient
let response: unknown
let listing: unknown[]
let failed: boolean
let fetchMock: ReturnType<typeof vi.fn>

function json(data: unknown, status = 200) {
  return new Response(JSON.stringify(data), { status, headers: { 'Content-Type': 'application/json' } })
}

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  host = document.createElement('div')
  document.body.appendChild(host)
  root = createRoot(host)
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  response = archived
  listing = [first]
  failed = false
  fetchMock = vi.fn(async (url: string) => {
    if (url === path) return json({ runs: listing })
    if (url === path + '/' + first.run_id) return failed ? json({ detail: '暂时不可用' }, 503) : json(response)
    return json({}, 404)
  })
  vi.stubGlobal('fetch', fetchMock)
  Object.defineProperties(HTMLDialogElement.prototype, {
    showModal: { configurable: true, value(this: HTMLDialogElement) { this.open = true } },
    close: { configurable: true, value(this: HTMLDialogElement) { this.open = false } },
  })
  Element.prototype.scrollIntoView = vi.fn()
})

afterEach(() => {
  act(() => root.unmount())
  client.clear()
  host.remove()
  vi.unstubAllGlobals()
})

async function until(assert: () => void) {
  for (let attempt = 0; attempt < 20; attempt++) {
    await act(async () => { await new Promise(resolve => setTimeout(resolve, 15)) })
    try {
      assert()
      return
    } catch (error) {
      if (attempt === 19) throw error
    }
  }
}

function button(label: string) {
  const target = [...host.querySelectorAll('button')].find(node => node.textContent?.includes(label))
  if (!target) throw new Error('找不到按钮 ' + label)
  return target
}

async function load(label = '波段基准策略') {
  await act(async () => {
    root.render(<QueryClientProvider client={client}><CloudHistory /></QueryClientProvider>)
  })
  await until(() => expect(button(label)).toBeTruthy())
}

it('按点击的编号读取已归档曲线和成交，支持分页并返回记录', async () => {
  await load()
  expect(fetchMock.mock.calls.map(call => call[0])).toEqual([path])
  await act(async () => button('波段基准策略').click())
  await until(() => expect(host.textContent).toContain('2 个净值点，2 个回撤点'))
  expect(fetchMock.mock.calls.map(call => call[0])).toEqual([path, path + '/' + first.run_id])
  expect(host.querySelector('dialog')?.open).toBe(true)
  expect(host.textContent).toContain('2026-10-15 09:30')
  expect(host.textContent).toContain('688368.SH')
  expect(host.textContent).toContain('89.30 元')
  expect(host.querySelectorAll('.pr-run-trade')).toHaveLength(20)
  await act(async () => button('下一页').click())
  expect(host.querySelectorAll('.pr-run-trade')).toHaveLength(1)
  expect(host.textContent).toContain('测试标的21')
  await act(async () => button('返回记录').click())
  expect(host.querySelector('dialog')).toBeNull()
})

it('详情请求失败可以重试，也能打开只归档摘要的旧结果', async () => {
  failed = true
  response = { run_id: first.run_id }
  await load()
  await act(async () => button('波段基准策略').click())
  await until(() => expect(host.querySelector('[role="alert"]')?.textContent).toContain('暂时无法读取回测详情'))
  failed = false
  await act(async () => button('重试').click())
  await until(() => expect(host.textContent).toContain('此回测未保存成交明细'))
})

it('列表和详情使用同一个中文策略名称，保留回测编号', async () => {
  const id = 'research_double_golden_5_20_v1'
  listing = [{ ...first, strategy_id: id, strategy_name: '当日双金叉' }]
  response = { ...archived, strategy_info: { name: '均线与 MACD 同日双金叉（实验定义）' } }
  await load('当日双金叉')
  expect(button('当日双金叉').textContent).toContain(first.run_id)
  expect(host.textContent).not.toContain(id)
  await act(async () => button('当日双金叉').click())
  await until(() => expect(host.textContent).toContain('2 个净值点，2 个回撤点'))
  expect(host.querySelector('.pr-run-content h2')?.textContent).toBe('当日双金叉')
})

it('仅有内部编号的旧档以自定义策略显示', async () => {
  listing = [{ ...first, strategy_id: 'legacy_custom_id', strategy_name: 'legacy_custom_id' }]
  response = { ...archived, strategy_info: { name: 'legacy_custom_id' } }
  await load('自定义策略')
  await act(async () => button('自定义策略').click())
  await until(() => expect(host.textContent).toContain('2 个净值点，2 个回撤点'))
  expect(host.textContent).not.toContain('legacy_custom_id')
})
