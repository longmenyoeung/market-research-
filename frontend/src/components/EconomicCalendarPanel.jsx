import React, { useEffect, useState } from 'react';
import { CalendarClock, CheckCircle2, XCircle } from 'lucide-react';
import { api, post, localTime } from '../api.js';
import { Badge, ErrorBox } from './Common.jsx';
import { eventStatus, formatCountdown, requirementsSummary, secondsUntil, statusTone } from '../economicCalendar.js';

function useNow(intervalMs = 1000) {
  const [now, setNow] = useState(Date.now());
  useEffect(() => {
    const id = setInterval(() => setNow(Date.now()), intervalMs);
    return () => clearInterval(id);
  }, [intervalMs]);
  return now;
}

function VerdictLine({ verdict }) {
  if (!verdict) return null;
  const tone = verdict.verdict === 'BUY' ? 'positive' : verdict.verdict === 'SELL' ? 'negative' : '';
  return (
    <p className="calendar-verdict" data-testid="gold-verdict">
      <Badge tone={tone}>Gold {verdict.verdict}</Badge> <small>({verdict.basis}, confidence {verdict.confidence})</small>
      <br />
      <span>{verdict.reason}</span>
    </p>
  );
}

export function EntryChecklist({ checklist, direction }) {
  if (!Array.isArray(checklist) || !checklist.length) return null;
  return (
    <div className="entry-checklist" data-testid="entry-checklist">
      <small>
        5 requirements for {direction || 'entry'}: <strong>{requirementsSummary(checklist)}</strong> passed
      </small>
      <ul>
        {checklist.map(item => (
          <li key={item.name} className={item.passed ? 'pass' : 'fail'}>
            {item.passed ? <CheckCircle2 size={14} aria-label="passed" /> : <XCircle size={14} aria-label="failed" />}
            <strong>{item.name}</strong>
            <span>{item.detail}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

export function strengthTone(label) {
  return label === 'STRONG' ? 'positive' : label === 'OPPOSING' ? 'negative' : '';
}

export function BinanceStrength({ strength }) {
  if (!strength) return null;
  const score = strength.side === 'SELL' ? strength.sell_score : strength.buy_score;
  return (
    <div className="binance-strength" data-testid="binance-strength">
      <small>
        Binance strength for {strength.side || 'entry'}:{' '}
        <strong className={`strength-score ${strengthTone(strength.label)}`}>{score ?? '—'}</strong>/100{' '}
        <Badge tone={strengthTone(strength.label)}>{strength.label}</Badge>
      </small>
      <ul>
        {(strength.inputs || []).map(input => (
          <li key={input.name} className={input.available ? '' : 'unavailable'}>
            <strong>{input.name.replace('_', ' ')}</strong>
            <span>{input.reason}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

export default function EconomicCalendarPanel({ onChanged }) {
  const [calendar, setCalendar] = useState(null);
  const [error, setError] = useState('');
  const [actualText, setActualText] = useState('');
  const [submitted, setSubmitted] = useState(null);
  const [busy, setBusy] = useState(false);
  const now = useNow();

  async function load() {
    try {
      setCalendar(await api('/api/v1/news/calendar'));
      setError('');
    } catch (err) {
      setError(err.message);
    }
  }

  useEffect(() => {
    load();
    const id = setInterval(load, 5 * 60_000);
    return () => clearInterval(id);
  }, []);

  const next = calendar?.next_event;
  const released = calendar?.latest_released;
  // Show the next event; once it is RELEASED by the live clock, keep it as the focus for entering the actual.
  const focus = next || released;
  const liveStatus = focus ? eventStatus(focus.timestamp_ms, now) : null;
  const liveSeconds = focus ? secondsUntil(focus.timestamp_ms, now) : NaN;
  // The actual-value input targets the focused event once released, otherwise the latest released event.
  const target = focus && liveSeconds <= 0 ? focus : released;
  const targetVerdict = submitted && submitted.id === target?.id ? submitted.gold_verdict : target?.gold_verdict;

  useEffect(() => {
    // Reload once the countdown crosses release so the backend computes the reaction verdict.
    if (focus && liveSeconds === 0) load();
  }, [focus?.id, liveSeconds]);

  async function submitActual(event) {
    event.preventDefault();
    if (!target || !actualText.trim()) return;
    setBusy(true);
    try {
      const result = await post(`/api/v1/news/calendar/${target.id}/actual`, { actual: actualText.trim() });
      setSubmitted(result);
      await load();
      onChanged?.();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="panel calendar-panel" data-testid="economic-calendar">
      <div className="section-heading">
        <div>
          <span className="eyebrow">HIGH-IMPACT USD NEWS · MAINLY FOR GOLD</span>
          <h3><CalendarClock size={16} /> Next news countdown</h3>
        </div>
        <Badge>{calendar?.stale ? 'Saved calendar (stale)' : calendar ? 'Live calendar' : 'Loading'}</Badge>
      </div>
      <ErrorBox error={error} />
      {calendar?.warning && <p className="muted">{calendar.warning}</p>}
      {focus ? (
        <div className="calendar-focus">
          <div>
            <strong>{focus.title}</strong>
            <small>{localTime(focus.date)} · Forecast {focus.forecast || '—'} · Previous {focus.previous || '—'}</small>
          </div>
          <div className="countdown" data-testid="news-countdown">{formatCountdown(liveSeconds)}</div>
          <Badge tone={statusTone(liveStatus)}>{liveStatus}</Badge>
        </div>
      ) : (
        <p className="muted">No upcoming high-impact USD events this week.</p>
      )}
      {liveStatus === 'BLACKOUT' && (
        <p className="calendar-warning">News blackout: no new entries from 30 min before to 15 min after the release.</p>
      )}
      {target && (
        <div className="calendar-last">
          {target.id !== focus?.id && (
            <small>Last release: {target.title} ({localTime(target.date)}) · forecast {target.forecast || '—'} · actual {target.actual || 'not entered'}</small>
          )}
          <form className="inline calendar-actual" onSubmit={submitActual}>
            <label>
              Actual value for {target.title}
              <input
                aria-label="Actual released value"
                placeholder={target.forecast || 'e.g. 0.3% or 250K'}
                value={actualText}
                maxLength={32}
                onChange={e => setActualText(e.target.value)}
              />
            </label>
            <button type="submit" className="primary" disabled={busy || !actualText.trim()}>
              {busy ? 'Checking...' : 'Get gold BUY/SELL'}
            </button>
          </form>
          <VerdictLine verdict={targetVerdict} />
        </div>
      )}
      <p className="muted">Analysis only. Verdicts need fundamental surprise and price reaction to agree; you place any trade manually.</p>
    </section>
  );
}
