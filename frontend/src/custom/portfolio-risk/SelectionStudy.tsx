import { stockLabel } from '@/lib/stockNames'
import { useState } from 'react'
import { useMutation } from '@tanstack/react-query'
import { riskApi, type Selection, type Selector } from './api'

const names = {
  v1: '原版',
  covered: '仅限行业覆盖',
  sector: '行业强度',
  trend: '趋势质量',
  cool: '防追高',
  both: '趋势＋防追高',
  matched: '两项＋限覆盖',
  v2: '三项组合',
}
const descriptions = {
  v1: '收盘站上向上的 MA20，20 日成交额中位数至少 1 亿元，按 20 日正动量取前五。',
  covered: '原版仅保留行业可查且同行样本至少 10 只的股票，检查缺少分类造成的影响。',
  sector: '行业动量中位数高于市场中位数，个股强于本行业，按超出行业的幅度排序。',
  trend: '最近 20 日上涨至少 11 天，净涨幅对应的价格变化至少占逐日绝对价格变动之和的 30%。',
  cool: '收盘高出 MA20 不超过 10%，近 5 日涨幅不超过 12%。',
  both: '同时要求趋势质量和防追高，保留原来的动量排名。',
  matched: '同时要求趋势质量和防追高，行业覆盖范围与三项组合相同，按原来的动量排名。',
  v2: '同时要求趋势质量、防追高和行业强度，按超出行业的幅度排序。',
}
const scenarios = { main: '全期', early: '前段', late: '后段', ma: '均线退出', single: '单股' }
const pct = (n: number) => (100 * n).toFixed(2) + '%'
const delta = (n: number) => (n > 0 ? '+' : '') + (n * 100).toFixed(2)

export default function SelectionStudy({
  study,
  local,
  expired,
  refresh,
}: {
  study?: Selection | null
  local: boolean
  expired: boolean
  refresh: () => void
}) {
  const [index, setIndex] = useState(0)
  const [rule, setRule] = useState<Selector>('v2')
  const action = useMutation({ mutationFn: riskApi.selection, onSuccess: refresh })
  const sample = study?.groups[index]
  const base = sample?.rows[0]
  const active = sample?.rows.find((r) => r.rule === rule)
  if (!study && !local) return null
  return (
    <section className="pr-card pr-exit pr-selection">
      <div className="pr-line">
        <h2>选股策略对照</h2>
        {local && (
          <button className="pr-action" onClick={() => action.mutate()} disabled={action.isPending}>
            {action.isPending ? '计算中…' : '运行选股对照'}
          </button>
        )}
      </div>
      {action.isError && <p role="alert">{action.error.message}</p>}
      {!study && <p>比较行业相对强度、趋势质量和防追高。需要历史行业表和至少 140 个交易日的日线。</p>}
      {study && sample && base && active && (
        <>
          <p>
            入场 {sample.first} 至 {sample.last} · {sample.accounts} 个起始日
          </p>
          <div className="pr-stages pr-sets" role="group" aria-label="选股实验场景">
            {study.groups.map((g, i) => (
              <button key={g.group} aria-pressed={i === index} onClick={() => setIndex(i)}>
                {scenarios[g.group]}
              </button>
            ))}
          </div>
          <p>
            {sample.group === 'single' ? '仅买第一名，允许满仓' : '最多持有 5 只'} · 8% 止损或
            {sample.group === 'ma' ? '收盘跌破 MA20' : '收盘跌破 2 倍 ATR 保护线'}
          </p>
          <div className="pr-impact" aria-live="polite">
            <div>{names[rule]} 相对原版 · 单位为百分点</div>
            <div className="pr-line">
              <div>
                累计收益变化<b>{delta(active.gain - base.gain)}</b>
              </div>
              <div>
                最大回撤变化<b>{delta(active.drawdown - base.drawdown)}</b>
              </div>
            </div>
            <div>
              {rule === 'v1'
                ? '原版为对照基准'
                : active.better + ' / ' + sample.accounts + ' 个起始日收益提高且回撤降低'}
            </div>
          </div>
          <table aria-label="选股实验结果">
            <thead>
              <tr>
                <th>点选规则</th>
                <th>累计收益</th>
                <th>最大回撤</th>
                <th>交易数</th>
              </tr>
            </thead>
            <tbody>
              {sample.rows.map((r) => (
                <tr key={r.rule} data-selected={r.rule === rule}>
                  <td>
                    <button aria-pressed={r.rule === rule} onClick={() => setRule(r.rule)}>
                      {names[r.rule]}
                    </button>
                  </td>
                  <td>{pct(r.gain)}</td>
                  <td>{pct(r.drawdown)}</td>
                  <td>{r.trades}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <small>收益和回撤取各账户中位数，变化量在四舍五入前计算。交易数为合计。</small>
          {active.gain < 0 && <p className="pr-negative">{names[rule]}在这个样本仍亏损，结果仅供研究。</p>}
          <div className="pr-inspect">
            <b>{names[rule]}</b>
            <p>{descriptions[rule]}</p>
            <dl className="pr-pairs">
              <dt>最差账户回撤</dt>
              <dd>{pct(active.worst)}</dd>
              <dt>平均资金占用</dt>
              <dd>{pct(active.invested)}</dd>
              {rule !== 'v1' && (
                <>
                  <dt>收益高于原版</dt>
                  <dd>
                    {active.up} / {sample.accounts}
                  </dd>
                  <dt>回撤低于原版</dt>
                  <dd>
                    {active.safer} / {sample.accounts}
                  </dd>
                </>
              )}
              {active.pending > 0 && (
                <>
                  <dt>期末未成交卖出</dt>
                  <dd>{active.pending} 笔</dd>
                </>
              )}
            </dl>
          </div>
          <details>
            <summary>
              三项组合候选 · {study.end} {expired ? ' · 已过期' : ''}
            </summary>
            <small>
              符合 {study.eligible} 只，最多显示前五。行业超额为近 20 日收益减行业中位数。
              {expired ? '仅供复盘。' : '不触发交易提醒。'}
            </small>
            {study.picks.map((p) => (
              <div className="pr-event" key={p.symbol}>
                <div className="pr-line">
                  <b>
                    {stockLabel(p.symbol)} · {p.sector}
                  </b>
                  <span>超额 {delta(p.excess)} 个百分点</span>
                </div>
                <small>
                  趋势效率 {pct(p.efficiency)} · 高于 MA20 {pct(p.premium)}
                </small>
              </div>
            ))}
          </details>
          <details>
            <summary>行业来源与成交假设</summary>
            <p>
              中上协行业大类按公告日后的交易日生效。使用 {study.sources.join('、')} 公告。全期原版备选中，
              {pct(study.coverage)} 有足够的同行样本。行业和市场均按有连续行情且满足流动性要求的股票计算。
            </p>
            <p>
              每个起始日、每个版本各自使用 10 万元，21 个交易日一轮，提前卖出后持有现金。到第 20
              日收盘发出到期退出信号。次日开盘模拟买卖，含佣金、卖出税和滑点，涨停跳过买入，跌停顺延卖出。资金占用按开仓成本占当轮本金的比例逐日平均。
            </p>
            <p>
              不同版本独立计算买入预算，和风控页共用买入预算的试验口径不同。历史除权、退市、风险警示和分钟级执行未完整核验。各账户使用同一段行情。
            </p>
            <small>
              日线 {study.digest.slice(0, 12)} · 行业 {study.industry_digest.slice(0, 12)}
            </small>
          </details>
        </>
      )}
    </section>
  )
}
