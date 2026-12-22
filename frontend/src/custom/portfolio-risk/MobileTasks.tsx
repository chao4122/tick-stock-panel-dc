import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { RefreshCw, ShieldCheck, Sparkles } from 'lucide-react'
import { stockLabel } from '@/lib/stockNames'
import { ReportBody, topics } from './MobileAI'
import { mobileApi, mobileError, mobileKeys, mobileTime, type MobileTask } from './mobileApi'

const kindLabels = { review: '持仓复核', analysis: 'AI 报告', daily_indicators: '盘后指标更新' }
const statusLabels = { queued: '等待执行', running: '执行中', succeeded: '已完成', failed: '未完成' }
const active = (task: MobileTask) => task.status === 'queued' || task.status === 'running'
const formatTime = (time: string) => mobileTime.format(new Date(time))

function TaskReport({ id }: { id: string }) {
  const report = useQuery({ queryKey: [...mobileKeys.reports, 'detail', id], queryFn: () => mobileApi.report(id), retry: false })
  if (report.isError) return <p role="alert">{mobileError(report.error)} <button className="pr-ghost" onClick={() => void report.refetch()}>重试</button></p>
  if (!report.data) return <small>正在读取报告…</small>
  return <ReportBody report={report.data} />
}

function TaskResult({ task }: { task: MobileTask }) {
  const [showReport, setShowReport] = useState(false)
  if (task.kind === 'analysis' && task.result) {
    return <>
      <button type="button" className="pr-outline" aria-expanded={showReport}
        onClick={() => setShowReport(!showReport)}>{showReport ? '收起报告' : '查看报告'}</button>
      {showReport && <TaskReport id={task.result.report_id} />}
    </>
  }
  if (task.kind === 'review' && task.result) {
    const { rows, checked_at } = task.result
    return <details className="pr-task-result">
      <summary>{rows.length ? `查看复核结果 · ${rows.length} 笔持仓` : '当前无持仓'}</summary>
      <small>复核于 {formatTime(checked_at)}</small>
      {rows.map((row, i) => <div className="pr-task-stock" key={i}>
        <strong>{stockLabel(row.symbol, row.name ?? undefined)} · {row.label}</strong>
        <small>{row.note}</small>
      </div>)}
    </details>
  }
  if (task.kind === 'daily_indicators' && task.result) {
    return <details className="pr-task-result">
      <summary>{task.result.as_of} · 已核验 {task.result.updated} 只</summary>
      {task.result.missing.length ? task.result.missing.map(row => <div className="pr-task-stock" key={row.symbol}>
        <strong>{stockLabel(row.symbol, row.name ?? undefined)}</strong>
        <small>{row.note}</small>
      </div>) : <small>收盘日线指标已保存，AI 分析可直接读取。</small>}
    </details>
  }
  return null
}

export default function MobileTasks({ onAnalysis }: { onAnalysis: () => void }) {
  const client = useQueryClient()
  const jobs = useQuery({
    queryKey: mobileKeys.tasks,
    queryFn: mobileApi.tasks,
    retry: false,
    refetchInterval: query => query.state.data?.tasks.some(active) ? 3000 : 15000,
  })
  const review = useMutation({
    mutationFn: () => mobileApi.submitTask({ kind: 'review' }),
    onSuccess: () => client.invalidateQueries({ queryKey: mobileKeys.tasks }),
  })
  const tasks = jobs.data?.tasks ?? []
  const reviewActive = review.isPending || tasks.some(task => task.kind === 'review' && active(task))
  return (
    <section className="pr-stack" aria-label="任务中心">
      <header className="pr-line">
        <h2>任务中心</h2>
        <button type="button" className="pr-ghost" aria-label="刷新任务" disabled={jobs.isFetching}
          onClick={() => void jobs.refetch()}><RefreshCw size={17} /></button>
      </header>
      <div className="pr-task-actions">
        <button type="button" className="pr-action" disabled={reviewActive} onClick={() => review.mutate()}>
          <ShieldCheck size={16} /> {reviewActive ? '持仓复核已提交' : '一键复核持仓'}
        </button>
        <button type="button" className="pr-outline" onClick={onAnalysis}><Sparkles size={16} /> 生成 AI 报告</button>
      </div>
      {review.isError && <p role="alert">{mobileError(review.error)}</p>}
      {jobs.isPending && <small>正在读取任务…</small>}
      {jobs.isError && <p role="alert">{mobileError(jobs.error)}</p>}
      {jobs.isSuccess && tasks.length === 0 && <small>暂无任务。交易日 15:35 后自动更新持仓指标。</small>}
      {tasks.map(task => (
        <article key={task.id} className="pr-card pr-stack pr-task-card">
          <div className="pr-line">
            <strong>{kindLabels[task.kind]}</strong>
            <span className="pr-badge" data-task-status={task.status}>{statusLabels[task.status]}</span>
          </div>
          {task.kind === 'analysis' && <small>{stockLabel(task.symbol, task.result?.name)} · {topics[task.topic]}</small>}
          <small>{formatTime(task.finished_at || task.started_at || task.created_at)}</small>
          {task.message && <small>{task.message}</small>}
          <TaskResult task={task} />
        </article>
      ))}
    </section>
  )
}
