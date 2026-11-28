import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import type { FormEvent } from 'react';
import { api, ApiError, errorText } from '../api';
import { isSessionUuid } from './sessionJournal';
import { RepeatedCatalogGaps } from './RepeatedCatalogGaps';
import { ReplyTimer, useReplyTimer } from './ReplyTimer';
import {
  forgetReplyDraft, keptActiveSeconds, openReplyDrafts, rememberReplyDraft, replyDraft, replyEpoch, sealReplyDrafts,
} from './managerReplyDrafts';
import {
  currentReceiptEpoch, forgetStoredQuoteRequestId, readStoredQuoteRequestId, rememberVerifiedQuoteRequestId,
} from './quoteReceipt';
import { QuotePreviewComparison } from './QuotePreviewComparison';
import { CatalogSourceFacts, quoteConflictSources } from './CatalogSourceFacts';
import './softline.css';
import { catalogPrice, type CatalogPrice } from './catalogPrice';

const prefix = '/api/softline/quote';

type OfferRef = CatalogPrice & { offer_id: string; name: string };
type CartLine = OfferRef & { quantity: number };
type QuoteLine = {
  offer_id: string;
  name: string;
  url: string | null;
  version: string | null;
  period: string | null;
  quantity: number;
  unit: string | null;
  price?: string | null;
  amount: string | null;
  currency: string | null;
  unresolved?: string[];
  notices?: string[];
  fit_warnings?: unknown;
  discount_percent?: string | null;
};

/** Server money strings only — never compute or round an amount in the UI. */
function isPositiveDecimalString(value: unknown): value is string {
  return typeof value === 'string'
    && /^[0-9]{1,16}(?:\.[0-9]{1,2})?$/.test(value)
    && !/^0+(?:\.0+)?$/.test(value);
}

/** Read-only qty × unit-price when the server already confirmed every field. */
function lineAmountBacking(line: QuoteLine): string | null {
  if (!isPositiveDecimalString(line.price)
    || !isPositiveDecimalString(line.amount)
    || !Number.isSafeInteger(line.quantity)
    || line.quantity < 1 || line.quantity > 10000
    || typeof line.currency !== 'string'
    || !/^(?:RUB|USD|EUR|CNY)$/.test(line.currency)
    || line.unresolved?.length) {
    return null;
  }
  const unit = typeof line.unit === 'string' && line.unit.trim() ? ` (${line.unit.trim()})` : '';
  return `${line.quantity} × ${line.price} ${line.currency}${unit}`;
}
type QuoteSelection = {
  items: { offer_id: string; quantity: number }[];
  session_id?: string;
  requirements?: string;
  history: string[];
};
type QuoteSnapshot = {
  deal_version?: number;
  terms_under_review?: boolean;
  lines: QuoteLine[];
  known_subtotals: Record<string, string>;
  status: 'needs_manager' | 'draft_ready';
  manager_question: { offer_id: string; fields: string[] }[];
  catalog_revision: string;
  discount_percent?: string | null;
};
type Confirmation = QuoteSelection & { confirmation: string; request_id: string; confirmed: true };
type Pending = {
  contextKey: string;
  preview: QuoteSnapshot & { confirmation?: string };
  payload: Confirmation;
};
type HeldPreview = {
  requestId: string;
  epoch: number;
  contextKey: string;
  snapshot: QuoteSnapshot;
};

function snapshotForComparison(preview: QuoteSnapshot & { confirmation?: string }): QuoteSnapshot {
  const { confirmation: _bearer, ...snapshot } = preview;
  return snapshot;
}
type RequestRecord = Omit<QuoteSnapshot, 'status'> & {
  customer?: string;
  billing?: Bill;
  id: string;
  document_url: string;
  status: QuoteSnapshot['status'] | 'agent_closed' | 'invoice_accepted' | 'superseded';
  requirements?: string;
  history: string[];
};
type Access = { manager_authenticated: boolean };
type ReceiptPhase = 'idle' | 'loading' | 'retry' | 'missing';

function isOwnedReceipt(value: Partial<RequestRecord> | null | undefined, expectedId: string): value is RequestRecord {
  return !!value
    && value.id === expectedId
    && isSessionUuid(value.id)
    && value.document_url === `${prefix}/requests/${value.id}/document`
    && (value.status === 'needs_manager' || value.status === 'draft_ready' || value.status === 'agent_closed' || value.status === 'superseded' || value.status === 'invoice_accepted')
    && Array.isArray(value.lines)
    && Array.isArray(value.manager_question)
    && !!value.known_subtotals
    && typeof value.known_subtotals === 'object';
}

function serverLabel(value: string | null | undefined): string | null {
  return typeof value === 'string' && value.trim() ? value : null;
}

function lineNotices(line: QuoteLine): string[] {
  if (!Array.isArray(line.notices)) return [];
  return line.notices.filter((item): item is string => typeof item === 'string' && item.trim() !== '');
}

function QuoteDetails({ snapshot }: { snapshot: QuoteSnapshot | RequestRecord }) {
  const sums = Object.entries(snapshot.known_subtotals);
  const requestedDiscount = serverLabel(snapshot.discount_percent);
  const unpriced = snapshot.lines.some(line => !serverLabel(line.amount));
  return <>
    <ul>{snapshot.lines.map(line => {
      const backing = lineAmountBacking(line);
      const notices = lineNotices(line);
      const conflicts = quoteConflictSources(line.fit_warnings, line.offer_id, snapshot.catalog_revision);
      const appliedDiscount = serverLabel(line.discount_percent);
      const priced = Boolean(serverLabel(line.amount));
      const basis = backing
        ? (appliedDiscount && priced ? `цена каталога ${backing}` : backing)
        : `${line.quantity}${line.unit ? ` ${line.unit}` : ''}`;
      return <li key={line.offer_id}>
        {line.url ? <a href={line.url} target="_blank" rel="noreferrer">{line.name}</a> : line.name}
        {line.version && ` · ${line.version}`}
        {notices.map(notice => <span key={notice}>{` · ${notice}`}</span>)}
        {' · '}{basis}{line.period && ` · ${line.period}`}
        {appliedDiscount && priced && ` · скидка ${appliedDiscount}%`}
        {!appliedDiscount && !priced && requestedDiscount && ` · запрошена скидка ${requestedDiscount}%, не применена`}
        {' · '}{line.amount
          ? `${appliedDiscount && priced ? 'сумма ' : ''}${line.amount} ${line.currency ?? ''}`.trim()
          : 'Сумма требует уточнения'}
        {conflicts.length > 0 && <CatalogSourceFacts sources={conflicts} revisionLabel="Ревизия расчёта" />}
      </li>;
    })}</ul>
    {requestedDiscount && !unpriced && <p>Скидка {requestedDiscount}% учтена в суммах сервера. Цена каталога показана отдельно.</p>}
    {requestedDiscount && unpriced && <p>Запрошена скидка {requestedDiscount}%. На строках без суммы она не показана как применённая.</p>}
    <p>Известная часть — {sums.length
      ? sums.map(([currency, amount]) => `${amount} ${currency}`).join(' · ')
      : 'сумм пока нет'}.</p>
    <p>Итог, НДС, оплата и сроки требуют проверки. Срок поставки не обещан.</p>
    {snapshot.manager_question.length > 0 && <ul aria-label="Что уточнить">
      {snapshot.manager_question.map(item => <li key={item.offer_id}>
        {snapshot.lines.find(line => line.offer_id === item.offer_id)?.name ?? item.offer_id} — {item.fields.join(', ')}
      </li>)}
    </ul>}
    <details><summary>Ревизия каталога</summary><p>{snapshot.catalog_revision}</p></details>
  </>;
}

const QUANTITY_HINT = 'Укажите целое количество от 1 до 10 000.';

function committedQuantity(text: string) {
  if (!/^(?:[1-9]\d{0,3}|10000)$/.test(text)) return null;
  return Number(text);
}

function quantityFieldId(offerId: string) {
  return `quote-qty-${offerId.replace(/[^A-Za-z0-9_-]/g, '-')}`;
}

export function QuoteActions({ offer, calculation, history = [], sessionId, enabled = true, linkEpoch = 0, onReceipt }: {
  offer?: OfferRef | null;
  calculation?: { status?: string; lines?: { offer_id?: string; quantity?: number }[] };
  history?: string[];
  sessionId?: string;
  enabled?: boolean;
  linkEpoch?: number;
  onReceipt?: (id: string) => void;
}) {
  const selected = offer?.offer_id;
  const line = calculation?.status === 'draft_ready' && Array.isArray(calculation.lines)
    && calculation.lines.length === 1 ? calculation.lines[0] : undefined;
  const calculated = selected && line?.offer_id === selected && typeof line.quantity === 'number'
    && Number.isSafeInteger(line.quantity) && line.quantity >= 1 && line.quantity <= 10000 ? line.quantity : undefined;
  const [customer, setCustomer] = useState('');
  const contextKey = JSON.stringify([sessionId ?? null, selected ?? null, history.slice(-8), calculated ?? null, customer]);
  const requestSerial = useRef(0);
  const appliedCalculation = useRef<typeof calculation>();
  const activePreview = useRef(0);
  const confirming = useRef(false);
  const [available, setAvailable] = useState(false);
  const [cart, setCart] = useState<CartLine[]>([]);
  const [prepared, setPending] = useState<Pending>();
  const [heldPreview, setHeldPreview] = useState<HeldPreview>();
  const [signedPreview, setSignedPreview] = useState<QuoteSnapshot>();
  const contextNow = useRef(contextKey);
  contextNow.current = contextKey;
  const [record, setRecord] = useState<RequestRecord>();
  const [previewing, setPreviewing] = useState(false);
  const [error, setError] = useState('');
  const [attempt, setAttempt] = useState<{ payload: Confirmation; error?: string }>();
  const [quantityDrafts, setQuantityDrafts] = useState<Record<string, string>>({});
  const [receiptPhase, setReceiptPhase] = useState<ReceiptPhase>('idle');
  const [receiptReload, setReceiptReload] = useState(0);
  const busy = previewing || !!attempt || !available || receiptPhase === 'loading';
  const pending = prepared?.contextKey === contextKey ? prepared : undefined;

  function quantityText(item: CartLine) {
    return Object.hasOwn(quantityDrafts, item.offer_id) ? quantityDrafts[item.offer_id] : String(item.quantity);
  }

  function quantityInvalid(item: CartLine) {
    return committedQuantity(quantityText(item)) === null;
  }

  const quantityBlocked = cart.some(quantityInvalid);

  useLayoutEffect(() => {
    if (!selected || calculated === undefined || calculation === appliedCalculation.current) return;
    appliedCalculation.current = calculation;
    setCart(current => current.map(item => item.offer_id === selected ? { ...item, quantity: calculated } : item));
    forgetQuantity(selected);
  }, [selected, calculated, calculation]);

  useLayoutEffect(() => {
    activePreview.current = 0;
    setPending(undefined);
    setHeldPreview(undefined);
    setSignedPreview(undefined);
    setError('');
    setPreviewing(false);
  }, [contextKey]);

  useEffect(() => {
    setRecord(undefined);
    setAttempt(undefined);
    setPending(undefined);
    setHeldPreview(undefined);
    setSignedPreview(undefined);
    setError('');
    setPreviewing(false);
    activePreview.current = 0;
    confirming.current = false;
    setCart([]);
    setQuantityDrafts({});
    setCustomer('');
  }, [linkEpoch]);

  useEffect(() => {
    if (!enabled) return;
    const epoch = currentReceiptEpoch();
    const saved = readStoredQuoteRequestId();
    let alive = true;
    if (saved) setReceiptPhase('loading');
    void (async () => {
      let accessOk = false;
      try {
        await api<Access>(prefix + '/access');
        accessOk = true;
      } catch {
        accessOk = false;
      }
      if (!alive || epoch !== currentReceiptEpoch()) return;
      setAvailable(accessOk);
      if (!accessOk) {
        if (saved) setReceiptPhase('retry');
        return;
      }
      if (!saved) {
        setReceiptPhase('idle');
        return;
      }
      try {
        const loaded = await api<RequestRecord>(`${prefix}/requests/${encodeURIComponent(saved)}`);
        if (!alive || epoch !== currentReceiptEpoch()) return;
        if (readStoredQuoteRequestId() !== saved) {
          setReceiptPhase('idle');
          return;
        }
        if (!isOwnedReceipt(loaded, saved)) {
          setReceiptPhase('retry');
          return;
        }
        setRecord(loaded);
        setReceiptPhase('idle');
      } catch (problem) {
        if (!alive || epoch !== currentReceiptEpoch()) return;
        if (readStoredQuoteRequestId() !== saved) {
          setReceiptPhase('idle');
          return;
        }
        if (problem instanceof ApiError && problem.status === 404) {
          forgetStoredQuoteRequestId(saved);
          setRecord(undefined);
          setReceiptPhase('missing');
          return;
        }
        setReceiptPhase('retry');
      }
    })();
    return () => { alive = false; };
  }, [enabled, linkEpoch, receiptReload]);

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
    if (busy || activePreview.current || confirming.current || quantityBlocked) return;
    const visibleItems = offer && !cart.some(item => item.offer_id === offer.offer_id)
      ? [...cart, { ...offer, quantity: calculated ?? 1 }]
      : cart;
    if (!visibleItems.length) return;
    const ready = visibleItems.map(item => {
      const quantity = committedQuantity(quantityText(item));
      return quantity === null ? null : { ...item, quantity };
    });
    if (ready.some(item => item === null)) return;
    const items = ready.filter((item): item is CartLine => item !== null);
    const serial = ++requestSerial.current;
    const epoch = currentReceiptEpoch();
    activePreview.current = serial;
    updateCart(items);
    const selection = {
      items: items.map(({ offer_id, quantity }) => ({ offer_id, quantity })),
      ...(customer.trim() ? { customer: customer.trim() } : {}),
      ...(sessionId ? { session_id: sessionId } : {}),
      requirements: history.at(-1)?.slice(0, 1000),
      history: history.slice(-8).map(line => line.slice(0, 500)),
    };
    setPreviewing(true);
    try {
      const preview = await api<QuoteSnapshot & { confirmation: string }>(prefix + '/preview', selection);
      if (activePreview.current !== serial || epoch !== currentReceiptEpoch()) return;
      setPending({
        contextKey,
        preview,
        payload: { ...selection, confirmed: true, confirmation: preview.confirmation, request_id: crypto.randomUUID() },
      });
    } catch (problem) {
      if (activePreview.current === serial && epoch === currentReceiptEpoch()) setError(errorText(problem));
    } finally {
      if (activePreview.current === serial) {
        activePreview.current = 0;
        if (epoch === currentReceiptEpoch()) setPreviewing(false);
      }
    }
  }

  async function confirm(payload: Confirmation) {
    if (confirming.current || activePreview.current || quantityBlocked) return;
    const epoch = currentReceiptEpoch();
    const requestContext = contextKey;
    const captured = pending?.payload.request_id === payload.request_id
      ? snapshotForComparison(pending.preview) : undefined;
    const retained = heldPreview
      && heldPreview.requestId === payload.request_id
      && heldPreview.epoch === epoch
      && heldPreview.contextKey === requestContext
      ? heldPreview.snapshot : undefined;
    const snapshot = captured ?? retained;
    setHeldPreview(snapshot
      ? { requestId: payload.request_id, epoch, contextKey: requestContext, snapshot }
      : undefined);
    confirming.current = true;
    setPending(undefined);
    setAttempt({ payload });
    setError('');
    try {
      const saved = await api<RequestRecord>(prefix + '/confirm', payload);
      if (epoch !== currentReceiptEpoch()) return;
      setRecord(saved);
      setHeldPreview(undefined);
      setSignedPreview(undefined);
      setAttempt(undefined);
      if (isOwnedReceipt(saved, saved?.id ?? '')) {
        rememberVerifiedQuoteRequestId(saved.id, epoch);
        onReceipt?.(saved.id);
      }
    } catch (problem) {
      if (epoch !== currentReceiptEpoch()) return;
      if (problem instanceof ApiError && problem.status === 409) {
        const sameBuyer = contextNow.current === requestContext && epoch === currentReceiptEpoch();
        setHeldPreview(undefined);
        setAttempt(undefined);
        setError(errorText(problem));
        setSignedPreview(snapshot && sameBuyer ? snapshot : undefined);
      } else {
        // The server may have committed before the response was lost.
        setAttempt({ payload, error: errorText(problem) });
      }
    } finally {
      if (epoch === currentReceiptEpoch()) confirming.current = false;
    }
  }

  const receiptNotice = receiptPhase !== 'idle';
  const canPreview = Boolean(offer) || cart.length > 0;
  if (!enabled || (!available && !receiptNotice) || (!offer && !attempt && !record && !error && !receiptNotice)) return null;
  const selectedInCart = cart.some(item => item.offer_id === selected);
  const simpleMissingPrice = offer && !cart.length && !catalogPrice(offer);
  return <section aria-label="Черновик и уточнение цены" className="sl-selection">
    {canPreview && <label>Плательщик для КП <input type="text" value={customer} maxLength={160}
      placeholder="Название организации" disabled={busy} onChange={event => {
        setCustomer(event.currentTarget.value); setRecord(undefined);
      }} /></label>}
    {offer && calculated !== undefined && !selectedInCart && !pending && !record &&
      <p>Количество для предпросмотра — {calculated}.</p>}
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
        disabled={busy} onClick={() => updateCart([...cart, { ...offer, quantity: calculated ?? 1 }])}>Добавить к подбору</button>}
      {!pending && !attempt && !record && canPreview && <button type="button" disabled={busy || quantityBlocked || (cart.length >= 12 && !!offer && !selectedInCart)}
        onClick={() => void prepare()}>{simpleMissingPrice ? 'Уточнить цену' : 'Предпросмотр КП'}</button>}
    </div>
    {pending && <>
      <h3>Проверьте выбранные позиции</h3>
      {!!pending.preview.deal_version && pending.preview.deal_version > 1 && <p>После подтверждения версии {pending.preview.deal_version} документы предыдущей версии утратят силу.</p>}
      {signedPreview && <QuotePreviewComparison
        prior={signedPreview} current={snapshotForComparison(pending.preview)} />}
      <QuoteDetails snapshot={pending.preview} />
      <button type="button" disabled={busy || quantityBlocked} onClick={() => void confirm(pending.payload)}>
        {pending.preview.status === 'needs_manager' ? 'Подтвердить заявку менеджеру' : 'Подтвердить черновик'}
      </button>
    </>}
    {attempt && (attempt.error ? <>
      <p role="alert">{attempt.error}</p>
      <button type="button" onClick={() => void confirm(attempt.payload)}>Повторить отправку</button>
    </> : <p role="status">Отправляем подтверждение…</p>)}
    {receiptPhase === 'loading' && <p role="status">Загружаем сохранённую заявку…</p>}
    {receiptPhase === 'retry' && <>
      <p role="alert">Не удалось загрузить сохранённую заявку.</p>
      <button type="button" onClick={() => setReceiptReload(value => value + 1)}>Повторить загрузку</button>
    </>}
    {receiptPhase === 'missing' && <p role="status">Сохранённая заявка недоступна.</p>}
    {record && <>
      {record.deal_version && <p>Версия сделки {record.deal_version}</p>}
      {canPreview && !attempt && <button type="button" className="secondary" onClick={() => setRecord(undefined)}>Изменить сделку</button>}
      <p role="status">{record.status === 'invoice_accepted' ? 'Сумма и реквизиты подтверждены. Счёт готов к скачиванию.' : record.status === 'superseded' ? 'Эта версия устарела. Используйте последнюю подтверждённую версию сделки.' : record.status === 'needs_manager'
        ? 'Заявка добавлена в локальную очередь. Продолжайте консультацию.'
        : record.status === 'agent_closed'
          ? 'Менеджер закрыл заявку. Документ принадлежит этой сессии.'
          : 'Черновик КП сохранён.'}</p>
      <QuoteDetails snapshot={record} />
      {record.deal_version && record.status !== 'superseded' && <>
        <button className="secondary" type="button" onClick={() => setReceiptReload(value => value + 1)}>Проверить решение менеджера</button>
        {record.billing && <BillingSummary bill={record.billing} />}
        {record.billing && !record.billing.accepted && <button type="button" onClick={async () => {
          const epoch = currentReceiptEpoch();
          try {
            const updated = await api<RequestRecord>(prefix + '/requests/' + record.id + '/accept-invoice',
              {proposal_id: record.billing!.proposal_id, confirmed: true});
            if (currentReceiptEpoch() === epoch && contextNow.current === contextKey) setRecord(updated);
          } catch (problem) { if (currentReceiptEpoch() === epoch) setError(errorText(problem)); }
        }}>Подтвердить сумму и реквизиты</button>}
      </>}
      {record.status !== 'superseded' && <a href={record.document_url} download>Скачать черновик КП</a>}
      {record.status !== 'superseded' && (record.billing ? record.billing.accepted : !record.terms_under_review && (record.status === 'draft_ready' || record.status === 'agent_closed')) &&
        <a href={record.document_url.replace(/\/document$/, '/invoice')} download>Скачать счёт</a>}
    </>}
    {error && <p role="alert">{error}</p>}
  </section>;
}

type ManagerCard = {
  revision: number;
  goal: string | null;
  unresolved: string | null;
  verified: Array<{ url: string | null; revision: string | null }>;
  document_status: 'current' | 'recheck' | 'none';
  next_step: string;
  zero_touch: boolean;
  human_actions: number;
  timed_actions: number;
  observed_active_seconds: number | null;
};

type ReplyCardProps = { eventId: string; onReplied: () => void; showGoal?: boolean };

function ClientReply(props: ReplyCardProps) {
  return <ReplyForm key={props.eventId} {...props} />;
}

function ReplyForm({ eventId, onReplied, showGoal }: ReplyCardProps) {
  const restored = useRef(replyDraft(eventId));
  const [card, setCard] = useState<ManagerCard | null>(null);
  const [text, setText] = useState(restored.current?.text ?? '');
  const [checkedRevision, setCheckedRevision] = useState<number | null>(restored.current?.revision ?? null);
  const [notice, setNotice] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const pending = useRef<{ request_id: string; revision: number; action: 'reply'; text: string; active_seconds: number | null }>();
  const timer = useReplyTimer();
  const textRef = useRef(text);
  const checkedRef = useRef(checkedRevision);
  const carried = useRef(restored.current?.activeSeconds ?? null);
  const released = useRef(false);
  const measured = useRef(false);
  const epochRef = useRef(replyEpoch());
  textRef.current = text;
  checkedRef.current = checkedRevision;
  const stale = Boolean(card && text.trim() && checkedRevision !== null && checkedRevision !== card.revision);

  useEffect(() => {
    if (timer.seconds !== null) measured.current = true;
    else if (measured.current && !timer.running) {
      carried.current = null;
      measured.current = false;
    }
  }, [timer.seconds, timer.running]);

  const pauseTimer = timer.pause;
  useEffect(() => () => {
    if (released.current) return;
    const activeSeconds = keptActiveSeconds(carried.current, pauseTimer());
    rememberReplyDraft(eventId, { text: textRef.current, revision: checkedRef.current, activeSeconds }, epochRef.current);
  }, [eventId, pauseTimer]);

  useEffect(() => {
    let alive = true;
    setCard(null);
    setNotice('');
    setError('');
    void api<ManagerCard>(`/api/softline/journal/manager/cases/${eventId}`).then(result => {
      if (alive) setCard(result);
    }).catch(problem => {
      if (alive) setError(errorText(problem));
    });
    return () => { alive = false; };
  }, [eventId]);

  function keep(value: string, revision: number | null) {
    rememberReplyDraft(eventId, {
      text: value, revision, activeSeconds: keptActiveSeconds(carried.current, timer.seconds),
    }, epochRef.current);
  }

  function discard() {
    if (busy) return;
    released.current = true;
    forgetReplyDraft(eventId);
    pending.current = undefined;
    carried.current = null;
    timer.clear();
    setText('');
    setCheckedRevision(null);
    setNotice('');
  }

  async function send(event: FormEvent) {
    event.preventDefault();
    if (!card || busy || !text.trim() || stale || card.zero_touch) return;
    const activeSeconds = keptActiveSeconds(carried.current, timer.pause());
    if (!pending.current || pending.current.text !== text.trim() || pending.current.revision !== card.revision) {
      pending.current = { request_id: crypto.randomUUID(), revision: card.revision,
        action: 'reply', text: text.trim(), active_seconds: activeSeconds };
    }
    const seen = epochRef.current;
    setBusy(true);
    setError('');
    try {
      const saved = await api<{ answer: string; replayed: boolean; zero_touch: boolean }>(
        `/api/softline/journal/manager/cases/${eventId}/operator`,
        pending.current,
      );
      if (seen !== replyEpoch()) return;
      released.current = true;
      pending.current = undefined;
      carried.current = null;
      forgetReplyDraft(eventId);
      timer.clear();
      setText('');
      setCheckedRevision(null);
      setNotice(saved.replayed
        ? 'Этот ответ уже записан в сессию клиента.'
        : 'Ответ записан в сессию клиента. Общая справка при этом не публикуется.');
      onReplied();
      try {
        const refreshed = await api<ManagerCard>(`/api/softline/journal/manager/cases/${eventId}`);
        if (seen !== replyEpoch()) return;
        setCard(refreshed);
      } catch (problem) {
        if (seen !== replyEpoch()) return;
        setError(errorText(problem));
      }
    } catch (problem) {
      if (seen !== replyEpoch()) return;
      setError(errorText(problem));
      keep(text, checkedRevision);
    } finally {
      if (seen === replyEpoch()) setBusy(false);
    }
  }

  if (!card && !error) return <p role="status">Открываем карточку обращения…</p>;
  return <form onSubmit={send} onBlur={event => {
    if (!event.currentTarget.contains(event.relatedTarget)) timer.pause();
  }}>
    {error && <p role="alert">{error}</p>}
    {card && <>
      {showGoal && card.goal && <p>Запрос клиента — {card.goal}</p>}
      <p>{card.next_step}</p>
      <p>Нерешённый вопрос — {card.unresolved}</p>
      {card.document_status === 'recheck' && <p role="alert">Документ изменился. Прежний вывод нельзя повторить без новой проверки.</p>}
      {stale && <p role="alert">Ревизия обращения изменилась. Проверьте текст перед отправкой.</p>}
      {card.verified.map((source, index) => <p key={index}>Проверенный источник — {source.url} · {source.revision}</p>)}
      <p>Участие человека учитывается отдельно. Это не автоматическое закрытие.</p>
      {card.timed_actions > 0 && <p>Учтено {card.observed_active_seconds} с для {card.timed_actions} из {card.human_actions} ответов.</p>}
      {!card.zero_touch && <ReplyTimer timer={timer} disabled={busy || !!pending.current} />}
    </>}
    <label>Ответ этому клиенту <textarea value={text} maxLength={1200} disabled={busy}
      onChange={event => {
        const value = event.currentTarget.value;
        if (pending.current && pending.current.text !== value.trim()) pending.current = undefined;
        const revision = card?.revision ?? checkedRevision;
        if (card) setCheckedRevision(card.revision);
        setText(value);
        keep(value, revision);
      }} /></label>
    {stale && <button type="button" disabled={busy} onClick={() => {
      if (!card) return;
      setCheckedRevision(card.revision);
      keep(text, card.revision);
    }}>Текст проверен</button>}
    <button type="submit" disabled={busy || !card || !text.trim() || card.zero_touch || stale}>Записать в сессию клиента</button>
    <button type="button" className="secondary" disabled={busy || !text.trim()} onClick={discard}>Убрать черновик</button>
    {notice && <p role="status">{notice}</p>}
  </form>;
}

function JournalDetails({ title, children }: {
  title: string; children: (opened: boolean) => React.ReactNode;
}) {
  const [opened, setOpened] = useState(false);
  return <details onToggle={event => { if (event.currentTarget.open) setOpened(true); }}>
    <summary>{title}</summary>
    {children(opened)}
  </details>;
}

export function QuoteManager() {
  const [authenticated, setAuthenticated] = useState(false);
  const [password, setPassword] = useState('');
  const [queue, setQueue] = useState<RequestRecord[]>([]);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [journalEnabled, setJournalEnabled] = useState(false);
  const [inboxEnabled, setInboxEnabled] = useState(false);
  const [gapsVersion, setGapsVersion] = useState(0);
  const [knowledgeEnabled, setKnowledgeEnabled] = useState(false);
  const [reviewQueueEnabled, setReviewQueueEnabled] = useState(false);
  const [draftEvent, setDraftEvent] = useState<string>();
  const selectedEvent = useRef<{ id: string }>();
  const journalRefreshSerial = useRef(0);
  const [journal, setJournal] = useState<Array<{
    event_id: string; created_at: string; question: string; answer: string | null; outcome: string;
    sources: Array<{ offer_id: string | null; revision: string | null }>;
  }> | null>(null);

  const queueSerial = useRef(0);
  async function refresh() {
    const serial = ++queueSerial.current;
    try {
      const items = await api<RequestRecord[]>(prefix + '/manager/queue');
      if (serial !== queueSerial.current) return;
      setQueue(items);
      setAuthenticated(true);
      const health = await api<{ features?: {
        journal?: boolean; knowledge?: boolean; manager_inbox?: boolean; review_source_queue?: boolean
      } }>('/api/health');
      setJournalEnabled(health.features?.journal === true);
      setInboxEnabled(health.features?.manager_inbox === true);
      setKnowledgeEnabled(health.features?.knowledge === true);
      setReviewQueueEnabled(health.features?.review_source_queue === true);
    } catch (problem) {
      if (problem instanceof ApiError && problem.status === 401) {
        sealReplyDrafts();
        setAuthenticated(false);
      }
      else setError(errorText(problem));
    }
  }

  useEffect(() => {
    openReplyDrafts();
    void refresh();
    return () => { sealReplyDrafts(); };
  }, []);

  async function logout() {
    ++queueSerial.current;
    setActiveSection('');
    setQueue([]);
    sealReplyDrafts();
    setAuthenticated(false);
    setJournal(null);
    selectedEvent.current = undefined;
    setDraftEvent(undefined);
    setError('');
    try {
      await api(prefix + '/manager/logout', {});
    } catch {
      // The manager screen is already closed when the session is gone.
    }
  }

  function selectDraftEvent(eventId: string) {
    selectedEvent.current = { id: eventId };
    setDraftEvent(eventId);
    setActiveSection('knowledge');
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

  async function closeQuote(id: string) {
    setError('');
    setBusy(true);
    try {
      await api(prefix + '/manager/requests/' + id + '/close', {});
      await refresh();
    } catch (problem) {
      setError(errorText(problem));
    } finally {
      setBusy(false);
    }
  }

  async function login(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError('');
    setBusy(true);
    try {
      await api<Access>(prefix + '/manager/login', { password });
      openReplyDrafts();
      await refresh();
    } catch (problem) {
      setError(errorText(problem));
    } finally {
      setPassword('');
      setBusy(false);
    }
  }

  const sections = [
    ...(inboxEnabled ? [['inbox', 'Входящие']] : []),
    ['quotes', 'Заявки на КП'],
    ...(journalEnabled ? [['journal', 'Журнал'], ['repeated', 'Повторные вопросы']] : []),
    ...(knowledgeEnabled ? [['knowledge', 'База знаний']] : []),
    ...(journalEnabled ? [['metrics', 'Показатели']] : []),
  ];
  const [activeSection, setActiveSection] = useState('');
  const shown = sections.some(([id]) => id === activeSection) ? activeSection : sections[0][0];
  const knownQueue = useRef<Set<string>>();
  const [toast, setToast] = useState<{ id: string; count: number }>();
  const [openRequest, setOpenRequest] = useState('');
  useEffect(() => {
    if (!authenticated) {
      knownQueue.current = undefined;
      setToast(undefined);
      setOpenRequest('');
      return;
    }
    const previous = knownQueue.current;
    knownQueue.current = new Set(queue.map(item => item.id));
    const arrivals = previous ? queue.filter(item => !previous.has(item.id)) : [];
    if (arrivals.length) setToast({ id: arrivals[0].id, count: arrivals.length });
  }, [queue, authenticated]);

  useEffect(() => {
    if (!authenticated) return;
    let cancelled = false;
    let handle: number;
    async function poll() {
      const serial = queueSerial.current;
      try {
        const items = await api<RequestRecord[]>(prefix + '/manager/queue');
        if (!cancelled && serial === queueSerial.current) setQueue(items);
      } catch (problem) {
        if (!cancelled && serial === queueSerial.current && problem instanceof ApiError && problem.status === 401) {
          sealReplyDrafts();
          setAuthenticated(false);
        }
      } finally {
        if (!cancelled) handle = window.setTimeout(poll, 4000);
      }
    }
    handle = window.setTimeout(poll, 4000);
    return () => { cancelled = true; window.clearTimeout(handle); };
  }, [authenticated]);

  useEffect(() => {
    if (!toast) return;
    const timer = window.setTimeout(() => setToast(undefined), 6000);
    return () => window.clearTimeout(timer);
  }, [toast]);

  useEffect(() => {
    if (shown !== 'quotes' || !openRequest) return;
    const row = document.getElementById('quote-' + openRequest) as HTMLDetailsElement | null;
    if (row) {
      row.open = true;
      row.querySelector('summary')?.focus();
    }
    setOpenRequest('');
  }, [shown, openRequest]);

  return <main className="sl-page sl-manager-workspace">
    <header className="manager-top">
      <div className="manager-heading"><BrandMark className="manager-brand-mark" /><p className="manager-context">Кабинет менеджера</p><h1>Уточнения для менеджера</h1></div>
      {authenticated && <div className="manager-top-actions">
        <button type="button" className="manager-bell" aria-label={queue.length ? `Заявки на КП: ${queue.length}` : 'Заявки на КП: новых нет'}
          onClick={() => setActiveSection('quotes')}>
          <svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true"><path d="M12 3a6 6 0 0 0-6 6v3.6L4.5 16h15L18 12.6V9a6 6 0 0 0-6-6zm-2 15a2 2 0 0 0 4 0" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" /></svg>
          {queue.length > 0 && <span className="manager-bell-count">{queue.length}</span>}
        </button>
        <button type="button" className="secondary manager-exit" onClick={() => void logout()}>Выйти</button>
      </div>}
    </header>
    {!authenticated ? <section className="manager-login" aria-label="Очередь уточнений">
      <h2>Вход в кабинет</h2>
      {error && <p role="alert">{error}</p>}
      <form onSubmit={login}>
        <label>Пароль менеджера <input autoComplete="current-password" type="password"
          required value={password} onChange={event => setPassword(event.target.value)} /></label>
        <button type="submit" disabled={busy}>Войти</button>
      </form>
    </section> : <div className="manager-layout">
      <nav className="manager-nav" aria-label="Разделы кабинета">
        {sections.map(([id, name]) => <a key={id} href={'#manager-' + id}
          aria-current={shown === id ? 'location' : undefined}
          onClick={event => { event.preventDefault(); setActiveSection(id); }}>{name}</a>)}
      </nav>
      <div className="manager-content">
        {inboxEnabled && <div id="manager-inbox" hidden={shown !== 'inbox'} tabIndex={-1}><ManagerInbox version={gapsVersion}
          onReplied={() => setGapsVersion(v => v + 1)}
          renderCase={(id, done) => <ClientReply key={id} eventId={id} showGoal onReplied={done} />} /></div>}
        <section id="manager-quotes" hidden={shown !== 'quotes'} tabIndex={-1} aria-label="Очередь уточнений" className="panel pad">
          <div className="manager-section-heading"><h2>Заявки на КП</h2>
            <button type="button" className="secondary" onClick={() => void refresh()}>Обновить очередь</button>
          </div>
          {error && <p role="alert">{error}</p>}
        {queue.length === 0 && <p>Заявок пока нет.</p>}
        {queue.map(item => <details key={item.id} id={'quote-' + item.id} data-quote-request-id={item.id}>
          <summary>{item.lines[0]?.name} · требуется уточнение</summary>
          <QuoteDetails snapshot={item} />
          {!item.terms_under_review && !item.billing && <button type="button" onClick={() => void closeQuote(item.id)}>Подтвердить одним нажатием</button>}
          {item.deal_version && <BillingForm id={item.id} buyer={item.customer} onSaved={() => void refresh()} />}
          {item.requirements && <p>Запрос клиента — {item.requirements}</p>}
          {!!item.history.length && <ul aria-label="История запроса">{item.history.map((entry, i) =>
            <li key={i}>{entry}</li>)}</ul>}
        </details>)}
        </section>
        {journalEnabled && <section id="manager-journal" hidden={shown !== 'journal'} tabIndex={-1} aria-label="Журнал консультаций" className="panel pad">
      <h2>Журнал консультаций</h2>
      <button type="button" className="secondary" onClick={() => void refreshJournal()}>Загрузить записи</button>
      {journal?.length === 0 && <p>Записей пока нет.</p>}
      {journal?.map(event => <JournalDetails key={event.event_id}
        title={event.outcome === 'manager_reply' ? 'Ответ менеджера' : event.question}>{opened => <>
        <p>{event.answer || 'Ответ не был сформирован.'}</p>
        <p>{new Date(event.created_at).toLocaleString('ru-RU')} · {event.outcome}</p>
        {event.sources.map((source, i) =>
          <p key={i}>Источник {source.offer_id || 'справка'} · {source.revision || 'версия не указана'}</p>)}
        {opened && event.outcome === 'manager_request' && <ClientReply eventId={event.event_id} onReplied={() => setGapsVersion(v => v + 1)} />}
        {knowledgeEnabled && event.outcome === 'manager_request' && <button type="button"
          onClick={() => selectDraftEvent(event.event_id)}>Подготовить ответ для справки</button>}
      </>}</JournalDetails>)}
        </section>}
        {journalEnabled && <div id="manager-repeated" hidden={shown !== 'repeated'} tabIndex={-1}><RepeatedCatalogGaps refreshVersion={gapsVersion}
          renderCase={(id, onSaved) => <ClientReply key={id} eventId={id} showGoal
            onReplied={() => { onSaved(); setGapsVersion(v => v + 1); }} />} /></div>}
        {knowledgeEnabled && <div id="manager-knowledge" hidden={shown !== 'knowledge'} tabIndex={-1}><KnowledgeReview eventId={draftEvent} sourceQueueEnabled={reviewQueueEnabled} /></div>}
        {journalEnabled && <div id="manager-metrics" hidden={shown !== 'metrics'} tabIndex={-1}><PilotMetrics /></div>}
      </div>
    </div>}
    {toast && <div className="manager-toast" role="status">
      <button type="button" className="manager-toast-close" aria-label="Закрыть уведомление" onClick={() => setToast(undefined)}>×</button>
      <strong>{toast.count === 1 ? 'Новая заявка на КП' : 'Новых заявок на КП: ' + toast.count}</strong>
      <p>Клиент ждёт коммерческое предложение. Откройте заявку и подтвердите условия.</p>
      <div className="manager-toast-actions"><button type="button" onClick={() => { setActiveSection('quotes'); setOpenRequest(toast.id); setToast(undefined); }}>Открыть заявку</button></div>
    </div>}
  </main>;
}
import { KnowledgeReview } from './KnowledgeReview';
import { PilotMetrics } from './PilotMetrics';
import { ManagerInbox } from './ManagerInbox';
import './managerWorkspace.css';
import { BrandMark } from './brand/BrandMark';
import { BillingForm, BillingSummary, type Bill } from './BillingReview';
import './managerTabs.css';
