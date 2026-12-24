import { useEffect, useMemo, useState, type FormEvent } from 'react'
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ChevronDown, Settings2, Sparkles } from 'lucide-react'
import { MarkdownRenderer } from '@/components/financials/MarkdownRenderer'
import { stockLabel } from '@/lib/stockNames'
import { mobileApi, mobileKeys, mobileError, mobileTime, type AnalysisReport, type AnalysisTopic, type ModelDraft } from './mobileApi'
import { useMobileStrategies } from './MobileStrategies'
import type { Row } from './api'

export const topics: Record<AnalysisTopic, string> = { risk: '风险体检', trend: '趋势观察', selection: '入选依据' }
export type AnalysisTarget = { symbol: string; strategyId?: string; batchId?: string; signalId?: string }

function ModelForm({ close }: { close: () => void }) {
  const client = useQueryClient()
  const config = useQuery({ queryKey: mobileKeys.model, queryFn: mobileApi.model, retry: false })
  const [draft, setDraft] = useState<ModelDraft | null>(null)
  const test = useMutation({ mutationFn: mobileApi.testModel })
  const save = useMutation({
    mutationFn: mobileApi.saveModel,
    onSuccess: (model) => {
      client.setQueryData(mobileKeys.model, model)
      close()
    },
  })
  const fields = draft ?? { base_url: config.data?.base_url || '', model: config.data?.model || '', api_key: '' }
  const valid = fields.base_url.trim() !== '' && fields.model.trim() !== ''
  const submit = (event: FormEvent) => {
    event.preventDefault()
    save.mutate({ ...fields, base_url: fields.base_url.trim(), model: fields.model.trim() })
  }
  return (
    <form className="pr-card pr-stack" onSubmit={submit}>
      <div className="pr-line"><h3>模型配置</h3><button type="button" className="pr-ghost" onClick={close}>关闭</button></div>
      <small>OpenAI 兼容聊天接口。Key 保存在云端。</small>
      {config.isError && <p role="alert">{mobileError(config.error)}</p>}
      {config.isPending && <small>正在读取配置…</small>}
      <label className="pr-mobile-field">接口地址
        <input type="url" required maxLength={250} value={fields.base_url} placeholder="https://api.openai.com/v1"
          onChange={(event) => { test.reset(); setDraft({ ...fields, base_url: event.target.value }) }} />
      </label>
      <label className="pr-mobile-field">模型 ID
        <input required maxLength={100} value={fields.model} onChange={(event) => { test.reset(); setDraft({ ...fields, model: event.target.value }) }} />
      </label>
      <label className="pr-mobile-field">API Key
        <input autoComplete="off" type="password" maxLength={512} value={fields.api_key ?? ''}
          placeholder={config.data?.configured ? '接口不变时可留空' : '填写模型服务的 Key'}
          onChange={(event) => { test.reset(); setDraft({ ...fields, api_key: event.target.value }) }} />
      </label>
      <details><summary>可用服务域名</summary><p>{config.data?.allowed_hosts.join('、') || '正在读取'}</p></details>
      <div className="pr-inline">
        <button type="button" className="pr-outline" disabled={!valid || test.isPending || save.isPending}
          onClick={() => test.mutate({ ...fields, base_url: fields.base_url.trim(), model: fields.model.trim() })}>
          {test.isPending ? '测试中…' : '测试连接'}
        </button>
        <button type="submit" className="pr-action" disabled={!valid || save.isPending || test.isPending}>
          {save.isPending ? '保存中…' : '保存配置'}
        </button>
      </div>
      {test.isSuccess && <p role="status">连接成功。</p>}
      {(test.isError || save.isError) && <p role="alert">{mobileError(test.error ?? save.error)}</p>}
    </form>
  )
}

export function ReportBody({ report }: { report: AnalysisReport }) {
  const body = report.analysis.trimEnd().replace(/\r?\n[\t ]*(?:[-+*][\t ]+)?\*\*$/, '')
  const formatted = body.replace(/^[\t ]*\*\*([^*\r\n]+)\*\*[\t ]*(?=\r?$)/gm, '### $1')
  return (
    <>
      {report.indicator_notice && <p className="pr-report-notice">{report.indicator_notice}</p>}
      {report.metrics?.map((group, index) => (
        <section key={index} className="pr-report-metrics" aria-label={group.title}>
          <div className="pr-report-meta">
            <strong>{group.title}</strong>
            {group.at && <small>{group.at.includes('T') ? mobileTime.format(new Date(group.at)) : group.at}</small>}
          </div>
          <dl>
            {group.rows.map(({ label, value }) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}
          </dl>
        </section>
      ))}
      <div className="pr-ai-answer">
        <MarkdownRenderer content={formatted} />
      </div>
      {body !== report.analysis.trimEnd() && <p className="pr-report-notice">这份历史报告可能在结尾截断，可重新生成。</p>}
      {report.sources.length > 0 && <footer className="pr-ai-sources">
        {report.sources.map((source, i) => <small key={i}>{source.label} · {source.at || '时间待核验'}</small>)}
      </footer>}
    </>
  )
}

function AnalysisReports() {
  const history = useInfiniteQuery({
    queryKey: mobileKeys.reports,
    queryFn: ({ pageParam }) => mobileApi.reports(pageParam),
    initialPageParam: null as string | null,
    getNextPageParam: (page) => page.next_cursor ?? undefined,
    refetchOnMount: 'always',
    retry: false,
  })
  const reports = history.data?.pages.flatMap((page) => page.reports) ?? []
  return (
    <section className="pr-stack" aria-label="分析报告">
      <h3>分析报告</h3>
      {history.isPending && <small>正在读取报告…</small>}
      {history.isError && <p role="alert">{mobileError(history.error)} <button className="pr-ghost"
        onClick={() => void (history.isFetchNextPageError ? history.fetchNextPage() : history.refetch())}>重试</button></p>}
      {history.isSuccess && !reports.length && <small>暂无已生成的报告。</small>}
      {reports.map((report, index) => (
        <details key={report.id} className="pr-card pr-ai-report" open={index === 0}>
          <summary className="pr-line">
            <span>
              <strong>{stockLabel(report.symbol, report.name)} · {topics[report.topic]}</strong>
              <small>{mobileTime.format(new Date(report.created_at))} · {report.model}</small>
            </span>
            <ChevronDown size={16} aria-hidden="true" />
          </summary>
          <ReportBody report={report} />
        </details>
      ))}
      {history.hasNextPage && !history.isFetchNextPageError && <button className="pr-outline" disabled={history.isFetching}
        onClick={() => void history.fetchNextPage()}>{history.isFetchingNextPage ? '正在读取…' : '查看更早报告'}</button>}
    </section>
  )
}

export default function MobileAI({ target, holdings, onTasks }: {
  target: AnalysisTarget | null; holdings: Row[]; onTasks: () => void
}) {
  const client = useQueryClient()
  const model = useQuery({ queryKey: mobileKeys.model, queryFn: mobileApi.model, retry: false })
  const selections = useMobileStrategies(true)
  const [setup, setSetup] = useState(false)
  const [choice, setChoice] = useState(target?.symbol ?? '')
  const [topic, setTopic] = useState<AnalysisTopic>(target?.strategyId ? 'selection' : 'risk')
  const reply = useMutation({
    mutationFn: mobileApi.submitTask,
    onSuccess: () => client.invalidateQueries({ queryKey: mobileKeys.tasks }),
  })
  const pending = reply.isPending
  const symbols = useMemo(() => {
    const options = new Map<string, string>()
    if (target) options.set(target.symbol, '')
    for (const r of holdings) options.set(r.lot.symbol, r.name)
    for (const s of selections.data?.strategies ?? []) {
      for (const p of s.latest?.picks ?? []) if (!options.get(p.symbol)) options.set(p.symbol, p.name)
    }
    return options
  }, [holdings, selections.data, target])
  const symbol = choice || symbols.keys().next().value || ''
  useEffect(() => {
    if (model.data && !model.data.configured) setSetup(true)
  }, [model.data])
  const submit = (event: FormEvent) => {
    event.preventDefault()
    if (pending || !symbol || !model.data?.configured) return
    const context = symbol === target?.symbol ? target : null
    const fromStrategy = topic === 'selection' || (!context?.signalId && !holdings.some(row => row.lot.symbol === symbol))
    const match = fromStrategy ? selections.data?.strategies.find(s => s.latest?.picks.some(p => p.symbol === symbol)) : undefined
    reply.mutate({ kind: 'analysis', ask: { symbol, topic, strategy_id: context?.strategyId ?? match?.id,
      batch_id: context?.batchId ?? match?.latest?.batch_id,
      signal_id: context?.signalId } })
  }
  return (
    <section className="pr-stack" aria-label="AI 分析">
      <header className="pr-line pr-mobile-ai-head">
        <small>{model.data?.configured ? model.data.model : '尚未配置模型'}</small>
        <button type="button" className="pr-outline" aria-expanded={setup} onClick={() => setSetup(!setup)}><Settings2 size={16} /> 模型配置</button>
      </header>
      {model.isError && <p role="alert">{mobileError(model.error)}</p>}
      {setup && <ModelForm close={() => setSetup(false)} />}
      <form className="pr-card pr-stack" onSubmit={submit}>
        <label className="pr-mobile-field">分析对象
          <select value={symbol} disabled={pending} onChange={(event) => { setChoice(event.target.value); reply.reset() }}>
            {!symbols.size && <option value="">暂无可分析股票</option>}
            {Array.from(symbols.entries()).map(([code, name]) => <option key={code} value={code}>{stockLabel(code, name)}</option>)}
          </select>
        </label>
        <div className="pr-mobile-filters" role="group" aria-label="分析方向">
          {(Object.keys(topics) as AnalysisTopic[]).map((key) => (
            <button type="button" key={key} className="pr-outline" aria-pressed={topic === key}
              disabled={pending} onClick={() => { setTopic(key); reply.reset() }}>{topics[key]}</button>
          ))}
        </div>
        <button type="submit" className="pr-action" disabled={!symbol || !model.data?.configured || pending}>
          <Sparkles size={16} /> {pending ? '正在提交…' : '生成分析'}
        </button>
        {reply.isSuccess && <div className="pr-line">
          <small role="status">任务已提交，可离开页面。</small>
          <button type="button" className="pr-ghost" onClick={onTasks}>查看任务</button>
        </div>}
      </form>
      {reply.isError && <p role="alert">{mobileError(reply.error)}</p>}
      <AnalysisReports />
    </section>
  )
}
