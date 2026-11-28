import { useEffect, useId, useRef, useState } from 'react';
import type { KeyboardEvent } from 'react';
import { api } from '../api';
import { isSessionUuid } from './sessionJournal';
import './dialogHistory.css';

type Item = { session_id: string; title: string; updated_at: string; message_count: number };
type Page = { items: Item[]; next_cursor: string | null };

function validItem(item: Item) {
  return item && isSessionUuid(item.session_id) && typeof item.title === 'string'
    && typeof item.updated_at === 'string' && Number.isFinite(Date.parse(item.updated_at))
    && Number.isSafeInteger(item.message_count) && item.message_count >= 0;
}

function HistoryIcon() {
  return <svg className="sl-history-icon" viewBox="0 0 24 24" aria-hidden="true" focusable="false">
    <path fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round"
      d="M4.75 12a7.25 7.25 0 1 0 2.05-5.02M4.5 4.75v3.2h3.2M12 8.2V12l2.7 1.65" />
  </svg>;
}

export function DialogHistory({ activeId, disabled, version, onSelect }: {
  activeId?: string; disabled: boolean; version: number; onSelect: (id: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const [page, setPage] = useState<Page>();
  const [pending, setPending] = useState(false);
  const [failed, setFailed] = useState(false);
  const sequence = useRef(0);
  const toggleRef = useRef<HTMLButtonElement>(null);
  const panelId = useId();

  async function load(cursor?: string) {
    const request = ++sequence.current;
    setPending(true);
    setFailed(false);
    if (!cursor) setPage(undefined);
    try {
      const params = new URLSearchParams({ limit: '20' });
      if (cursor) params.set('cursor', cursor);
      const result = await api<Page>('/api/softline/journal/sessions?' + params, undefined, 4000);
      if (request !== sequence.current) return;
      if (!Array.isArray(result?.items) || !result.items.every(validItem)
        || !(result.next_cursor === null || (typeof result.next_cursor === 'string'
          && result.next_cursor.length > 0 && result.next_cursor !== cursor))) {
        throw new Error('Некорректная страница истории');
      }
      setPage(previous => {
        const items = new Map((cursor ? previous?.items : [])?.map(item => [item.session_id, item]));
        for (const item of result.items) items.set(item.session_id, item);
        return { items: [...items.values()], next_cursor: result.next_cursor };
      });
    } catch {
      if (request === sequence.current) setFailed(true);
    } finally {
      if (request === sequence.current) setPending(false);
    }
  }

  useEffect(() => {
    if (open) void load();
    return () => { sequence.current += 1; };
  }, [open, version]);

  function onKeyDown(event: KeyboardEvent<HTMLElement>) {
    if (!open) return;
    if (event.key === 'Escape') {
      event.preventDefault();
      setOpen(false);
      toggleRef.current?.focus();
      return;
    }
    if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp' && event.key !== 'Home' && event.key !== 'End') return;
    const rows = [...event.currentTarget.querySelectorAll<HTMLButtonElement>('button.sl-history-row:not(:disabled)')];
    if (!rows.length) return;
    const index = rows.findIndex(row => row === document.activeElement);
    event.preventDefault();
    const last = rows.length - 1;
    const next = event.key === 'Home' || (index < 0 && event.key === 'ArrowDown') ? 0
      : event.key === 'End' || (index < 0 && event.key === 'ArrowUp') ? last
      : event.key === 'ArrowDown' ? (index + 1) % rows.length
      : (index - 1 + rows.length) % rows.length;
    rows[next]?.focus();
  }

  return <section className="sl-dialog-history" aria-label="История диалогов" onKeyDown={onKeyDown}>
    <button type="button" className="sl-history-toggle" ref={toggleRef} aria-expanded={open}
      aria-controls={panelId} onClick={() => setOpen(value => !value)}>
      <HistoryIcon />
      <span className="sl-history-label">История диалогов</span>
      <span className="sl-history-chevron" aria-hidden="true" />
    </button>
    {open && <div className="sl-history-panel" id={panelId}>
      {pending && <p className="sl-history-status" role="status">Загружаем историю…</p>}
      {failed && <p className="sl-history-status" role="alert">Не удалось загрузить историю. Текущий диалог доступен.</p>}
      {page && !failed && !pending && !page.items.length && <p className="sl-history-status">Сохранённых диалогов пока нет.</p>}
      {page && page.items.length > 0 && <ul className="sl-history-list" aria-busy={pending || undefined}>{page.items.map(item => {
        const current = item.session_id === activeId;
        return <li key={item.session_id}>
          <button type="button" className="sl-history-row" disabled={disabled}
            aria-current={current ? 'true' : undefined}
            aria-disabled={current ? true : undefined}
            onClick={() => { if (!disabled && !current) onSelect(item.session_id); }}>
            <span className="sl-history-title">{item.title || 'Диалог'}</span>
            <time className="sl-history-time" dateTime={item.updated_at}>{new Date(item.updated_at).toLocaleString('ru-RU')}</time>
          </button>
        </li>;
      })}</ul>}
      {failed && <button type="button" className="sl-history-more" onClick={() => void load(page?.next_cursor ?? undefined)}>Повторить загрузку</button>}
      {!failed && page?.next_cursor && <button type="button" className="sl-history-more" disabled={pending}
        onClick={() => void load(page.next_cursor!)}>Показать ещё</button>}
    </div>}
  </section>;
}
