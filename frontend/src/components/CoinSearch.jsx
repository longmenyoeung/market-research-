import React, { useId, useMemo, useRef, useState } from 'react';
import { Search, X } from 'lucide-react';

export function defaultCoinLabel(symbol) {
  const base = symbol.endsWith('USDT') ? symbol.slice(0, -4) : symbol;
  return `${base} (${symbol})`;
}

export function matchesCoin(symbol, query, formatLabel = defaultCoinLabel) {
  const needle = String(query || '').trim().toLowerCase();
  if (!needle) return true;
  const label = String(formatLabel(symbol) || '');
  return symbol.toLowerCase().includes(needle) || label.toLowerCase().includes(needle);
}

export default function CoinSearch({
  markets = [],
  onSelect,
  label = 'Search coins',
  placeholder = 'Search coin, e.g. BTC or SOL',
  formatLabel = defaultCoinLabel,
  limit = 60,
}) {
  const id = useId();
  const inputRef = useRef(null);
  const [query, setQuery] = useState('');
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);

  const symbols = useMemo(() => {
    const seen = new Set();
    return (markets || [])
      .map(market => (typeof market === 'string' ? market : market?.symbol))
      .filter(symbol => symbol && !seen.has(symbol) && seen.add(symbol));
  }, [markets]);

  const allMatches = useMemo(
    () => symbols.filter(symbol => matchesCoin(symbol, query, formatLabel)),
    [symbols, query, formatLabel],
  );
  const results = allMatches.slice(0, limit);
  const showResults = open && (results.length > 0 || query.trim().length > 0);

  function choose(symbol) {
    setQuery('');
    setOpen(false);
    setActive(0);
    onSelect?.(symbol);
  }

  function clear() {
    setQuery('');
    setActive(0);
    setOpen(true);
    inputRef.current?.focus();
  }

  function onKeyDown(event) {
    if (event.key === 'ArrowDown') {
      event.preventDefault();
      setOpen(true);
      setActive(index => Math.min(index + 1, Math.max(0, results.length - 1)));
    } else if (event.key === 'ArrowUp') {
      event.preventDefault();
      setActive(index => Math.max(index - 1, 0));
    } else if (event.key === 'Enter' && results[active]) {
      event.preventDefault();
      choose(results[active]);
    } else if (event.key === 'Escape') {
      setOpen(false);
    }
  }

  return (
    <div
      className="coin-search"
      onBlur={event => {
        if (!event.currentTarget.contains(event.relatedTarget)) setOpen(false);
      }}
    >
      <div className="coin-search-box">
        <Search size={14} aria-hidden="true" />
        <input
          ref={inputRef}
          type="text"
          role="combobox"
          aria-label={label}
          aria-expanded={showResults}
          aria-controls={`${id}-results`}
          aria-autocomplete="list"
          aria-activedescendant={showResults && results[active] ? `${id}-option-${active}` : undefined}
          autoComplete="off"
          spellCheck="false"
          placeholder={placeholder}
          value={query}
          onFocus={() => setOpen(true)}
          onChange={event => {
            setQuery(event.target.value);
            setActive(0);
            setOpen(true);
          }}
          onKeyDown={onKeyDown}
        />
        {query && (
          <button type="button" className="coin-search-clear" aria-label={`Clear ${label}`} onClick={clear}>
            <X size={13} />
          </button>
        )}
      </div>
      {showResults && (
        <div className="coin-search-results" id={`${id}-results`} role="listbox" aria-label="Matching coins">
          {results.length > 0 ? (
            <>
              <small className="coin-search-count">
                {allMatches.length > results.length
                  ? `${results.length} of ${allMatches.length} matching contracts`
                  : `${allMatches.length} matching contract${allMatches.length === 1 ? '' : 's'}`}
              </small>
              {results.map((symbol, index) => (
                <button
                  key={symbol}
                  id={`${id}-option-${index}`}
                  type="button"
                  role="option"
                  aria-selected={index === active}
                  className="coin-search-option"
                  onMouseDown={event => event.preventDefault()}
                  onMouseEnter={() => setActive(index)}
                  onClick={() => choose(symbol)}
                >
                  <span>{formatLabel(symbol)}</span>
                  <small>{symbol}</small>
                </button>
              ))}
            </>
          ) : (
            <p className="coin-search-empty" role="status">
              No discovered contract matches “{query.trim()}”.
            </p>
          )}
        </div>
      )}
    </div>
  );
}
