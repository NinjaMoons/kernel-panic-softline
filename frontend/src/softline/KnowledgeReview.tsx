import { useEffect, useState } from 'react';
import type { FormEvent } from 'react';
import { api, errorText } from '../api';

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
  const context = review?.eventId === eventId ? review?.context : undefined;

  async function refresh() {
    const result = await api<{ records: Entry[] }>(prefix + '/entries');
    setRecords(result.records);
  }

  useEffect(() => {
    void refresh().catch(problem => setError(errorText(problem)));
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
    if (!eventId || !context || busy) return;
    setBusy(true);
    setError('');
    try {
      await api(prefix + '/drafts', { event_id: eventId, answer });
      await refresh();
    } catch (problem) {
      setError(errorText(problem));
    } finally {
      setBusy(false);
    }
  }

  async function decide(entry: Entry, action: 'publish' | 'reject' | 'revoke') {
    setBusy(true);
    setError('');
    try {
      await api(prefix + '/entries/' + entry.revision, {
        action, expected_active_revision: entry.expected_active_revision,
      });
      await refresh();
    } catch (problem) {
      setError(errorText(problem));
    } finally {
      setBusy(false);
    }
  }

  return <section aria-label="Проверенные ответы" className="panel pad">
    <h2>Проверенные ответы</h2>
    {error && <p role="alert">{error}</p>}
    {eventId && context && <form onSubmit={save}>
      <h3>{context.title}</h3>
      <label>Общий ответ без данных клиента
        <textarea required minLength={20} maxLength={900} rows={3}
          readOnly={!context.editable} value={answer} onChange={event => setAnswer(event.target.value)} />
      </label>
      <p><a href={context.source_url} target="_blank" rel="noreferrer">Официальная справка Softline</a></p>
      <button type="submit" disabled={busy}>Сохранить черновик ответа</button>
    </form>}
    {records.map(entry => <article key={entry.revision} className="sl-selection">
      <h3>{entry.record.title}</h3>
      <p>{entry.record.body}</p>
      <p><a href={entry.source_url} target="_blank" rel="noreferrer">Официальный источник</a>
        {' · '}{entry.revision.slice(0, 12)} · {{
          draft: 'Черновик', published: 'Опубликован', rejected: 'Отклонён', superseded: 'Снят',
        }[entry.status]}</p>
      {entry.status === 'draft' && <div className="sl-offer-actions">
        <button type="button" disabled={busy}
          onClick={() => void decide(entry, 'publish')}>Опубликовать проверенный ответ</button>
        <button type="button" className="secondary" disabled={busy}
          onClick={() => void decide(entry, 'reject')}>Отклонить</button>
      </div>}
      {entry.status === 'published' && <button type="button" className="secondary" disabled={busy}
        onClick={() => void decide(entry, 'revoke')}>Отозвать ответ</button>}
    </article>)}
  </section>;
}
