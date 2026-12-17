import rows from '@/lib/stocks.json'

export type Stock = { symbol: string; code: string; name: string }

function normalize(value: string) {
  return value.normalize('NFKC').replace(/\s+/g, '').toUpperCase()
}

export function createStockDirectory(entries: string[][]) {
  const stocks = entries.map(([symbol, name]) => ({
    symbol,
    code: symbol.slice(0, 6),
    name,
    key: normalize(name),
  }))
  const bySymbol = new Map(stocks.map((stock) => [stock.symbol, stock]))

  function match(text: string, original?: string): { stock?: Stock; choices: Stock[] } {
    const query = normalize(text)
    if (!query) return { choices: [] }

    const qualified = bySymbol.get(query)
    if (qualified) return { stock: qualified, choices: [] }
    // Keep older lots editable even when the company has left the latest directory.
    if (original && !bySymbol.has(original) && query === original) {
      return { stock: { symbol: original, code: original.slice(0, 6), name: '' }, choices: [] }
    }

    const numeric = /^\d+$/.test(query)
    const exact: Stock[] = []
    const prefix: Stock[] = []
    const contains: Stock[] = []
    for (const stock of stocks) {
      const key = numeric ? stock.code : stock.key
      if (key === query) exact.push(stock)
      else if (key.startsWith(query)) prefix.push(stock)
      else if (!numeric && key.includes(query)) contains.push(stock)
    }
    if (exact.length === 1) return { stock: exact[0], choices: [] }
    return { choices: (exact.length ? exact : prefix.concat(contains)).slice(0, 6) }
  }

  return { match, get: (symbol: string) => bySymbol.get(symbol) }
}

export const stockDirectory = createStockDirectory(rows)

// The desktop lot editor also supports ETFs and pinyin from its live instrument search.
export function lotLookup(text: string, results: Stock[] = []) {
  const { stock, choices } = stockDirectory.match(text)
  const items = new Map<string, Stock>()
  for (const entry of stock ? [stock] : choices) items.set(entry.symbol, entry)
  for (const entry of results) items.set(entry.symbol, entry)
  const query = normalize(text)
  const suggestions = [...items.values()]
  const exact = suggestions.filter((s) =>
    query && (s.symbol === query || s.symbol.slice(0, 6) === query || normalize(s.name || '') === query),
  )
  return { exact: exact.length === 1 ? exact[0] : undefined, suggestions }
}
