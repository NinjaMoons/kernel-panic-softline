import { useEffect, useRef, useState } from 'react';
import { api } from '../api';
import { isSessionUuid } from './sessionJournal';

type Item = { session_id: string; title: string; updated_at: string; message_count: number };
type Page = { items: Item[]; next_cursor: string | null };

function validItem(item: Item) {
  return item && isSessionUuid(item.session_id) && typeof item.title === 'string'
    && typeof item.updated_at === 'string' && Number.isFinite(Date.parse(item.updated_at))
    && Number.isSafeInteger(item.message_count) && item.message_count >= 0;
}

export function DialogHistory({ activeId, disabled, version, onSelect }: {
  activeId?: string; disabled: boolean; version: number; onSelect: (id: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const [page, setPage] = useState<Page>();
  const [pending, setPending] = useState(false);
  const [failed, setFailed] = useState(false);
  const sequence = useRef(0);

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

  return <section aria-label="История диалогов">
    <button type="button" aria-expanded={open} onClick={() => setOpen(value => !value)}>
      История диалогов
    </button>
    {open && <>
      {pending && <p role="status">Загружаем историю…</p>}
      {failed && <p role="alert">Не удалось загрузить историю. Текущий диалог доступен.</p>}
      {page && !failed && !pending && !page.items.length && <p>Сохранённых диалогов пока нет.</p>}
      {page && page.items.length > 0 && <ul>{page.items.map(item => <li key={item.session_id}>
        <button type="button" disabled={disabled || item.session_id === activeId}
          aria-current={item.session_id === activeId ? 'true' : undefined}
          onClick={() => onSelect(item.session_id)}>{item.title || 'Диалог'}</button>
        {' · '}<time dateTime={item.updated_at}>{new Date(item.updated_at).toLocaleString('ru-RU')}</time>
      </li>)}</ul>}
      {failed && <button type="button" onClick={() => void load(page?.next_cursor ?? undefined)}>Повторить загрузку</button>}
      {!failed && page?.next_cursor && <button type="button" disabled={pending}
        onClick={() => void load(page.next_cursor!)}>Показать ещё</button>}
    </>}
  </section>;
}
