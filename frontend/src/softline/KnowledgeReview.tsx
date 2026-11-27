import { useEffect, useRef, useState } from 'react';
import type { FormEvent } from 'react';
import { api, ApiError, errorText } from '../api';

const prefix = '/api/softline/knowledge/manager';

type ReviewContext = {
  title: string;
  source_url: string;
  suggested_answer: string;
  editable: boolean;
};

type Entry = {
  revision: string;
  expected_active_revision: string | null;
  status: 'draft' | 'published' | 'rejected' | 'superseded';
  source_url: string;
  record: { title: string; body: string };
};

export function KnowledgeReview({ eventId }: { eventId?: string }) {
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
  const deciding = useRef(false);
  const saving = useRef(false);
  const refreshSequence = useRef(0);
  const context = review?.eventId === eventId ? review?.context : undefined;
  const decisionsLocked = busy || entriesStale;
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
      await api(prefix + '/entries/' + entry.revision, {
        action, expected_active_revision: entry.expected_active_revision,
      });
      setConflictDetail('');
      await refresh();
    } catch (problem) {
      if (problem instanceof ApiError && problem.status === 409) {
        setConflictDetail(errorText(problem));
        await refresh();
      } else {
        setError(errorText(problem));
      }
    } finally {
      deciding.current = false;
      setBusy(false);
    }
  }

  return <section aria-label="Проверенные ответы" className="panel pad">
    <h2>Проверенные ответы</h2>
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
    {records.map(entry => <article key={entry.revision} className="sl-selection">
      <h3>{entry.record.title}</h3>
      <p>{entry.record.body}</p>
      <p><a href={entry.source_url} target="_blank" rel="noreferrer">Официальный источник</a>
        {' · '}{entry.revision.slice(0, 12)} · {{
          draft: 'Черновик', published: 'Опубликован', rejected: 'Отклонён', superseded: 'Снят',
        }[entry.status]}</p>
      {entry.status === 'draft' && <div className="sl-offer-actions">
        <button type="button" disabled={decisionsLocked}
          onClick={() => void decide(entry, 'publish')}>Опубликовать проверенный ответ</button>
        <button type="button" className="secondary" disabled={decisionsLocked}
          onClick={() => void decide(entry, 'reject')}>Отклонить</button>
      </div>}
      {entry.status === 'published' && <button type="button" className="secondary" disabled={decisionsLocked}
        onClick={() => void decide(entry, 'revoke')}>Отозвать ответ</button>}
    </article>)}
  </section>;
}
