import { useState } from 'react'
import { useMutation } from '@tanstack/react-query'
import { riskApi, type ExitRule, type Comparison } from './api'

const labels = { ma: 'MA20', stop: '固定止损', stop_ma: '止损＋均线', atr: '动态保护', confirmed: '双重确认' }
const groups = { top: '动量前五', early: '前段', recent: '后段', spread: '分散排名', single: '单股' }
const definitions = {
  ma: '仅以收盘跌破 MA20 作为提前退出条件。',
  stop: '收盘亏损达到 8% 时发出退出信号。',
  stop_ma: '收盘亏损达到 8% 或跌破 MA20，任一满足即触发。',
  atr: '保留 8% 止损。浮盈保护线启用后，收盘跌破保护线即可触发，无需再等 MA20。',
  confirmed: '保留 8% 止损。浮盈保护线启用后，收盘同时低于保护线与 MA20 才触发止盈。',
}
const hints = {
  top: '每天按 20 日正动量排序，取前五名。',
  early: '前段独立回放。入场后留足持有、卖出与反弹观察期。',
  recent: '后段重新从 10 万元开始，持仓期与前段不重叠。',
  spread: '在通过筛选的股票中，按动量排名的 10%、30%、50%、70%、90% 各选一只。',
  single: '集中持仓压力测试。仅买排名第一的股票，允许使用全部可用预算。',
}
const num = (n: number | null) => (n == null ? '—' : (n * 100).toFixed(2))
const percent = (n: number) => num(n) + '%'
const ratio = (n: number, total: number) => (total ? ((100 * n) / total).toFixed(1) + '%' : '—')

export default function ExitStudy({
  result,
  local,
  refresh,
}: {
  result?: Comparison | null
  local: boolean
  refresh: () => void
}) {
  const [sample, selectSample] = useState(0)
  const [rule, selectRule] = useState<ExitRule>('atr')
  const action = useMutation({ mutationFn: riskApi.compare, onSuccess: refresh })
  const g = result?.groups[sample]
  const focus = g?.scores.find((s) => s.rule === rule)
  const minDD = g && Math.min(...g.scores.map((s) => s.drawdown))
  const minBack = g && Math.min(...g.scores.map((s) => s.giveback ?? Infinity))
  if (!local && !result) return null
  return (
    <div className="pr-card pr-exit">
      <div className="pr-line">
        <h2>风控对照回测</h2>
        {local && (
          <button className="pr-outline" disabled={action.isPending} onClick={() => action.mutate()}>
            {action.isPending ? '计算中…' : '运行对照'}
          </button>
        )}
      </div>
      {action.isError && <p role="alert">{action.error.message}</p>}
      {!result && <p>同一批股票、相同买入股数，比较五种退出规则。需本地至少 140 个交易日的日线。</p>}
      {result && g && focus && (
        <>
          <p>
            入场 {g.start} 至 {g.end} · {g.trades} 笔配对交易 · {g.accounts} 个错峰账户
          </p>
          <div className="pr-stages pr-sets" role="group" aria-label="回测样本">
            {result.groups.map((v, i) => (
              <button key={v.group} aria-pressed={i === sample} onClick={() => selectSample(i)}>
                {groups[v.group]}
              </button>
            ))}
          </div>
          <p>{hints[g.group]}</p>
          <table aria-label="各退出规则回测结果">
            <thead>
              <tr>
                <th>退出规则</th>
                <th>最大回撤</th>
                <th>平均回吐</th>
                <th>累计收益</th>
              </tr>
            </thead>
            <tbody>
              {g.scores.map((s) => (
                <tr key={s.rule} data-selected={rule === s.rule}>
                  <td>
                    <button aria-pressed={rule === s.rule} onClick={() => selectRule(s.rule)}>
                      {labels[s.rule]}
                    </button>
                  </td>
                  <td data-best={s.drawdown === minDD}>{percent(s.drawdown)}</td>
                  <td data-best={s.giveback === minBack}>{num(s.giveback)}</td>
                  <td>{percent(s.gain)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <small>
            回撤和收益取各账户中位数。回吐按共同浮盈达到 5% 的 {g.winners}{' '}
            笔交易计算，单位为百分点。绿色加粗标出各列最低风险值。
          </small>
          {g.scores.every((s) => s.gain < 0) && (
            <p className="pr-negative">五组收益中位数均为负。风险降低仍可能亏损。</p>
          )}
          <section className="pr-inspect" aria-live="polite">
            <b>{labels[rule]}</b> · 点上方规则名切换
            <p>{definitions[rule]}</p>
            <dl className="pr-pairs">
              <dt>最差账户回撤</dt>
              <dd>{percent(focus.worst)}</dd>
              <dt>回撤小于 MA20</dt>
              <dd>{rule === 'ma' ? '基准' : focus.better + ' / ' + g.accounts + ' 个账户'}</dd>
              <dt>回吐第 90 百分位</dt>
              <dd>{focus.tail == null ? '—' : num(focus.tail) + ' 个百分点'}</dd>
              <dt>浮盈转平或亏损</dt>
              <dd>
                {focus.lost} / {g.winners} · {ratio(focus.lost, g.winners)}
              </dd>
              <dt>平均持有</dt>
              <dd>{focus.days.toFixed(1)} 个交易日</dd>
              <dt>提前退出信号</dt>
              <dd>{focus.early} 笔</dd>
              <dt>卖后 5 日收复前高</dt>
              <dd>
                {focus.recovered} / {focus.follow} · {ratio(focus.recovered, focus.follow)}
              </dd>
              <dt>卖出顺延</dt>
              <dd>{focus.delayed} 笔</dd>
            </dl>
          </section>
          <details>
            <summary>成交假设与样本限制</summary>
            <p>
              每账户初始 10 万元，每 21
              个交易日选一次。各规则用共同预算买入同股同量，提前退出后持有现金至下一轮。最多持有 20
              个交易日后发出退出信号。账户共享行情，不能当作独立样本。
            </p>
            <p>
              收盘判断、次日开盘模拟，含双边佣金万二、滑点各 5
              个基点、卖出税万五。开盘涨停或无行情跳过买入，开盘跌停或无行情顺延卖出。本组跳过 {g.blocked}{' '}
              个受限买入、{g.unfunded} 个预算不足标的、{g.skipped} 轮未清仓调仓。
            </p>
            <p>
              动态线取持仓最高收盘减 2 倍
              ATR14，逐日只升不降，高于成本生效。只使用前一交易日已知的线。未模拟盘中触线成交及查看手机的延迟。
            </p>
            <p>
              共同浮盈要求在五组首次卖出前，最高收盘较含费买入成本高至少
              5%。每笔回吐取各自持仓期最高收盘浮盈减卖出净盈利，亏损按零盈利计。反弹统计仅含提前退出、曾有浮盈且有完整后续
              5 日行情的交易，含卖出当天收盘。
            </p>
            <p>
              日线 {result.start} 至 {result.end}，共 {result.bars} 日。
              {!result.adjusted && '本批原价与指标收盘相同，除权影响未独立核验。'}
              历史风险警示、退市样本和实际成交排队均可能有偏差。
            </p>
            <small>paired-close-v1 · 数据指纹 {result.digest.slice(0, 12)}</small>
          </details>
        </>
      )}
    </div>
  )
}
