import { useEffect, useState } from 'react';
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

export function ReviewSourceQueue({ disabled, open, refreshKey, onActive, onOpen }: {
  disabled: boolean;
  open: boolean;
  refreshKey: number;
  onActive: () => void;
  onOpen: (revision: string) => void;
}) {
  const [result, setResult] = useState<{ key: number; records: ReviewSource[]; total: number }>();
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!open) return;
    let current = true;
    setBusy(true);
    setError('');
    void api<{ records?: ReviewSource[]; total?: number }>(queuePath).then(page => {
      if (!current) return;
      if (!Array.isArray(page.records) || typeof page.total !== 'number') {
        throw new ApiError(0, 'Сервер не вернул очередь проверки.');
      }
      setResult({ key: refreshKey, records: page.records, total: page.total });
    }).catch(problem => {
      if (current) setError(errorText(problem));
    }).finally(() => {
      if (current) setBusy(false);
    });
    return () => { current = false; };
  }, [open, refreshKey]);

  return <div>
    <button type="button" className="secondary" aria-pressed={open} disabled={disabled || (open && busy)}
      onClick={onActive}>
      {open && busy ? 'Загружаем…' : 'Требуют проверки'}
    </button>
    {open && error && <p role="alert">{error}</p>}
    {open && result?.key === refreshKey && <section aria-label="Требуют проверки" data-review-total={result.total}>
      {result.total === 0 && <p>Подтверждений, требующих проверки, нет.</p>}
      {(['changed', 'unavailable'] as const).map(status => {
        const rows = result.records.filter(row => row.status === status);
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
