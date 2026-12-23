import { useState } from 'react'
import { useMutation, useQuery } from '@tanstack/react-query'
import { stockLabel } from '@/lib/stockNames'
import CloudHistory from './CloudHistory'
import { mobileApi, mobileError, mobileKeys, mobileTime } from './mobileApi'

const groups = { all: '全部', trend: '趋势', reversal: '反弹', breakout: '突破' } as const
type Group = keyof typeof groups

export function useMobileStrategies(enabled: boolean) {
  return useQuery({
    queryKey: mobileKeys.selections, queryFn: mobileApi.selections, enabled,
    refetchInterval: 30_000, retry: false,
  })
}

export function PublishSelections() {
  const mutation = useMutation({ mutationFn: mobileApi.publishSelections })
  const indicators = useMutation({ mutationFn: mobileApi.publishIndicators })
  const busy = mutation.isPending || indicators.isPending
  const failed = Object.entries(mutation.data?.failures ?? {})
  const outcomes = Object.values(mutation.data?.outcomes ?? {})
  return (
    <section className="pr-card pr-stack">
      <div className="pr-line pr-mobile-head">
        <div><h2>手机策略选股</h2><small>使用本机已收盘日线计算，每个策略发布最多 5 只到云端。</small></div>
        <div className="pr-mobile-filters">
          <button className="pr-action" disabled={busy} onClick={() => mutation.mutate()}>
            {mutation.isPending ? '正在计算并发布…' : '计算并发布选股'}
          </button>
          <button className="pr-outline" disabled={busy} onClick={() => indicators.mutate()}>
            {indicators.isPending ? '正在同步指标…' : '同步 AI 日线指标'}
          </button>
        </div>
      </div>
      {mutation.isError && <p role="alert">{mobileError(mutation.error)}</p>}
      {mutation.data && <p role="status">{mutation.data.as_of} · 已发布 {outcomes.filter((v) => v === 'published').length} 项 ·
        无需更新 {outcomes.filter((v) => v === 'unchanged').length} 项 · 云端已有更新 {outcomes.filter((v) => v === 'older').length} 项</p>}
      {failed.map(([strategy, reason]) => <small key={strategy}>{mutation.data?.labels?.[strategy] ?? strategy} · {reason}</small>)}
      {indicators.isError && <p role="alert">{mobileError(indicators.error)}</p>}
      {indicators.data && <p role="status">日线最新 {indicators.data.as_of} · 已同步 {indicators.data.received} 只
        {indicators.data.skipped.length > 0 && ` · ${indicators.data.skipped.length} 只日线不足`}</p>}
    </section>
  )
}

export default function MobileStrategies({ strategyId, onSelect, onAnalyze, onWatch }: {
  strategyId: string
  onSelect: (id: string) => void
  onAnalyze: (symbol: string, strategy: string, batchId: string) => void
  onWatch: (symbol: string, strategy: string, batchId: string) => void
}) {
  const query = useMobileStrategies(true)
  const [group, setGroup] = useState<Group>('all')
  const [showHistory, setShowHistory] = useState(false)
  const options = (query.data?.strategies ?? []).filter((item) => group === 'all' || item.group === group)
  const current = options.find((item) => item.id === strategyId) ?? options[0]
  const batch = current?.latest
  return (
    <section className="pr-stack" aria-label="策略选股">
      <small>查询 PC 最近发布的批次，每个策略最多 5 只。</small>
      {query.isError && <p role="alert">{mobileError(query.error)} <button className="pr-ghost" onClick={() => void query.refetch()}>重试</button></p>}
      {query.isPending && <p>正在读取策略结果…</p>}
      <div className="pr-mobile-filters" role="group" aria-label="策略分类">
        {(Object.keys(groups) as Group[]).map((value) => (
          <button key={value} className="pr-outline" aria-pressed={group === value} onClick={() => setGroup(value)}>{groups[value]}</button>
        ))}
      </div>
      {current && (
        <>
          <label className="pr-card pr-mobile-field">选择策略
            <select value={current.id} onChange={(event) => onSelect(event.target.value)}>
              {options.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
            </select>
          </label>
          <section className="pr-card">
            <h3>{current.name}</h3>
            {batch ? <><small>数据日 {batch.as_of} · PC 发布于 {mobileTime.format(new Date(batch.generated_at))}</small><p>{batch.rules}</p></>
              : <p>PC 尚未发布此策略。在 PC 端点击「计算并发布选股」后可查看。</p>}
          </section>
          {batch && (!batch.picks.length ? <p className="pr-card">本批次没有候选股票。</p> : batch.picks.map((pick, index) => (
            <details className="pr-card pr-mobile-signal" key={batch.batch_id + pick.symbol}>
              <summary>
                <span className="pr-line"><strong>{index + 1}. {stockLabel(pick.symbol, pick.name)}</strong>
                  <small>{pick.score == null ? '查看理由' : pick.score.toFixed(2) + ' 分'}</small></span>
              </summary>
              <p>{pick.reason}</p>
              <button className="pr-ghost" onClick={() => onAnalyze(pick.symbol, current.id, batch.batch_id)}>AI 解读入选依据</button>
              <button className="pr-ghost" onClick={() => onWatch(pick.symbol, current.id, batch.batch_id)}>加入进场观察</button>
            </details>
          )))}
        </>
      )}
      <button className="pr-outline" aria-expanded={showHistory} onClick={() => setShowHistory(!showHistory)}>云端回测记录</button>
      {showHistory && <CloudHistory />}
    </section>
  )
}
