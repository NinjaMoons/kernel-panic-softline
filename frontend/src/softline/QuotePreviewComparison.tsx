/** Prior and current quote previews, matched by offer id. Values stay the server strings. */

type Line = {
  offer_id: string;
  name: string;
  quantity: number;
  unit?: string | null;
  version?: string | null;
  period?: string | null;
  available?: boolean | null;
  price?: string | null;
  amount: string | null;
  currency: string | null;
  notices?: string[];
  unresolved?: string[];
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

function list(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  return value.filter((item): item is string => typeof item === 'string' && item.trim() !== '');
}

function missing(value: unknown, empty: string): string {
  return text(value) ?? empty;
}

function availability(line: Line): string {
  if (line.available === true) return 'в наличии';
  if (line.available === false) return 'нет в наличии';
  return 'не указано';
}

function commercial(line: Line | undefined) {
  if (!line) return null;
  return {
    quantity: line.quantity,
    unit: text(line.unit),
    version: text(line.version),
    period: text(line.period),
    available: line.available === true ? true : line.available === false ? false : null,
    price: text(line.price),
    amount: text(line.amount),
    currency: text(line.currency),
    notices: notices(line),
    unresolved: list(line.unresolved),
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
  const money = currency ? ` ${currency}` : '';
  const stock = availability(line);
  const extra = notices(line).filter(notice => notice !== stock);
  const open = list(line.unresolved);
  return <div>
    <p>{title}</p>
    <p>Количество {line.quantity}</p>
    <p>Единица: {missing(line.unit, 'не указана')}</p>
    <p>Версия: {missing(line.version, 'не указана')}</p>
    <p>Срок: {missing(line.period, 'не указан')}</p>
    <p>Наличие: {stock}</p>
    <p>{price ? `Цена ${price}${money}` : 'Цена не указана'}</p>
    <p>{amount ? `Сумма ${amount}${money}` : 'Сумма требует уточнения'}</p>
    {open.length > 0 && <p>Уточнить: {open.join(', ')}</p>}
    {extra.map(notice => <p key={notice}>{notice}</p>)}
    {discount && <p>Скидка {discount}%</p>}
  </div>;
}

export function QuotePreviewComparison({ prior, current }: { prior: Snapshot; current: Snapshot }) {
  const ids: string[] = [];
  for (const line of [...prior.lines, ...current.lines]) {
    if (line?.offer_id && !ids.includes(line.offer_id)) ids.push(line.offer_id);
  }
  const knownPrior = totals(prior);
  const knownCurrent = totals(current);
  const partial = [...prior.lines, ...current.lines].some(line => !text(line.amount));
  const sameRevision = prior.catalog_revision === current.catalog_revision;
  return <div role="group" aria-label="Что изменилось в условиях" style={{ overflowWrap: 'anywhere' }}>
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
        {same && <p>Позиция без изменений.</p>}
      </article>;
    })}
    <p>Известная часть была: {knownPrior}</p>
    <p>Известная часть стала: {knownCurrent}</p>
    {partial
      ? <p>Это не полная сумма: есть позиции без цены.</p>
      : knownPrior === knownCurrent && <p>Известная часть совпадает.</p>}
    <p>{sameRevision
      ? `Ревизия: ${current.catalog_revision}`
      : `Ревизия: ${prior.catalog_revision} → ${current.catalog_revision}`}</p>
  </div>;
}
