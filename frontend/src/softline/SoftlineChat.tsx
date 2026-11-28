import { lazy, Suspense, useEffect, useRef, useState } from 'react';
import type { FormEvent } from 'react';
import { CatalogSourceFacts } from './CatalogSourceFacts';
import { BrandMark } from './brand/BrandMark';
import { api, ApiError, errorText } from '../api';
import {
  clearStoredSessionId,
  isSessionUuid,
  memoryStatusLabel,
  parseMemoryStatus,
  readStoredSessionId,
  turnsFromJournalEvents,
  writeStoredSessionId,
  type JournalEvent,
  type MemoryStatus,
} from './sessionJournal';
import { BrowserCall } from './BrowserCall';
import { DialogHistory } from './DialogHistory';
import { ConsultActivity } from './ConsultActivity';
import { AnswerTrace } from './AnswerTrace';
import { AVAILABILITY_INQUIRY, AvailabilityInquiry } from './AvailabilityInquiry';
import { catalogPrice, type CatalogPrice } from './catalogPrice';
import { AssessmentPanel, validAssessment, type Assessment, type EvidenceSource } from './AssessmentPanel';
import { SessionFinishControls } from './SessionFinishControls';
import { CompareOfferPair } from './CompareOfferPair';
import { discardQuoteReceiptLink, readStoredQuoteRequestId } from './quoteReceipt';
import './softline.css';
import './clientWorkspace.css';
import './clientHome.css';

type Offer = CatalogPrice & {
  offer_id: string;
  name: string;
  url?: string | null;
  vendor?: string | null;
  category?: string | null;
  attrs?: Record<string, unknown> | null;
  available?: boolean | null;
  family?: string | null;
  version?: string | null;
};

const PENDING_KEY = 'softline.journal.pendingRequest';
const PENDING_TTL_MS = 900000;   // верхняя граница ожидания: сервер подтверждает pending через /progress
// В браузере хранятся только идентификаторы и время отправки: текст реплики клиента не сохраняется.
type PendingRecord = { session: string; id: string; at: number };
function writePending(value: PendingRecord) {
  try { sessionStorage.setItem(PENDING_KEY, JSON.stringify(value)); } catch { /* хранилище недоступно */ }
}
function clearPending() {
  try { sessionStorage.removeItem(PENDING_KEY); } catch { /* хранилище недоступно */ }
}
function readPending(): PendingRecord | null {
  try {
    const value = JSON.parse(sessionStorage.getItem(PENDING_KEY) ?? 'null') as PendingRecord | null;
    return value && isSessionUuid(value.session) && isSessionUuid(value.id)
      && Number.isFinite(value.at) && Date.now() - value.at < PENDING_TTL_MS ? value : null;
  } catch { return null; }
}

type Source = {
  kind?: 'knowledge';
  offer_id?: string | null;
  url?: string | null;
  revision?: string | null;
};

type CatalogComparison = {
  options: { position: number; name: string }[];
  fields: { label: string; left: string | null; right: string | null }[];
};

type ChoiceAction = { label: string; message: string; matching_offers?: { id: string; name: string }[] };

function choiceMatches(action: ChoiceAction) {
  const items = action.matching_offers;
  if (!Array.isArray(items) || !items.length || items.length > 6
      || !items.every(item => item && typeof item.id === 'string' && typeof item.name === 'string' && item.name.trim())) return [];
  return items;
}

type Consultation = {
  answer: string;
  state: unknown;
  offers: Offer[];
  path?: string;
  status?: string;
  actions?: ChoiceAction[];
  comparison?: CatalogComparison;
  sources?: (Source & EvidenceSource)[];
  assessment?: Assessment;
  quote_calculation?: { status?: string; lines?: { offer_id?: string; quantity?: number }[] };
  documentation?: { title: string; url: string }[];
  features?: { quote?: boolean };
  journal?: { status: 'saved' | 'unavailable'; event_id?: string; manager_request?: boolean };
  telemetry?: { model?: string; model_applied?: boolean; mode?: string; answer_assembly?: string; tool_observations?: unknown };
};

type Turn = {
  message: string;
  response: Consultation;
  restored?: boolean;
  manager?: boolean;
  managerEventId?: string;
  replyToEventId?: string;
};
type SessionContinuation = {
  event_id: string;
  state: Record<string, unknown>;
  actions?: Consultation['actions'];
};
const QuoteActions = lazy(() => import('./QuoteActions').then(module => ({ default: module.QuoteActions })));
const erasedDialogueDetail = 'История диалога удалена. Начните новый диалог.';
const offerQuestions = [
  { label: 'ОС', message: 'Какие ОС поддерживает выбранная позиция?' },
  { label: 'Срок лицензии', message: 'Какой срок действия выбранной лицензии?' },
  { label: 'Цена в каталоге', message: 'Сколько стоит выбранная позиция в каталоге?' },
];
const comparisonAspects = [
  { label: 'ОС', aspect: 'по ОС' },
  { label: 'Срок действия', aspect: 'по сроку действия' },
  { label: 'Тип лицензии', aspect: 'по типу лицензии' },
] as const;

function isErasedDialogue(reason: unknown): reason is ApiError {
  return reason instanceof ApiError && reason.status === 409 && reason.message === erasedDialogueDetail;
}

const starterPrompts = [
  {
    title: 'Знаю продукт',
    hint: 'Название, артикул или версия',
    prompt: 'Ищу ',
    demoPrompt: 'Нужна лицензия DEMO-ORBIT для Windows на 20 пользователей.',
  },
  {
    title: 'Выбираю решение',
    hint: 'Задача, среда и масштаб',
    prompt: 'Подберите программу для ',
    demoPrompt: 'Подберите решение для защиты почты',
  },
  {
    title: 'Вопрос о продукте',
    hint: 'Характеристика или условие лицензии',
    prompt: 'Какие операционные системы поддерживает ',
    demoPrompt: 'Какая версия у артикула DEMO-ORBIT?',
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

function OfferCard({ offer, selected, position, onSelect, onStockInquiry }: {
  offer: Offer;
  selected: boolean;
  position?: number;
  onSelect?: () => void;
  onStockInquiry?: () => void;
}) {
  const href = sourceUrl(offer.url);
  const facts = factsFrom(offer);
  const priceText = catalogPrice(offer);
  const feed = offer.available === true || offer.available === false || offer.available === null
    ? offer.available
    : undefined;
  const feedStatus = feed === false ? 'Недоступна в выгрузке'
    : feed === true ? 'Доступна в выгрузке'
    : feed === null ? 'Наличие в выгрузке не указано'
    : undefined;
  return <article className={selected ? 'sl-offer sl-offer-selected' : 'sl-offer'} data-offer-id={offer.offer_id}
    aria-label={offer.name}>
    <div className="sl-offer-info">
      <span>{[offer.vendor, offer.category].filter(Boolean).join(' · ')}</span>
      <strong>{offer.name}</strong>
      <span className="sl-sku">
        {position !== undefined && <><span>Вариант {position}</span> · </>}
        <span>ID в каталоге {offer.offer_id}</span>
      </span>
    </div>
    {facts.length > 0 && <FactList facts={facts.slice(0, 4)} />}
    {facts.length > 4 && <details>
      <summary>Все характеристики</summary>
      <FactList facts={facts.slice(4)} />
    </details>}
    {feedStatus && <p className="muted">{feedStatus}</p>}
    {priceText && feed !== false && <p className="sl-price">
      <strong>{priceText}</strong>
      <span>Цена в выгрузке</span>
    </p>}
    {priceText && feed === false && <p className="sl-price">
      <span>{priceText}</span>
      <span>Справочно, не для заказа</span>
    </p>}
    {!priceText && <p className="muted">Цена требует уточнения</p>}
    {(href || onSelect || onStockInquiry) && <div className="sl-offer-actions">
      {href && <a href={href} target="_blank" rel="noreferrer">Карточка в каталоге</a>}
      {onSelect && <button type="button" className="secondary" aria-pressed={selected}
        onClick={onSelect}>{selected ? 'Выбран для вопроса' : 'Уточнить по варианту'}</button>}
      {onStockInquiry && <AvailabilityInquiry available={offer.available} onRequest={onStockInquiry} />}
    </div>}
  </article>;
}

function isCatalogReference(source: Source) {
  return source.kind === undefined && typeof source.offer_id === 'string' && source.offer_id.trim()
    && typeof source.revision === 'string' && source.revision.trim() && sourceUrl(source.url);
}

function AnswerSources({ sources, offers, comparisonOptions, referenceCards }: {
  sources: Source[];
  offers: Offer[];
  comparisonOptions?: CatalogComparison['options'];
  referenceCards?: boolean;
}) {
  const references = sources.filter(source => {
    if (!source.offer_id && !sourceUrl(source.url)) return false;
    return !source.url || !offers.some(offer =>
      offer.offer_id === source.offer_id && sourceUrl(offer.url) === sourceUrl(source.url));
  });
  const revision = sources.find(source => source.revision)?.revision;
  if (!references.length && !revision) return null;
  const pairedOptions = comparisonOptions?.length === 2 && sources.length === 2 && references.length === 2
    && references[0].offer_id !== references[1].offer_id && references[0].revision
    && references.every(source => source.kind !== 'knowledge' && source.offer_id
      && source.revision === references[0].revision && sourceUrl(source.url))
    ? comparisonOptions
    : undefined;
  const catalogCards = referenceCards && references.some(isCatalogReference);
  return <details className="sl-sources">
    <summary>{catalogCards ? 'Справочные карточки каталога' : 'Источники ответа'}</summary>
    <ul>
      {references.map((source, index) => {
        const href = sourceUrl(source.url);
        const position = pairedOptions?.[index]?.position;
        const label = source.kind === 'knowledge' ? 'Справка Softline'
          : source.offer_id
            ? (catalogCards && isCatalogReference(source)
              ? `Артикул ${source.offer_id}`
              : position !== undefined
                ? `Вариант ${position} · Каталог · ${source.offer_id}`
                : `Каталог · ${source.offer_id}`)
            : 'Страница источника';
        return <li key={index}>{href ? <a href={href} target="_blank" rel="noreferrer">{label}</a> : label}</li>;
      })}
      {revision && <li>{sources.some(source => source.kind === 'knowledge') ? 'Версия справки' : 'Ревизия каталога'} {revision}</li>}
    </ul>
    <CatalogSourceFacts sources={sources} sourceUrl={sourceUrl} />
  </details>;
}

function validComparison(comparison?: CatalogComparison): comparison is CatalogComparison {
  return Array.isArray(comparison?.options) && comparison.options.length === 2
    && comparison.options.every(option => Number.isInteger(option?.position) && option.position > 0
      && typeof option.name === 'string')
    && comparison.options[0].position !== comparison.options[1].position
    && Array.isArray(comparison.fields) && comparison.fields.length > 0
    && comparison.fields.every(field => typeof field?.label === 'string'
      && (field.left === null || typeof field.left === 'string') && (field.right === null || typeof field.right === 'string'));
}

function ComparisonTable({ options, fields }: CatalogComparison) {
  return <table className="sl-comparison">
    <caption>Сравнение по каталогу</caption>
    <thead><tr>
      <th scope="col">Характеристика</th>
      {options.map(option => <th scope="col" key={option.position}>
        Вариант {option.position}<span>{option.name}</span>
      </th>)}
    </tr></thead>
    <tbody>{fields.map(({ label, left, right }) => <tr key={label}>
      <th scope="row">{label}</th>
      <td>{left ?? 'Не подтверждено'}</td>
      <td>{right ?? 'Не подтверждено'}</td>
    </tr>)}</tbody>
  </table>;
}

function selectedId(state: unknown) {
  if (state && typeof state === 'object' && 'selected_offer_id' in state
    && typeof state.selected_offer_id === 'string') return state.selected_offer_id;
}

function clearSelectedOffer(current: unknown) {
  if (!current || typeof current !== 'object' || Array.isArray(current)) return current;
  const record = current as Record<string, unknown>;
  if (typeof record.selected_offer_id !== 'string') return current;
  return { ...record, selected_offer_id: null };
}

function candidateIds(state: unknown): unknown[] {
  return state && typeof state === 'object' && 'candidate_ids' in state && Array.isArray(state.candidate_ids)
    ? state.candidate_ids : [];
}

function candidatePosition(state: unknown, offerId: string): number | undefined {
  const index = candidateIds(state).indexOf(offerId);
  return index >= 0 ? index + 1 : undefined;
}

function AnswerOrigin({ response }: { response: Consultation }) {
  const info = response.telemetry;
  if (!info) return null;
  if (['model_fallback', 'api_degraded', 'open_weight_degraded'].includes(info.mode ?? '')) {
    return <p className="muted">Ответ подготовлен по локальным данным в резервном режиме.</p>;
  }
  if (!response.sources?.some(source => source.revision && sourceUrl(source.url))) return null;
  if (info.answer_assembly === 'server_from_native_check') {
    return <p className="muted">Модель запросила проверку условий. Вывод составлен по данным карточки.</p>;
  }
  if (info.mode === 'catalog_verified_fact') {
    return <p className="muted">Значение взято из актуальной карточки каталога.</p>;
  }
  if (info.mode === 'reviewed_memory' || info.mode === 'reviewed_knowledge') {
    return <p className="muted">Использованы сведения, подтверждённые менеджером.</p>;
  }
  return info.model_applied ? <p className="muted">Факты сверены с источниками.</p> : null;
}

function hasComparableOffers(turn?: Turn): boolean {
  if (!turn || turn.restored || turn.response.comparison || turn.response.offers.length !== 2) return false;
  const [left, right] = turn.response.offers;
  const ids = candidateIds(turn.response.state);
  return ids.length === 2 && left.offer_id !== right.offer_id && ids.includes(left.offer_id) && ids.includes(right.offer_id);
}

function comparisonAspectMessage(options: CatalogComparison['options'], aspect: string) {
  const [left, right] = options;
  return `Сравните варианты ${left.position} и ${right.position} ${aspect}`;
}

export function SoftlineChat() {
  const [turns, setTurns] = useState<Turn[]>([]);
  const [draft, setDraft] = useState('');
  const [state, setState] = useState<unknown>(undefined);
  const [selection, setSelection] = useState<Offer | null>(null);
  const [catalogCount, setCatalogCount] = useState<number>();
  const [explicitSelection, setExplicitSelection] = useState<string>();
  const [pendingSelection, setPendingSelection] = useState<string>();
  const [sending, setSending] = useState(false);
  const [restoring, setRestoring] = useState(false);
  const [erasing, setErasing] = useState(false);
  const [erased, setErased] = useState(false);
  const [dialogueErased, setDialogueErased] = useState(false);
  const [eraseArmed, setEraseArmed] = useState(false);
  const [error, setError] = useState('');
  const [journalEnabled, setJournalEnabled] = useState(false);
  const [agentProgress, setAgentProgress] = useState(false);
  const [sessionContinuationEnabled, setSessionContinuationEnabled] = useState(false);
  const [sessionMemoryEnabled, setSessionMemoryEnabled] = useState(false);
  const [sessionMemoryWorker, setSessionMemoryWorker] = useState(false);
  const [quoteEnabled, setQuoteEnabled] = useState(false);
  const [quoteReceiptId, setQuoteReceiptId] = useState(readStoredQuoteRequestId);
  const [quoteLinkEpoch, setQuoteLinkEpoch] = useState(0);
  const [memory, setMemory] = useState<MemoryStatus | null>(null);
  const input = useRef<HTMLTextAreaElement>(null);
  const transcript = useRef<HTMLDivElement>(null);
  const inFlight = useRef(false);
  const journalReady = useRef(false);
  const [historyVersion, setHistoryVersion] = useState(0);
  const [lateWaiting, setLateWaiting] = useState(false);
  const lateWatch = useRef(0);
  const sessionId = useRef<string>();
  useEffect(() => () => { lateWatch.current += 1; }, []);
  const pendingRequest = useRef<{ id?: string; message: string; offerId?: string; eventId?: string }>();
  const epoch = useRef(0);
  const memoryRead = useRef<{ id: string; token: number }>();
  const sessionMemoryEnabledRef = useRef(false);
  sessionMemoryEnabledRef.current = sessionMemoryEnabled;

  useEffect(() => {
    void api<{ catalog?: { count?: number }; features?: {
      journal?: boolean; session_continuation?: boolean; session_memory?: boolean; session_memory_worker?: boolean; quote?: boolean;
      catalog_agent?: string;
    } }>('/api/health')
      .then(health => {
        const count = health.catalog?.count;
        if (typeof count === 'number' && Number.isSafeInteger(count) && count >= 0) setCatalogCount(count);
        setSessionContinuationEnabled(health.features?.session_continuation === true);
        setSessionMemoryEnabled(health.features?.session_memory === true);
        setSessionMemoryWorker(health.features?.session_memory_worker === true);
        setQuoteEnabled(health.features?.quote === true);
        setJournalEnabled(health.features?.journal === true);
        setAgentProgress(health.features?.catalog_agent === 'configured');
      })
      .catch(() => {});
  }, []);

  async function restoreSession(saved: string, switching: boolean) {
    let token = ++epoch.current;
    if (!switching) sessionId.current = saved;
    setRestoring(true);
    try {
      await api('/api/softline/journal/bootstrap', undefined, 3000);
      if (token !== epoch.current) return;
      journalReady.current = true;
      const sessionPath = `/api/softline/journal/sessions/${saved}`;
      const events = await api<JournalEvent[]>(sessionPath, undefined, 4000);
      if (token !== epoch.current) return;
      if (!Array.isArray(events)) throw new Error('Нет данных диалога');
      const restored = turnsFromJournalEvents(events);
      if (!restored.length) {
        if (switching) {
          setError('Выбранный диалог больше недоступен.');
          return;
        }
        if (!switching && readPending()?.session === saved) return;  // ответ ещё не сохранён: сессию не теряем
        sessionId.current = undefined;
        clearStoredSessionId();
        return;
      }
      if (switching) {
        reset();
        token = epoch.current;
        sessionId.current = saved;
        writeStoredSessionId(saved);
        setRestoring(true);
      }
      const history = restored.map(turn => ({ ...turn, restored: true }));
      setTurns(history);
      setState(undefined);
      setSelection(null);
      setExplicitSelection(undefined);
      setPendingSelection(undefined);
      void refreshMemory(saved, token);
      const newest = events[0];
      const clientEvent = events.find(event => event.outcome !== 'manager_reply' && event.actor_role !== 'manager') ?? newest;
      if (!sessionContinuationEnabled || typeof newest?.event_id !== 'string'
        || typeof clientEvent?.question !== 'string' || !clientEvent.question.trim()) return;
      const continuation = await api<SessionContinuation | null>(`${sessionPath}/continuation`, undefined, 4000);
      if (token !== epoch.current || sessionId.current !== saved || continuation?.event_id !== newest.event_id) return;
      const context = continuation.state;
      if (!context || typeof context !== 'object' || Array.isArray(context)) return;
      setState({ ...context, candidate_ids: [], selected_offer_id: null });
      if (Array.isArray(continuation.actions)) {
        const last = history[history.length - 1];
        setTurns([...history.slice(0, -1), { ...last, response: { ...last.response, actions: continuation.actions } }]);
      }
    } catch {
      if (token !== epoch.current) return;
      if (switching) setError('Не удалось полностью загрузить выбранный диалог.');
    } finally {
      if (token === epoch.current) setRestoring(false);
    }
  }

  useEffect(() => {
    if (!journalEnabled || inFlight.current || epoch.current !== 0) return;
    const saved = readStoredSessionId();
    if (saved) void restoreSession(saved, false).then(() => resumePending(saved));
  }, [journalEnabled, sessionMemoryEnabled, sessionContinuationEnabled]);

  async function resumePending(saved: string) {
    const pending = readPending();
    if (!pending || pending.session !== saved || sessionId.current !== saved || inFlight.current) return;
    const token = epoch.current;
    pendingRequest.current = { id: pending.id, message: '' };
    watchLateAnswer(pending.id, saved, undefined, token, pending.at);
  }

  useEffect(() => {
    if (!journalEnabled || restoring) return;
    let stopped = false;
    const pull = () => {
      if (stopped || document.visibilityState !== 'visible' || inFlight.current) return;
      const id = sessionId.current;
      if (!isSessionUuid(id)) return;
      void (async () => {
        try {
          const events = await api<JournalEvent[]>(`/api/softline/journal/sessions/${id}`, undefined, 4000);
          if (stopped || sessionId.current !== id || inFlight.current) return;
          const replies = events.filter((event): event is JournalEvent & { event_id: string; answer: string } =>
            (event.outcome === 'manager_reply' || event.actor_role === 'manager')
            && typeof event.event_id === 'string'
            && typeof event.answer === 'string'
            && event.answer.trim() !== '');
          if (!replies.length) return;
          setTurns(previous => {
            const known = new Set(previous.flatMap(turn => turn.managerEventId ? [turn.managerEventId] : []));
            const added = replies.filter(event => !known.has(event.event_id)).reverse();
            if (!added.length) return previous;
            return [...previous, ...added.map(event => ({
              message: '',
              manager: true,
              managerEventId: event.event_id,
              replyToEventId: event.reply_to_event_id,
              response: { answer: event.answer, state: undefined, offers: [] as [] },
            }))];
          });
        } catch {
          // An open tab retries on the next tick. Reload still restores the reply.
        }
      })();
    };
    document.addEventListener('visibilitychange', pull);
    window.addEventListener('focus', pull);
    const timer = window.setInterval(pull, 5000);
    return () => {
      stopped = true;
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', pull);
      window.removeEventListener('focus', pull);
    };
  }, [journalEnabled, restoring]);

  useEffect(() => {
    const log = transcript.current;
    if (!log) return;
    const last = log.lastElementChild;
    log.scrollTop = last instanceof HTMLElement ? last.offsetTop : log.scrollHeight;
  }, [turns, sending, restoring]);

  useEffect(() => {
    if (!sessionMemoryEnabled || (memory?.state !== 'pending' && memory?.state !== 'running')) return;
    const onReturn = () => {
      if (document.visibilityState !== 'visible' || inFlight.current) return;
      const id = sessionId.current;
      if (!isSessionUuid(id)) return;
      void refreshMemory(id, epoch.current);
    };
    document.addEventListener('visibilitychange', onReturn);
    window.addEventListener('focus', onReturn);
    return () => {
      document.removeEventListener('visibilitychange', onReturn);
      window.removeEventListener('focus', onReturn);
    };
  }, [sessionMemoryEnabled, memory?.state]);

  async function refreshMemory(id: string, token: number) {
    if (!sessionMemoryEnabledRef.current || !isSessionUuid(id)) return;
    if (token !== epoch.current || sessionId.current !== id) return;
    if (memoryRead.current?.id === id && memoryRead.current.token === token) return;
    const request = { id, token };
    memoryRead.current = request;
    try {
      const status = parseMemoryStatus(
        await api(`/api/softline/journal/sessions/${id}/memory`),
      );
      if (sessionMemoryEnabledRef.current && token === epoch.current && sessionId.current === id) {
        setMemory(status);
      }
    } catch {
      // Keep the last known state so a later return can retry a temporary error.
    } finally {
      if (memoryRead.current === request) memoryRead.current = undefined;
    }
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    void send(draft);
  }

  async function send(text: string, origin: 'composer' | 'goal' | 'offer-question' = 'composer',
    card?: { offerId: string; eventId: string }, onAnswer?: (answer?: string) => void) {
    const message = text.trim();
    if (!message || inFlight.current || restoring || erasing || dialogueErased) return;
    const goalAction = origin === 'goal';
    const offerQuestion = origin === 'offer-question';
    const offerId = card?.offerId ?? (goalAction ? undefined : offerQuestion ? questionOfferId : pendingSelection);
    if (offerQuestion && !offerId) return;
    const requestState = goalAction ? clearSelectedOffer(state) : state;
    const token = ++epoch.current;
    inFlight.current = true;
    if (goalAction) {
      setState(requestState);
      setSelection(null);
      setExplicitSelection(undefined);
      setPendingSelection(undefined);
    } else if (offerQuestion) {
      setPendingSelection(offerId);
    }
    setMemory(null);
    setSending(true);
    setError('');
    setErased(false);
    setEraseArmed(false);
    try {
      if (journalEnabled) {
        if (!isSessionUuid(sessionId.current)) {
          sessionId.current = crypto.randomUUID?.();
        }
        if (isSessionUuid(sessionId.current)) {
          writeStoredSessionId(sessionId.current);
        }
        if (pendingRequest.current?.message !== message || pendingRequest.current?.offerId !== offerId
          || pendingRequest.current?.eventId !== card?.eventId) {
          pendingRequest.current = { id: crypto.randomUUID?.(), message, offerId, eventId: card?.eventId };
        }
        if (isSessionUuid(sessionId.current) && pendingRequest.current?.id) {
          writePending({ session: sessionId.current, id: pendingRequest.current.id, at: Date.now() });
        }
        if (!journalReady.current) {
          try {
            await api('/api/softline/journal/bootstrap', undefined, 3000);
            journalReady.current = true;
          } catch {
            // The protected page may already have established the cookie.
          }
        }
        if (token !== epoch.current) return;
      }
      const result = await api<Consultation>('/api/softline/consult', {
        message,
        ...(journalEnabled && isSessionUuid(sessionId.current)
          ? { session_id: sessionId.current, request_id: pendingRequest.current?.id }
          : {}),
        ...(requestState !== undefined ? { state: requestState } : {}),
        ...(offerId ? { selected_offer_id: offerId } : {}),
        ...(card ? { expected_event_id: card.eventId } : {}),
      }, 55000);
      if (token !== epoch.current) return;
      if (!result || typeof result.answer !== 'string' || !Array.isArray(result.offers)) {
        throw new ApiError(0, 'Не удалось прочитать ответ. Повторите отправку.');
      }
      clearPending();
      setTurns(previous => [...previous, { message, response: result }]);
      onAnswer?.(result.answer);
      if (result.journal?.status === 'saved') setHistoryVersion(value => value + 1);
      setState(result.state);
      const id = selectedId(result.state);
      setSelection(result.offers.find(offer => offer.offer_id === id)
        ?? (!goalAction && selection?.offer_id === id ? selection : null));
      if (id !== explicitSelection) setExplicitSelection(undefined);
      setPendingSelection(undefined);
      pendingRequest.current = undefined;
      setDraft('');
      if (result.journal?.status === 'unavailable') {
        setError('Ответ получен, но запись в журнал временно недоступна.');
      }
      if (journalEnabled && isSessionUuid(sessionId.current)) {
        void refreshMemory(sessionId.current, token);
      }
    } catch (reason) {
      if (token !== epoch.current) return;
      if (isErasedDialogue(reason)) {
        reset({ keepDraft: true });
        setError(erasedDialogueDetail);
        setDialogueErased(true);
        return;
      }
      if (reason instanceof ApiError && reason.status === 0 && journalEnabled
        && pendingRequest.current?.id && isSessionUuid(sessionId.current)) {
        // Сервер мог сохранить ответ после обрыва: ждём его в журнале с тем же request_id.
        setError('');
        watchLateAnswer(pendingRequest.current.id, sessionId.current, message, token, Date.now(), onAnswer);
        return 'waiting' as const;
      }
      if (!(reason instanceof ApiError) || (reason.status !== 0 && reason.status !== 409)) clearPending();
      setError(reason instanceof ApiError && reason.status === 503
        ? 'Поиск временно недоступен. Повторите попытку после загрузки каталога.'
        : errorText(reason));
    } finally {
      if (token === epoch.current) {
        inFlight.current = false;
        setSending(false);
        input.current?.focus({ preventScroll: true });
      }
    }
  }

  function watchLateAnswer(requestId: string, session: string, knownMessage: string | undefined, token: number,
    startedAt = Date.now(), onAnswer?: (answer?: string) => void) {
    const run = ++lateWatch.current;
    setLateWaiting(true);
    let completedSeen = 0;
    const alive = () => run === lateWatch.current && token === epoch.current
      && sessionId.current === session && pendingRequest.current?.id === requestId;
    const stop = (failure?: string) => {
      if (run !== lateWatch.current) return;
      clearPending();
      setLateWaiting(false);
      onAnswer?.();
      if (failure) setError(failure);
    };
    const show = async (hit: JournalEvent) => {
      const message = knownMessage ?? (typeof hit.question === 'string' ? hit.question : '');
      let full: Consultation | undefined;
      try {
        const receipt = await api<Consultation>(
          `/api/softline/journal/sessions/${session}/requests/${requestId}`, undefined, 4000);
        if (receipt && typeof receipt.answer === 'string' && Array.isArray(receipt.offers)) full = receipt;
      } catch { /* старая база: используем чтение журнала */ }
      if (!alive()) return stop();
      if (full) {
        setTurns(previous => [...previous, { message, response: full! }]);
        setState(full.state);
        const chosen = selectedId(full.state);
        setSelection(full.offers.find(offer => offer.offer_id === chosen) ?? null);
        setExplicitSelection(undefined);
        setPendingSelection(undefined);
        if (full.journal?.status === 'saved') void refreshMemory(session, token);
      } else {
        setTurns(previous => [...previous, { message, restored: true,
          response: { answer: hit.answer as string, state: undefined, offers: [] as [] } }]);
      }
      onAnswer?.(full?.answer ?? hit.answer as string);
      pendingRequest.current = undefined;
      setDraft('');
      setError('');
      setHistoryVersion(value => value + 1);
      stop();
    };
    const tick = async () => {
      if (!alive()) return stop();
      if (Date.now() - startedAt > PENDING_TTL_MS) {
        return stop('Ответ пока не получен. Повторите отправку: тот же запрос не будет продублирован.');
      }
      if (document.visibilityState === 'visible' && !inFlight.current) {
        try {
          const events = await api<JournalEvent[]>(`/api/softline/journal/sessions/${session}`, undefined, 4000);
          if (!alive()) return stop();
          const hit = Array.isArray(events) ? events.find(event => event?.request_id === requestId
            && event.outcome !== 'manager_reply' && event.actor_role !== 'manager'
            && typeof event.answer === 'string' && event.answer !== '') : undefined;
          if (hit) return void await show(hit);
          // Ответа в журнале нет: продолжаем ждать, только пока сервер подтверждает pending.
          const progress = await api<{ status: string }>(
            `/api/softline/journal/sessions/${session}/requests/${requestId}/progress`, undefined, 4000)
            .catch((reason: unknown) => (reason instanceof ApiError && reason.status === 404 ? { status: 'missing' }
              : reason instanceof ApiError && [401, 403, 409, 428].includes(reason.status) ? { status: 'closed' }
              : { status: 'unreachable' }));
          if (!alive()) return stop();
          if (progress.status === 'indeterminate') {
            return stop('Обработка прервалась. Повторите отправку: тот же запрос не будет продублирован.');
          }
          if (progress.status === 'missing' || progress.status === 'closed') return stop();
          if (progress.status === 'completed' && ++completedSeen > 3) {
            return stop('Ответ получен сервером, но не найден в истории. Обновите диалог.');
          }
        } catch (reason) {
          if (reason instanceof ApiError && [401, 404, 409].includes(reason.status)) return stop();
        }
      }
      window.setTimeout(() => void tick(), 3000);
    };
    window.setTimeout(() => void tick(), 3000);
  }

  function reset(options?: { keepDraft?: boolean }) {
    discardQuoteReceiptLink();
    setQuoteReceiptId(undefined);
    setQuoteLinkEpoch(value => value + 1);
    const keptDraft = options?.keepDraft ? draft : '';
    epoch.current += 1;
    lateWatch.current += 1;
    setLateWaiting(false);
    inFlight.current = false;
    sessionId.current = undefined;
    pendingRequest.current = undefined;
    clearPending();
    clearStoredSessionId();
    setMemory(null);
    setTurns([]);
    setDraft(keptDraft);
    setState(undefined);
    setSelection(null);
    setExplicitSelection(undefined);
    setPendingSelection(undefined);
    setError('');
    setSending(false);
    setRestoring(false);
    setErased(false);
    setDialogueErased(false);
    setEraseArmed(false);
    input.current?.focus();
  }

  function recoverErasedDialogue() {
    if (!dialogueErased || inFlight.current || restoring) return;
    setDialogueErased(false);
    setError('');
    input.current?.focus();
  }

  async function eraseHistory() {
    const id = sessionId.current;
    if (!eraseArmed || !journalEnabled || !isSessionUuid(id) || inFlight.current || restoring || !turns.length) return;

    inFlight.current = true;
    setErasing(true);
    setError('');
    try {
      const result = await api<{ deleted: number }>(`/api/softline/journal/sessions/${id}`, undefined, 10000, 'DELETE');
      if (!result || !Number.isInteger(result.deleted) || result.deleted < 0) {
        throw new ApiError(0, 'Сервер не подтвердил удаление.');
      }
      reset();
      setErased(true);
      setHistoryVersion(value => value + 1);
    } catch {
      setError('Не удалось подтвердить удаление истории. Повторите попытку.');
    } finally {
      inFlight.current = false;
      setErasing(false);
    }
  }

  function choose(offer: Offer) {
    if (inFlight.current) return;
    setSelection(offer);
    setExplicitSelection(offer.offer_id);
    setPendingSelection(offer.offer_id);
    setError('');
    input.current?.focus();
  }

  function clearOfferSelection() {
    if (inFlight.current) return;
    setSelection(null);
    setExplicitSelection(undefined);
    setPendingSelection(undefined);
    setState((current: unknown) => clearSelectedOffer(current));
    // The failed journal id stays only for the same message and pending offer.
    // Clearing the chosen offer changes that request, so the next send must not reuse it.
    pendingRequest.current = undefined;
    input.current?.focus();
  }

  const memoryLabel = sessionMemoryEnabled ? memoryStatusLabel(memory) : undefined;
  const busy = sending || restoring || erasing;
  const currentSession = sessionId.current;
  const memorySession = sessionMemoryEnabled && isSessionUuid(currentSession)
    ? { id: currentSession, epoch: epoch.current } : undefined;
  const canErase = journalEnabled && isSessionUuid(sessionId.current) && turns.length > 0;
  const latestTurn = turns.at(-1);
  const canCompare = hasComparableOffers(latestTurn) && !busy && !dialogueErased && !draft.trim();
  const canRefineComparison = Boolean(latestTurn && !latestTurn.restored
    && validComparison(latestTurn.response.comparison)) && !busy && !dialogueErased && !draft.trim();
  const questionOfferId = selection && selection.offer_id === explicitSelection
    && candidatePosition(state, selection.offer_id) !== undefined ? selection.offer_id : undefined;
  const showQuote = Boolean(latestTurn?.response.features?.quote) || (quoteEnabled && Boolean(quoteReceiptId));
  const actions = Array.isArray(latestTurn?.response.actions)
    ? latestTurn.response.actions.filter(action =>
        typeof action?.label === 'string' && action.label.trim()
        && typeof action.message === 'string' && action.message.trim() && action.message.length <= 1000).slice(0, 6)
    : [];

  return <main className={`sl-page sl-client-workspace${turns.length ? ' sl-has-turns' : ''}`}>
    <div className="sl-topbar">
      <a className="sl-wordmark" href="#sl-conversation" aria-label="Softline — к текущей консультации">
        <BrandMark className="sl-brand-mark" />
      </a>
      <nav aria-label="Рабочие места">
        <a href="#sl-conversation" aria-current="page">Консультация</a>
        <a href="/softline?catalog=demo">Демокаталог</a>
        {quoteEnabled && <a href="/softline?manager=quote" target="_blank" rel="noopener noreferrer">Кабинет менеджера <span aria-hidden="true">↗</span></a>}
      </nav>
    </div>
    <header className="sl-heading">
      <div>
        <h1>Подбор программного обеспечения</h1>
        <p>Найдите нужную версию или опишите задачу. Консультант поможет подобрать варианты и покажет источники.</p>
      </div>
      {catalogCount !== undefined && <aside className="sl-catalog-count" aria-label="Размер подключённого каталога">
        <div className="sl-catalog-sheets" aria-hidden="true"><i></i><i></i><i></i></div>
        <div><strong>{catalogCount.toLocaleString('ru-RU')}</strong><span>Позиций в каталоге</span></div>
      </aside>}
    </header>

    <section id="sl-conversation" className="sl-chat" aria-label="Подбор по каталогу">
      <header className="sl-chat-header">
        <h2><span className="sl-chat-dot" aria-hidden="true"></span>Чат с консультантом</h2>
        <div className="sl-chat-actions">
          {canErase && (eraseArmed ? (
            <div className="sl-chat-actions sl-erase-confirm" role="group" aria-label="Подтверждение удаления истории">
              <span id="sl-erase-note">Удалить историю чата и сводку? Отправленные заявки на КП хранятся отдельно.</span>
              <button type="button" className="sl-reset" disabled={busy} aria-describedby="sl-erase-note"
                onClick={eraseHistory}>{erasing ? 'Удаляем…' : 'Удалить'}</button>
              <button type="button" className="sl-reset secondary" disabled={busy}
                onClick={() => setEraseArmed(false)}>Отмена</button>
            </div>
          ) : <button type="button" className="sl-reset secondary" disabled={busy}
            onClick={() => setEraseArmed(true)}>Удалить историю</button>)}
          {!dialogueErased && (turns.length > 0 || draft || restoring || quoteReceiptId) && <button type="button" className="sl-reset secondary"
            disabled={sending || erasing} onClick={() => { if (!inFlight.current) reset(); }}>Новый диалог</button>}
        </div>
      </header>
      {journalEnabled && <DialogHistory activeId={currentSession} disabled={busy || Boolean(draft.trim())}
        version={historyVersion} onSelect={id => void restoreSession(id, true)} />}
      {erased && <p className="muted" role="status">Сохранённая история удалена.</p>}
      {agentProgress && sending && sessionId.current && pendingRequest.current?.id &&
        <ConsultActivity key={pendingRequest.current.id} session={sessionId.current} request={pendingRequest.current.id} />}
      {lateWaiting && <p className="muted" role="status" data-late-wait="pending">
        Ответ ещё готовится. Он появится в этом диалоге, повторно отправлять запрос не нужно.</p>}
      {memoryLabel && <p className="sl-memory-status" role="status" data-memory-state={memory?.state}>{memoryLabel}</p>}
      {memorySession && memory && isSessionUuid(memory.watermark_event_id) && <SessionFinishControls
        key={`${memorySession.id}:${memory.watermark_event_id}`}
        sessionId={memorySession.id}
        status={memory}
        disabled={busy || dialogueErased}
        automatic={sessionMemoryWorker}
        onUpdate={next => {
          if (epoch.current === memorySession.epoch && sessionId.current === memorySession.id) setMemory(next);
        }}
        onRefresh={() => void refreshMemory(memorySession.id, memorySession.epoch)}
      />}
      <div className="sl-log" role="log" aria-label="История консультации"
        aria-busy={busy} ref={transcript}>
        {turns.length === 0 && !restoring && <div className="sl-starters">
          {starterPrompts.map((starter, index) => <button type="button" className="secondary sl-starter"
            key={starter.title} disabled={sending} onClick={() => {
              const isJuryDemo = document.querySelector('[data-softline-jury="synthetic-r610"]') !== null;
              setDraft(isJuryDemo ? starter.demoPrompt : starter.prompt);
              input.current?.focus();
            }}>
            <span className={`sl-starter-icon sl-starter-icon-${index}`} aria-hidden="true">{index === 2 ? '?' : null}</span>
            <strong>{starter.title}</strong>
            <span>{starter.hint}</span>
            <i className="sl-card-arrow" aria-hidden="true">↗</i>
          </button>)}
        </div>}
        {restoring && <p className="sl-wait" role="status">Загружаем сохранённую историю…</p>}
        {turns.map(({ message, response, restored, manager }, index) => <div className="sl-turn" key={index}>
          {message ? <p className="sl-user-message">{message}</p> : null}
          <div className="sl-answer">
            {manager && <p>Ответ менеджера</p>}
            {!manager && response.journal?.status === 'saved' && response.journal.manager_request && response.journal.event_id
              && !turns.some(turn => turn.manager && turn.replyToEventId === response.journal?.event_id)
              && <p className="muted" role="status" data-manager-wait="pending">
                Вопрос передан менеджеру. Ответ появится в этом чате, страницу обновлять не нужно.</p>}
            {validComparison(response.comparison) ? <>
              <ComparisonTable {...response.comparison} />
              {index === turns.length - 1 && canRefineComparison && <div
                className="sl-chat-actions sl-comparison-actions" role="group"
                aria-label="Уточнения сравнения">
                {comparisonAspects.map(({ label, aspect }) => {
                  const message = comparisonAspectMessage(response.comparison!.options, aspect);
                  return <button type="button" className="secondary" key={aspect}
                    onClick={() => {
                      if (inFlight.current) return;
                      setDraft(message);
                      void send(message, 'goal');
                    }}>{label}</button>;
                })}
              </div>}
            </> : response.answer ? <p>{response.answer}</p> : <p className="muted">Ответ в журнале не сохранён.</p>}
            {index === turns.length - 1 && !busy && !dialogueErased && !draft.trim() && actions.length > 0
              && <div className="sl-chat-actions" role="group" aria-label="Уточнения для подбора">
                {actions.map(action => {
                  const matches = choiceMatches(action);
                  return <button type="button" className={matches.length ? 'secondary sl-choice-preview' : 'secondary'}
                    key={action.message} onClick={() => {
                      if (inFlight.current) return;
                      setDraft(action.message);
                      void send(action.message, 'goal');
                    }}>
                    {action.label}
                    {matches.length > 0 && <span className="sl-choice-items">
                      <span>{matches.length === 1 ? '1 позиция' : matches.length < 5 ? matches.length + ' позиции' : matches.length + ' позиций'}</span>
                      {matches.slice(0, 2).map(item => <span key={item.id}>{item.name}</span>)}
                      {matches.length > 2 && <span>и ещё {matches.length - 2}</span>}
                    </span>}
                  </button>;
                })}
              </div>}
            {!response.comparison && response.offers.length > 0 && <div className="sl-offers" aria-label="Варианты из каталога">
              {response.offers.map(offer => {
                const position = index === turns.length - 1 && !restored && !busy && !dialogueErased
                  ? candidatePosition(response.state, offer.offer_id) : undefined;
                const event = response.journal?.status === 'saved' ? response.journal.event_id : undefined;
                return <OfferCard key={offer.offer_id} offer={offer} position={position}
                  selected={selection?.offer_id === offer.offer_id}
                  onStockInquiry={position !== undefined && journalEnabled && quoteEnabled && event && !draft.trim()
                    ? () => void send(AVAILABILITY_INQUIRY, 'composer', { offerId: offer.offer_id, eventId: event }) : undefined}
                  onSelect={position === undefined ? undefined : () => choose(offer)} />;
              })}
            </div>}
            {index === turns.length - 1 && canCompare && <div className="sl-chat-actions">
              <button type="button" className="secondary" onClick={() => {
                if (inFlight.current) return;
                const message = 'Сравните варианты';
                setDraft(message);
                void send(message, 'goal');
              }}>Сравнить варианты</button>
            </div>}
            {index === turns.length - 1 && <CompareOfferPair
              key={response.offers.map(offer => offer.offer_id).join('|')}
              offers={response.offers.map(offer => ({ position: candidatePosition(response.state, offer.offer_id) }))}
              candidateCount={candidateIds(response.state).length}
              active={!restored}
              disabled={busy || dialogueErased || Boolean(draft.trim())}
              onCompare={message => {
                if (inFlight.current) return;
                setDraft(message);
                void send(message, 'goal');
              }} />}
            <AnswerSources sources={response.sources ?? []}
              offers={response.comparison ? [] : response.offers}
              comparisonOptions={!restored && validComparison(response.comparison)
                ? response.comparison.options : undefined}
              referenceCards={!restored && response.path === 'B' && !response.comparison && response.offers.length === 0
                && (response.status === 'clarify' || response.status === 'unknown')} />
            {!restored && validAssessment(response.assessment)
              && <AssessmentPanel assessment={response.assessment} sources={response.sources ?? []}
                onClarify={message => { setDraft(message); input.current?.focus(); }} />}
            {Boolean(response.documentation?.length) && <ul className="sl-sources">
              {response.documentation?.map(reference => {
                const href = sourceUrl(reference.url);
                return href && <li key={href}><a href={href} target="_blank" rel="noreferrer">{reference.title}</a></li>;
              })}
            </ul>}
            <AnswerOrigin response={response} />
            <AnswerTrace observations={response.telemetry?.tool_observations} />
          </div>
        </div>)}
        {sending && <p className="sl-wait" role="status">Ищем по каталогу…</p>}
      </div>
      <form className="sl-composer" onSubmit={submit}>
        {selection && <div className="sl-selection sl-offer-actions">
          <span>Вопрос о варианте <strong>{selection.name}</strong></span>
          <button type="button" className="secondary" disabled={busy} onClick={clearOfferSelection}>Снять выбор</button>
        </div>}
        {questionOfferId && !busy && !dialogueErased && !draft.trim()
          && <div className="sl-selection sl-offer-actions" role="group" aria-label="Вопросы по выбранному варианту">
            {offerQuestions.map(({ label, message }) => <button type="button" className="secondary"
              key={label} onClick={() => {
                if (inFlight.current) return;
                setDraft(message);
                void send(message, 'offer-question');
              }}>{label}</button>)}
          </div>}
        {error && <p className="error" role="alert">{error}</p>}
        {dialogueErased && <button type="button" className="sl-reset" disabled={busy}
          onClick={recoverErasedDialogue}>Начать новый диалог</button>}
        <BrowserCall key={quoteLinkEpoch} disabled={busy || dialogueErased || lateWaiting || !!draft.trim()}
          onFinal={async (text, onAnswer) => {
            if (inFlight.current) return false;
            setDraft(text);
            return await send(text, 'composer', undefined, onAnswer) === 'waiting';
          }} />
        <div className="sl-composer-row">
          <textarea aria-label="Сообщение" ref={input}
            placeholder={selection ? 'Что уточнить о выбранном варианте?' : 'Название продукта или задача…'}
            value={draft} onChange={event => setDraft(event.target.value)} readOnly={busy}
            onKeyDown={event => {
              if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
                event.preventDefault();
                if (!dialogueErased) event.currentTarget.form?.requestSubmit();
              }
            }}
            maxLength={1000} rows={2} />
          <button type="submit" disabled={busy || dialogueErased || !draft.trim()}>Отправить</button>
        </div>
      </form>
      {journalEnabled && <p className="muted sl-privacy">Вопросы и ответы хранятся до 7 дней для контроля качества. Не вводите пароли или платёжные данные.</p>}
      {showQuote && <Suspense fallback={null}>
        <QuoteActions offer={selection}
          sessionId={journalEnabled && isSessionUuid(currentSession) ? currentSession : undefined}
          calculation={!latestTurn?.restored && !latestTurn?.manager ? latestTurn?.response.quote_calculation : undefined}
          history={turns.filter(turn => !turn.restored && !turn.manager && turn.message).map(turn => turn.message).slice(-8)}
          enabled linkEpoch={quoteLinkEpoch} onReceipt={setQuoteReceiptId} />
      </Suspense>}
    </section>
    <footer className="sl-prototype-credit">
      <BrandMark width={125} />
      <span>Конкурсный прототип · KERNEL PANIC</span>
    </footer>
  </main>;
}
