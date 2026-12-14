import { describe, it, expect } from 'vitest';
import { FALLBACK_COINS, formatCoinLabel } from './components/NewsScanner.jsx';

describe('Dynamic universe fallback list and labels', () => {
  it('provides a static fallback universe with more than the original three contracts', () => {
    const symbols = FALLBACK_COINS.map(c => c.symbol);
    expect(symbols).toEqual(expect.arrayContaining(['BTCUSDT', 'ETHUSDT', 'XAUTUSDT', 'SOLUSDT', 'BNBUSDT']));
    expect(symbols.length).toBeGreaterThan(3);
  });

  it('formats known and any discovered contract labels', () => {
    expect(formatCoinLabel('XAUTUSDT')).toContain('មាស');
    expect(formatCoinLabel('BTCUSDT')).toContain('Bitcoin');
    expect(formatCoinLabel('ETHUSDT')).toContain('Ethereum');
    expect(formatCoinLabel('SOLUSDT')).toBe('SOL (SOLUSDT)');
    expect(formatCoinLabel('TESTUSDT')).toBe('TEST (TESTUSDT)');
  });
});

