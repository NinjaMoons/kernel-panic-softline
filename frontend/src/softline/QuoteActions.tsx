import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import type { FormEvent } from 'react';
import { api, ApiError, errorText } from '../api';
import './softline.css';

const prefix = '/api/softline/quote';

type OfferRef = { offer_id: string; name: string; price?: string | number | null };
type CartLine = OfferRef & { quantity: number };
type QuoteLine = {
  offer_id: string;
  name: string;
  url: string | null;
  version: string | null;
  period: string | null;
  quantity: number;
  unit: string | null;
  amount: string | null;
  currency: string | null;
};
type QuoteSelection = {
  items: { offer_id: string; quantity: number }[];
  requirements?: string;
  history: string[];
};
type QuoteSnapshot = {
  lines: QuoteLine[];
  known_subtotals: Record<string, string>;
  status: 'needs_manager' | 'draft_ready';
  manager_question: { offer_id: string; fields: string[] }[];
  catalog_revision: string;
};
type Confirmation = QuoteSelection & { confirmation: string; request_id: string; confirmed: true };
type Pending = {
  contextKey: string;
  preview: QuoteSnapshot;
  payload: Confirmation;
};
type RequestRecord = QuoteSnapshot & {
  id: string;
  document_url: string;
  requirements?: string;
  history: string[];
};
type Access = { manager_authenticated: boolean };

function QuoteDetails({ snapshot }: { snapshot: QuoteSnapshot }) {
  const sums = Object.entries(snapshot.known_subtotals);
  return <>
    <ul>{snapshot.lines.map(line => <li key={line.offer_id}>
      {line.url ? <a href={line.url} target="_blank" rel="noreferrer">{line.name}</a> : line.name}
      {line.version && ` · ${line.version}`}
      {' · '}{line.quantity}{line.unit && ` ${line.unit}`}{line.period && ` · ${line.period}`}
      {' · '}{line.amount ? `${line.amount} ${line.currency}` : 'Сумма требует уточнения'}
    </li>)}</ul>
    <p>Известная часть — {sums.length
      ? sums.map(([currency, amount]) => `${amount} ${currency}`).join(' · ')
      : 'сумм пока нет'}.</p>
    <p>Итог, НДС, оплата и сроки требуют проверки.</p>
    {snapshot.manager_question.length > 0 && <ul aria-label="Что уточнить">
      {snapshot.manager_question.map(item => <li key={item.offer_id}>
        {snapshot.lines.find(line => line.offer_id === item.offer_id)?.name ?? item.offer_id} — {item.fields.join(', ')}
      </li>)}
    </ul>}
    <details><summary>Ревизия каталога</summary><p>{snapshot.catalog_revision}</p></details>
  </>;
}

const QUANTITY_HINT = 'Укажите целое количество от 1 до 10 000.';

function quoteContextKey(selected: string | undefined, history: string[]) {
  return JSON.stringify([selected ?? null, history.slice(-8)]);
}

function committedQuantity(text: string) {
  if (!/^(?:[1-9]\d{0,3}|10000)$/.test(text)) return null;
  return Number(text);
}

function quantityFieldId(offerId: string) {
  return `quote-qty-${offerId.replace(/[^A-Za-z0-9_-]/g, '-')}`;
}

export function QuoteActions({ offer, history = [], enabled = true }: {
  offer?: OfferRef | null;
  history?: string[];
  enabled?: boolean;
}) {
  const selected = offer?.offer_id;
  const contextKey = quoteContextKey(selected, history);
  const requestSerial = useRef(0);
  const activePreview = useRef(0);
  const confirming = useRef(false);
  const [available, setAvailable] = useState(false);
  const [cart, setCart] = useState<CartLine[]>([]);
  const [prepared, setPending] = useState<Pending>();
  const [record, setRecord] = useState<RequestRecord>();
  const [previewing, setPreviewing] = useState(false);
  const [error, setError] = useState('');
  const [attempt, setAttempt] = useState<{ payload: Confirmation; error?: string }>();
  const [quantityDrafts, setQuantityDrafts] = useState<Record<string, string>>({});
  const busy = previewing || !!attempt;
  const pending = prepared?.contextKey === contextKey ? prepared : undefined;

  function quantityText(item: CartLine) {
    return Object.hasOwn(quantityDrafts, item.offer_id) ? quantityDrafts[item.offer_id] : String(item.quantity);
  }

  function quantityInvalid(item: CartLine) {
    return committedQuantity(quantityText(item)) === null;
  }

  const quantityBlocked = cart.some(quantityInvalid);

  useLayoutEffect(() => {
    activePreview.current = 0;
    setPending(undefined);
    setError('');
    setPreviewing(false);
  }, [contextKey]);

  useEffect(() => {
    if (!enabled) return;
    let alive = true;
    api<Access>(prefix + '/access').then(
      () => { if (alive) setAvailable(true); },
      () => { if (alive) setAvailable(false); },
    );
    return () => { alive = false; };
  }, [enabled]);

  function updateCart(next: CartLine[]) {
    setCart(next);
    setPending(undefined);
    setRecord(undefined);
    setError('');
  }

  function editQuantity(offerId: string, text: string) {
    const quantity = committedQuantity(text);
    setQuantityDrafts(current => ({ ...current, [offerId]: text }));
    if (quantity === null) {
      setPending(undefined);
      return;
    }
    if (cart.some(entry => entry.offer_id === offerId && entry.quantity !== quantity)) {
      updateCart(cart.map(entry => entry.offer_id === offerId ? { ...entry, quantity } : entry));
    }
  }

  function forgetQuantity(offerId: string) {
    setQuantityDrafts(current => {
      if (!Object.hasOwn(current, offerId)) return current;
      const next = { ...current };
      delete next[offerId];
      return next;
    });
  }

  async function prepare() {
    if (activePreview.current || confirming.current || attempt || quantityBlocked) return;
    const visibleItems = offer && !cart.some(item => item.offer_id === offer.offer_id)
      ? [...cart, { ...offer, quantity: 1 }]
      : cart;
    if (!visibleItems.length) return;
    const ready = visibleItems.map(item => {
      const quantity = committedQuantity(quantityText(item));
      return quantity === null ? null : { ...item, quantity };
    });
    if (ready.some(item => item === null)) return;
    const items = ready.filter((item): item is CartLine => item !== null);
    const serial = ++requestSerial.current;
    activePreview.current = serial;
    updateCart(items);
    const selection = {
      items: items.map(({ offer_id, quantity }) => ({ offer_id, quantity })),
      requirements: history.at(-1)?.slice(0, 1000),
      history: history.slice(-8).map(line => line.slice(0, 500)),
    };
    setPreviewing(true);
    try {
      const preview = await api<QuoteSnapshot & { confirmation: string }>(prefix + '/preview', selection);
      if (activePreview.current !== serial) return;
      setPending({
        contextKey,
        preview,
        payload: { ...selection, confirmed: true, confirmation: preview.confirmation, request_id: crypto.randomUUID() },
      });
    } catch (problem) {
      if (activePreview.current === serial) setError(errorText(problem));
    } finally {
      if (activePreview.current === serial) {
        activePreview.current = 0;
        setPreviewing(false);
      }
    }
  }

  async function confirm(payload: Confirmation) {
    if (confirming.current || activePreview.current || quantityBlocked) return;
    confirming.current = true;
    setPending(undefined);
    setAttempt({ payload });
    setError('');
    try {
      setRecord(await api<RequestRecord>(prefix + '/confirm', payload));
      setAttempt(undefined);
    } catch (problem) {
      if (problem instanceof ApiError && problem.status === 409) {
        setAttempt(undefined);
        setError(errorText(problem));
      } else {
        // The server may have committed before the response was lost.
        setAttempt({ payload, error: errorText(problem) });
      }
    } finally {
      confirming.current = false;
    }
  }

  if (!enabled || !available || (!offer && !attempt && !record && !error)) return null;
  const selectedInCart = cart.some(item => item.offer_id === selected);
  const simpleMissingPrice = offer && !cart.length && !(Number(offer.price) > 0);
  return <section aria-label="Черновик и уточнение цены" className="sl-selection">
    {cart.length > 0 && <details>
      <summary>Позиции черновика ({cart.length})</summary>
      <ul>{cart.map(item => {
        const text = quantityText(item);
        const invalid = quantityInvalid(item);
        const hintId = quantityFieldId(item.offer_id);
        return <li key={item.offer_id}>
          <label>{item.name} · Количество <input type="number" min={1} max={10000} step={1}
            inputMode="numeric" value={text} disabled={busy} aria-invalid={invalid || undefined}
            aria-describedby={invalid ? hintId : undefined}
            onChange={event => editQuantity(item.offer_id, event.currentTarget.value)} /></label>
          {invalid && <p id={hintId} className="muted" role="alert">{QUANTITY_HINT}</p>}
          <button type="button" className="secondary" disabled={busy}
            onClick={() => { forgetQuantity(item.offer_id); updateCart(cart.filter(entry => entry.offer_id !== item.offer_id)); }}>Убрать</button>
        </li>;
      })}</ul>
    </details>}
    <div className="sl-offer-actions">
      {offer && cart.length < 12 && !selectedInCart && <button type="button" className="secondary"
        disabled={busy} onClick={() => updateCart([...cart, { ...offer, quantity: 1 }])}>Добавить к подбору</button>}
      {!pending && !attempt && !record && <button type="button" disabled={busy || quantityBlocked || (cart.length >= 12 && !!offer && !selectedInCart)}
        onClick={() => void prepare()}>{simpleMissingPrice ? 'Уточнить цену' : 'Предпросмотр КП'}</button>}
    </div>
    {pending && <>
      <h3>Проверьте выбранные позиции</h3>
      <QuoteDetails snapshot={pending.preview} />
      <button type="button" disabled={busy || quantityBlocked} onClick={() => void confirm(pending.payload)}>
        {pending.preview.status === 'needs_manager' ? 'Подтвердить заявку менеджеру' : 'Подтвердить черновик'}
      </button>
    </>}
    {attempt && (attempt.error ? <>
      <p role="alert">{attempt.error}</p>
      <button type="button" onClick={() => void confirm(attempt.payload)}>Повторить отправку</button>
    </> : <p role="status">Отправляем подтверждение…</p>)}
    {record && <>
      <p role="status">{record.status === 'needs_manager'
        ? 'Заявка добавлена в локальную очередь. Продолжайте консультацию.'
        : 'Черновик КП сохранён.'}</p>
      <a href={record.document_url} download>Скачать черновик КП</a>
    </>}
    {error && <p role="alert">{error}</p>}
  </section>;
}

export function QuoteManager() {
  const [authenticated, setAuthenticated] = useState(false);
  const [password, setPassword] = useState('');
  const [queue, setQueue] = useState<RequestRecord[]>([]);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [journalEnabled, setJournalEnabled] = useState(false);
  const [knowledgeEnabled, setKnowledgeEnabled] = useState(false);
  const [draftEvent, setDraftEvent] = useState<string>();
  const selectedEvent = useRef<{ id: string }>();
  const journalRefreshSerial = useRef(0);
  const [journal, setJournal] = useState<Array<{
    event_id: string; created_at: string; question: string; answer: string | null; outcome: string;
    sources: Array<{ offer_id: string | null; revision: string | null }>;
  }> | null>(null);

  async function refresh() {
    try {
      setQueue(await api<RequestRecord[]>(prefix + '/manager/queue'));
      setAuthenticated(true);
      const health = await api<{ features?: { journal?: boolean; knowledge?: boolean } }>('/api/health');
      setJournalEnabled(health.features?.journal === true);
      setKnowledgeEnabled(health.features?.knowledge === true);
    } catch (problem) {
      if (problem instanceof ApiError && problem.status === 401) setAuthenticated(false);
      else setError(errorText(problem));
    }
  }

  useEffect(() => { void refresh(); }, []);

  function selectDraftEvent(eventId: string) {
    selectedEvent.current = { id: eventId };
    setDraftEvent(eventId);
  }

  async function refreshJournal() {
    setError('');
    const serial = ++journalRefreshSerial.current;
    try {
      const recent = await api<NonNullable<typeof journal>>('/api/softline/journal/manager/recent');
      if (serial !== journalRefreshSerial.current) return;
      setJournal(recent);
      const selected = selectedEvent.current;
      if (!selected || recent.some(event => event.event_id === selected.id)) return;
      try {
        await api(`/api/softline/knowledge/manager/context/${encodeURIComponent(selected.id)}`);
      } catch (problem) {
        if (serial !== journalRefreshSerial.current || selectedEvent.current !== selected) return;
        if (problem instanceof ApiError && problem.status === 404) {
          selectedEvent.current = undefined;
          setDraftEvent(current => current === selected.id ? undefined : current);
        }
      }
    } catch (problem) {
      if (serial !== journalRefreshSerial.current) return;
      setJournal(null);
      setError(errorText(problem));
    }
  }

  async function login(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError('');
    setBusy(true);
    try {
      await api<Access>(prefix + '/manager/login', { password });
      await refresh();
    } catch (problem) {
      setError(errorText(problem));
    } finally {
      setPassword('');
      setBusy(false);
    }
  }

  return <main className="sl-page">
    <header className="sl-heading"><div>
      <h1>Уточнения для менеджера</h1>
      <p>Заявки из локальной консультации по каталогу</p>
    </div></header>
    <section aria-label="Очередь уточнений" className="panel pad">
      {error && <p role="alert">{error}</p>}
      {authenticated ? <>
        <button type="button" className="secondary" onClick={() => void refresh()}>Обновить очередь</button>
        {queue.length === 0 && <p>Заявок пока нет.</p>}
        {queue.map(item => <details key={item.id} data-quote-request-id={item.id}>
          <summary>{item.lines[0]?.name} · требуется уточнение</summary>
          <QuoteDetails snapshot={item} />
          {item.requirements && <p>Запрос клиента — {item.requirements}</p>}
          {!!item.history.length && <ul aria-label="История запроса">{item.history.map((entry, i) =>
            <li key={i}>{entry}</li>)}</ul>}
        </details>)}
      </> : <form onSubmit={login}>
        <label>Пароль менеджера <input autoComplete="current-password" type="password"
          required value={password} onChange={event => setPassword(event.target.value)} /></label>
        <button type="submit" disabled={busy}>Войти</button>
      </form>}
    </section>
    {authenticated && journalEnabled && <section aria-label="Журнал консультаций" className="panel pad">
      <h2>Журнал консультаций</h2>
      <button type="button" className="secondary" onClick={() => void refreshJournal()}>Загрузить записи</button>
      {journal?.length === 0 && <p>Записей пока нет.</p>}
      {journal?.map(event => <details key={event.event_id}>
        <summary>{event.question}</summary>
        <p>{event.answer || 'Ответ не был сформирован.'}</p>
        <p>{new Date(event.created_at).toLocaleString('ru-RU')} · {event.outcome}</p>
        {event.sources.map((source, i) =>
          <p key={i}>Источник {source.offer_id || 'справка'} · {source.revision || 'версия не указана'}</p>)}
        {knowledgeEnabled && event.outcome === 'manager_request' && <button type="button"
          onClick={() => selectDraftEvent(event.event_id)}>Подготовить ответ для справки</button>}
      </details>)}
    </section>}
    {authenticated && knowledgeEnabled && <KnowledgeReview eventId={draftEvent} />}
  </main>;
}
import { KnowledgeReview } from './KnowledgeReview';
