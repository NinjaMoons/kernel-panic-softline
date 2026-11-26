import { useEffect, useRef, useState } from 'react';
import { api, ApiError, errorText, formatTime } from '../api';
import type { Message } from '../api';
import './support.css';

type Source = { source_id: string; source_revision: string };
type SupportRow = {
  session_id: string; case_id: string; stage: string; revision: number;
  product: string | null; version: string | null; platform: string | null; symptom: string | null;
  completed: { step_id: string; outcome: string; source_id: string; source_revision: string }[];
  handoff_reason: string | null; draft_status: string | null; published: boolean;
  recommendation?: { step_id: string; instruction: string; source_id: string; source_revision: string } | null;
  handoff_summary?: string | null;
  handoff_sources?: Source[];
  unanswered?: string[];
  draft?: { title: string; status: string; sources: string[] } | null;
  messages?: Message[];
};

type OperatorAction = 'claim' | 'reply' | 'resolve' | 'return';
const stageLabel: Record<string, string> = {
  escalated: 'Ожидает оператора',
  operator_active: 'У оператора',
  resolved: 'Закрыто',
  triage: 'Уточнение',
  investigating: 'Диагностика',
  bot_active: 'В работе помощника',
};
const roleLabel = { customer: 'Клиент', assistant: 'Помощник', manager: 'Оператор' };

type CaseLink = Pick<SupportRow, 'session_id' | 'case_id'>;

function casePath(row: CaseLink) {
  return '/api/manager/support-cases/' + row.session_id + '/' + row.case_id;
}

function caseFromHash(hash: string): CaseLink | null {
  const match = /^#support\/([0-9a-f-]{36})\/([0-9a-f-]{36})$/i.exec(hash);
  return match ? { session_id: match[1], case_id: match[2] } : null;
}

export function SupportPanel() {
  const [rows, setRows] = useState<SupportRow[]>([]);
  const [selected, setSelected] = useState<SupportRow | null>(null);
  const [error, setError] = useState('');
  const [reply, setReply] = useState('');
  const [busy, setBusy] = useState(false);
  const inFlight = useRef(false);
  const retry = useRef(new Map<string, string>());
  const transcript = useRef<HTMLDivElement>(null);
  const panel = useRef<HTMLElement>(null);
  const [caseHash, setCaseHash] = useState(() => window.location.hash);
  const handledHash = useRef('');

  async function run(task: () => Promise<void>) {
    if (inFlight.current) return;
    inFlight.current = true;
    setBusy(true);
    setError('');
    try {
      await task();
    } catch (reason) {
      setError(errorText(reason));
    } finally {
      inFlight.current = false;
      setBusy(false);
    }
  }

  async function refresh() {
    await run(async () => {
      const next = await api<SupportRow[]>('/api/manager/support-cases');
      setRows(next);
      if (selected) {
        const current = next.find(row => row.case_id === selected.case_id);
        setSelected(current ? await api<SupportRow>(casePath(current)) : null);
      }
    });
  }

  useEffect(() => { void refresh(); }, []);

  const watchedPath = selected?.stage === 'operator_active' ? casePath(selected) : null;
  useEffect(() => {
    if (!watchedPath) return;
    let closed = false;
    let checking = false;
    const timer = window.setInterval(async () => {
      if (inFlight.current || checking) return;
      checking = true;
      try {
        const next = await api<SupportRow>(watchedPath);
        if (closed || inFlight.current) return;
        setSelected(previous => previous?.case_id === next.case_id && previous.revision < next.revision
          ? next : previous);
        setRows(previous => previous.map(row => row.case_id === next.case_id && row.revision < next.revision
          ? next : row));
      } catch {
        // Manual refresh displays the error and leaves the reply draft available.
      } finally {
        checking = false;
      }
    }, 2400);
    return () => {
      closed = true;
      window.clearInterval(timer);
    };
  }, [watchedPath]);

  useEffect(() => {
    if (transcript.current) transcript.current.scrollTop = transcript.current.scrollHeight;
  }, [selected?.case_id, selected?.messages?.length]);

  async function open(row: CaseLink) {
    await run(async () => {
      const detail = await api<SupportRow>(casePath(row));
      if (detail.case_id !== selected?.case_id) setReply('');
      setSelected(detail);
    });
  }

  useEffect(() => {
    function syncHash() {
      setCaseHash(window.location.hash);
    }
    window.addEventListener('hashchange', syncHash);
    return () => window.removeEventListener('hashchange', syncHash);
  }, []);

  useEffect(() => {
    if (busy || inFlight.current || handledHash.current === caseHash) return;
    handledHash.current = caseHash;
    const target = caseFromHash(caseHash);
    if (target) {
      panel.current?.scrollIntoView({ block: 'start' });
      void open(target);
    }
  }, [busy, caseHash]);

  function openFromList(row: SupportRow) {
    if (caseFromHash(window.location.hash)) {
      window.history.replaceState(window.history.state, '', window.location.pathname + window.location.search);
      setCaseHash('');
    }
    void open(row);
  }

  async function operate(action: OperatorAction) {
    if (!selected) return;
    const text = reply.trim();
    const needsText = action === 'reply' || action === 'resolve';
    if (needsText && !text) return;
    const path = casePath(selected) + '/operator';
    const fields = { revision: selected.revision, action, ...(needsText ? { text } : {}) };
    const key = path + JSON.stringify(fields);
    await run(async () => {
      const requestId = retry.current.get(key) ?? crypto.randomUUID();
      retry.current.set(key, requestId);
      try {
        const updated = await api<SupportRow>(path, { request_id: requestId, ...fields });
        retry.current.delete(key);
        setSelected(updated);
        setRows(previous => previous.map(row => row.case_id === updated.case_id ? updated : row));
        setReply('');
      } catch (reason) {
        if (reason instanceof ApiError && reason.status >= 400 && reason.status < 500) {
          retry.current.delete(key);
        }
        throw reason;
      }
    });
  }

  return <section ref={panel} className="panel support-panel" aria-label="Техническая поддержка" aria-busy={busy}>
    <div className="panel-heading">
      <h2>Техническая поддержка</h2>
      <button type="button" className="secondary" onClick={() => void refresh()} disabled={busy}>
        Обновить поддержку
      </button>
    </div>
    <div className="pad">
      {error ? <p className="error" role="alert">{error}</p> : null}
      {rows.length ? <ul className="case-list">{rows.map(row => <li key={row.case_id}>
        <button type="button" className={selected?.case_id === row.case_id ? 'selected' : ''}
          aria-pressed={selected?.case_id === row.case_id} disabled={busy} onClick={() => openFromList(row)}>
          <span>{row.stage} · {row.product || 'продукт не назван'} · {row.version || 'версия не названа'}</span>
        </button>
      </li>)}</ul> : <p className="muted">Технических обращений нет.</p>}
      {selected ? <article className="support-detail">
        <div className="support-detail-heading">
          <h3>Обращение #{selected.session_id.slice(0, 8)}</h3>
          <span role="status" className="pill">{stageLabel[selected.stage] ?? selected.stage}</span>
        </div>
        <p className="muted">{selected.symptom || 'симптом уточняется'} · {selected.platform || 'среда не названа'} · ревизия {selected.revision}</p>
        {selected.handoff_reason ? <div className="callout">
          <strong>Передача специалисту</strong>
          <p>{selected.handoff_summary || selected.handoff_reason}</p>
        </div> : null}
        {selected.unanswered?.length ? <p>Уточнить — {selected.unanswered.join(', ')}.</p> : null}
        {selected.handoff_sources?.length ? <p className="muted">Источники — {selected.handoff_sources.map(
          source => `${source.source_id}@${source.source_revision}`,
        ).join(', ')}.</p> : null}
        <p>Шаги — {selected.completed.map(step => `${step.step_id} (${step.outcome}, ${step.source_id}@${step.source_revision})`).join(', ') || 'ещё не выполнялись'}</p>
        {selected.recommendation ? <p>Текущий шаг: {selected.recommendation.instruction}
          <small className="muted"> · {selected.recommendation.source_id}@{selected.recommendation.source_revision}</small>
        </p> : null}
        {selected.draft ? <p>Черновик «{selected.draft.title}» — {selected.draft.status}, не опубликован.</p> : null}
        {selected.messages?.length ? <div ref={transcript} className="messages support-messages"
          role="log" aria-label="История обращения">
          {selected.messages.map((message, index) => <div className={'message ' + message.role} key={index}>
            <div className="message-meta"><strong>{roleLabel[message.role]}</strong>
              <time dateTime={message.created_at}>{formatTime(message.created_at)}</time>
            </div>
            <div>{message.text}</div>
          </div>)}
        </div> : null}
        {selected.stage === 'escalated' ? <div className="button-row">
          <button type="button" disabled={busy} onClick={() => void operate('claim')}>Взять обращение</button>
        </div> : null}
        {selected.stage === 'operator_active' ? <form className="form-stack" onSubmit={event => {
          event.preventDefault();
          void operate('reply');
        }}>
          <label>Ответ или итог для клиента
            <textarea rows={3} maxLength={1200} value={reply} disabled={busy}
              onChange={event => setReply(event.target.value)} />
          </label>
          <div className="button-row">
            <button type="submit" disabled={busy || !reply.trim()}>Отправить ответ</button>
            <button type="button" className="secondary" disabled={busy || !reply.trim()}
              onClick={() => void operate('resolve')}>Закрыть обращение</button>
            <button type="button" className="secondary" disabled={busy}
              onClick={() => void operate('return')}>Вернуть боту</button>
          </div>
        </form> : null}
      </article> : null}
    </div>
  </section>;
}
