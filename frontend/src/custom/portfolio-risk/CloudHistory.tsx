import { lazy, Suspense, useEffect, useId, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { ArrowLeft, ChevronRight } from 'lucide-react'
import { ApiError, type StrategyBacktestTrade } from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import { stockLabel } from '@/lib/stockNames'
import { riskApi, type CloudRunSummary } from './api'

const RunChart = lazy(() => import('./RunChart').catch(() => ({
  default: () => <p role="alert">曲线加载失败，请刷新页面后重试。</p>,
})))
const PAGE_SIZE = 20
const integer = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 0 })
const money = new Intl.NumberFormat('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
const price = new Intl.NumberFormat('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 4 })
const exitLabels: Record<string, string> = {
  signal: '策略信号', stop_loss: '止损', take_profit: '止盈',
  trailing_stop: '移动止损', trailing_take_profit: '回撤止盈',
  max_hold: '持有期满', pending_exit: '待卖出', end: '回测期末',
}

function percent(value?: number | null) {
  return value == null || !Number.isFinite(value)
    ? '—'
    : (value > 0 ? '+' : '') + (value * 100).toFixed(2) + '%'
}

function amount(value: number | undefined, formatter = money) {
  return value == null || !Number.isFinite(value) ? '—' : formatter.format(value)
}

function dateTime(value?: string, time?: string) {
  if (!value) return '—'
  const date = value.replace('T', ' ').slice(0, 16)
  return date.length > 10 || !time ? date : date + ' ' + time.slice(0, 5)
}

function exitLabel(reason: string) {
  return Object.prototype.hasOwnProperty.call(exitLabels, reason) ? exitLabels[reason] : reason || '—'
}

function Trade({ trade }: { trade: StrategyBacktestTrade }) {
  const pending = trade.exit_reason === 'pending_exit'
  const fills = Array.isArray(trade.exit_fills) ? trade.exit_fills : []
  return (
    <article className="pr-run-trade">
      <div className="pr-line">
        <strong>{stockLabel(trade.symbol, trade.name)}</strong>
        {!pending && (
          <b className="pr-return" data-profit={trade.pnl_pct < 0 ? 'loss' : trade.pnl_pct > 0 ? 'gain' : undefined}>
            {percent(trade.pnl_pct)}
          </b>
        )}
      </div>
      <dl className="pr-pairs">
        <div>
          <dt>买入成交</dt>
          <dd>{dateTime(trade.entry_date, trade.entry_fill_time)}</dd>
          <dd>{amount(trade.entry_price, price)} 元</dd>
        </div>
        <div>
          <dt>卖出成交</dt>
          {pending ? <dd>待卖出</dd> : <>
            <dd>{dateTime(trade.exit_date, trade.exit_fill_time)}</dd>
            <dd>{amount(trade.exit_price, price)} 元</dd>
          </>}
        </div>
        <div>
          <dt>数量</dt>
          <dd>{trade.shares == null && trade.lots != null
            ? amount(trade.lots, price) + ' 手' : amount(trade.shares, integer) + ' 股'}</dd>
        </div>
        <div>
          <dt>{pending ? '退出状态' : '退出原因'}</dt>
          <dd>{exitLabel(trade.exit_reason)}</dd>
        </div>
        {trade.pnl_amount != null && !pending && (
          <div>
            <dt>成交盈亏</dt>
            <dd>{amount(trade.pnl_amount)} 元</dd>
          </div>
        )}
        {trade.duration != null && (
          <div>
            <dt>持有天数</dt>
            <dd>{trade.duration} 天</dd>
          </div>
        )}
      </dl>
      {fills.length > 1 && (
        <details>
          <summary>分批卖出记录（{fills.length} 笔）</summary>
          <ul className="pr-run-fills">
            {fills.map((fill, i) => (
              <li key={i}>{dateTime(fill.date, fill.time)} · {amount(fill.shares, integer)} 股 · {amount(fill.price, price)} 元</li>
            ))}
          </ul>
        </details>
      )}
    </article>
  )
}

function Trades({ trades }: { trades: StrategyBacktestTrade[] }) {
  const [page, setPage] = useState(0)
  const heading = useRef<HTMLHeadingElement>(null)
  const pages = Math.ceil(trades.length / PAGE_SIZE)
  const changePage = (next: number) => {
    setPage(next)
    heading.current?.focus({ preventScroll: true })
    heading.current?.scrollIntoView({ block: 'start' })
  }
  return (
    <section className="pr-card">
      <div className="pr-line">
        <h2 ref={heading} className="pr-run-trade-title" tabIndex={-1}>成交明细</h2>
        <small>共 {trades.length} 笔</small>
      </div>
      {trades.length ? trades.slice(page * PAGE_SIZE, (page + 1) * PAGE_SIZE).map((trade, i) => (
        <Trade key={page * PAGE_SIZE + i} trade={trade} />
      )) : <p>此回测未保存成交明细。</p>}
      {pages > 1 && (
        <div className="pr-line pr-run-pages">
          <button type="button" className="pr-outline" disabled={page === 0} onClick={() => changePage(page - 1)}>上一页</button>
          <small role="status">{page + 1} / {pages} 页</small>
          <button type="button" className="pr-outline" disabled={page + 1 >= pages} onClick={() => changePage(page + 1)}>下一页</button>
        </div>
      )}
    </section>
  )
}

type NamedRunSummary = CloudRunSummary & { strategy_name?: string | null }

function strategyTitle(summary: NamedRunSummary, archivedName?: string) {
  const name = [summary.strategy_name, archivedName]
    .find(value => typeof value === 'string' && /[\u3400-\u9fff]/.test(value))
  return name?.trim() || (summary.strategy_id === 'custom_swing_ma20_v1' ? '波段基准策略' : '自定义策略')
}

function RunDetail({ summary, close }: { summary: NamedRunSummary; close: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null)
  const returnButton = useRef<HTMLButtonElement>(null)
  const title = useId()
  const query = useQuery({
    queryKey: QK.portfolioRiskRun(summary.run_id),
    queryFn: async ({ signal }) => {
      const data = await riskApi.run(summary.run_id, signal)
      if (data?.run_id !== summary.run_id) throw new Error('回测编号与云端档案不一致')
      return data
    },
    staleTime: Infinity,
    gcTime: 0,
    networkMode: 'always',
    retry: false,
  })

  useEffect(() => {
    const el = dialog.current!
    el.showModal()
    returnButton.current?.focus()
    return () => el.close()
  }, [])

  const run = query.data
  const start = typeof run?.config?.start === 'string' ? run.config.start.slice(0, 10) : null
  const end = typeof run?.config?.end === 'string' ? run.config.end.slice(0, 10) : null
  const status = query.error instanceof ApiError ? query.error.status : null
  return (
    <dialog className="pr-run-dialog" ref={dialog} aria-labelledby={title} onCancel={event => {
      event.preventDefault()
      close()
    }}>
      <header className="pr-line pr-run-head">
        <button ref={returnButton} type="button" className="pr-ghost" onClick={close}>
          <ArrowLeft size={17} aria-hidden="true" /> 返回记录
        </button>
        <h2 id={title}>回测详情</h2>
      </header>
      <div className="pr-stack pr-run-content">
        <section className="pr-card">
          <h2>{strategyTitle(summary, run?.strategy_info?.name)}</h2>
          <small className="pr-run-meta">{start && end ? start + ' 至 ' + end : dateTime(summary.created_at)} · {summary.run_id}</small>
          <div className="pr-run-score">
            <span>收益 {percent(summary.summary.total_return)}</span>
            <span>最大回撤 {percent(summary.summary.max_drawdown)}</span>
            <span>成交 {summary.summary.n_trades ?? '—'} 笔</span>
          </div>
        </section>
        {query.isPending && <p role="status">正在读取云端回测详情…</p>}
        {query.isError && (
          <section className="pr-card">
            <p role="alert">{status === 404 ? '找不到这条云端回测记录。'
              : status === 401 ? '登录已失效，请重新登录。' : '暂时无法读取回测详情。'}</p>
            {status !== 401 && status !== 404 && (
              <button type="button" className="pr-outline" onClick={() => void query.refetch()}>重试</button>
            )}
          </section>
        )}
        {run && <>
          <section className="pr-card" aria-label="净值与回撤曲线">
            <h2>净值与回撤</h2>
            <Suspense fallback={<p role="status">正在加载曲线…</p>}>
              <RunChart run={run} />
            </Suspense>
          </section>
          <Trades trades={Array.isArray(run.trades) ? run.trades.filter(trade => trade?.symbol) : []} />
        </>}
      </div>
    </dialog>
  )
}

export default function CloudHistory() {
  const [selected, setSelected] = useState<NamedRunSummary | null>(null)
  const history = useQuery({
    queryKey: QK.portfolioRiskRuns, queryFn: riskApi.history,
    refetchInterval: 15000, retry: false, networkMode: 'always',
  })
  return (
    <section className="pr-card pr-run-history">
      <h2>云端回测记录</h2>
      <p>最近 30 次策略回测</p>
      {history.isError ? <p role="alert">回测记录读取失败，请稍后刷新。</p>
        : history.isLoading ? <p role="status">正在读取…</p>
        : !history.data?.runs.length ? <p>暂无已上传的回测。</p>
        : history.data.runs.map(run => (
          <button type="button" key={run.run_id} className="pr-run-link" aria-haspopup="dialog" onClick={() => setSelected(run)}>
            <span>
              <strong>{strategyTitle(run)}</strong>
              <span className="pr-run-score">
                <span>收益 {percent(run.summary.total_return)}</span>
                <span>回撤 {percent(run.summary.max_drawdown)}</span>
                <span>成交 {run.summary.n_trades ?? '—'} 笔</span>
              </span>
              <small>{dateTime(run.created_at)} · {run.run_id}</small>
            </span>
            <ChevronRight size={18} aria-hidden="true" />
          </button>
        ))}
      {selected && <RunDetail key={selected.run_id} summary={selected} close={() => setSelected(null)} />}
    </section>
  )
}
