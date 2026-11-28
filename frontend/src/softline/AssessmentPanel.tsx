import './catalogResults.css';
import './clientHome.css';
// Основание ответа: подтверждённые значения с источником, неизвестные и противоречащие условия отдельно.
// Необязательный ответ сервера. Без assessment прежний ответ рисуется как раньше (компонент не вызывается).
import type { ReactNode } from 'react';

export type AssessmentCondition = { key: string; status: string; field?: string | null; content_sha256?: string | null };
export type Assessment = { verdict?: string; conditions: AssessmentCondition[] };
export type EvidenceSource = {
  offer_id?: string | null; url?: string | null; revision?: string | null; locator?: string | null; value?: string | null;
  field?: string | null; content_sha256?: string | null;
};

// Контракт Astra: supported | contradicted | unknown; ранее ожидавшееся confirmed тоже принимается.
const CONFIRMED = new Set(['supported', 'confirmed']);
const LABELS: Record<string, string> = {
  platform: 'Операционная система', os: 'Операционная система', users: 'Число пользователей',
  license_kind: 'Тип лицензии', seats: 'Число пользователей', devices: 'Число устройств', term_months: 'Срок, мес.', other: 'Другое условие', version: 'Версия', edition: 'Редакция', price: 'Цена', term: 'Срок действия',
  license: 'Тип лицензии', deployment: 'Развёртывание',
};
const VERDICTS: Record<string, string> = {
  supported: 'Подходит по подтверждённым условиям', feasible: 'Есть подходящие варианты, условия проверяются',
  clarify: 'Нужно уточнение', suitable: 'Подходит по подтверждённым условиям', fits: 'Подходит по подтверждённым условиям',
  unconfirmed: 'Пригодность не подтверждена', unknown: 'Пригодность не подтверждена',
  unsuitable: 'Не подходит под заявленное условие', contradicted: 'Не подходит под заявленное условие',
};

export function validAssessment(value: unknown): value is Assessment {
  const item = value as Assessment | undefined;
  return Boolean(item) && Array.isArray(item?.conditions) && item!.conditions.length > 0
    && item!.conditions.length <= 20
    && item!.conditions.every(c => c && typeof c.key === 'string' && c.key.length <= 60 && typeof c.status === 'string');
}

const label = (condition: AssessmentCondition) => LABELS[condition.key]
  || condition.field?.trim().replace(/^\/(?:attrs\/)?/, '') || condition.key;

function safeUrl(value?: string | null) {
  try {
    const url = new URL(value ?? '');
    return (url.protocol === 'https:' || url.protocol === 'http:') && !url.username && !url.password ? url.href : undefined;
  } catch { return undefined; }
}

function evidence(condition: AssessmentCondition, sources: EvidenceSource[]) {
  if (condition.field) {
    // Точное соответствие поля и, если сервер его отдал, хеша значения. Иначе значение не показываем.
    const exact = sources.find(source => source.value && (source.field ?? source.locator) === condition.field
      && (!condition.content_sha256 || source.content_sha256 === condition.content_sha256));
    if (exact || condition.content_sha256) return exact;
  }
  const names = [condition.field, condition.key].filter(Boolean).map(v => String(v).toLowerCase());
  return sources.find(source => source.value && source.locator
    && names.some(name => source.locator!.toLowerCase().includes(name)));
}

export function AssessmentPanel({ assessment, sources, onClarify }: {
  assessment: Assessment; sources: EvidenceSource[]; onClarify: (message: string) => void;
}) {
  const confirmed = assessment.conditions.filter(c => CONFIRMED.has(c.status));
  const contradicted = assessment.conditions.filter(c => c.status === 'contradicted');
  const unknown = assessment.conditions.filter(c => !CONFIRMED.has(c.status) && c.status !== 'contradicted');
  const open = [...contradicted, ...unknown];
  const row = (condition: AssessmentCondition, extra?: ReactNode) => <li key={condition.key + (condition.field ?? '')}>
    <strong>{label(condition)}</strong>{extra}
  </li>;
  return <section className="sl-assessment" aria-label="Основание ответа" data-verdict={assessment.verdict ?? 'unknown'}>
    <p className="sl-assessment-verdict">{VERDICTS[assessment.verdict ?? ''] ?? 'Основание ответа'}</p>
    {confirmed.length > 0 && <div>
      <h4>Подтверждено источником</h4>
      <ul>{confirmed.map(c => {
        const found = evidence(c, sources);
        const href = safeUrl(found?.url);
        return row(c, <>
          {found?.value ? <>: {found.value}</> : <>: подтверждено</>}
          {href && <> · <a href={href} target="_blank" rel="noreferrer">источник</a></>}
          {found?.revision && <span className="muted"> · ревизия {found.revision.slice(0, 12)}</span>}
        </>);
      })}</ul>
    </div>}
    {contradicted.length > 0 && <div>
      <h4>Противоречит условию</h4>
      <ul className="sl-assessment-conflict">{contradicted.map(c => {
        const found = evidence(c, sources);
        const href = safeUrl(found?.url);
        return row(c, <>
          {found?.value ? <>: в источнике указано {found.value}</> : <>: источник указывает другое значение</>}
          {href && <> · <a href={href} target="_blank" rel="noreferrer">источник</a></>}
        </>);
      })}</ul>
    </div>}
    {unknown.length > 0 && <div>
      <h4>Не подтверждено</h4>
      <ul>{unknown.map(c => row(c, <>: в источнике нет данных</>))}</ul>
    </div>}
    {open.length > 0 && <button type="button" className="secondary"
      onClick={() => onClarify('Уточните условия: ' + open.map(label).join(', '))}>
      Уточнить: {open.map(label).join(', ')}
    </button>}
  </section>;
}
