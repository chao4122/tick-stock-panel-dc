import { useMemo } from 'react'
import { chartTheme } from '@/lib/theme'
import { StrategyNavPlot } from '@/pages/backtest/charts/StrategyNavChart'
import type { CloudRun } from './api'

const light = chartTheme('light')

function dailyPoints(series: CloudRun['equity_curve']) {
  const points = new Map<string, { date: string; value: number }>()
  for (const point of Array.isArray(series) ? series : []) {
    if (typeof point?.date !== 'string' || !Number.isFinite(point.value)) continue
    const date = point.date.slice(0, 10)
    const timestamp = Date.parse(date)
    if (!/^\d{4}-\d{2}-\d{2}$/.test(date) || !Number.isFinite(timestamp)
      || new Date(timestamp).toISOString().slice(0, 10) !== date) continue
    points.set(date, { date, value: point.value })
  }
  return [...points.values()].sort((a, b) => a.date.localeCompare(b.date))
}

export default function RunChart({ run }: { run: CloudRun }) {
  const result = useMemo(() => ({
    run_id: run.run_id,
    stats: { mode: run.stats?.mode ?? run.config?.mode },
    equity_curve: dailyPoints(run.equity_curve),
    drawdown_curve: dailyPoints(run.drawdown_curve),
  }), [run])
  return <StrategyNavPlot result={result} theme={light} compact />
}
