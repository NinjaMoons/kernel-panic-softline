/** Read-only field values from review-queue detail. Nothing is fetched or inferred here. */

type Side = { value: string; revision: string };

function side(value: unknown): Side | undefined {
  if (!value || typeof value !== 'object') return undefined;
  const row = value as { value?: unknown; revision?: unknown };
  if (typeof row.value !== 'string' || typeof row.revision !== 'string') return undefined;
  return { value: row.value, revision: row.revision };
}

export function SourceComparison({ comparison }: { comparison: unknown }) {
  if (!comparison || typeof comparison !== 'object' || !('current' in comparison)) return null;
  const record = comparison as { reviewed?: unknown; current?: unknown };
  const reviewed = side(record.reviewed);
  const current = record.current === null ? null : side(record.current);
  if (!reviewed || (record.current !== null && !current)) return null;
  return <div className="sl-source-diff" role="group" aria-label="Сравнение поля">
    <div>
      <p>Проверенное</p>
      <p>{reviewed.value}</p>
      <p>ревизия {reviewed.revision}</p>
    </div>
    <div>
      <p>Текущее</p>
      {current ? <>
        <p>{current.value}</p>
        <p>ревизия {current.revision}</p>
      </> : <p>Недоступно</p>}
    </div>
  </div>;
}
