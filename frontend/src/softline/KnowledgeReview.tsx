import { useEffect, useRef, useState } from 'react';
import type { FormEvent } from 'react';
import { api, ApiError, errorText } from '../api';
import { ReviewSourceQueue } from './ReviewSourceQueue';
import { SourceComparison } from './SourceComparison';

const prefix = '/api/softline/knowledge/manager';

type ReviewContext = {
  title: string;
  source_url: string;
  suggested_answer: string;
  editable: boolean;
};

type CatalogFact = {
  sku: string;
  field: string;
  field_label: string;
  catalog_revision: string;
  status: 'matches' | 'changed' | 'unavailable';
  disagreement: boolean;
};

type Entry = {
  revision: string;
  expected_active_revision: string | null;
  status: 'draft' | 'published' | 'rejected' | 'superseded';
  source_url: string;
  record: { title: string; body: string };
  memory_candidate?: boolean;
  frequency?: number;
  catalog_fact?: CatalogFact;
  source_comparison?: unknown;
};

function provenanceText(entry: Entry): string {
  const fact = entry.catalog_fact;
  if (!fact) return '';
  const field = fact.field_label || fact.field;
  const standing = {
    matches: 'совпадает с текущим источником',
    changed: 'источник изменился',
    unavailable: 'источник недоступен',
  }[fact.status] ?? fact.status;
  const place = [
    fact.sku ? `Артикул ${fact.sku}` : '',
    field ? `поле ${field}` : '',
    fact.catalog_revision ? `ревизия ${fact.catalog_revision}` : '',
    standing,
  ].filter(Boolean).join(' · ');
  const lines = [place + '.'];
  if (fact.disagreement) {
    lines.push(fact.status === 'matches'
      ? 'Историческое расхождение: другая выгрузка той же ревизии сохранена рядом. Каталог при этом не заменён.'
      : 'Историческое расхождение относится к той же ревизии. Устаревшим считается только несовпадение с текущим источником.');
  }
  if (fact.status !== 'matches') {
    lines.push(entry.status === 'draft'
      ? 'Устаревший черновик не публикуется. Актуальная замена требует новой проверки.'
      : 'Прежняя запись остаётся доступной для чтения.');
  }
  return lines.join(' ');
}

export function KnowledgeReview({ eventId, sourceQueueEnabled }: { eventId?: string; sourceQueueEnabled?: boolean }) {
  const [answer, setAnswer] = useState('');
  const [review, setReview] = useState<{ eventId: string; context: ReviewContext }>();
  const [records, setRecords] = useState<Entry[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [conflictDetail, setConflictDetail] = useState('');
  const [entriesStale, setEntriesStale] = useState(false);
  const [refreshError, setRefreshError] = useState('');
  const [acceptedSave, setAcceptedSave] = useState<{ eventId: string; answer: string; notice: string } | null>(null);
  const [saveFailure, setSaveFailure] = useState<{ eventId: string; answer: string; detail: string }>();
  const [questions, setQuestions] = useState<Record<string, string>>({});
  const [notices, setNotices] = useState<Record<string, string>>({}); 
  const [attention, setAttention] = useState(false);
  const [opened, setOpened] = useState('');
  const [queueRefresh, setQueueRefresh] = useState(0);
  const [queueEntry, setQueueEntry] = useState<Entry>();
  const [queueNotice, setQueueNotice] = useState('');
  const [queueError, setQueueError] = useState('');
  const deciding = useRef(false);
  const saving = useRef(false);
  const refreshSequence = useRef(0);
  const context = review?.eventId === eventId ? review?.context : undefined;
  const decisionsLocked = busy || (!attention && entriesStale);
  const acceptedHere = Boolean(
    eventId && acceptedSave?.eventId === eventId && acceptedSave.answer === answer,
  );
  const saveError = saveFailure && saveFailure.eventId === eventId && saveFailure.answer === answer
    ? saveFailure.detail : '';

  async function refresh() {
    const sequence = ++refreshSequence.current;
    try {
      const result = await api<{ records: Entry[] }>(prefix + '/entries');
      if (sequence !== refreshSequence.current) return;
      if (!Array.isArray(result?.records)) throw new ApiError(0, 'Сервер не вернул очередь проверки.');
      setRecords(result.records);
      setEntriesStale(false);
      setRefreshError('');
    } catch (problem) {
      if (sequence !== refreshSequence.current) return;
      setEntriesStale(true);
      setRefreshError(errorText(problem));
    }
  }

  useEffect(() => {
    void refresh();
    return () => { refreshSequence.current += 1; };
  }, []);

  useEffect(() => {
    if (!opened) return;
    let current = true;
    setQueueEntry(undefined);
    setQueueError('');
    void api<Entry>(prefix + '/review-queue/' + encodeURIComponent(opened)).then(entry => {
      if (!current) return;
      if (entry?.revision !== opened || entry.status !== 'published' || entry.expected_active_revision !== opened) {
        throw new ApiError(0, 'Не удалось подтвердить текущую версию карточки.');
      }
      setQueueEntry(entry);
    }).catch(problem => {
      if (current) setQueueError(errorText(problem));
    });
    return () => { current = false; };
  }, [opened, queueRefresh]);

  function showQueue() {
    setAttention(true);
    setOpened('');
    setQueueEntry(undefined);
    setQueueError('');
    setQueueNotice('');
    setQueueRefresh(value => value + 1);
  }

  function openQueueEntry(revision: string) {
    setQueueNotice('');
    setQueueError('');
    setQueueEntry(undefined);
    if (opened === revision) setQueueRefresh(value => value + 1);
    setOpened(revision);
  }

  useEffect(() => {
    setAnswer('');
    setReview(undefined);
    setError('');
    if (!eventId) return;
    let current = true;
    void api<ReviewContext>(prefix + '/context/' + eventId).then(result => {
      if (!current) return;
      setReview({ eventId, context: result });
      setAnswer(result.suggested_answer);
    }).catch(problem => {
      if (current) setError(errorText(problem));
    });
    return () => { current = false; };
  }, [eventId]);

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!eventId || !context || busy || saving.current) return;
    const submitted = answer;
    if (acceptedSave?.eventId === eventId && acceptedSave.answer === submitted) return;
    saving.current = true;
    setBusy(true);
    setError('');
    setSaveFailure(undefined);
    let posted = false;
    try {
      const receipt = await api<{ status?: string; revision?: string } | null>(
        prefix + '/drafts', { event_id: eventId, answer: submitted },
      );
      posted = true;
      let notice = 'Запрос принят. Статус публикации уточните в списке ответов.';
      if (typeof receipt?.revision === 'string' && receipt.revision.trim()) {
        if (receipt.status === 'published') notice = 'Ответ опубликован в базе знаний. Версия ' + receipt.revision;
        if (receipt.status === 'draft') notice = 'Ответ сохранён как черновик. Версия ' + receipt.revision;
      }
      setAcceptedSave({ eventId, answer: submitted, notice });
      await refresh();
    } catch (problem) {
      if (!posted) setSaveFailure({ eventId, answer: submitted, detail: errorText(problem) });
    } finally {
      saving.current = false;
      setBusy(false);
    }
  }

  async function retryEntries() {
    if (!entriesStale || busy) return;
    setBusy(true);
    setRefreshError('');
    await refresh();
    setBusy(false);
  }

  async function decide(entry: Entry, action: 'publish' | 'reject' | 'revoke') {
    if (deciding.current || decisionsLocked) return;
    deciding.current = true;
    setBusy(true);
    setError('');
    try {
      // Правка формулировки уходит только при публикации автоматически предложенного черновика.
      const edited = questions[entry.revision]?.trim();
      if (action === 'publish' && entry.memory_candidate && edited !== undefined && edited !== entry.record.title
        && (edited.length < 4 || edited.length > 200)) {
        // Предел сервера (feedback.py): 4–200 символов. Правка остаётся на экране, запрос не отправляется.
        setError('Формулировка вопроса должна быть от 4 до 200 символов.');
        return;
      }
      const question = action === 'publish' && entry.memory_candidate && edited && edited !== entry.record.title
        ? edited : undefined;
      await api(prefix + '/entries/' + entry.revision, {
        action, expected_active_revision: entry.expected_active_revision,
        ...(question ? { question } : {}),
      });
      setConflictDetail('');
      setNotices(previous => ({ ...previous, [entry.revision]: {
        publish: 'Ответ опубликован. Его можно отозвать.', reject: 'Черновик отклонён.', revoke: 'Ответ отозван.',
      }[action] }));
      if (attention && action === 'revoke') {
        setQueueNotice('Ответ отозван.');
        setOpened('');
        setQueueRefresh(value => value + 1);
      }
      await refresh();
    } catch (problem) {
      if (problem instanceof ApiError && problem.status === 409) {
        setConflictDetail(errorText(problem));
        if (attention) {
          setOpened('');
          setQueueRefresh(value => value + 1);
        }
        await refresh();
      } else {
        // 422 и прочие ошибки: правка остаётся на экране (questions не очищается).
        setError(errorText(problem));
      }
    } finally {
      deciding.current = false;
      setBusy(false);
    }
  }

  const shown = attention ? (queueEntry && queueEntry.revision === opened ? [queueEntry] : []) : records;
  return <section aria-label="Проверенные ответы" className="panel pad">
    <h2>Проверенные ответы</h2>
    {sourceQueueEnabled && <ReviewSourceQueue disabled={busy} open={attention} refreshKey={queueRefresh}
      onActive={showQueue} onOpen={openQueueEntry} />}
    {attention && <button type="button" className="secondary" disabled={busy}
      onClick={() => { setAttention(false); setOpened(''); }}>Все карточки</button>}
    {attention && queueNotice && <p role="status">{queueNotice}</p>}
    {opened && queueError && <p role="alert">{queueError} <button type="button" className="secondary"
      onClick={() => setQueueRefresh(value => value + 1)}>Повторить загрузку карточки</button></p>}
    {conflictDetail && <p role="alert">{conflictDetail}</p>}
    {refreshError && <p role="alert">{refreshError}</p>}
    {entriesStale && <button type="button" disabled={busy} onClick={() => void retryEntries()}>Повторить обновление</button>}
    {error && <p role="alert">{error}</p>}
    {eventId && context && <form onSubmit={save}>
      <h3>{context.title}</h3>
      <label>Общий ответ без данных клиента
        <textarea required minLength={20} maxLength={900} rows={3}
          readOnly={!context.editable} value={answer} onChange={event => setAnswer(event.target.value)} />
      </label>
      <p><a href={context.source_url} target="_blank" rel="noreferrer">Официальная справка Softline</a></p>
      {acceptedHere && <p role="status">{acceptedSave?.notice}</p>}
      {saveError && <p role="alert">{saveError}</p>}
      <button type="submit" disabled={busy || acceptedHere}>Опубликовать ответ в базе знаний</button>
    </form>}
    {shown.map(entry => <article key={entry.revision} className="sl-selection">
      <h3>{entry.record.title}</h3>
      {entry.memory_candidate && entry.status === 'draft' && <p className="muted" data-memory-candidate="true">
        Предложено автоматически · встретилось {entry.frequency ?? 1} раз · черновик, проверьте перед публикацией</p>}
      <p>{entry.record.body}</p>
      {entry.catalog_fact && <p className="muted" data-catalog-sku={entry.catalog_fact.sku}
        data-catalog-field={entry.catalog_fact.field} data-catalog-revision={entry.catalog_fact.catalog_revision}
        data-catalog-status={entry.catalog_fact.status}
        data-catalog-disagreement={entry.catalog_fact.disagreement ? 'true' : 'false'}>{provenanceText(entry)}</p>}
      {attention && <SourceComparison comparison={entry.source_comparison} />}
      <p><a href={entry.source_url} target="_blank" rel="noreferrer">Официальный источник</a>
        {' · '}{entry.revision.slice(0, 12)} · {{
          draft: 'Черновик', published: 'Опубликован', rejected: 'Отклонён', superseded: 'Снят',
        }[entry.status]}</p>
      {entry.memory_candidate && entry.status === 'draft' && <label>Формулировка вопроса
        <input type="text" maxLength={200} disabled={decisionsLocked}
          value={questions[entry.revision] ?? entry.record.title}
          onChange={event => setQuestions(previous => ({ ...previous, [entry.revision]: event.target.value }))} />
      </label>}
      {entry.status === 'draft' && <div className="sl-offer-actions">
        <button type="button" disabled={decisionsLocked || (entry.catalog_fact != null && entry.catalog_fact.status !== 'matches')}
          onClick={() => void decide(entry, 'publish')}>Опубликовать проверенный ответ</button>
        <button type="button" className="secondary" disabled={decisionsLocked}
          onClick={() => void decide(entry, 'reject')}>Отклонить</button>
      </div>}
      {notices[entry.revision] && <p role="status">{notices[entry.revision]}</p>}
      {entry.status === 'published' && <button type="button" className="secondary" disabled={decisionsLocked}
        onClick={() => void decide(entry, 'revoke')}>Отозвать ответ</button>}
    </article>)}
  </section>;
}
