import { describe, it, expect } from 'vitest';
import { eventStatus, formatCountdown, requirementsSummary, secondsUntil } from './economicCalendar.js';

const T = 1_796_909_400_000;

describe('economic calendar countdown', () => {
  it('matches backend status windows', () => {
    expect(eventStatus(T, T - 31 * 60_000)).toBe('UPCOMING');
    expect(eventStatus(T, T - 30 * 60_000)).toBe('BLACKOUT');
    expect(eventStatus(T, T + 15 * 60_000)).toBe('BLACKOUT');
    expect(eventStatus(T, T + 15 * 60_000 + 1000)).toBe('RELEASED');
  });

  it('formats countdown before and after release', () => {
    expect(secondsUntil(T, T - 90_000)).toBe(90);
    expect(formatCountdown(3725)).toBe('01:02:05');
    expect(formatCountdown(90061)).toBe('1d 01:01:01');
    expect(formatCountdown(-65)).toBe('+00:01:05');
    expect(formatCountdown(NaN)).toBe('—');
  });

  it('summarizes the 5-item checklist', () => {
    expect(requirementsSummary([{ passed: true }, { passed: false }, { passed: true }, { passed: true }, { passed: true }])).toBe('4/5');
    expect(requirementsSummary(undefined)).toBe('0/5');
  });
});
