import { lazy, Suspense, useEffect, useRef, useState } from 'react';
import type { FormEvent, MouseEvent, ReactNode } from 'react';
import { createRoot } from 'react-dom/client';
import { api, ApiError, errorText, formatMoney, formatTime, loadAccess, messageTimeoutMs, requireSession } from './api';
import type {
  AccessState, Case, Condition, Counteroffer, Deal, Decision, Draft, ManagerDecision,
  Message, Metrics, Session, Timings,
} from './api';
import './style.css';
import { AutomationCockpit } from './automation/AutomationCockpit';
import { JourneyCockpit } from './omnichannel/JourneyCockpit';
import { QuoteCheck } from './quote-check';
import { OpsQueue } from './ops/OpsQueue';
import { SupportPanel } from './support/SupportPanel';

const statusLabel = {
  collecting: 'Уточнение заявки', review: 'На согласовании', offer: 'Ждёт ответа клиента', ready: 'Документы готовы',
};
const termLabel = { pending: 'На согласовании', approved: 'Одобрено', rejected: 'Отклонено' };
const roleLabel = { customer: 'Клиент', assistant: 'Помощник', manager: 'Менеджер' };
const startPrompt = 'Нужно ПО для 120 сотрудников. Подбери и подготовь КП.';
const bundlePrompt = 'Подбери комплект. Защита рабочих станций: 15 пользователей, Linux и Windows. VPN: 15 пользователей, Linux и Windows. Общий бюджет 170000 рублей.';
const sessionStorageKey = 'ik5-current-session';
const draftKey = (id: string) => 'ik5-draft-' + id;

function useMutation() {
  const retry = useRef(new Map<string, string>());
  const pending = useRef(new Map<string, Promise<unknown>>());
  return function post<T>(path: string, fields: object, timeoutMs?: number): Promise<T> {
    const key = path + JSON.stringify(fields);
    const existing = pending.current.get(key);
    if (existing) return existing as Promise<T>;
    const requestId = retry.current.get(key) ?? crypto.randomUUID();
    retry.current.set(key, requestId);
    const task = (async () => {
      try {
        const response = await api<T>(path, { request_id: requestId, ...fields }, timeoutMs);
        retry.current.delete(key);
        return response;
      } catch (error) {
        if (error instanceof ApiError && error.status >= 400 && error.status < 500) {
          retry.current.delete(key);
        }
        throw error;
      } finally {
        pending.current.delete(key);
      }
    })();
    pending.current.set(key, task);
    return task;
  };
}

function statusText(session: Session) {
  if (session.status === 'review' || session.status === 'offer') return statusLabel[session.status];
  if (session.quote && !session.quote.documents?.invoice) return 'КП готово';
  return statusLabel[session.status] ?? 'Статус обновляется';
}

function Header({ manager }: { manager: boolean }) {
  return <header className="site-header">
    <div className="header-inner">
      <a href="/client" className="brand" aria-label="ИИкузница, клиентский чат">
        <span className="brand-mark" aria-hidden="true">ИИ</span>
        <span>ИИкузница <small>Поддержка</small></span>
      </a>
      <nav aria-label="Экраны демо">
        <a href="/client" aria-current={window.location.pathname === '/client' ? 'page' : undefined}>Клиент</a>
        <a href="/manager" aria-current={manager ? 'page' : undefined}>Менеджер</a>
        <a href="/journey" aria-current={window.location.pathname === '/journey' ? 'page' : undefined}>Путь обращения</a>
        <a href="/automation" aria-current={window.location.pathname === '/automation' ? 'page' : undefined}>Автономность</a>
      </nav>
      <span className="dataset">Синтетические данные</span>
    </div>
  </header>;
}

function Panel({ title, children, className = '' }: {
  title: string; children: ReactNode; className?: string;
}) {
  return <section className={'panel ' + className}>
    <div className="panel-heading"><h2>{title}</h2></div>
    {children}
  </section>;
}

function ErrorMessage({ text }: { text: string }) {
  return text ? <p className="error" role="alert">{text}</p> : null;
}

function Messages({ messages, chat = false, pending = '' }: {
  messages: Message[]; chat?: boolean; pending?: string;
}) {
  const end = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (chat) end.current?.scrollIntoView({ block: 'nearest' });
  }, [messages.length, chat, pending]);
  return <div className={'messages ' + (chat ? 'is-chat' : '')}
    role={chat ? 'log' : undefined} aria-label="История диалога" aria-busy={pending ? true : undefined}>
    {messages.map((message, index) => <article className={'message ' + message.role} key={index}>
      <div className="message-meta"><strong>{roleLabel[message.role]}</strong>
        <time dateTime={message.created_at}>{formatTime(message.created_at)}</time>
      </div>
      <div>{message.text}</div>
    </article>)}
    {pending ? <article className="message assistant pending" role="status">
      <div className="message-meta"><strong>Помощник</strong></div>
      <div>{pending}<span className="pulse" aria-hidden="true" /></div>
    </article> : null}
    <div ref={end} />
  </div>;
}

function requestUnit(items: { pricing_unit?: string | null }[]): string | null {
  const codes = items.map(item => item.pricing_unit).filter((code): code is string => Boolean(code));
  if (!codes.length) return null;
  if (codes.every(code => code === codes[0])) return codes[0];
  if (codes.every(code => code === 'per_hour' || code === 'per_item' || code === 'per_visit')) return 'mixed';
  return null;
}

function requestWord(items: { pricing_unit?: string | null }[]): string {
  const unit = requestUnit(items);
  if (unit === 'per_hour') return 'часов';
  if (unit === 'per_item') return 'штук';
  if (unit === 'per_visit') return 'выездов';
  if (unit === 'mixed') return 'единиц';
  return 'лицензий';
}

function unitPresentation(code?: string | null): { noun: string; short: string } {
  if (code === 'per_hour') return { noun: 'Часы', short: 'ч' };
  if (code === 'per_item') return { noun: 'Штуки', short: 'шт.' };
  if (code === 'per_visit') return { noun: 'Выезды', short: 'выезд' };
  return { noun: 'Лицензии', short: 'лиц.' };
}

function OrderSummary({ session }: { session: Session }) {
  const { order, quote } = session;
  const items = order.items ?? [];
  const terms = order.terms ?? {};
  const single = items.length === 1 ? items[0] : null;
  const licenses = order.quantity ?? single?.quantity;
  const measured = single?.pricing_unit === 'per_hour' || single?.pricing_unit === 'per_item' || single?.pricing_unit === 'per_visit';
  const singleUnit = unitPresentation(single?.pricing_unit);
  return <>
    <dl className="details">
      {items.length > 1
        ? items.map(item => {
          const unit = unitPresentation(item.pricing_unit);
          return <div key={item.sku}>
            <dt>{item.sku}</dt>
            <dd>{item.name} · {item.quantity === null ? 'количество уточняется' : `${item.quantity} ${unit.short}`}</dd>
          </div>;
        })
        : <>
          <div><dt>Продукт</dt><dd>{order.product?.name ?? single?.name ?? 'Уточняется'}</dd></div>
          <div><dt>{measured ? singleUnit.noun : 'Лицензии'}</dt>
            <dd>{licenses == null ? 'Уточняется' : measured ? `${licenses} ${singleUnit.short}` : licenses}</dd></div>
        </>}
      <div><dt>Период</dt><dd>{quote?.period ?? (order.period === 'annual' ? '12 месяцев' : 'Уточняется')}</dd></div>
      {order.payer ? <div><dt>Плательщик</dt><dd>{order.payer}</dd></div> : null}
      {quote ? <>
        <div><dt>Оплата</dt><dd>{quote.payment}</dd></div>
        <div><dt>Активация</dt><dd>{quote.delivery}</dd></div>
      </> : null}
    </dl>
    {Object.keys(terms).length > 0 || order.support === 'pending' ?
      <ul className="terms">
        {Object.entries(terms).map(([name, term]) => <li key={name}>
          <span>{term.description}</span><span className={'pill ' + term.status}>{termLabel[term.status]}</span>
        </li>)}
        {order.support === 'pending' ? <li>Вопрос передан менеджеру</li> : null}
      </ul> : null}
    {session.standard_estimate ? <div className="price">
      <span>{quote ? 'Итого' : 'Базовый расчёт'}</span>
      <strong>{formatMoney(quote?.total ?? session.standard_estimate)}</strong>
    </div> : null}
  </>;
}

function OfferPanel({ offer, children }: { offer: Counteroffer; children?: ReactNode }) {
  return <Panel title="Встречное предложение">
    <div className="pad form-stack">
      <ul className="offer-terms">
        {Object.entries(offer.terms).map(([name, term]) => <li key={name}>{term}</li>)}
      </ul>
      {offer.total ? <div className="price"><span>Итого при принятии</span>
        <strong>{formatMoney(offer.total)}</strong></div> : null}
      {children}
    </div>
  </Panel>;
}

function Documents({ session, onOpen }: {
  session: Session;
  onOpen: (event: MouseEvent<HTMLAnchorElement>) => void;
}) {
  const quote = session.quote;
  const quoteHref = quote?.documents?.quote;
  const lines = quote?.items ?? [];
  return <Panel title="Документы">
    {quote && quoteHref ? <div className="documents">
      <p className="muted">Версия {quote.version}</p>
      {lines.length > 0 ? <ul className="line-items">
        {lines.map(item => <li key={item.sku + ':' + item.quantity}>
          <span>{item.name}</span>
          <span>{item.quantity} × {formatMoney(item.unit_price)}</span>
        </li>)}
      </ul> : null}
      <a href={quoteHref} target="_blank" rel="noreferrer" onClick={onOpen}>Открыть КП <span aria-hidden="true">↗</span></a>
      {quote.documents.invoice
        ? <a href={quote.documents.invoice} target="_blank" rel="noreferrer" onClick={onOpen}>Открыть демо-счёт <span aria-hidden="true">↗</span></a>
        : <p className="muted">Укажите в чате плательщика, чтобы получить демо-счёт.</p>}
    </div> : <p className="pad muted">{quote
      ? 'Ссылка на документ не пришла. Обновите страницу.'
      : session.status === 'review'
        ? 'Документы появятся после согласования условий.'
        : session.status === 'offer' ? 'Документы появятся после ответа на предложение.'
          : 'Документы появятся, когда уточним параметры заявки.'}</p>}
  </Panel>;
}

function ApprovalNotice({ session }: { session: Session }) {
  const pending = Object.values(session.order.terms ?? {}).filter(term => term?.status === 'pending');
  if (session.status === 'offer') {
    return <p className="callout" role="status">Есть встречное предложение. Новое КП появится после вашего ответа.</p>;
  }
  if (pending.length > 0) {
    return <p className="callout" role="status">Нужно согласование менеджера. Прежние КП и счёт не действуют, пока условия не подтвердят заново.</p>;
  }
  if (session.order.support === 'pending' || session.status === 'review') {
    return <p className="callout" role="status">Вопрос передан менеджеру. Ответ появится в этом диалоге.</p>;
  }
  return null;
}

function LicenseRequest({ quantity, busy, unit, onRequest }: {
  quantity: number | null;
  busy: boolean;
  unit?: string | null;
  onRequest: (count: number) => void;
}) {
  const [count, setCount] = useState(quantity && quantity > 0 ? quantity : 120);
  useEffect(() => {
    if (quantity && quantity > 0) setCount(quantity);
  }, [quantity]);
  const valid = Number.isInteger(count) && count >= 1 && count <= 10000;
  const caption = unit === 'per_hour' ? 'Число часов' : unit === 'per_item' ? 'Число штук'
    : unit === 'per_visit' ? 'Число выездов' : unit === 'mixed' ? 'Количество' : 'Число лицензий';
  return <form className="license" onSubmit={event => {
    event.preventDefault();
    if (valid) onRequest(count);
  }}>
    <label>{caption}
      <input type="number" min={1} max={10000} step={1} inputMode="numeric" value={count}
        disabled={busy} onChange={event => setCount(Number(event.target.value))} />
    </label>
    <button type="submit" className="secondary" disabled={busy || !valid}>Запросить в чате</button>
  </form>;
}

function Client() {
  const [session, setSession] = useState<Session | null>(null);
  const [text, setText] = useState('');
  const [phase, setPhase] = useState<'connect' | 'send' | 'offer' | 'idle'>('connect');
  const [error, setError] = useState('');
  const [connection, setConnection] = useState('');
  const post = useMutation();
  const input = useRef<HTMLTextAreaElement>(null);
  const sending = useRef(false);
  const sessionRef = useRef<Session | null>(null);
  const op = useRef(0);
  sessionRef.current = session;
  const busy = phase !== 'idle';

  function remember(next: Session) {
    const current = sessionRef.current;
    if (current && current.id === next.id && current.revision > next.revision) return current;
    sessionRef.current = next;
    setSession(next);
    localStorage.setItem(sessionStorageKey, next.id);
    return next;
  }

  async function connect(restore: boolean) {
    const token = ++op.current;
    sending.current = true;
    setPhase('connect');
    setError('');
    try {
      await loadAccess();
      if (op.current !== token) return;
      let next: Session | undefined;
      const saved = restore ? localStorage.getItem(sessionStorageKey) : null;
      if (saved) {
        try { next = requireSession(await api<Session>('/api/sessions/' + saved)); }
        catch (failure) {
          if (!(failure instanceof ApiError) || failure.status !== 404) throw failure;
        }
      }
      if (op.current !== token) return;
      next ??= requireSession(await post<Session>('/api/sessions', {}));
      if (op.current !== token) return;
      remember(next);
      setText(sessionStorage.getItem(draftKey(next.id)) ?? '');
      setConnection('');
    } catch (failure) {
      if (op.current === token) setError(errorText(failure));
    } finally {
      if (op.current === token) {
        sending.current = false;
        setPhase('idle');
      }
    }
  }

  useEffect(() => { void connect(true); }, []);
  const sessionId = session?.id;
  useEffect(() => {
    if (!session) return;
    if (phase === 'connect') return;
    const key = draftKey(session.id);
    if (text) sessionStorage.setItem(key, text);
    else sessionStorage.removeItem(key);
  }, [text, session?.id, phase]);
  useEffect(() => {
    if (!sessionId) return;
    let closed = false;
    let refreshing = false;
    const timer = window.setInterval(async () => {
      if (refreshing || sending.current) return;
      refreshing = true;
      try {
        const next = requireSession(await api<Session>('/api/sessions/' + sessionId));
        if (!closed) {
          const previous = sessionRef.current;
          if (!previous || previous.id !== next.id || previous.revision < next.revision) {
            remember(next);
            setError('');
          }
          setConnection('');
        }
      } catch (failure) {
        if (!closed) setConnection(errorText(failure));
      } finally {
        refreshing = false;
      }
    }, 2400);
    return () => { closed = true; window.clearInterval(timer); };
  }, [sessionId]);

  async function deliver(raw: string) {
    const message = raw.trim();
    const current = sessionRef.current;
    if (!current || !message || sending.current) return;
    const token = ++op.current;
    sending.current = true;
    setPhase('send');
    setError('');
    try {
      const updated = requireSession(await post<Session>(
        '/api/sessions/' + current.id + '/messages',
        { text: message },
        messageTimeoutMs,
      ));
      if (op.current !== token) return;
      remember(updated);
      setText('');
      sessionStorage.removeItem(draftKey(current.id));
    } catch (failure) {
      if (op.current !== token) return;
      setError(errorText(failure));
      if (failure instanceof ApiError && (failure.status === 409 || failure.status === 404)) {
        try { remember(requireSession(await api<Session>('/api/sessions/' + current.id))); }
        catch { /* карточка остаётся прежней, ошибка уже показана */ }
      }
    } finally {
      if (op.current === token) {
        sending.current = false;
        setPhase('idle');
        requestAnimationFrame(() => {
          const active = document.activeElement;
          if (active?.matches('input, select, textarea') || (active instanceof HTMLElement && active.isContentEditable)) return;
          input.current?.focus();
        });
      }
    }
  }

  function send(event: FormEvent) {
    event.preventDefault();
    void deliver(text);
  }

  async function answerOffer(decision: 'accept' | 'reject') {
    const current = sessionRef.current;
    const offer = current?.order.counteroffer;
    if (!current || !offer || sending.current) return;
    const token = ++op.current;
    sending.current = true;
    setPhase('offer');
    setError('');
    try {
      const updated = requireSession(await post<Session>(
        '/api/sessions/' + current.id + '/counteroffer-response',
        { offer_id: offer.id, decision },
      ));
      if (op.current !== token) return;
      remember(updated);
    } catch (failure) {
      if (op.current !== token) return;
      setError(errorText(failure));
      if (failure instanceof ApiError && (failure.status === 409 || failure.status === 404)) {
        try { remember(requireSession(await api<Session>('/api/sessions/' + current.id))); }
        catch { /* ответ на предложение уже объяснён сообщением об ошибке */ }
      }
    } finally {
      if (op.current === token) {
        sending.current = false;
        setPhase('idle');
      }
    }
  }

  function openDocument(event: MouseEvent<HTMLAnchorElement>) {
    event.preventDefault();
    const href = event.currentTarget.href;
    const current = sessionRef.current;
    if (!href || !current) return;
    const popup = window.open('', '_blank');
    void (async () => {
      try {
        const response = await fetch(href, { cache: 'no-store' });
        if (response.status === 410) {
          popup?.close();
          setError('Эта ссылка на документ больше не действует. Ниже показана актуальная заявка.');
          try { remember(requireSession(await api<Session>('/api/sessions/' + current.id))); }
          catch (failure) { setConnection(errorText(failure)); }
          return;
        }
        if (!response.ok || !popup) {
          popup?.close();
          setError('Документ сейчас недоступен. Обновите страницу и откройте ссылку ещё раз.');
          return;
        }
        popup.location.href = href;
      } catch {
        popup?.close();
        setError('Нет соединения с сервером. Документ не открыт.');
      }
    })();
  }

  const confirmation = session?.solution?.confirmation_text;
  const pending = phase === 'send'
    ? 'Обрабатываем запрос: подбор лицензий и расчёт условий…'
    : phase === 'offer' ? 'Фиксируем ответ по предложению…' : '';

  return <main>
    <div className="page-heading">
      <div><h1>Подбор ПО и поддержка</h1>
        <p>{(session?.order.items ?? []).some(item => item.pricing_unit === 'per_hour'
          || item.pricing_unit === 'per_item' || item.pricing_unit === 'per_visit')
          ? 'Подберите позиции, согласуйте условия и получите документы.'
          : 'Подберите лицензии, согласуйте условия и получите документы.'}</p></div>
      {session ? <button className="secondary" onClick={() => void connect(false)} disabled={busy}>
        Новый диалог
      </button> : null}
    </div>
    {!session ? <div className="panel pad">
      <ErrorMessage text={error} />
      {busy ? <p role="status">Открываем диалог…</p> : <div className="button-row">
        <button onClick={() => void connect(true)}>Повторить подключение</button>
        <button className="secondary" onClick={() => void connect(false)}>Новый диалог</button>
      </div>}
    </div> : <div className="client-grid">
      <section className="panel chat">
        <div className="panel-heading">
          <h2>Диалог</h2>
          <span className="mode">{session.mode === 'demo' ? 'Демо · без LLM' : 'Подбор инструментов LLM'}</span>
        </div>
        <Messages messages={session.messages} chat pending={pending} />
        <form className="composer" onSubmit={send}>
          {session.messages.length === 1 && !text ? <button className="suggestion" type="button"
            onClick={() => { setText(session.solution === undefined ? startPrompt : bundlePrompt); input.current?.focus(); }} disabled={busy}>
            Подобрать ПО для команды
          </button> : null}
          {connection && connection !== error ? <p className="error" role="status">{connection}</p> : null}
          <ErrorMessage text={error} />
          <p className="hint">Enter отправляет сообщение, Shift+Enter переносит строку.</p>
          <div className="composer-row">
            <textarea ref={input} aria-label="Сообщение" placeholder="Напишите сообщение…"
              maxLength={2000} rows={2} value={text} disabled={busy}
              onChange={event => setText(event.target.value)}
              onKeyDown={event => {
                if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
                  event.preventDefault();
                  void deliver(event.currentTarget.value);
                }
              }} />
            <button type="submit" disabled={busy || !text.trim()}>{
              phase === 'connect' ? 'Открываем…' : phase === 'idle' ? 'Отправить' : 'Отправляем…'
            }</button>
          </div>
        </form>
      </section>
      <aside className="side">
        {session.solution?.candidates.length ? <Panel title="Варианты комплектации">
          <div className="pad form-stack">{session.solution.candidates.map((option, index) =>
            <div className="form-stack" key={option.id}>
              <strong>Вариант {index + 1} · {formatMoney(option.total_rub)}</strong>
              <ul>{option.lines.map(line =>
                <li key={line.sku}>{line.name} · {line.quantity} шт.</li>)}</ul>
              <button className="secondary" disabled={busy || session.solution?.selected_id === option.id}
                onClick={() => void deliver('Выбираю вариант ' + (index + 1))}>
                Выбрать вариант {index + 1}
              </button>
            </div>)}
            {session.solution.candidates.length > 1 && <button className="secondary" disabled={busy}
              onClick={() => void deliver('Сравни варианты')}>Сравнить варианты</button>}
            {confirmation ? <>
              {session.solution.preview_standard_total_rub && <p>Базовая сумма заявки после переноса — {
                formatMoney(session.solution.preview_standard_total_rub)}.</p>}
              <button disabled={busy} onClick={() => void deliver(confirmation)}>
                Подтвердить перенос в заявку</button>
            </> : null}
          </div>
        </Panel> : null}
        <Panel title="Заявка">
          <div className="order-body">
            <div className="order-ref">
              <span className="reference">#{session.id.slice(0, 8)}</span>
              <span role="status" className={'pill ' + (session.status || '')}>{statusText(session)}</span>
            </div>
            <OrderSummary session={session} />
            <ApprovalNotice session={session} />
            <LicenseRequest quantity={session.order.quantity} busy={busy}
              unit={requestUnit(session.order.items)}
              onRequest={count => void deliver(`Нужно ${count} ${requestWord(session.order.items)}.`)} />
          </div>
        </Panel>
        {session.order.counteroffer ? <OfferPanel offer={session.order.counteroffer}>
          <div className="button-row">
            <button type="button" disabled={busy} onClick={() => void answerOffer('accept')}>Принять предложение</button>
            <button type="button" disabled={busy} className="secondary"
              onClick={() => void answerOffer('reject')}>Отклонить предложение</button>
          </div>
        </OfferPanel> : null}
        <Documents session={session} onOpen={openDocument} />
      </aside>
    </div>}
  </main>;
}

function CaseDetail({ item, rule, refresh }: { item: Case; rule: string; refresh: () => Promise<void> }) {
  const [deal, setDeal] = useState<Deal | null>(null);
  const [dealError, setDealError] = useState('');
  useEffect(() => {
    let active = true;
    void api<Deal>('/api/manager/cases/' + encodeURIComponent(item.id) + '/deal').then(current => {
      if (active && current.revision === item.revision) setDeal(current);
    }).catch(failure => {
      if (active && !(failure instanceof ApiError && failure.status === 404)) setDealError(errorText(failure));
    });
    return () => { active = false; };
  }, [item.id, item.revision]);
  const [decisions, setDecisions] = useState<Partial<Record<Condition, ManagerDecision>>>({});
  const [counterValues, setCounterValues] = useState<Record<Condition, string>>({
    discount: '5', postpay: '15', priority: '1',
  });
  const [note, setNote] = useState('');
  const [title, setTitle] = useState('');
  const [body, setBody] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [accepted, setAccepted] = useState(item.commercial ?? null);
  const post = useMutation();
  const live = item.commercial ?? null;
  const diverged = Boolean(accepted && live && (
    accepted.catalog_revision !== live.catalog_revision
    || accepted.base !== live.base
    || accepted.policy_revision !== live.policy_revision
  ));
  const shown = accepted ? { ...item, standard_estimate: accepted.base } : item;

  const pending = (Object.keys(item.order.terms) as Condition[])
    .filter(name => item.order.terms[name]?.status === 'pending');
  const support = item.order.support === 'pending';
  const countered = pending.filter(name => decisions[name] === 'counter');
  const valid = pending.every(name => decisions[name]) && (!support || Boolean(note.trim()))
    && countered.every(name => Boolean(counterValues[name])) && (!countered.length || !!item.standard_estimate);

  async function save(event: FormEvent, type: 'decision' | 'kb-drafts') {
    event.preventDefault();
    setBusy(true);
    setError('');
    setNotice('');
    const path = '/api/manager/cases/' + item.id + '/' + type;
    try {
      if (type === 'decision' && diverged) {
        setError('Прайс изменился. Сверьте новую базу и отправьте решение ещё раз.');
        return;
      }
      await post(path, type === 'decision'
        ? {
          revision: item.revision, decisions, note: note.trim(),
          ...(accepted ? {
            catalog_revision: accepted.catalog_revision,
            reviewed_base: accepted.base,
            policy_revision: accepted.policy_revision,
          } : {}),
          counteroffers: Object.fromEntries(countered.map(name => [name, name === 'discount'
            ? { percent: counterValues[name] } : { days: Number(counterValues[name]) }])),
        }
        : { title: title.trim(), body: body.trim() });
      if (type === 'kb-drafts') {
        setNotice('Черновик сохранён. Он ждёт проверки.');
        setTitle('');
        setBody('');
      }
      await refresh();
    } catch (failure) {
      setError(errorText(failure));
      if (type === 'decision') await refresh();
    }
    finally { setBusy(false); }
  }

  return <div className="side case-detail">
    <Panel title={'Обращение #' + item.id.slice(0, 8)}>
      <div className="order-body"><span className={'pill ' + item.status}>
        {item.status === 'review' || item.status === 'offer' ? statusLabel[item.status] : 'Рассмотрено'}
      </span><OrderSummary session={shown} /></div>
    </Panel>
    <ErrorMessage text={error} />
    <QuoteCheck sessionId={item.id} revision={item.revision} />
    <ErrorMessage text={dealError} />
    {deal && <Panel title="Следующие шаги">
      <div className="pad form-stack">
        <ul>{deal.next_actions.map(action => <li key={action.kind + action.description}>{action.description}</li>)}</ul>
        {deal.catalog_sources.length > 0 && <details className="deal-sources"><summary>Источники цен</summary>
          <ul>{deal.catalog_sources.map(source => <li key={source.sku}>
            {source.sku} · {source.unit_price_rub === null ? 'Цена уточняется' : formatMoney(source.unit_price_rub)}
            <small>{source.revision}</small></li>)}</ul>
        </details>}
      </div>
    </Panel>}
    {item.status === 'review' ? <Panel title="Решение по обращению">
      <form className="pad form-stack" onSubmit={event => void save(event, 'decision')}>
        <p className="callout">{rule || 'Загружаем демо-правила…'}</p>
        {accepted ? <p className="callout">Согласуемая база {accepted.base ?? 'без суммы'} ₽ · каталог {accepted.catalog_revision}</p> : null}
        {diverged && live ? <p className="callout" role="status">
          Прайс изменился: на карточке {accepted?.base ?? 'прежняя сумма'} ₽, сейчас {live.base ?? 'нет суммы'} ₽.
          Решение не отправлено, пока вы не сверите новый расчёт.
          <button type="button" onClick={() => setAccepted(live)}>Сверить новый прайс</button>
        </p> : null}
        {pending.map(name => <div className="form-stack" key={name}>
          <label>{item.order.terms[name]?.description}
            <select value={decisions[name] ?? ''} onChange={event => setDecisions({
              ...decisions, [name]: (event.target.value || undefined) as ManagerDecision | undefined,
            })} disabled={busy} required>
              <option value="">Выберите решение</option>
              <option value="approve" disabled={!!deal?.conditions.find(term => term.name === name)?.approval_blocker}>Одобрить</option>
              <option value="reject">Отклонить</option>
              <option value="counter" disabled={!item.standard_estimate}>Предложить другое условие</option>
            </select>
          </label>
          {decisions[name] === 'counter' ? <label>{
            { discount: 'Встречная скидка (%)', postpay: 'Встречная отсрочка (дни)', priority: 'Срок активации (дни)' }[name]
          }
            <input type="number" required min={name === 'postpay' ? 15 : 1}
              max={name === 'discount' ? 10 : name === 'postpay' ? 15 : 1}
              step={name === 'discount' ? '0.01' : '1'} value={counterValues[name]} disabled={busy}
              onChange={event => setCounterValues({ ...counterValues, [name]: event.target.value })} />
          </label> : null}
        </div>)}
        <label>{support ? 'Ответ клиенту' : 'Комментарий для клиента'}
          <textarea rows={2} value={note} onChange={event => setNote(event.target.value)}
            maxLength={800} required={support} disabled={busy} />
        </label>
        <button disabled={busy || !valid || !rule || diverged}>Отправить решение клиенту</button>
      </form>
    </Panel> : null}
    {item.order.counteroffer ? <OfferPanel offer={item.order.counteroffer}>
      <p className="muted">Ожидается ответ клиента.</p>
    </OfferPanel> : null}
    <Panel title="Контекст диалога"><Messages messages={item.messages} /></Panel>
    <Panel title="Журнал действий">
      <ul className="audit">{item.events.map((event, index) => <li key={index}>
        <time dateTime={event.created_at}>{formatTime(event.created_at)}</time><span>{event.detail}</span>
      </li>)}</ul>
    </Panel>
    {item.status !== 'review' && item.status !== 'offer' ? <Panel title="Предложить статью">
      <form className="pad form-stack" onSubmit={event => void save(event, 'kb-drafts')}>
        <label>Заголовок<input value={title} onChange={event => setTitle(event.target.value)}
          minLength={4} maxLength={120} required disabled={busy} /></label>
        <label>Текст статьи<textarea value={body} onChange={event => setBody(event.target.value)}
          minLength={10} maxLength={1600} rows={4} required disabled={busy} /></label>
        <button disabled={busy || title.trim().length < 4 || body.trim().length < 10}>Сохранить черновик</button>
        {notice ? <p className="muted" role="status">{notice}</p> : null}
      </form>
    </Panel> : null}
  </div>;
}

const formatMetric = new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 3 });

function formatTiming(timing: Timings) {
  if (timing.p50_ms === null || timing.p95_ms === null) return 'Нет замеров';
  return formatMetric.format(timing.p50_ms) + ' / ' + formatMetric.format(timing.p95_ms) + ' мс';
}

function MetricsPanel({ metrics }: { metrics: Metrics }) {
  const { usage, provider } = metrics;
  return <Panel title="Метрики ответов">
    <div className="pad">
      <p className="muted">До {formatMetric.format(metrics.window)} последних сохранённых ответов.</p>
      <dl className="details">
        <div><dt>Ответы</dt><dd>{metrics.turns} · LLM {metrics.llm_turns} · демо {metrics.demo_turns}</dd></div>
        <div><dt>Агент, p50 / p95</dt><dd>{formatTiming(metrics.agent)}</dd></div>
        <div><dt>Провайдер, p50 / p95</dt><dd>{formatTiming(provider)}</dd></div>
        <div><dt>Сбои LLM</dt><dd>{provider.failed_attempts} из {provider.attempts} вызовов</dd></div>
        <div><dt>Токены, вход / выход</dt><dd>{usage.prompt_tokens !== null && usage.completion_tokens !== null
          ? formatMetric.format(usage.prompt_tokens) + ' / ' + formatMetric.format(usage.completion_tokens)
          : 'Нет данных'}</dd></div>
        <div><dt>Оценка стоимости</dt><dd>{usage.estimated_cost_usd !== null
          ? usage.estimated_cost_usd.replace('.', ',') + ' USD · ' + usage.estimated_turns + ' из ' + provider.attempts + ' вызовов'
          : 'Нет данных'}</dd></div>
      </dl>
    </div>
  </Panel>;
}

function Manager({ onLogout, onAuthLost }: {
  onLogout?: () => void;
  onAuthLost?: () => void;
}) {
  const [cases, setCases] = useState<Case[]>([]);
  const [metrics, setMetrics] = useState<Metrics | null>(null);
  const [drafts, setDrafts] = useState<Draft[]>([]);
  const [rule, setRule] = useState('');
  const [selected, setSelected] = useState('');
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState('');
  const generation = useRef(0);
  const post = useMutation();

  async function refresh() {
    const index = ++generation.current;
    void api<Metrics>('/api/manager/metrics').then(value => {
      if (index === generation.current) setMetrics(value);
    }).catch(() => {
      if (index === generation.current) setMetrics(null);
    });
    try {
      const [nextCases, nextDrafts, rules] = await Promise.all([
        api<Case[]>('/api/manager/cases'),
        api<Draft[]>('/api/manager/kb-drafts'),
        api<{ text: string }>('/api/manager/rules'),
      ]);
      if (index === generation.current) {
        setCases(nextCases);
        setDrafts(nextDrafts);
        setRule(rules.text);
        setError('');
      }
    } catch (failure) {
      if (index === generation.current) {
        if (failure instanceof ApiError && failure.status === 401 && onAuthLost) onAuthLost();
        else setError(errorText(failure));
      }
    } finally {
      if (index === generation.current) setLoading(false);
    }
  }

  useEffect(() => {
    void refresh();
    const timer = window.setInterval(() => void refresh(), 4000);
    return () => { window.clearInterval(timer); };
  }, []);

  async function review(draft: Draft, decision: Decision) {
    setBusy(draft.id);
    setError('');
    try {
      await post('/api/manager/kb-drafts/' + draft.id + '/review', { decision });
      await refresh();
    } catch (failure) { setError(errorText(failure)); }
    finally { setBusy(''); }
  }

  const active = cases.find(item => item.id === selected) ?? cases[0];
  return <main>
    <div className="page-heading">
      <div><h1>Рабочее место менеджера</h1>
        <p>Согласуйте запросы клиентов и проверьте статьи перед публикацией.</p></div>
      <div className="button-row">
        <button className="secondary" onClick={() => void refresh()}>Обновить</button>
        {onLogout ? <button className="secondary" onClick={onLogout}>Выйти</button> : null}
      </div>
    </div>
    <ErrorMessage text={error} />
    <div className="manager-grid">
      <aside className="side">
        <Panel title="Обращения">
          {cases.length ? <ul className="case-list">{cases.map(item => (
            <li key={item.id}><button type="button" className={active?.id === item.id ? 'selected' : ''}
              onClick={() => setSelected(item.id)} aria-pressed={active?.id === item.id}>
              <span>{item.order.product?.name ?? ((item.order.items?.length ?? 0) > 1
                ? (item.order.items.length + ' позиции в заявке') : 'Вопрос клиента')} <small>#{item.id.slice(0, 8)}</small></span>
              <span className={'pill ' + item.status}>
                {item.status === 'review' || item.status === 'offer' ? statusLabel[item.status] : 'Рассмотрено'}
              </span>
            </button></li>
          ))}</ul> : <p className="pad muted">{loading ? 'Загружаем…' : 'Обращения на согласование появятся здесь.'}</p>}
        </Panel>
        {metrics ? <MetricsPanel metrics={metrics} /> : null}
        <OpsQueue />
        <SupportPanel />
        <Panel title="Черновики базы знаний">
          {drafts.length ? drafts.map(draft => <article className="draft pad" key={draft.id}>
            <h3>{draft.title}</h3><p className="draft-body">{draft.body}</p>
            <p className="muted">Обращение #{draft.session_id.slice(0, 8)}</p>
            {draft.status === 'draft' ? <div className="button-row">
              <button disabled={Boolean(busy)} onClick={() => void review(draft, 'approve')}>Опубликовать</button>
              <button className="secondary" disabled={Boolean(busy)}
                onClick={() => void review(draft, 'reject')}>Отклонить</button>
            </div> : <p role="status" className="published">
              {draft.status === 'published' ? 'Опубликовано' : 'Отклонено'}
            </p>}
          </article>) : <p className="pad muted">Черновиков пока нет.</p>}
        </Panel>
      </aside>
      {active ? <CaseDetail key={active.id + ':' + active.revision} item={active} rule={rule} refresh={refresh} />
        : <section className="panel pad empty-detail">
          <h2>{loading ? 'Загружаем обращения…' : 'Очередь пуста'}</h2>
          <p>Запросите скидку или постоплату в <a href="/client">клиентском чате</a>, чтобы увидеть согласование.</p>
        </section>}
    </div>
  </main>;
}

function ManagerGate() {
  const [access, setAccess] = useState<AccessState | null>(null);
  const [password, setPassword] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(true);

  async function load() {
    setBusy(true);
    setError('');
    try { setAccess(await loadAccess()); }
    catch (failure) { setError(errorText(failure)); }
    finally { setBusy(false); }
  }

  useEffect(() => { void load(); }, []);

  async function login(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError('');
    try {
      setAccess(await api<AccessState>('/api/manager/login', { password }));
      setPassword('');
    } catch (failure) { setError(errorText(failure)); }
    finally { setBusy(false); }
  }

  function signOut() {
    setAccess(previous => previous ? { ...previous, manager_authenticated: false } : previous);
  }

  async function logout() {
    setError('');
    try {
      await api<AccessState>('/api/manager/logout', {});
      signOut();
    } catch (failure) {
      if (failure instanceof ApiError && failure.status === 401) signOut();
      else setError(errorText(failure));
    }
  }

  if (access?.manager_authenticated) return <>
    {error ? <div className="gate-message"><ErrorMessage text={error} /></div> : null}
    <Manager onLogout={access.mode === 'protected' ? () => void logout() : undefined}
      onAuthLost={access.mode === 'protected' ? signOut : undefined} />
  </>;

  return <main className="login">
    <div className="page-heading"><div><h1>Вход менеджера</h1></div></div>
    <Panel title="Доступ к обращениям">
      <div className="pad">
        <ErrorMessage text={error} />
        {access ? <form className="form-stack" onSubmit={login}>
          <label>Пароль менеджера
            <input type="password" autoComplete="current-password" autoFocus required value={password}
              maxLength={4096} disabled={busy} onChange={event => setPassword(event.target.value)} />
          </label>
          <button disabled={busy || !password}>Войти</button>
        </form> : busy ? <p role="status">Проверяем доступ…</p>
          : <button className="secondary" onClick={() => void load()}>Повторить</button>}
      </div>
    </Panel>
  </main>;
}

const manager = window.location.pathname === '/manager';
const journey = window.location.pathname === '/journey';
const automation = window.location.pathname === '/automation';
const SoftlineChat = lazy(() => import('./softline/SoftlineChat').then(module => ({ default: module.SoftlineChat })));
const PublicDemoCatalog = lazy(() => import('./softline/PublicDemoCatalog'));
const QuoteManager = lazy(() => import('./softline/QuoteActions').then(module => ({ default: module.QuoteManager })));
const competition = window.location.pathname === '/softline';
const query = new URLSearchParams(window.location.search);
const quoteManager = query.get('manager') === 'quote';
const demoCatalog = query.get('catalog') === 'demo';
createRoot(document.getElementById('root')!).render(competition ? (
  <Suspense fallback={<main role="status">Загружаем рабочее место…</main>}>
    {quoteManager ? <QuoteManager /> : demoCatalog ? <PublicDemoCatalog /> : <SoftlineChat />}
  </Suspense>
) : <>
  <Header manager={manager} />
  {automation ? <AutomationCockpit /> : journey ? <JourneyCockpit /> : manager ? <ManagerGate /> : <Client />}
</>);
