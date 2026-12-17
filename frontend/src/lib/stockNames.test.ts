import { describe, expect, it } from 'vitest'
import { stockLabel, stockNameFor } from './stockNames'

describe('股票显示名称', () => {
  it.each(['300736.SZ', '300736', 'sz300736', ' 300736.sz '])('识别 %s', symbol => {
    expect(stockNameFor(symbol)).toBe('百邦科技')
  })

  it('空值、占位符和用代码充当的名称都可补全', () => {
    for (const value of [undefined, null, '  ', '—', '--', '300736', '300736.SZ', 'sz300736']) {
      expect(stockLabel('300736.SZ', value)).toBe('百邦科技 · 300736.SZ')
    }
  })

  it('采用给定的有效简称，保留历史名称及风险警示前缀', () => {
    expect(stockNameFor('300736.SZ', '300736', ' ST百邦 ')).toBe('ST百邦')
    expect(stockNameFor('300736.SZ', '历史名称', '其他名称')).toBe('历史名称')
  })

  it('沪深北均可查询，不会将指数误标为股票', () => {
    expect(stockNameFor('600519.SH')).toBe('贵州茅台')
    expect(stockNameFor('920001.BJ')).toBe('纬达光电')
    expect(stockNameFor('000001.SZ')).toBe('平安银行')
    expect(stockLabel('000001.SH')).toBe('000001.SH')
    expect(stockLabel('000001.SH', '上证指数')).toBe('上证指数 · 000001.SH')
    expect(stockLabel('999999.SZ', '999999.SZ')).toBe('999999.SZ')
    expect(stockLabel('O81')).toBe('O81')
  })
})
