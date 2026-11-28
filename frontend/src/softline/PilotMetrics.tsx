import { useState } from 'react';
import { api, errorText } from '../api';
import { DemandGroups } from './DemandGroups';
import { ManagerEffort, type Effort } from './ManagerEffort';

const modeLabels = {
  catalog: 'Поиск по каталогу', cloud_model: 'Облачная модель', local_model: 'Локальная модель',
  reviewed: 'Проверенные знания', fallback: 'Резервный режим', other: 'Режим не определён',
};
type Metrics = {
  manager_effort?: Effort;
  from: string; through: string; consultations: number; manager_requests: number; manager_replies: number;
  priced_turns: number; unknown_cost_turns: number; known_provider_usd: string | null;
  mean_per_priced_turn_usd: string | null; modes: Record<keyof typeof modeLabels, number>;
};

// Показываем сумму без хвоста нулей («0.00000000» → «0»), но не теряем малые значения: до 6 знаков.
const usd = (value: number | string) => Number(value).toLocaleString('ru-RU', { maximumFractionDigits: 6 }) + ' USD';
export function PilotMetrics() {
  const [snapshot, setSnapshot] = useState<Metrics>();
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  async function refresh() {
    if (busy) return;
    setBusy(true);
    setError('');
    try {
      setSnapshot(await api<Metrics>('/api/softline/journal/manager/metrics'));
    } catch (exc) {
      setSnapshot(undefined);
      setError(errorText(exc));
    } finally {
      setBusy(false);
    }
  }
  const date = (stamp: string) => new Date(stamp).toLocaleDateString('ru-RU');
  return <>
  <section className="panel pad" aria-label="Показатели пилота">
    <h2>Показатели пилота</h2>
    <button type="button" className="secondary" disabled={busy} onClick={() => void refresh()}>
      {busy ? 'Загружаем…' : snapshot ? 'Обновить показатели' : 'Загрузить показатели'}
    </button>
    {error && <p role="alert">{error}</p>}
    {snapshot && <>
      <p>Сохранённые обращения с {date(snapshot.from)} по {date(snapshot.through)}.</p>
      <dl>
        <div><dt>Сообщения клиентов</dt><dd>{snapshot.consultations}</dd></div>
        <div><dt>Передано менеджеру</dt><dd>{snapshot.manager_requests}</dd></div>
        <div><dt>Ответы менеджеров</dt><dd>{snapshot.manager_replies}</dd></div>
        <div><dt>Оценка вызовов провайдера</dt>
        <dd>{snapshot.known_provider_usd === null ? 'Нет данных' : usd(snapshot.known_provider_usd)}</dd></div>
        <div><dt>В среднем на обращение с известной стоимостью</dt>
        <dd>{snapshot.mean_per_priced_turn_usd === null ? 'Нет данных' : usd(snapshot.mean_per_priced_turn_usd)}</dd></div>
      </dl>
      <p>Известна стоимость {snapshot.priced_turns} обращений. Без оценки — {snapshot.unknown_cost_turns}.
        {' '}Инфраструктура и рабочее время в сумму не входят.</p>
      {snapshot.manager_effort && <ManagerEffort data={snapshot.manager_effort} />}
      <ul aria-label="Режимы ответов">{(Object.keys(modeLabels) as (keyof typeof modeLabels)[])
        .filter(mode => snapshot.modes[mode] > 0)
        .map(mode => <li key={mode}>{modeLabels[mode]} — {snapshot.modes[mode]}</li>)}</ul>
    </>}
  </section>
  <DemandGroups />
  </>;
}
