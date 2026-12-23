import { lotRequestKeys } from '@/lib/api'
import { stockNameFor, stockLabel } from '@/lib/stockNames'
import { useEffect, useMemo, useRef, useState, type FormEvent } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  Activity,
  ArrowUpRight,
  Bell,
  Check,
  ChevronRight,
  Download,
  ListChecks,
  ListFilter,
  FileUp,
  LogOut,
  Pencil,
  Plus,
  RefreshCw,
  ShieldCheck,
  Sparkles,
  Trash2,
  X,
} from 'lucide-react'
import { api, ApiError, type Lot } from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import { riskApi, type Overview, type Report, type Row } from './api'
import ExitStudy from './ExitStudy'
import SelectionStudy from './SelectionStudy'
import MarketPanel from './MarketPanel'
import CloudHistory from './CloudHistory'
import StockField from './StockField'
import { stockDirectory } from './stockDirectory'
import MobileSignals, { useMobileSignals } from './MobileSignals'
import MobileStrategies, { PublishSelections } from './MobileStrategies'
import MobileAI, { type AnalysisTarget } from './MobileAI'
import MobileTasks from './MobileTasks'
import MobileLifecycle, { type TradeIntent } from './MobileLifecycle'
import './risk.css'
import './mobile.css'

const dateCN = () => new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai' }).format(new Date())
const fmt = (n?: number | null, digits = 2) => (n == null ? '—' : n.toFixed(digits))
const pct = (n?: number | null) => (n == null ? '—' : (n > 0 ? '+' : '') + fmt(n) + '%')
const clock = (v?: string | null) => (v ? v.replace('T', ' ').slice(0, 19) : '等待更新')
const tabs = ['持仓监控', '事件记录', '盘后研究']
const priority = new Set(['warn', 'confirmed', 'stop', 'wait', 'target'])
const errorText = (error: unknown) => (error instanceof Error ? error.message : '请求失败，请重试')

function HoldingCard({ row, edit, analyze }: { row: Row; edit: () => void; analyze?: () => void }) {
  const { lot, state } = row
  const name = stockNameFor(lot.symbol, row.name)
  const stopReference = lot.stop_pct > 0 ? lot.cost_price * (1 - lot.stop_pct / 100) : null
  const metrics = row.reference ?? row
  const showsStopReference = metrics.line == null && stopReference != null
  return (
    <article className="pr-card pr-position" data-state={state}>
      <div className="pr-line">
        <strong>
          {name || lot.symbol}
          {name && <small> {lot.symbol.slice(0, 6)}</small>}
        </strong>
        <div className="pr-inline">
          <span className="pr-badge">{row.label}</span>
          <button className="pr-icon" onClick={edit} aria-label={'编辑 ' + lot.symbol}>
            <Pencil size={16} />
          </button>
        </div>
      </div>
      <small className="pr-facts">
        <span>成本 {fmt(lot.cost_price, 4).replace(/(\.\d{2})0{1,2}$/, '$1')}</span>
        <span>{lot.qty} 股</span>
        <span>买入 {lot.buy_date || '未登记'}</span>
      </small>
      <div className="pr-metrics">
        <div>
          {row.reference ? '参考价' : '最新价'}<b>{fmt(metrics.price)}</b>
        </div>
        <div>
          成本收益<b>{pct(metrics.profit)}</b>
        </div>
        <div>
          {showsStopReference ? '止损参考价' : '浮盈保护线'}<b>{fmt(metrics.line ?? stopReference)}</b>
        </div>
        <div>
          MA20<b>{fmt(metrics.ma20)}</b>
        </div>
      </div>
      {row.reference && <small>参考行情 · {clock(row.reference.as_of)}</small>}
      <p className="pr-callout">
        {row.note} {row.restricted && ' 当日买入份额不可卖。'}
      </p>
      {analyze && <button className="pr-ghost" onClick={analyze}><Sparkles size={15} /> AI 解读持仓</button>}
      <details>
        <summary>
          查看依据 <span>{clock(row.as_of)}</span>
        </summary>
        <dl className="pr-pairs">
          <dt>买入日</dt>
          <dd>{lot.buy_date || '未登记'}</dd>
          <dt>批次成本 / 数量</dt>
          <dd>
            {fmt(lot.cost_price)} / {lot.qty || '未登记'}
          </dd>
          <dt>止损参考价</dt>
          <dd>{stopReference == null ? '未设置' : fmt(stopReference)}</dd>
          <dt>此前最高收盘</dt>
          <dd>{fmt(metrics.peak)}</dd>
          <dt>前一交易日 ATR14</dt>
          <dd>{fmt(metrics.atr, 3)}</dd>
          <dt>浮盈回吐</dt>
          <dd>{metrics.giveback == null ? '—' : fmt(metrics.giveback) + ' 个百分点'}</dd>
          {row.phase === 'close' && (
            <>
              <dt>下一交易日保护线</dt>
              <dd>{fmt(row.next_line)}</dd>
            </>
          )}
        </dl>
        <small>
          浮盈保护线取买入后最高收盘减 2 倍 ATR14 的历史最高值，高于成本才启用。可卖数需在券商端核对。
        </small>
      </details>
    </article>
  )
}

function Editor({ lot, done }: { lot: Lot | null; done: (changed?: boolean) => void }) {
  const [requestKey] = useState(lotRequestKeys)
  const dialog = useRef<HTMLDialogElement>(null)
  const [removing, setRemoving] = useState(false)
  const [stockText, setStockText] = useState(() => {
    if (!lot) return ''
    const code = lot.symbol.slice(0, 6)
    return stockDirectory.match(code).stock?.symbol === lot.symbol ? code : lot.symbol
  })
  const result = useMemo(() => stockDirectory.match(stockText, lot?.symbol), [stockText, lot?.symbol])
  const save = useMutation({
    mutationFn: async (body: Lot | null) => {
      if (body) await api.lotSave(body, requestKey(body))
      else if (lot) await api.lotDelete(lot.id, lot.version, requestKey(null))
    },
    onSuccess: () => done(true),
  })
  useEffect(() => {
    const el = dialog.current!
    el.showModal()
    return () => el.close()
  }, [])
  function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault()
    if (!result.stock || save.isPending) return
    const f = new FormData(e.currentTarget)
    save.mutate({
      id: lot?.id || '',
      version: lot?.version,
      symbol: result.stock.symbol,
      cost_price: Number(f.get('cost')),
      qty: Number(f.get('qty')),
      buy_date: String(f.get('date')),
      stop_pct: Number(f.get('stop')),
      target_pct: Number(f.get('target')),
      remind_date: lot?.remind_date || null,
      lead_days: lot?.lead_days ?? 1,
    })
  }
  return (
    <dialog
      ref={dialog}
      aria-label="持仓登记"
      onCancel={(e) => {
        e.preventDefault()
        if (!save.isPending) done()
      }}
    >
      <div className="pr-line">
        <h2>{lot ? '编辑持仓' : '登记持仓'}</h2>
        <button className="pr-icon" aria-label="关闭" disabled={save.isPending} onClick={() => done()}>
          <X size={19} />
        </button>
      </div>
      {removing ? (
        <div className="pr-stack">
          <p>确定移除 {stockLabel(lot?.symbol)} 这笔持仓及对应提醒吗？历史事件仍会保留。</p>
          <div className="pr-line">
            <button disabled={save.isPending} className="pr-ghost" onClick={() => setRemoving(false)}>
              取消
            </button>
            <button
              disabled={save.isPending}
              className="pr-action pr-danger"
              onClick={() => save.mutate(null)}
            >
              确认移除
            </button>
          </div>
        </div>
      ) : (
        <form onSubmit={submit}>
          <StockField text={stockText} change={setStockText} result={result} />
          <label>
            买入日期
            <input required name="date" type="date" max={dateCN()} defaultValue={lot?.buy_date || dateCN()} />
          </label>
          <div className="pr-fields">
            <label>
              成本价（元）
              <input
                required
                name="cost"
                type="number"
                inputMode="decimal"
                min="0.0001"
                step="0.0001"
                defaultValue={lot?.cost_price}
              />
            </label>
            <label>
              数量（股）
              <input required name="qty" type="number" min="1" inputMode="numeric" defaultValue={lot?.qty} />
            </label>
            <label>
              止损幅度（%）
              <input
                required
                name="stop"
                type="number"
                min="0.01"
                max="99.99"
                step="0.01"
                inputMode="decimal"
                defaultValue={lot?.stop_pct || ''}
              />
            </label>
            <label>
              止盈幅度（选填 %）
              <input
                name="target"
                type="number"
                min="0"
                max="10000"
                step="0.01"
                inputMode="decimal"
                defaultValue={lot?.target_pct || ''}
              />
            </label>
          </div>
          <small>请按实际成交填写普通 A 股批次，除权后需核对成本。只登记提醒，不连接交易账户。</small>
          <div className="pr-line">
            {lot ? (
              <button
                type="button"
                className="pr-ghost"
                disabled={save.isPending}
                onClick={() => setRemoving(true)}
              >
                <Trash2 size={16} /> 移除
              </button>
            ) : (
              <span />
            )}
            <button className="pr-action" disabled={save.isPending || !result.stock}>
              <Check size={16} /> {save.isPending ? '保存中…' : '保存持仓'}
            </button>
          </div>
        </form>
      )}
      {save.isError && <p role="alert">{errorText(save.error)}</p>}
    </dialog>
  )
}

function download(report: Report) {
  const href = URL.createObjectURL(new Blob([JSON.stringify(report)], { type: 'application/json' }))
  const link = document.createElement('a')
  link.href = href
  link.download = 'TSP-' + report.as_of + '.json'
  link.click()
  window.setTimeout(() => URL.revokeObjectURL(href), 1000)
}

function Baseline({ report, local, refresh }: { report: Report; local: boolean; refresh: () => void }) {
  const result = report.baseline
  const run = useMutation({
    mutationFn: async () => {
      const start = new Date(report.as_of + 'T00:00:00Z')
      start.setUTCDate(start.getUTCDate() - 64)
      const bt = await riskApi.backtest(start.toISOString().slice(0, 10), report.as_of)
      if (!bt.run_id || bt.error) throw new Error(bt.error || '未生成回测记录')
      await riskApi.attach(bt.run_id)
    },
    onSuccess: refresh,
  })
  return (
    <div className="pr-card">
      <div className="pr-line">
        <h2>波段基准回测</h2>
        {local && (
          <button className="pr-outline" disabled={run.isPending} onClick={() => run.mutate()}>
            {run.isPending ? '回测中…' : '本地回测'}
          </button>
        )}
      </div>
      <p>
        MA20 与动量前五，次日开盘模拟成交。初始 10 万，最多 5 个仓位，佣金万二、卖出税万五、滑点 5
        个基点。未应用动态保护线。
      </p>
      {run.isError && <p role="alert">{errorText(run.error)}</p>}
      {result ? (
        <>
          <div className="pr-metrics">
            <div>
              累计收益<b>{pct(result.total_return * 100)}</b>
            </div>
            <div>
              最大回撤<b>{fmt(Math.abs(result.max_drawdown) * 100)}%</b>
            </div>
            <div>
              胜率<b>{fmt(result.win_rate * 100, 1)}%</b>
            </div>
            <div>
              交易次数<b>{result.trades}</b>
            </div>
          </div>
          <small>
            {result.start} 至 {result.end} ·{' '}
            {result.checked ? '未来数据抽检与成交时序检查通过' : '检查未全部通过，待核验'} · {result.run_id}
          </small>
        </>
      ) : (
        <small>
          {local ? '使用截至选股日的近 65 个自然日。需先安装个人波段基准策略。' : '本次摘要未附回测。'}
        </small>
      )}
    </div>
  )
}

function Research({ data, refresh }: { data: Overview; refresh: () => void }) {
  const { research, mode } = data
  const input = useRef<HTMLInputElement>(null)
  const scan = useMutation({
    mutationFn: async (file?: File) => {
      if (file) {
        if (file.size > 32768) throw new Error('摘要超过 32 KB')
        const result = await riskApi.upload(await file.text())
        return result.updated ? '研究摘要已更新' : '这份摘要已经导入'
      }
      await riskApi.scan()
      return '计算完成'
    },
    onSuccess: refresh,
  })
  const r = research?.report
  return (
    <section className="pr-stack">
      {r && (
        <MarketPanel
          study={r.market}
          local={mode === 'local'}
          expired={research?.expired ?? true}
          refresh={refresh}
        />
      )}
      {r && (
        <SelectionStudy
          study={r.selection}
          local={mode === 'local'}
          expired={research?.expired ?? true}
          refresh={refresh}
        />
      )}
      {r && <ExitStudy result={r.comparison} local={mode === 'local'} refresh={refresh} />}
      <div className="pr-card">
        <div className="pr-line">
          <h2>原版波段候选</h2>
          {mode === 'local' ? (
            <button className="pr-action" disabled={scan.isPending} onClick={() => scan.mutate(undefined)}>
              <Activity size={16} />
              {scan.isPending ? '扫描中…' : '本地扫描'}
            </button>
          ) : (
            <>
              <input
                hidden
                ref={input}
                type="file"
                accept=".json"
                onChange={(e) => {
                  const file = e.target.files?.[0]
                  if (file) scan.mutate(file)
                  e.target.value = ''
                }}
              />
              <button className="pr-action" disabled={scan.isPending} onClick={() => input.current?.click()}>
                <FileUp size={16} /> 导入摘要
              </button>
            </>
          )}
        </div>
        <p>
          MA20 向上、价格在均线上方、20 日成交额中位数至少 1 亿元。按近 20 日涨幅取正值前 5 名，仅作观察。
        </p>
        {scan.isError && <p role="alert">{errorText(scan.error)}</p>}
        {scan.data && !scan.isError && <p role="status">{scan.data}</p>}
        {data.report_error && <p role="alert">{data.report_error}</p>}
        {!r ? (
          <p className="pr-callout">
            {mode === 'local'
              ? '暂无结果。同步至少 25 个交易日的日线后即可扫描。'
              : '请导入电脑端导出的 JSON 文件。'}
          </p>
        ) : (
          <>
            <div className="pr-callout">
              {r.as_of} · 本地覆盖 {r.universe} 只 · 通过 {r.eligible} 只<br />
              {research?.expired ? '已过期，仅供复盘' : '观察至 ' + research?.until + ' 收盘'}
            </div>
            {!r.candidates.length && <p>本次没有符合条件的候选。</p>}
            {r.candidates.map((c, i) => (
              <div className="pr-event" key={c.symbol}>
                <div className="pr-line">
                  <strong>
                    {i + 1}　{stockLabel(c.symbol)}
                  </strong>
                  <b className="pr-return">20 日 {pct(c.momentum * 100)}</b>
                </div>
                <small className="pr-facts">
                  <span>收盘 {fmt(c.close)}</span>
                  <span>MA20 {fmt(c.ma20)}</span>
                  <span>成交额中位 {fmt(c.amount / 1e8, 1)} 亿</span>
                </small>
              </div>
            ))}
            {mode === 'local' && data.storage !== 'mysql' && (
              <button className="pr-ghost" onClick={() => download(r)}>
                <Download size={16} /> 导出到手机
              </button>
            )}
          </>
        )}
      </div>
      {r && <Baseline report={r} local={mode === 'local'} refresh={refresh} />}
      {r && (
        <div className="pr-card">
          <h2>历史信号表现</h2>
          <p>20 日动量与未来收益的平均排名相关系数，以及历史入选股票的收盘到收盘平均涨跌。</p>
          <table>
            <thead>
              <tr>
                <th>周期</th>
                <th>Rank IC</th>
                <th>平均涨跌</th>
                <th>入选样本</th>
              </tr>
            </thead>
            <tbody>
              {r.study.map((s) => (
                <tr key={s.days}>
                  <td>{s.days} 日</td>
                  <td>{fmt(s.rank_ic, 3)}</td>
                  <td>{s.mean_return == null ? '—' : pct(s.mean_return * 100)}</td>
                  <td>{s.observations}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <small>
            限本地最近 90
            个交易日。样本可重叠，缺失的不计。未模拟成交、费用或不可交易情形，不能作为账户回测收益。
          </small>
        </div>
      )}
      {mode === 'local' && (
        <div className="pr-links">
          {[
            ['/screener', '策略选股'],
            ['/backtest', '历史回测'],
            ['/factors', '因子分析'],
          ].map(([url, name]) => (
            <a href={url} key={url}>
              {name}
              <ArrowUpRight size={15} />
            </a>
          ))}
        </div>
      )}
    </section>
  )
}

function Login({ retry }: { retry: () => void }) {
  const login = useMutation({ mutationFn: (password: string) => api.authLogin(password), onSuccess: retry })
  return (
    <div className="pr-wrap">
      <form
        className="pr-card pr-login"
        onSubmit={(e) => {
          e.preventDefault()
          login.mutate(String(new FormData(e.currentTarget).get('password')))
        }}
      >
        <ShieldCheck size={28} />
        <h2>登录持仓风控</h2>
        <label>
          访问密码
          <input type="password" required name="password" autoComplete="current-password" />
        </label>
        {login.isError && <p role="alert">{errorText(login.error)}</p>}
        <button className="pr-action" disabled={login.isPending}>
          登录
        </button>
      </form>
    </div>
  )
}

export default function Page({ standalone = false }: { standalone?: boolean }) {
  const client = useQueryClient()
  const [tab, setTab] = useState(0)
  const [editing, edit] = useState<Lot | null | undefined>()
  const [strategyId, setStrategyId] = useState('')
  const [analysisTarget, setAnalysisTarget] = useState<AnalysisTarget | null>(null)
  const [tradeIntent, setTradeIntent] = useState<TradeIntent | null>(null)
  const query = useQuery({
    queryKey: QK.portfolioRisk,
    queryFn: riskApi.overview,
    networkMode: 'always',
    retry: false,
    refetchInterval: 15000,
    refetchOnWindowFocus: 'always',
    refetchOnReconnect: 'always',
  })
  const reload = () => {
    void query.refetch()
  }
  const data = query.data
  const mobile = Boolean(standalone && data?.mode === 'cloud' && data.storage === 'mysql')
  const signals = useMobileSignals(mobile)
  if (query.error instanceof ApiError && query.error.status === 401) return <Login retry={reload} />
  const awaitingFreshData = query.isFetching && Date.now() - query.dataUpdatedAt > 30_000
  if (query.isError || !data || awaitingFreshData)
    return (
      <div className="pr-wrap">
        <div className="pr-card pr-login">
          <h2>{query.isError ? '暂时无法核验持仓' : '正在获取持仓…'}</h2>
          {query.isError && (
            <>
              <p role="alert">{errorText(query.error)}</p>
              <button className="pr-action" onClick={reload}>
                重试
              </button>
            </>
          )}
        </div>
      </div>
    )
  const missing = data.rows.filter((r) => r.state === 'missing').length
  const review = data.rows.filter((r) => priority.has(r.state)).length
  const covered = data.rows.length - missing
  const local = data.mode === 'local'
  const unread = signals.data?.signals.filter((signal) => !signal.read).length ?? 0
  const analyze = (target: AnalysisTarget) => {
    setAnalysisTarget(target)
    setTab(3)
  }
  const showHoldings = () => setTab(0)
  const goTrades = (intent: TradeIntent | null) => {
    setTradeIntent(intent)
    setTab(5)
  }
  const registerHolding = () => {
    if (mobile) {
      goTrades({ type: 'fill', side: 'buy' })
      return
    }
    showHoldings()
    edit(null)
  }
  return (
    <div className={'pr-wrap' + (standalone ? ' pr-full' : '') + (mobile ? ' pr-mobile' : '')}>
      <main className="pr-main">
        <header className={'pr-line' + (mobile ? ' pr-mobile-top' : '')}>
          <div className="pr-inline">
            <span className="pr-mark">
              <ShieldCheck size={24} />
            </span>
            <div>
              <h1>{mobile ? 'TSP 看板' : '持仓风控'}</h1>
              {!standalone && (
                <small>TSP · {data.storage === 'mysql' ? '云端共享 · 1.4' : local ? '本地研究' : '云端监控'}</small>
              )}
            </div>
          </div>
          <div className="pr-inline">
            <button
              className="pr-icon"
              aria-label="刷新"
              title="重新读取最新检查结果"
              disabled={query.isFetching}
              onClick={reload}
            >
              <RefreshCw size={17} />
            </button>
            {standalone && !local && (
              <button
                className="pr-icon"
                aria-label="退出登录"
                onClick={async () => {
                  await api.authLogout()
                  client.clear()
                  window.location.reload()
                }}
              >
                <LogOut size={17} />
              </button>
            )}
            <button
              className="pr-action"
              aria-label={mobile ? '登记持仓' : undefined}
              onClick={registerHolding}
            >
              <Plus size={17} /> {mobile ? '登记' : '登记持仓'}
            </button>
          </div>
        </header>
        {(!mobile || tab === 0) && <section className="pr-summary">
          <div className="pr-line">
            <span>风险概览</span>
            <span>{data.checked_at ? clock(data.checked_at).slice(5) : '等待更新'} 北京时间</span>
          </div>
          <div className="pr-counts">
            <div>
              <b>{covered ? review : '—'}</b>
              <span>待复核</span>
            </div>
            <div>
              <b>
                {covered}
                <i> / {data.rows.length}</i>
              </b>
              <span>有效数据批次</span>
            </div>
            <div>
              <b>{missing}</b>
              <span>数据待核验</span>
            </div>
          </div>
          <div className="pr-line pr-foot">
            {mobile ? (
              <button type="button" className="pr-mobile-shortcut" onClick={() => setTab(2)}>
                <span className="pr-inline">
                  <Bell size={16} aria-hidden="true" />
                  <span>信号提醒{unread > 0 && ' · ' + unread + ' 条未读'}</span>
                </span>
                <ChevronRight size={16} aria-hidden="true" />
              </button>
            ) : (
              <span className="pr-inline">
                <Bell size={14} /> 外部通知 · {data.channel}
              </span>
            )}
          </div>
        </section>}
        {data.issue && (!mobile || tab === 0) && <p role="alert">{data.issue}</p>}
        <nav className={mobile ? 'pr-mobile-nav' : undefined} aria-label={mobile ? '手机看板' : '持仓风控'}>
          {(mobile ? ['持仓预警', '策略选股', '信号提醒', 'AI 分析', '任务'] : tabs).map((t, i) => {
            const Icon = [ShieldCheck, ListFilter, Bell, Sparkles, ListChecks][i]
            return (
            <button
              key={t}
              aria-pressed={i === tab || (mobile && tab === 5 && i === 0)}
              onClick={() => setTab(i)}
            >
              {mobile && <Icon size={17} aria-hidden="true" />}
              <span>{t}</span>
              {mobile && i === 2 && unread > 0 && <span className="pr-mobile-count" aria-label={unread + ' 条未读'}>{unread}</span>}
            </button>
          )})}
        </nav>
        {mobile && tab === 0 && <button className="pr-outline pr-lifecycle-entry" onClick={() => goTrades(null)}>
          持仓生命周期 <ChevronRight size={16} aria-hidden />
        </button>}
        {tab === 0 &&
          (data.rows.length ? (
            <div className="pr-stack">
              {data.rows.map((row) => (
                <HoldingCard key={row.lot.id} row={row} edit={() => edit(row.lot)}
                  analyze={mobile ? () => analyze({ symbol: row.lot.symbol }) : undefined} />
              ))}
            </div>
          ) : (
            <section className="pr-card pr-empty">
              <svg viewBox="0 0 172 80" width="172" height="80" fill="none" aria-hidden="true">
                <path d="M4 56H168" stroke="#c78032" strokeDasharray="4 4" />
                <path
                  d="M7 37 29 25 48 41 71 14 89 25 111 64 135 37 163 22"
                  stroke="#168276"
                  strokeWidth="3"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                />
                <circle cx="111" cy="64" r="8" fill="#fceacf" />
                <circle cx="111" cy="64" r="4" fill="#c78032" />
              </svg>
              <h2>还没有登记持仓</h2>
              <p>登记买入信息后，即可在这里查看持仓风险。</p>
              <button className="pr-outline" onClick={registerHolding}>登记持仓</button>
            </section>
          ))}
        {mobile && tab === 1 && <MobileStrategies strategyId={strategyId} onSelect={setStrategyId}
          onWatch={(symbol, strategy_id, batch_id) => goTrades({ type: 'watch', symbol, strategy_id, batch_id })}
          onAnalyze={(symbol, id, batchId) => analyze({ symbol, strategyId: id, batchId })} />}
        {mobile && tab === 2 && <MobileSignals onAnalyze={(symbol, signalId) => analyze({ symbol, signalId })}
          onTrade={(signal) => goTrades({ type: 'fill', symbol: signal.symbol, signal,
            side: signal.action === 'entry' || signal.action === 'add' ? 'buy' : 'sell' })}
          onStrategy={(id) => { setStrategyId(id); setTab(1) }} />}
        {mobile && tab === 3 && <MobileAI target={analysisTarget} holdings={data.rows} onTasks={() => setTab(4)} />}
        {mobile && tab === 4 && <MobileTasks onAnalysis={() => { setAnalysisTarget(null); setTab(3) }} />}
        {mobile && tab === 5 && <MobileLifecycle key={tradeIntent ? JSON.stringify(tradeIntent) : 'book'}
          intent={tradeIntent} setIntent={setTradeIntent} back={showHoldings} />}
        {!mobile && tab === 1 && (
          <section className="pr-card">
            <div className="pr-line">
              <h2>最近事件</h2>
              <button className="pr-ghost" onClick={showHoldings}>
                查看当前状态 <ChevronRight size={15} />
              </button>
            </div>
            <p>历史事件保留当时的判断，处理前请复核当前状态。</p>
            {data.events.length === 0 && <div className="pr-empty">暂无风险状态变化</div>}
            {data.events.map((e) => (
              <div key={e.id + e.at} className="pr-event" data-state={e.state}>
                <div className="pr-line">
                  <strong>{stockLabel(e.symbol)}</strong>
                  <span className="pr-badge">{e.label}</span>
                </div>
                <p>{e.note}</p>
                <small>
                  {clock(e.at)} · {e.delivery}
                </small>
              </div>
            ))}
          </section>
        )}
        {!mobile && tab === 2 && data.storage === 'mysql' && local && <PublishSelections />}
        {!mobile && tab === 2 && <Research data={data} refresh={reload} />}
        {!mobile && tab === 2 && data.storage === 'mysql' && <CloudHistory />}
        {!mobile && <footer>
          仅供个人复核 · 不自动交易{data.storage === 'mysql' ? ' · 持仓和研究摘要存储在云端' : local ? ' · 研究数据保存在本机' : ' · 使用原始日线，除权后请重新核对'}
        </footer>}
      </main>
      {editing !== undefined && (
        <Editor
          lot={editing}
          done={(changed) => {
            edit(undefined)
            if (changed) {
              showHoldings()
              void client.invalidateQueries({ queryKey: QK.lots })
              void client.invalidateQueries({ queryKey: QK.monitorRules })
              reload()
            }
          }}
        />
      )}
    </div>
  )
}
