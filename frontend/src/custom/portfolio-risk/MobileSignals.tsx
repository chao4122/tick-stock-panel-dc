import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Bell } from 'lucide-react'
import { stockLabel } from '@/lib/stockNames'
import { mobileApi, mobileKeys, mobileError, mobileTime, type MobileSignal, type Preferences, type SignalKind } from './mobileApi'

const labels: Record<SignalKind, string> = { risk: '持仓风控', movement: '行情异动', strategy: '策略信号', trade: '交易提醒' }

export function useMobileSignals(enabled: boolean) {
  return useQuery({
    queryKey: mobileKeys.signals, queryFn: mobileApi.signals, enabled,
    refetchInterval: 15_000, refetchOnWindowFocus: true, retry: false,
  })
}

function NotificationSettings() {
  const client = useQueryClient()
  const query = useQuery({ queryKey: mobileKeys.preferences, queryFn: mobileApi.prefs, retry: false })
  const save = useMutation({
    mutationFn: mobileApi.savePrefs,
    onSuccess: (data) => client.setQueryData(mobileKeys.preferences, data),
  })
  const data = query.data
  return (
    <div className="pr-card pr-stack">
      <h3>外部推送</h3>
      {query.isError ? <p role="alert">{mobileError(query.error)}</p> : !data ? <p>正在读取设置…</p> : (
        <>
          <p>通知渠道 · {data.channel}。各类信号也可在此查看。</p>
          {(Object.keys(labels) as SignalKind[]).map((kind) => {
            const key = (kind + '_push') as keyof Preferences
            return (
              <label key={kind} className="pr-mobile-toggle">
                {labels[kind]}
                <input type="checkbox" checked={!!(save.isPending ? save.variables : data.preferences)[key]} disabled={save.isPending}
                  onChange={(event) => save.mutate({ ...data.preferences, [key]: event.target.checked })} />
              </label>
            )
          })}
        </>
      )}
      {save.isError && <p role="alert">{mobileError(save.error)}</p>}
    </div>
  )
}

export default function MobileSignals({ onAnalyze, onStrategy, onTrade }: {
  onAnalyze: (symbol: string, signalId: string) => void
  onStrategy: (id: string) => void
  onTrade: (signal: MobileSignal) => void
}) {
  const query = useMobileSignals(true)
  const client = useQueryClient()
  const [filter, setFilter] = useState<'all' | SignalKind>('all')
  const [unread, setUnread] = useState(false)
  const [settings, setSettings] = useState(false)
  const read = useMutation({
    mutationFn: mobileApi.read,
    onSuccess: () => client.invalidateQueries({ queryKey: mobileKeys.signals }),
  })
  const ignore = useMutation({
    mutationFn: mobileApi.ignoreTrade,
    onSuccess: () => client.invalidateQueries({ queryKey: mobileKeys.signals }),
  })
  const rows = (query.data?.signals ?? [])
    .filter((item) => (filter === 'all' || item.kind === filter) && (!unread || !item.read))
    .sort((a, b) => Number(!b.read && !!b.urgent) - Number(!a.read && !!a.urgent))
  const unreadIds = rows.filter((item) => !item.read).map((item) => item.id)
  return (
    <section className="pr-stack" aria-label="信号提醒">
      <header className="pr-line pr-mobile-head">
        <small>先复核持仓风险，再查看行情和策略信号。</small>
        <button className="pr-outline" aria-expanded={settings} onClick={() => setSettings(!settings)}><Bell size={15} /> 提醒设置</button>
      </header>
      {settings && <NotificationSettings />}
      <div className="pr-mobile-filters pr-mobile-signal-toolbar" role="group" aria-label="信号分类">
        {(['all', ...Object.keys(labels)] as ('all' | SignalKind)[]).map((key) => (
          <button key={key} className="pr-outline" aria-pressed={filter === key} onClick={() => setFilter(key)}>
            {key === 'all' ? '全部' : labels[key]}
          </button>
        ))}
      </div>
      <div className="pr-line pr-mobile-signal-meta">
        <label className="pr-mobile-signal-unread">
          <input type="checkbox" checked={unread} onChange={(event) => setUnread(event.target.checked)} />
          <span>仅看未读</span>
        </label>
        <button className="pr-ghost" disabled={!unreadIds.length || read.isPending} onClick={() => read.mutate(unreadIds)}>本页标为已读</button>
      </div>
      {filter === 'movement' && query.data?.minute_status && <small>{query.data.minute_status}</small>}
      {query.isError && <p role="alert">{mobileError(query.error)} <button className="pr-ghost" onClick={() => void query.refetch()}>重试</button></p>}
      {read.isError && <p role="alert">{mobileError(read.error)}</p>}
      {ignore.isError && <p role="alert">{mobileError(ignore.error)}</p>}
      {!query.isError && (query.isPending ? <p>正在读取信号…</p> : !rows.length && <p className="pr-card">暂无符合条件的信号。</p>)}
      {rows.map((signal) => {
        const inactive = signal.invalid_reason || (signal.expires_at && Date.parse(signal.expires_at) <= Date.now() ? '建议已过期' : '')
        return (
        <details key={signal.id} className="pr-card pr-mobile-signal" data-urgent={Boolean(signal.urgent)}>
          <summary>
            <span className="pr-line">
              <span className="pr-badge">{labels[signal.kind]}{signal.read ? '' : ' · 未读'}</span>
              <small>{mobileTime.format(new Date(signal.occurred_at))}</small>
            </span>
            <strong>{stockLabel(signal.symbol, signal.name)} · {signal.title}</strong>
            <span>{signal.note}</span>
            {signal.latest && <small>{signal.latest.reason ||
              `盘中复核 · ${signal.latest.price} 元 · 建议 ${signal.latest.qty} 股`}</small>}
          </summary>
          <div className="pr-mobile-signal-actions">
            <small>{signal.delivery}</small>
            {!signal.read && <button className="pr-ghost" disabled={read.isPending} onClick={() => read.mutate([signal.id])}>标为已读</button>}
            {signal.strategy_id && <button className="pr-ghost" onClick={() => onStrategy(signal.strategy_id!)}>查看策略</button>}
            {signal.kind === 'trade' ? <>
              {inactive && <small>{inactive}</small>}
              <button className="pr-ghost" onClick={() => onTrade(signal)}>登记实际成交</button>
              {!inactive && <button className="pr-ghost" disabled={ignore.isPending}
                onClick={() => ignore.mutate(signal.id.split(':')[1])}>忽略</button>}
            </> : <button className="pr-ghost" onClick={() => onAnalyze(signal.symbol, signal.id)}>AI 解读</button>}
          </div>
        </details>
        )
      })}
    </section>
  )
}
