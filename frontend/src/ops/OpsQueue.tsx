import { useEffect, useState } from 'react';
import { api, errorText } from '../api';

type OpsItem = {
  id: string; kind: string; source: string; status: string; priority: number;
  required_action: string; basis: string; organization?: string | null;
  product?: string | null; session_id?: string | null; case_id?: string | null;
  documents?: boolean;
};

const supportStatus: Record<string, string> = {
  triage: 'Уточнение',
  investigating: 'Диагностика',
  escalated: 'Ожидает оператора',
  operator_active: 'У оператора',
};

const supportAction: Record<string, string> = {
  monitor_diagnosis: 'Проверить ход диагностики',
  review_handoff: 'Взять обращение',
  continue_support: 'Продолжить переписку',
};

export function OpsQueue() {
  const [items, setItems] = useState<OpsItem[]>([]);
  const [error, setError] = useState('');

  async function refresh() {
    setError('');
    try {
      const payload = await api<{ items: OpsItem[] }>('/api/manager/ops/queue');
      setItems(payload.items);
    } catch (reason) {
      setError(errorText(reason));
    }
  }

  useEffect(() => { void refresh(); }, []);

  return <section className="panel" aria-label="Очередь действий">
    <div className="panel-heading">
      <h2>Очередь действий</h2>
      <button type="button" className="secondary" onClick={() => void refresh()}>Обновить очередь</button>
    </div>
    <div className="pad">
      {error ? <p className="error" role="alert">{error}</p> : null}
      {items.length ? <ul>{items.map(item => {
        const support = item.kind === 'support';
        const status = support ? supportStatus[item.status] ?? item.status : item.status;
        const action = support ? supportAction[item.required_action] ?? item.required_action : item.required_action;
        return <li key={item.id}>
          <strong>{support ? 'Поддержка' : item.kind}</strong> · {status} · приоритет {item.priority}
          <div>{action}: {item.basis}</div>
          <div className="muted">
            {[item.organization, item.product, item.session_id ? '#' + item.session_id.slice(0, 8) : null]
              .filter(Boolean).join(' · ') || item.source}
            {item.documents ? ' · есть документы' : ''}
          </div>
          {support && item.session_id && item.case_id ? (
            <a href={`#support/${item.session_id}/${item.case_id}`}>Открыть обращение</a>
          ) : null}
        </li>;
      })}</ul> : <p className="muted">Сейчас нет действий, требующих менеджера.</p>}
    </div>
  </section>;
}
