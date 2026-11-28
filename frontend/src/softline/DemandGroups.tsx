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
const money: Record<Budget['currency'], string> = { rub: '₽', usd: '$', eur: '€' };

export function DemandGroups() {
  const [groups, setGroups] = useState<Group[]>();
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  async function refresh() {
    if (busy) return;
    setBusy(true);
    setError('');
    try {
      const page = await api<{ groups?: Group[] }>('/api/softline/journal/manager/demand-groups');
      setGroups(Array.isArray(page.groups) ? page.groups : []);
    } catch (exc) {
      setGroups(undefined);
      setError(errorText(exc));
    } finally {
      setBusy(false);
    }
  }
  return <section className="panel pad" aria-label="Повторяющиеся потребности">
    <h2>Повторяющиеся потребности</h2>
    <p>Одинаковая задача и одинаковые ограничения у двух и более покупателей. Текст обращения не показывается.</p>
    <button type="button" className="secondary" disabled={busy} onClick={() => void refresh()}>
      {busy ? 'Загружаем…' : groups ? 'Обновить потребности' : 'Показать повторяющиеся потребности'}
    </button>
    {error && <p role="alert">{error}</p>}
    {groups?.length === 0 && <p>Повторов по двум и более покупателям нет.</p>}
    {groups?.map(group => {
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
  </section>;
}
