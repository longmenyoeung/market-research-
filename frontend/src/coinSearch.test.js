import { describe, it, expect } from 'vitest';
import { defaultCoinLabel, matchesCoin } from './components/CoinSearch.jsx';

describe('CoinSearch matching and labels', () => {
  it('formats arbitrary discovered USDT-M contracts', () => {
    expect(defaultCoinLabel('SOLUSDT')).toBe('SOL (SOLUSDT)');
    expect(defaultCoinLabel('TESTUSDT')).toBe('TEST (TESTUSDT)');
  });

  it('matches symbols and labels case-insensitively', () => {
    expect(matchesCoin('BTCUSDT', 'btc')).toBe(true);
    expect(matchesCoin('BTCUSDT', 'bitcoin', () => 'Bitcoin (BTCUSDT)')).toBe(true);
    expect(matchesCoin('ETHUSDT', 'sol')).toBe(false);
    expect(matchesCoin('ETHUSDT', '   ')).toBe(true);
    expect(matchesCoin('EDENUSDT', 'eden')).toBe(true);
    expect(defaultCoinLabel('EDENUSDT')).toBe('EDEN (EDENUSDT)');
  });
});
