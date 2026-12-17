import { useState } from 'react'
import { useMutation } from '@tanstack/react-query'
import { riskApi, type Gate, type MarketStudy } from './api'

const titles = { A: 'A 原版', B: 'B 指数', C: 'C 宽度', D: 'D 联合' }
const rules = {
  A: '沿用 V2 三项组合候选，不限制开仓日期。',
  B: '沪深300收盘价高于自身 MA20 才允许开仓。',
  C: '全市场至少 50% 的有效股票收在自身 MA20 上方才允许开仓。',
  D: '同时满足 B 和 C。候选所在行业站上 MA20 的比例还要高于全市场，不达标的仓位保留现金。',
}
const scenarios = { main: '全期', early: '前段', late: '后段', ma: '均线退出', single: '单股' }
const pct = (v: number | null) => (v === null ? '—' : (100 * v).toFixed(2) + '%')
const diff = (n: number) => (n > 0 ? '+' : '') + (100 * n).toFixed(2)
export default function MarketPanel({
  study,
  local,
  refresh,
  expired,
}: {
  study?: MarketStudy | null
  local: boolean
  refresh: () => void
  expired: boolean
}) {
  const [scenario, change] = useState(0)
  const [gate, choose] = useState<Gate>('D')
  const mutation = useMutation({ mutationFn: riskApi.market, onSuccess: refresh })
  const g = study?.groups[scenario]
  const a = g?.rows[0]
  const row = g?.rows.find((r) => r.rule === gate)
  if (!study && !local) return null
  return (
    <section className="pr-card pr-exit pr-market">
      <div className="pr-line">
        <h2>大盘环境过滤</h2>
        {local && (
          <button className="pr-action" disabled={mutation.isPending} onClick={() => mutation.mutate()}>
            {mutation.isPending ? '正在回测…' : '运行大盘对照'}
          </button>
        )}
      </div>
      {mutation.isError && <p role="alert">{mutation.error.message}</p>}
      {!study && (
        <p>比较 V2 原版、指数趋势、市场宽度和联合过滤。需至少 140 个交易日的股票、指数和对应行业历史数据。</p>
      )}
      {study && g && a && row && (
        <>
          <p>
            入场 {g.first} 至 {g.last} · {g.accounts} 个起始日
          </p>
          <div className="pr-stages pr-sets" role="group" aria-label="大盘过滤场景">
            {study.groups.map((s, i) => (
              <button key={s.group} aria-pressed={i === scenario} onClick={() => change(i)}>
                {scenarios[s.group]}
              </button>
            ))}
          </div>
          <small>
            {g.group === 'single' ? '仅买第一名，允许满仓' : '最多五只'} · 8% 止损或
            {g.group === 'ma' ? '跌破 MA20' : '跌破 2 倍 ATR 保护线'}
          </small>
          <table aria-label="四种市场条件下的表现">
            <thead>
              <tr>
                <th>点选方案</th>
                <th>累计收益</th>
                <th>最大回撤</th>
                <th>资金占用</th>
              </tr>
            </thead>
            <tbody>
              {g.rows.map((x) => (
                <tr key={x.rule} data-selected={gate === x.rule}>
                  <td>
                    <button aria-pressed={gate === x.rule} onClick={() => choose(x.rule)}>
                      {titles[x.rule]}
                    </button>
                  </td>
                  <td>{pct(x.gain)}</td>
                  <td>{pct(x.drawdown)}</td>
                  <td>
                    {pct(x.invested)}
                    <span className="pr-usage">
                      <span style={{ width: pct(x.invested) }} />
                    </span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          <small>
            收益、回撤为账户中位数，含全程空仓账户。资金占用按每日持仓成本占当轮本金的比例取均值。
          </small>
          <div className="pr-impact" aria-live="polite">
            <div>{titles[gate]} 相对 A · 单位为百分点</div>
            <div className="pr-line">
              <div>
                累计收益变化<b>{diff(row.gain - a.gain)}</b>
              </div>
              <div>
                最大回撤变化<b>{diff(row.drawdown - a.drawdown)}</b>
              </div>
            </div>
            {gate === 'A'
              ? 'V2 三项组合作为基准'
              : row.better + ' / ' + g.accounts + ' 个起始日收益提高且回撤降低'}
          </div>
          {row.active < g.accounts && (
            <p className="pr-negative">
              {g.accounts - row.active} 个账户全程空仓。仅看有交易的账户，收益中位数 {pct(row.active_gain)}
              ，回撤中位数 {pct(row.active_dd)}。
            </p>
          )}
          {row.gain < 0 && <p className="pr-negative">本组累计收益中位数为负。减少交易也会降低回撤。</p>}
          <div className="pr-inspect">
            <b>{titles[gate]}</b>
            <p>{rules[gate]}</p>
            <dl className="pr-pairs">
              <dt>有可选股的信号日</dt>
              <dd>
                {row.allowed} / {g.rounds}
              </dd>
              <dt>实际参与账户</dt>
              <dd>
                {row.active} / {g.accounts}
              </dd>
              <dt>模拟买入笔数</dt>
              <dd>{row.trades}</dd>
              <dt>最差账户回撤</dt>
              <dd>{pct(row.worst)}</dd>
              {gate !== 'A' && (
                <>
                  <dt>收益高于 A</dt>
                  <dd>
                    {row.up} / {g.accounts}
                  </dd>
                  <dt>回撤低于 A</dt>
                  <dd>
                    {row.safer} / {g.accounts}
                  </dd>
                </>
              )}
              {row.pending > 0 && (
                <>
                  <dt>期末未卖出</dt>
                  <dd>{row.pending}</dd>
                </>
              )}
            </dl>
          </div>
          <details>
            <summary>
              市场快照 · {study.end}
              {expired ? ' · 已过期' : ''}
            </summary>
            <p>
              沪深300 收盘 {study.index_close.toFixed(2)}，MA20 为 {study.index_ma.toFixed(2)}。{study.stocks}{' '}
              只有效股票中，{pct(study.width)} 站上 MA20。
            </p>
            <p>
              全市场宽度取连续 20 个交易日有效的 A 股，行业宽度要求至少 10
              只同行。沿用已公布的行业名单。每个账户每 21
              日尝试开仓，过滤失败等下一轮。只限制新买入，已有持仓继续按原规则退出。
            </p>
            <small>
              收盘判断，次日开盘模拟，计入佣金、滑点和卖出税。指数指纹 {study.index_digest.slice(0, 12)} ·
              仅供复盘
            </small>
          </details>
        </>
      )}
    </section>
  )
}
