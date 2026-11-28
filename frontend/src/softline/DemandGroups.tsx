import { useState } from 'react';
import { api, errorText } from '../api';

type Budget = { currency: 'rub' | 'usd' | 'eur'; amount: string };
type Constraints = {
  unit?: 'devices' | 'seats';
  quantity?: number;
  unit_label?: string;
  license?: 'new' | 'renewal';
  license_label?: string;
  platform?: string;
  edition?: string;
  budget?: Budget;
};
type Group = {
  family: string;
  label: string;
  owners: number;
  mentions: number;
  constraints: Constraints;
};
type Page = { groups: Group[]; total: number; offset: number; limit: number };
const money: Record<Budget['currency'], string> = { rub: '₽', usd: '$', eur: '€' };
const pageSize = 20;

export function DemandGroups() {
  const [page, setPage] = useState<Page>();
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  async function refresh(offset = 0) {
    if (busy) return;
    setBusy(true);
    setError('');
    try {
      const loaded = await api<Page>(
        `/api/softline/journal/manager/demand-groups?offset=${offset}&limit=${pageSize}`,
      );
      if (!Array.isArray(loaded.groups) || typeof loaded.total !== 'number') {
        throw new Error('Сервер вернул неполный ответ. Повторите попытку.');
      }
      setPage({
        groups: loaded.groups,
        total: loaded.total,
        offset: typeof loaded.offset === 'number' ? loaded.offset : offset,
        limit: typeof loaded.limit === 'number' ? loaded.limit : pageSize,
      });
    } catch (exc) {
      setPage(undefined);
      setError(errorText(exc));
    } finally {
      setBusy(false);
    }
  }
  const shown = page ? page.offset + page.groups.length : 0;
  return <section className="panel pad" aria-label="Повторяющиеся потребности" data-demand-total={page?.total ?? ''}>
    <h2>Повторяющиеся потребности</h2>
    <p>Одинаковая задача и одинаковые ограничения у двух и более покупателей. Текст обращения не показывается.</p>
    <button type="button" className="secondary" disabled={busy} onClick={() => void refresh(page?.offset ?? 0)}>
      {busy ? 'Загружаем…' : page ? 'Обновить потребности' : 'Показать повторяющиеся потребности'}
    </button>
    {error && <p role="alert">{error}</p>}
    {page?.total === 0 && <p>Повторов по двум и более покупателям нет.</p>}
    {page && page.total > 0 && <p>Группы {page.offset + 1}–{shown} из {page.total}.</p>}
    {page?.groups.map(group => {
      const budget = group.constraints.budget;
      const mark = budget ? money[budget.currency] : '';
      return <article key={group.family + JSON.stringify(group.constraints)}
        data-demand-family={group.family}
        data-demand-unit={group.constraints.unit || ''}
        data-demand-quantity={group.constraints.quantity ?? ''}
        data-demand-owners={group.owners}>
        <h3>{group.label}</h3>
        <p>Покупателей: {group.owners}. Упоминаний: {group.mentions}.</p>
        <ul>
          {group.constraints.unit_label && group.constraints.quantity != null
            && <li>{group.constraints.unit_label}: {group.constraints.quantity}</li>}
          {group.constraints.license_label && <li>{group.constraints.license_label}</li>}
          {group.constraints.platform && <li>{group.constraints.platform}</li>}
          {group.constraints.edition && <li>{group.constraints.edition}</li>}
          {budget && mark && <li>{budget.amount} {mark}</li>}
        </ul>
      </article>;
    })}
    {page && page.offset > 0 && <button type="button" onClick={() => void refresh(Math.max(0, page.offset - page.limit))}>Назад</button>}
    {page && shown < page.total && <button type="button" onClick={() => void refresh(shown)}>Следующие группы</button>}
  </section>;
}
