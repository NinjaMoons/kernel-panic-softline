import { useState } from 'react';
import { api, ApiError, errorText } from '../api';

const queuePath = '/api/softline/knowledge/manager/review-queue';

export type ReviewSource = {
  revision: string;
  sku: string;
  field: string;
  field_label: string;
  catalog_revision: string;
  status: 'changed' | 'unavailable';
  disagreement: boolean;
};

const reasonText = {
  changed: 'Источник изменился',
  unavailable: 'Источник недоступен',
};

export function ReviewSourceQueue({ disabled, onActive, onOpen }: {
  disabled: boolean;
  onActive: () => void;
  onOpen: (revision: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const [records, setRecords] = useState<ReviewSource[]>();
  const [total, setTotal] = useState(0);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  async function load() {
    if (busy) return;
    setBusy(true);
    setError('');
    try {
      const page = await api<{ records?: ReviewSource[]; total?: number }>(queuePath);
      if (!Array.isArray(page.records) || typeof page.total !== 'number') {
        throw new ApiError(0, 'Сервер не вернул очередь проверки.');
      }
      setRecords(page.records);
      setTotal(page.total);
      setOpen(true);
      onActive();
    } catch (problem) {
      setRecords(undefined);
      setError(errorText(problem));
    } finally {
      setBusy(false);
    }
  }

  return <div>
    <button type="button" className="secondary" aria-pressed={open} disabled={disabled || busy}
      onClick={() => void load()}>
      {busy ? 'Загружаем…' : 'Требуют проверки'}
    </button>
    {error && <p role="alert">{error}</p>}
    {open && records && <section aria-label="Требуют проверки" data-review-total={total}>
      {total === 0 && <p>Подтверждений, требующих проверки, нет.</p>}
      {(['changed', 'unavailable'] as const).map(status => {
        const rows = records.filter(row => row.status === status);
        if (!rows.length) return null;
        return <div key={status}>
          <h3>{reasonText[status]}</h3>
          <ul>{rows.map(row => <li key={row.revision} data-review-sku={row.sku} data-review-status={row.status}
            data-review-field={row.field} data-review-revision={row.catalog_revision}>
            <p>Артикул {row.sku} · поле {row.field_label || row.field} · ревизия {row.catalog_revision}</p>
            <button type="button" disabled={disabled} onClick={() => onOpen(row.revision)}>Открыть карточку</button>
          </li>)}</ul>
        </div>;
      })}
    </section>}
  </div>;
}
