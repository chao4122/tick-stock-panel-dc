import rows from './stocks.json'

// Build both indexes once. A bare code is usable only when it resolves uniquely.
const names = new Map<string, string>()
for (const [symbol, name] of rows) {
  names.set(symbol, name)
  const code = symbol.slice(0, 6)
  names.set(code, names.has(code) ? '' : name)
}

function symbolKey(value: unknown) {
  const key = String(value ?? '').trim().toUpperCase()
  const prefix = /^(SH|SZ|BJ)\.?([0-9]{6})$/.exec(key)
  return prefix ? prefix[2] + '.' + prefix[1] : key
}

/** Display only. Keep the caller's symbol for queries, trades and navigation. */
export function stockNameFor(symbol: unknown, ...provided: unknown[]): string {
  const key = symbolKey(symbol)
  for (const value of provided) {
    if (typeof value !== 'string') continue
    const name = value.trim()
    if (!name || /^(?:-+|—+|未知|暂无|名称待同步|null|undefined)$/i.test(name)) continue
    if (symbolKey(name) === key || /^(?:(?:SH|SZ|BJ)\.?)?\d{6}(?:\.(?:SH|SZ|BJ))?$/i.test(name)) continue
    return name
  }
  // Never strip a supplied exchange. 000001.SH and 000001.SZ are different instruments.
  return names.get(key) ?? ''
}

export function stockLabel(symbol: unknown, ...provided: unknown[]): string {
  const code = String(symbol ?? '').trim()
  const name = stockNameFor(code, ...provided)
  return name && code ? `${name} · ${code}` : name || code
}
