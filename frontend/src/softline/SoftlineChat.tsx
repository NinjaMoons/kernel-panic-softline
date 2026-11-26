import { lazy, Suspense, useEffect, useRef, useState } from 'react';
import type { FormEvent } from 'react';
import { api, ApiError, errorText } from '../api';
import './softline.css';

type Offer = {
  offer_id: string;
  name: string;
  url?: string | null;
  vendor?: string | null;
  category?: string | null;
  attrs?: Record<string, unknown> | null;
  price?: string | number | null;
  currency?: string | null;
  family?: string | null;
  version?: string | null;
};

type Source = {
  kind?: 'knowledge';
  offer_id?: string | null;
  url?: string | null;
  revision?: string | null;
};

type Consultation = {
  answer: string;
  state: unknown;
  offers: Offer[];
  sources?: Source[];
  documentation?: { title: string; url: string }[];
  features?: { quote?: boolean };
  journal?: { status: 'saved' | 'unavailable' };
  telemetry?: { model?: string; model_applied?: boolean };
};

type Turn = { message: string; response: Consultation };
const QuoteActions = lazy(() => import('./QuoteActions').then(module => ({ default: module.QuoteActions })));

const starterPrompts = [
  {
    title: 'Знаю продукт',
    hint: 'Название, артикул или версия',
    prompt: 'Ищу ',
  },
  {
    title: 'Выбираю решение',
    hint: 'Задача, среда и масштаб',
    prompt: 'Подберите программу для ',
  },
];

function sourceUrl(value?: string | null) {
  if (!value) return undefined;
  try {
    const url = new URL(value);
    if ((url.protocol === 'https:' || url.protocol === 'http:') && !url.username && !url.password) {
      return url.href;
    }
  } catch {
    // The offer ID is still a usable source reference when the feed URL is missing.
  }
}

function factsFrom(offer: Offer) {
  const missing = /^(?:друг[а-я]+ или отсутствует|не определен[а-я]*|не указан[а-я]*|нет данных|unknown|n\/a|-)$/i;
  const choice = /верси|редакц|лиценз|пользовател|срок|платформ|совместим/i;
  const facts: [string, string][] = [];
  if (offer.family && !missing.test(offer.family)) facts.push(['Семейство', offer.family]);
  if (offer.version && !missing.test(offer.version)) facts.push(['Версия', offer.version]);
  for (const [name, value] of Object.entries(offer.attrs ?? {})) {
    const entries = Array.isArray(value) ? value : [value];
    const text = entries.filter(entry => typeof entry === 'string' || typeof entry === 'number')
      .map(entry => String(entry).trim()).filter(entry => entry && !missing.test(entry)).join(' · ');
    if (text && !facts.some(([label, value]) => label.toLowerCase() === name.toLowerCase() && value === text)) {
      facts.push([name, text]);
    }
  }
  return facts.sort(([left], [right]) => Number(choice.test(right)) - Number(choice.test(left)));
}

function FactList({ facts }: { facts: [string, string][] }) {
  return <dl className="sl-facts">
    {facts.map(([name, value], index) => <div key={index}><dt>{name}</dt><dd>{value}</dd></div>)}
  </dl>;
}

function OfferCard({ offer, selected, onSelect }: {
  offer: Offer;
  selected: boolean;
  onSelect?: () => void;
}) {
  const href = sourceUrl(offer.url);
  const facts = factsFrom(offer);
  const numericPrice = Number(offer.price);
  const hasPrice = numericPrice > 0 && Number.isFinite(numericPrice) && Boolean(offer.currency);
  return <article className={selected ? 'sl-offer sl-offer-selected' : 'sl-offer'} data-offer-id={offer.offer_id}
    aria-label={offer.name}>
    <div className="sl-offer-info">
      <span>{[offer.vendor, offer.category].filter(Boolean).join(' · ')}</span>
      <strong>{offer.name}</strong>
      <span className="sl-sku">ID в каталоге {offer.offer_id}</span>
    </div>
    {facts.length > 0 && <FactList facts={facts.slice(0, 4)} />}
    {facts.length > 4 && <details>
      <summary>Все характеристики</summary>
      <FactList facts={facts.slice(4)} />
    </details>}
    {hasPrice && <p className="sl-price">
      <strong>{String(offer.price)} {offer.currency}</strong>
      <span>Цена в выгрузке</span>
    </p>}
    {!hasPrice && <p className="muted">Цена требует уточнения</p>}
    {(href || onSelect) && <div className="sl-offer-actions">
      {href && <a href={href} target="_blank" rel="noreferrer">Карточка в каталоге</a>}
      {onSelect && <button type="button" className="secondary" aria-pressed={selected}
        onClick={onSelect}>{selected ? 'Выбран для вопроса' : 'Уточнить по варианту'}</button>}
    </div>}
  </article>;
}

function AnswerSources({ sources, offers }: { sources: Source[]; offers: Offer[] }) {
  const references = sources.filter(source => {
    if (!source.offer_id && !sourceUrl(source.url)) return false;
    return !source.url || !offers.some(offer =>
      offer.offer_id === source.offer_id && sourceUrl(offer.url) === sourceUrl(source.url));
  });
  const revision = sources.find(source => source.revision)?.revision;
  if (!references.length && !revision) return null;
  return <details className="sl-sources">
    <summary>Источники ответа</summary>
    <ul>
      {references.map((source, index) => {
        const href = sourceUrl(source.url);
        const label = source.kind === 'knowledge' ? 'Справка Softline'
          : source.offer_id ? `Каталог · ${source.offer_id}` : 'Страница источника';
        return <li key={index}>{href ? <a href={href} target="_blank" rel="noreferrer">{label}</a> : label}</li>;
      })}
      {revision && <li>{sources.some(source => source.kind === 'knowledge') ? 'Версия справки' : 'Ревизия каталога'} {revision}</li>}
    </ul>
  </details>;
}

function selectedId(state: unknown) {
  if (state && typeof state === 'object' && 'selected_offer_id' in state
    && typeof state.selected_offer_id === 'string') return state.selected_offer_id;
}

function canSelect(state: unknown, offerId: string) {
  return !!(state && typeof state === 'object' && 'candidate_ids' in state
    && Array.isArray(state.candidate_ids) && state.candidate_ids.includes(offerId));
}

export function SoftlineChat() {
  const [turns, setTurns] = useState<Turn[]>([]);
  const [draft, setDraft] = useState('');
  const [state, setState] = useState<unknown>(undefined);
  const [selection, setSelection] = useState<Offer | null>(null);
  const [pendingSelection, setPendingSelection] = useState<string>();
  const [sending, setSending] = useState(false);
  const [error, setError] = useState('');
  const [journalEnabled, setJournalEnabled] = useState(false);
  const input = useRef<HTMLTextAreaElement>(null);
  const transcript = useRef<HTMLDivElement>(null);
  const inFlight = useRef(false);
  const sessionId = useRef<string>();
  const pendingRequest = useRef<{ id?: string; message: string; offerId?: string }>();

  useEffect(() => {
    void api<{ features?: { journal?: boolean } }>('/api/health')
      .then(health => setJournalEnabled(health.features?.journal === true))
      .catch(() => {});
  }, []);

  useEffect(() => {
    const log = transcript.current;
    if (!log) return;
    const last = log.lastElementChild;
    log.scrollTop = last instanceof HTMLElement ? last.offsetTop : log.scrollHeight;
  }, [turns, sending]);

  async function send(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const message = draft.trim();
    if (!message || inFlight.current) return;
    inFlight.current = true;
    setSending(true);
    setError('');
    try {
      if (journalEnabled) {
        sessionId.current ??= crypto.randomUUID?.();
        if (pendingRequest.current?.message !== message || pendingRequest.current?.offerId !== pendingSelection) {
          pendingRequest.current = { id: crypto.randomUUID?.(), message, offerId: pendingSelection };
        }
      }
      const result = await api<Consultation>('/api/softline/consult', {
        message,
        ...(journalEnabled ? { session_id: sessionId.current, request_id: pendingRequest.current?.id } : {}),
        ...(state !== undefined ? { state } : {}),
        ...(pendingSelection ? { selected_offer_id: pendingSelection } : {}),
      }, 55000);
      if (!result || typeof result.answer !== 'string' || !Array.isArray(result.offers)) {
        throw new ApiError(0, 'Не удалось прочитать ответ. Повторите отправку.');
      }
      setTurns(previous => [...previous, { message, response: result }]);
      setState(result.state);
      const id = selectedId(result.state);
      setSelection(result.offers.find(offer => offer.offer_id === id)
        ?? (selection?.offer_id === id ? selection : null));
      setPendingSelection(undefined);
      pendingRequest.current = undefined;
      setDraft('');
      if (result.journal?.status === 'unavailable') {
        setError('Ответ получен, но запись в журнал временно недоступна.');
      }
    } catch (reason) {
      setError(reason instanceof ApiError && reason.status === 503
        ? 'Поиск временно недоступен. Повторите попытку после загрузки каталога.'
        : errorText(reason));
    } finally {
      inFlight.current = false;
      setSending(false);
      input.current?.focus({ preventScroll: true });
    }
  }

  function reset() {
    if (inFlight.current) return;
    sessionId.current = undefined;
    pendingRequest.current = undefined;
    setTurns([]);
    setDraft('');
    setState(undefined);
    setSelection(null);
    setPendingSelection(undefined);
    setError('');
    input.current?.focus();
  }

  function choose(offer: Offer) {
    if (inFlight.current) return;
    setSelection(offer);
    setPendingSelection(offer.offer_id);
    setError('');
    input.current?.focus();
  }

  return <main className="sl-page">
    <header className="sl-heading">
      <div>
        <h1>Подбор программного обеспечения</h1>
        <p>Найдите нужную версию или опишите задачу. Консультант поможет подобрать варианты и покажет источники.</p>
      </div>
    </header>

    <section className="sl-chat" aria-label="Подбор по каталогу">
      <header className="sl-chat-header">
        <h2>Чат с консультантом</h2>
        {(turns.length > 0 || draft) && <button type="button" className="sl-reset secondary"
          disabled={sending} onClick={reset}>Новый диалог</button>}
      </header>
      {journalEnabled && <p className="muted">Вопросы и ответы хранятся до 7 дней для контроля качества. Не вводите пароли или платёжные данные.</p>}
      <div className="sl-log" role="log" aria-label="История консультации"
        aria-busy={sending} ref={transcript}>
        {turns.length === 0 && <div className="sl-starters">
          {starterPrompts.map(starter => <button type="button" className="secondary sl-starter"
            key={starter.title} disabled={sending} onClick={() => {
              setDraft(starter.prompt);
              input.current?.focus();
            }}>
            <strong>{starter.title}</strong>
            <span>{starter.hint}</span>
          </button>)}
        </div>}
        {turns.map(({ message, response }, index) => <div className="sl-turn" key={index}>
          <p className="sl-user-message">{message}</p>
          <div className="sl-answer">
            <p>{response.answer}</p>
            {response.offers.length > 0 && <div className="sl-offers" aria-label="Варианты из каталога">
              {response.offers.map(offer => <OfferCard key={offer.offer_id} offer={offer}
                selected={selection?.offer_id === offer.offer_id}
                onSelect={index === turns.length - 1 && !sending && canSelect(response.state, offer.offer_id)
                  ? () => choose(offer) : undefined} />)}
            </div>}
            <AnswerSources sources={response.sources ?? []} offers={response.offers} />
            {Boolean(response.documentation?.length) && <ul className="sl-sources">
              {response.documentation?.map(reference => {
                const href = sourceUrl(reference.url);
                return href && <li key={href}><a href={href} target="_blank" rel="noreferrer">{reference.title}</a></li>;
              })}
            </ul>}
            {response.telemetry?.model_applied && <p className="muted">
              План поиска выбран локальной моделью {response.telemetry.model}. Факты сверены с источниками.
            </p>}
          </div>
        </div>)}
        {sending && <p className="sl-wait" role="status">Ищем по каталогу…</p>}
      </div>
      <form className="sl-composer" onSubmit={send}>
        {selection && <p className="sl-selection">Вопрос о варианте <strong>{selection.name}</strong></p>}
        {error && <p className="error" role="alert">{error}</p>}
        <div className="sl-composer-row">
          <textarea aria-label="Сообщение" ref={input}
            placeholder={selection ? 'Что уточнить о выбранном варианте?' : 'Название продукта или задача…'}
            value={draft} onChange={event => setDraft(event.target.value)} readOnly={sending}
            onKeyDown={event => {
              if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
                event.preventDefault();
                event.currentTarget.form?.requestSubmit();
              }
            }}
            maxLength={1000} rows={2} />
          <button type="submit" disabled={sending || !draft.trim()}>Отправить</button>
        </div>
      </form>
      {selection && turns.at(-1)?.response.features?.quote && <Suspense fallback={null}>
        <QuoteActions offer={selection} history={turns.map(turn => turn.message).slice(-8)} enabled />
      </Suspense>}
    </section>
  </main>;
}
