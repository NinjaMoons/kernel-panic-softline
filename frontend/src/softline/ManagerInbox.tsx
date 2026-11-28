import { useEffect, useRef, useState } from 'react';
import type { ReactNode } from 'react';
import { api, ApiError, errorText } from '../api';
import { sealReplyDrafts } from './managerReplyDrafts';

type InboxPage = {
  cases: Array<{ event_id: string; created_at: string; question: string | null }>;
  next_after: number | null;
};

export function ManagerInbox({ version, renderCase, onReplied }: {
  version: number;
  renderCase: (id: string, done: () => void) => ReactNode;
  onReplied: () => void;
}) {
  const [cursors, setCursors] = useState([0]);
  const after = cursors[cursors.length - 1];
  const [page, setPage] = useState<InboxPage>();
  const [refresh, setRefresh] = useState(0);
  const [error, setError] = useState('');
  const [selected, setSelected] = useState<string>();
  const [notice, setNotice] = useState('');
  const authDenied = useRef(false);

  useEffect(() => {
    if (authDenied.current) return;
    let stopped = false;
    let pending = false;
    let timer = 0;
    const pull = () => {
      if (stopped || pending || document.visibilityState !== 'visible') return;
      pending = true;
      void api<InboxPage>(`/api/softline/journal/manager/inbox?after=${after}`).then(data => {
        if (stopped) return;
        setError('');
        if (after && data.cases.length === 0) {
          setCursors([0]);
          return;
        }
        setPage(data);
        setSelected(current => data.cases.some(item => item.event_id === current) ? current : undefined);
      }).catch(problem => {
        if (stopped) return;
        const rejected = problem instanceof ApiError && (problem.status === 401 || problem.status === 403);
        if (rejected) {
          authDenied.current = true;
          stopped = true;
          window.clearInterval(timer);
          sealReplyDrafts();
          setPage(undefined);
          setSelected(undefined);
          setNotice('');
        }
        setError(errorText(problem));
      }).finally(() => { pending = false; });
    };
    const watch = () => {
      window.clearInterval(timer);
      if (stopped || document.visibilityState !== 'visible') return;
      pull();
      timer = window.setInterval(pull, 5000);
    };
    watch();
    document.addEventListener('visibilitychange', watch);
    return () => {
      stopped = true;
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', watch);
    };
  }, [after, version, refresh]);

  function navigate(next: number[]) {
    setSelected(undefined);
    setPage(undefined);
    setCursors(next);
  }

  return <section className="panel pad manager-inbox" aria-label="Ждут ответа менеджера">
    <div className="manager-section-heading"><h2>Ждут ответа менеджера</h2>
      <button type="button" className="secondary" onClick={() => setRefresh(n => n + 1)}>Обновить очередь</button>
    </div>
    {notice && <p role="status">{notice}</p>}
    {error && <p role="alert">{error}</p>}
    {!page && !error && <p role="status">Загружаем обращения…</p>}
    {page?.cases.length === 0 && <p className="manager-empty">Открытых обращений нет.</p>}
    {!!page?.cases.length && <ol className="manager-inbox-list">{page.cases.map(item => <li key={item.event_id}>
      <time dateTime={item.created_at}>{new Date(item.created_at).toLocaleString('ru-RU')}</time>{' '}
      <button type="button" className="secondary manager-inbox-open" aria-expanded={selected === item.event_id}
        onClick={() => { setNotice(''); setSelected(selected === item.event_id ? undefined : item.event_id); }}>
        {item.question || 'Открыть обращение'}
      </button>
      {selected === item.event_id && renderCase(item.event_id, () => {
        setSelected(undefined); setNotice('Ответ отправлен клиенту.'); onReplied();
      })}
    </li>)}</ol>}
    {cursors.length > 1 && <button type="button" className="secondary"
      onClick={() => navigate(cursors.slice(0, -1))}>Предыдущие обращения</button>}
    {page?.next_after != null && <button type="button" className="secondary"
      onClick={() => navigate([...cursors, page.next_after!])}>Следующие обращения</button>}
  </section>;
}
