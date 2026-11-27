import { useEffect, useState } from 'react';
import type { ReactNode } from 'react';
import { api, errorText } from '../api';

type Gap = {
  offer_id: string; field: string; catalog_revision: string;
  dialogs: number; open_cases: number; case_id: string;
};
type Page = { groups: Gap[]; total: number };

export function RepeatedCatalogGaps({ refreshVersion, renderCase }: {
  refreshVersion: number;
  renderCase: (id: string, onSaved: () => void) => ReactNode;
}) {
  const [expanded, setExpanded] = useState(false);
  const [offset, setOffset] = useState(0);
  const [reload, setReload] = useState(0);
  const [result, setResult] = useState<Page | null>(null);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [selected, setSelected] = useState<string>();

  useEffect(() => {
    let active = true;
    setSelected(undefined);
    setResult(null);
    setError('');
    if (expanded) {
      void api<Page>(`/api/softline/journal/manager/repeated-gaps?offset=${offset}`).then(page => {
        if (!active) return;
        if (offset && !page.groups.length) setOffset(0);
        else setResult(page);
      }).catch(problem => { if (active) setError(errorText(problem)); });
    }
    return () => { active = false; };
  }, [expanded, offset, reload, refreshVersion]);

  return <details className="panel pad" onToggle={event => setExpanded(event.currentTarget.open)}>
    <summary>Повторяющиеся вопросы по товарам</summary>
    {expanded && <section aria-label="Повторяющиеся вопросы по товарам">
      <button type="button" className="secondary" onClick={() => setReload(value => value + 1)}>Обновить группы</button>
      {notice && <p role="status">{notice}</p>}
      {error && <p role="alert">{error}</p>}
      {!error && !result && <p role="status">Загрузка…</p>}
      {result?.total === 0 && <p>Нет открытых вопросов по одному полю товара из двух разных диалогов.</p>}
      {result && result.groups.length > 0 && <ul>{result.groups.map(group =>
        <li key={JSON.stringify([group.offer_id, group.field, group.case_id])}>
          <strong>{group.offer_id} · {group.field}</strong>
          <p>Открытые обращения — {group.open_cases}. Диалоги — {group.dialogs}. Версия каталога — {group.catalog_revision}.</p>
          <button type="button" className="secondary" onClick={() => { setNotice(''); setSelected(group.case_id); }}>
            Открыть самое раннее обращение
          </button>
        </li>)}</ul>}
      {result && offset > 0 && <button type="button" onClick={() => setOffset(Math.max(0, offset - 20))}>Назад</button>}
      {result && offset + result.groups.length < result.total &&
        <button type="button" onClick={() => setOffset(offset + result.groups.length)}>Следующие группы</button>}
      {selected && <section aria-label="Выбранное обращение" key={selected}>
        {renderCase(selected, () => setNotice('Ответ записан в выбранный диалог.'))}
      </section>}
    </section>}
  </details>;
}
