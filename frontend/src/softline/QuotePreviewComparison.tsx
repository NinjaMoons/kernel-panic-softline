/** Prior and current quote previews, matched by offer id. Amounts stay the server strings. */

type Line = {
  offer_id: string;
  name: string;
  quantity: number;
  price?: string | null;
  amount: string | null;
  currency: string | null;
  notices?: string[];
  discount_percent?: string | null;
};

type Snapshot = {
  lines: Line[];
  known_subtotals: Record<string, string>;
  catalog_revision: string;
};

function text(value: unknown): string | null {
  return typeof value === 'string' && value.trim() ? value : null;
}

function notices(line: Line): string[] {
  if (!Array.isArray(line.notices)) return [];
  return line.notices.filter((item): item is string => typeof item === 'string' && item.trim() !== '');
}

function commercial(line: Line | undefined) {
  if (!line) return null;
  return {
    quantity: line.quantity,
    price: text(line.price),
    amount: text(line.amount),
    currency: text(line.currency),
    notices: notices(line),
    discount: text(line.discount_percent),
  };
}

function totals(snapshot: Snapshot): string {
  const entries = Object.entries(snapshot.known_subtotals ?? {}).filter(
    (pair): pair is [string, string] => typeof pair[1] === 'string' && pair[1].trim() !== '',
  );
  return entries.length ? entries.map(([currency, amount]) => `${amount} ${currency}`).join(' · ') : 'сумм пока нет';
}

function Column({ title, line }: { title: string; line: Line | undefined }) {
  if (!line) return <div><p>{title}</p><p>В этом предпросмотре позиции нет.</p></div>;
  const price = text(line.price);
  const amount = text(line.amount);
  const currency = text(line.currency);
  const discount = text(line.discount_percent);
  return <div>
    <p>{title}</p>
    <p>Количество {line.quantity}</p>
    {price && <p>Цена {price}{currency ? ` ${currency}` : ''}</p>}
    <p>{amount ? `Сумма ${amount}${currency ? ` ${currency}` : ''}` : 'Сумма требует уточнения'}</p>
    {notices(line).map(notice => <p key={notice}>{notice}</p>)}
    {discount && <p>Скидка {discount}%</p>}
  </div>;
}

export function QuotePreviewComparison({ prior, current }: { prior: Snapshot; current: Snapshot }) {
  const ids: string[] = [];
  for (const line of [...prior.lines, ...current.lines]) {
    if (line?.offer_id && !ids.includes(line.offer_id)) ids.push(line.offer_id);
  }
  const sameTotals = totals(prior) === totals(current);
  const sameRevision = prior.catalog_revision === current.catalog_revision;
  return <div role="group" aria-label="Что изменилось в условиях" style={{ overflowWrap: 'anywhere' }}>
    <p>Два ответа сервера. Суммы не пересчитываются.</p>
    {ids.map(id => {
      const left = prior.lines.find(line => line.offer_id === id);
      const right = current.lines.find(line => line.offer_id === id);
      const same = JSON.stringify(commercial(left)) === JSON.stringify(commercial(right));
      return <article key={id}>
        <p>{right?.name || left?.name || id}</p>
        <div style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 1fr) minmax(0, 1fr)', gap: '0.5rem' }}>
          <Column title="Было" line={left} />
          <Column title="Стало" line={right} />
        </div>
        {same && <p>Коммерческие поля без изменений.</p>}
      </article>;
    })}
    <p>Итог был: {totals(prior)}</p>
    <p>Итог стал: {totals(current)}</p>
    {sameTotals && <p>Итоги без изменений.</p>}
    <p>{sameRevision
      ? `Ревизия каталога без изменений: ${current.catalog_revision}`
      : `Ревизия была ${prior.catalog_revision}. Ревизия стала ${current.catalog_revision}.`}</p>
  </div>;
}
