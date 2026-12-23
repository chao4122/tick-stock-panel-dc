import { useState, type FormEvent, type ReactNode } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ApiError, lotRequestKeys } from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import { stockLabel } from '@/lib/stockNames'
import { mobileApi, mobileError, mobileKeys, mobileTime, tradeLabels, type MobileSignal, type TradeBook, type TradePlan } from './mobileApi'
import StockField from './StockField'
import { stockDirectory } from './stockDirectory'

export type TradeIntent =
  | { type: 'fill'; symbol?: string; side: 'buy' | 'sell'; signal?: MobileSignal }
  | { type: 'watch'; symbol?: string; strategy_id?: string; batch_id?: string; plan?: TradePlan }
  | { type: 'budget' }

function cnInputTime() {
  return new Date(Date.now() + 8 * 3600_000).toISOString().slice(0, 16)
}

function NumberField({ children, name, value, min = '0', step = '0.01', max }: {
  children: ReactNode; name: string; value?: string | number; min?: string; step?: string; max?: string
}) {
  return <label className="pr-mobile-field">{children}
    <input type="number" inputMode={step === '1' ? 'numeric' : 'decimal'}
      name={name} defaultValue={value} min={min} max={max} step={step} required />
  </label>
}

function TradeForm({ intent, book, close }: { intent: TradeIntent; book: TradeBook; close: () => void }) {
  const client = useQueryClient()
  const [stockText, setStockText] = useState('symbol' in intent ? intent.symbol ?? '' : '')
  const [side, setSide] = useState(intent.type === 'fill' ? intent.side : 'buy')
  const [requestKey] = useState(lotRequestKeys)
  const symbol = 'symbol' in intent && intent.symbol ? intent.symbol : stockDirectory.match(stockText).stock?.symbol
  const config = book.config
  const plan = intent.type === 'watch' ? intent.plan : undefined
  const signal = intent.type === 'fill' ? intent.signal : undefined
  const [saved, setSaved] = useState(false)
  const submit = useMutation({
    mutationFn: async (form: FormData) => {
      const field = (name: string) => String(form.get(name) ?? '')
      if (intent.type === 'budget') {
        return mobileApi.tradeBudget({ equity: field('equity'), cash: field('cash'), single_pct: field('single_pct'),
          risk: field('risk'), reduce_pct: field('reduce_pct'), chase_pct: field('chase_pct'),
          pc_candidates: form.has('pc_candidates'), revision: book.revision })
      }
      if (!symbol) throw new Error('请选择股票')
      if (intent.type === 'watch') {
        return mobileApi.saveWatch({ symbol, floor: field('floor'), ceiling: field('ceiling'), stop: field('stop'),
          through: field('through'), batch_id: intent.batch_id, strategy_id: intent.strategy_id })
      }
      const fill = {
        symbol, side, price: field('price'), qty: Number(field('qty')), fee: field('fee'),
        at: field('at') + ':00+08:00', stop_pct: side === 'buy' ? field('stop_pct') : undefined,
        signal_id: signal?.id.split(':')[1], revision: book.revision,
      }
      return mobileApi.recordFill({ ...fill, request_id: requestKey(fill) })
    },
    onError: (error) => {
      if (error instanceof ApiError && error.status === 409) void client.invalidateQueries({ queryKey: mobileKeys.trades })
    },
    onSuccess: () => {
      setSaved(true)
      void client.invalidateQueries({ queryKey: mobileKeys.trades })
      void client.invalidateQueries({ queryKey: mobileKeys.signals })
      void client.invalidateQueries({ queryKey: QK.portfolioRisk })
    },
  })
  const register = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (!submit.isPending) submit.mutate(new FormData(event.currentTarget))
  }
  const title = intent.type === 'budget' ? '资金与风控' : intent.type === 'watch' ? '进场观察计划' : '登记实际成交'
  return (
    <form className="pr-card pr-stack" onSubmit={register}>
      <div className="pr-line"><h3>{title}</h3><button type="button" disabled={submit.isPending} className="pr-ghost" onClick={close}>返回</button></div>
      {saved ? <p role="status">已保存</p> : <>
        {intent.type !== 'budget' && (intent.symbol ? <strong>{stockLabel(intent.symbol)}</strong> :
          <StockField text={stockText} change={setStockText} result={stockDirectory.match(stockText)} />)}
        {intent.type === 'budget' && <>
          <NumberField name="equity" min="0.01" value={config?.equity}>组合资金基数（元）</NumberField>
          <NumberField name="cash" value={Math.max(0, Number(config?.cash ?? 0))}>可用现金（元）</NumberField>
          <NumberField name="single_pct" min="0.01" max="100" value={config?.single_pct}>单股仓位上限（%）</NumberField>
          <NumberField name="risk" min="0.01" value={config?.risk}>单笔风险预算（元）</NumberField>
          <NumberField name="reduce_pct" min="0.01" max="100" value={config?.reduce_pct}>确认走弱时减持现有股数（%）</NumberField>
          <NumberField name="chase_pct" min="0.01" max="10" value={config?.chase_pct ?? '1'}>PC 突破候选最高追价幅度（%）</NumberField>
          <label className="pr-mobile-toggle">监控最近一期 PC 海龟突破候选
            <input name="pc_candidates" type="checkbox" defaultChecked={config?.pc_candidates ?? true} />
          </label>
        </>}
        {intent.type === 'watch' && <>
          <NumberField name="floor" value={plan?.floor} min="0.0001" step="0.0001">进场价下限</NumberField>
          <NumberField name="ceiling" value={plan?.ceiling} min="0.0001" step="0.0001">进场价上限</NumberField>
          <NumberField name="stop" value={plan?.stop} min="0.0001" step="0.0001">计划止损价</NumberField>
          <label className="pr-mobile-field">监控截止交易日
            <input name="through" type="date" required min={cnInputTime().slice(0, 10)} defaultValue={plan?.through ?? cnInputTime().slice(0, 10)} />
          </label>
        </>}
        {intent.type === 'fill' && <>
          <label className="pr-mobile-field">方向
            <select value={side} disabled={!!signal} onChange={event => setSide(event.target.value as 'buy' | 'sell')}>
              <option value="buy">买入</option><option value="sell">卖出</option>
            </select>
          </label>
          {signal && <small>历史建议 {signal.qty ?? 0} 股。请以券商的实际成交为准。</small>}
          <label className="pr-mobile-field">成交时间（北京时间）
            <input type="datetime-local" name="at" defaultValue={cnInputTime()} required />
          </label>
          <NumberField name="price" min="0.0001" step="0.0001">实际成交价</NumberField>
          <NumberField name="qty" step="1" min="1">实际成交股数</NumberField>
          <NumberField name="fee" min="0" step="0.0001" value={0}>成交费用（元）</NumberField>
          {side === 'buy' && <NumberField name="stop_pct" min="0.000001" max="99.999999" step="0.000001">新批次止损幅度（%）</NumberField>}
          {side === 'sell' && <small>{signal?.action === 'exit' ? '优先扣减止损提醒涉及的可卖批次。' :
            '按买入时间从最早的可卖批次开始扣减。'}</small>}
        </>}
        <button className="pr-action" disabled={submit.isPending || (intent.type !== 'budget' && !symbol)}>
          {submit.isPending ? '正在保存…' : intent.type === 'fill' ? '确认登记成交' : '保存'}
        </button>
        {submit.isError && <p role="alert">{mobileError(submit.error)}</p>}
      </>}
    </form>
  )
}

export default function MobileLifecycle({ intent, setIntent, back }: {
  intent: TradeIntent | null; setIntent: (intent: TradeIntent | null) => void; back: () => void
}) {
  const client = useQueryClient()
  const query = useQuery({ queryKey: mobileKeys.trades, queryFn: mobileApi.trades, retry: false })
  const remove = useMutation({
    mutationFn: mobileApi.removeWatch,
    onSuccess: () => client.invalidateQueries({ queryKey: mobileKeys.trades }),
  })
  const book = query.data
  return <section className="pr-stack" aria-label="持仓生命周期">
    <div className="pr-line"><h2>持仓生命周期</h2><button className="pr-ghost" onClick={back}>持仓预警</button></div>
    {query.isError && <p role="alert">{mobileError(query.error)} <button className="pr-ghost" onClick={() => void query.refetch()}>重试</button></p>}
    {query.isPending && <small>正在读取交易记录…</small>}
    {book && (intent ? <TradeForm intent={intent} book={book} close={() => setIntent(null)} /> : <>
      <div className="pr-mobile-filters">
        <button className="pr-outline" onClick={() => setIntent({ type: 'budget' })}>资金与风控</button>
        <button className="pr-outline" onClick={() => setIntent({ type: 'watch' })}>添加观察</button>
        <button className="pr-action" onClick={() => setIntent({ type: 'fill', side: 'buy' })}>登记买入</button>
      </div>
      {!book.config && <small>设置资金与风险预算后，进场和加仓提醒会计算建议股数。</small>}
      {book.positions.map(pos => <article className="pr-card pr-stack" key={pos.symbol}>
        <strong>{stockLabel(pos.symbol)}</strong>
        <small>持有 {pos.qty} 股 · 当日可卖估计 {pos.sellable} 股 · 剩余均价 {pos.cost}</small>
        {!book.cycles.some(cycle => cycle.symbol === pos.symbol && !cycle.closed_on) && <small>现有持仓 · 首次登记成交时接入时间线</small>}
        <div className="pr-inline">
          <button className="pr-outline" onClick={() => setIntent({ type: 'fill', side: 'buy', symbol: pos.symbol })}>登记买入</button>
          <button className="pr-outline" onClick={() => setIntent({ type: 'fill', side: 'sell', symbol: pos.symbol })}>登记卖出</button>
        </div>
      </article>)}
      {book.watch.length > 0 && <section className="pr-card pr-stack" aria-label="观察计划">
        <h3>观察计划</h3>
        {book.watch.map(item => <div className="pr-line" key={item.symbol}>
          <div><strong>{stockLabel(item.symbol)}</strong><small>{item.floor}～{item.ceiling} · 截止 {item.through}</small></div>
          <div className="pr-inline">
            <button className="pr-ghost" onClick={() => setIntent({ type: 'watch', ...item, plan: item })}>编辑</button>
            <button className="pr-ghost" disabled={remove.isPending} onClick={() => remove.mutate(item.symbol)}>移除</button>
          </div>
        </div>)}
        {remove.isError && <p role="alert">{mobileError(remove.error)}</p>}
      </section>}
      {book.cycles.map(cycle => <details className="pr-card pr-stack" key={cycle.id} open={!cycle.closed_on}>
        <summary>{stockLabel(cycle.symbol)} · {cycle.closed_on ? '已离场' : '持仓中'} · {cycle.opened_on}</summary>
        {cycle.baseline.length > 0 && <small>接管时持有 {cycle.baseline.reduce((qty, batch) => qty + batch.qty, 0)} 股</small>}
        {book.fills.filter(fill => fill.cycle_id === cycle.id).map(fill => <div className="pr-task-stock" key={fill.id}>
          <strong>{tradeLabels[fill.action]} {fill.qty} 股 · {fill.price} 元</strong>
          <small>{mobileTime.format(new Date(fill.at))} · 费用 {fill.fee} 元 · 剩余 {fill.remaining} 股</small>
          {fill.realized !== null && <small>{fill.from_baseline ? '按接管成本估算盈亏' : '本笔已实现盈亏'} {Number(fill.realized).toFixed(2)} 元</small>}
        </div>)}
      </details>)}
    </>)}
  </section>
}
