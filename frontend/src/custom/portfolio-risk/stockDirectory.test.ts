import { describe, expect, it } from 'vitest'
import { createStockDirectory, lotLookup, stockDirectory } from './stockDirectory'

describe('持仓股票匹配', () => {
  it.each([
    ['太辰光', '300570.SZ'],
    ['300570', '300570.SZ'],
    [' ３００５７０.sz ', '300570.SZ'],
    ['贵州茅台', '600519.SH'],
    ['600519', '600519.SH'],
    ['000001', '000001.SZ'],
    ['平安银行', '000001.SZ'],
    [' 五 粮 液 ', '000858.SZ'],
    ['万科ａ', '000002.SZ'],
    ['920001', '920001.BJ'],
    ['纬达光电', '920001.BJ'],
  ])('完整输入 %s 自动解析为 %s', (input, symbol) => {
    expect(stockDirectory.match(input).stock?.symbol).toBe(symbol)
  })

  it('仅部分匹配时不自动提交', () => {
    const result = stockDirectory.match('太辰')
    expect(result.choices.map((s) => s.symbol)).toContain('300570.SZ')
    expect(result.stock).toBeUndefined()
    expect(stockDirectory.match('300').choices).toHaveLength(6)
    expect(stockDirectory.match('茅台').choices.map((s) => s.symbol)).toContain('600519.SH')
  })

  it('桌面保留 ETF 与拼音结果，并合并本地缺少的股票', () => {
    const fund = { symbol: '510300.SH', name: '沪深300ETF', code: '510300' }
    expect(lotLookup('510300', [fund]).exact).toEqual(fund)
    expect(lotLookup('太辰光', []).exact?.symbol).toBe('300570.SZ')
    expect(lotLookup('hs', [fund]).suggestions).toContain(fund)
    expect(lotLookup('太辰光', [stockDirectory.get('300570.SZ')!]).suggestions).toHaveLength(1)
    expect(lotLookup('太辰光', [{ ...fund, name: '太辰光' }]).exact).toBeUndefined()
  })

  it('同名和同码均需要用户选择', () => {
    const d = createStockDirectory([['000001.SZ', '同名'], ['600002.SH', '同名'], ['600002.SZ', '另一个']])
    for (const input of ['同名', '600002']) {
      expect(d.match(input).stock).toBeUndefined()
      expect(d.match(input).choices).toHaveLength(2)
    }
    expect(d.match('600002.SH').stock?.name).toBe('同名')
  })

  it('不接受空白、错误市场和不存在的证券，允许原样编辑历史批次', () => {
    for (const query of ['', ' ', '000001.SH', '999999', '不存在的公司']) {
      expect(stockDirectory.match(query).stock).toBeUndefined()
    }
    expect(stockDirectory.match('600001.SH', '600001.SH').stock?.symbol).toBe('600001.SH')
    expect(stockDirectory.match('错误', '600001.SH').stock).toBeUndefined()
  })
})
