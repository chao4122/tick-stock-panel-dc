import { useId, useState } from 'react'
import { Check, Search } from 'lucide-react'
import { stockDirectory, type Stock } from './stockDirectory'

type Props = {
  text: string
  change: (text: string) => void
  result: ReturnType<typeof stockDirectory.match>
}

export default function StockField({ text, change, result }: Props) {
  const id = useId()
  const [open, setOpen] = useState(false)
  const [active, setActive] = useState(-1)
  const { stock, choices } = result
  const expanded = open && choices.length > 0
  const noMatch = text.trim() && !stock && !choices.length

  function choose(item: Stock) {
    // Retain the selected exchange when even the six-digit code is ambiguous.
    change(stockDirectory.match(item.code).stock ? item.code : item.symbol)
    setOpen(false)
    setActive(-1)
  }

  return (
    <div className="pr-stock">
      <label htmlFor={id}>股票名称或代码</label>
      <div className="pr-stock-input">
        <Search aria-hidden size={17} />
        <input
          id={id}
          required
          name="symbol"
          role="combobox"
          aria-autocomplete="list"
          aria-expanded={expanded}
          aria-controls={expanded ? id + '-options' : undefined}
          aria-activedescendant={expanded && active >= 0 ? id + '-' + active : undefined}
          aria-describedby={id + '-status'}
          aria-invalid={!!noMatch}
          placeholder="如 太辰光 或 300570"
          autoComplete="off"
          maxLength={32}
          value={text}
          onFocus={() => setOpen(true)}
          onBlur={() => { setOpen(false); setActive(-1) }}
          onChange={(event) => {
            change(event.target.value)
            setActive(-1)
            setOpen(true)
          }}
          onKeyDown={(event) => {
            if (event.nativeEvent.isComposing) return
            if (event.key === 'Escape' && expanded) {
              event.preventDefault()
              event.stopPropagation()
              setOpen(false)
              setActive(-1)
            } else if (choices.length && (event.key === 'ArrowDown' || event.key === 'ArrowUp')) {
              event.preventDefault()
              setOpen(true)
              const step = event.key === 'ArrowDown' ? 1 : -1
              const next = active === -1 && step < 0 ? choices.length - 1 : (active + step + choices.length) % choices.length
              setActive(next)
              document.getElementById(id + '-' + next)?.scrollIntoView({ block: 'nearest' })
            } else if (event.key === 'Enter' && !stock) {
              event.preventDefault()
              if (expanded && active >= 0) choose(choices[active])
              else if (expanded && choices.length === 1) choose(choices[0])
              else setOpen(true)
            }
          }}
        />
        {expanded && (
          <ul id={id + '-options'} role="listbox" aria-label="匹配的股票">
            {choices.map((item, index) => (
              <li
                key={item.symbol}
                id={id + '-' + index}
                role="option"
                aria-selected={active === index}
                onMouseDown={(event) => event.preventDefault()}
                onClick={() => choose(item)}
              >
                <span>{item.name}</span>
                <span>{item.code} · {{ SH: '沪', SZ: '深', BJ: '北' }[item.symbol.slice(-2)]}</span>
              </li>
            ))}
          </ul>
        )}
      </div>
      <small aria-live="polite" id={id + '-status'}>
        {stock ? (
          <><Check size={14} aria-hidden /> {stock.name || '原持仓'} · {stock.code}</>
        ) : noMatch ? (
          '未找到该股票，请核对简称或六位代码'
        ) : choices.length ? (
          '请选择股票，或输入完整简称、六位代码'
        ) : '输入简称或六位代码即可'}
      </small>
    </div>
  )
}
