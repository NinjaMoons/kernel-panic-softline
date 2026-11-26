import { useEffect, useState } from 'react';
import type { FormEvent } from 'react';
import { errorText, formatMoney } from '../api';
import { previewQuote, readQuoteCheck } from './api';
import type { Change, Current, IssuedQuote, QuoteCheckState, QuoteItem, QuotePreview } from './api';
import './quote-check.css';

const statusLabels = {
  collecting: 'Требуются данные',
  review: 'На согласовании',
  offer: 'Ожидается ответ клиента',
  ready: 'КП действует',
};
const termLabels = { pending: 'На согласовании', approved: 'Одобрено', rejected: 'Отклонено' };
const checkLabels = { catalog_prices: 'Источник цен', terms: 'Условия', documents: 'Документы' };
const checkStates = { ok: 'Готово', pending: 'Ожидание', missing: 'Нет данных' };
const amount = (value: string | null) => value === null ? '—' : formatMoney(value);
const count = (value: number | null) => value === null ? '—' : String(value);

function ChangeList({ changes, label }: { changes: Change[]; label: string }) {
  if (!changes.length) return <p className="qc-muted">По количеству и составу изменений нет.</p>;
  return <ul className="qc-changes" aria-label={label}>
    {changes.map(change => <li key={change.sku}>
      <strong>{change.sku}</strong>
      <span>{count(change.before_quantity)} → {count(change.after_quantity)}</span>
      <span className="qc-muted">{
        { added: 'Добавлено', removed: 'Удалено', quantity_changed: 'Количество' }[change.kind]
      }</span>
    </li>)}
  </ul>;
}

function Items({ items }: { items: QuoteItem[] }) {
  if (!items.length) return <p className="qc-muted">Позиции ещё не выбраны.</p>;
  return <div className="qc-table-wrap"><table className="qc-table">
    <thead><tr><th scope="col">Позиция</th><th scope="col">Шт.</th><th scope="col">За ед.</th><th scope="col">Сумма</th></tr></thead>
    <tbody>
      {items.map((item, index) => <tr key={item.sku ?? index}>
        <th scope="row">{item.name ?? 'Название не сохранено'}
          <small>{item.sku ?? 'SKU не сохранён'}</small>
        </th>
        <td>{count(item.quantity)}</td><td>{amount(item.unit_price)}</td><td>{amount(item.subtotal)}</td>
      </tr>)}
    </tbody>
  </table></div>;
}

function Terms({ terms }: { terms: Current['terms'] }) {
  const entries = Object.entries(terms);
  if (entries.length === 0) return <p className="qc-muted">Особые условия не запрошены.</p>;
  return <ul className="qc-terms">
    {entries.map(([name, term]) => <li key={name}>
      <span>{term.description}</span>
      <small className={'qc-term-' + term.status}>{termLabels[term.status]}</small>
    </li>)}
  </ul>;
}

function IssuedDetails({ quote }: { quote: IssuedQuote }) {
  return <dl className="qc-details">
    <div><dt>База</dt><dd>{amount(quote.subtotal)}</dd></div>
    <div><dt>Скидка</dt><dd>{amount(quote.discount)}</dd></div>
    <div><dt>Оплата</dt><dd>{quote.payment ?? '—'}</dd></div>
    <div><dt>Активация</dt><dd>{quote.delivery ?? '—'}</dd></div>
  </dl>;
}

function Comparison({ state }: { state: QuoteCheckState }) {
  const { current, issued, changes } = state;
  const active = issued.find(quote => quote.current);
  const earlier = issued.find(quote => !quote.current);
  const currentAmount = current.quote_total ?? current.offer_total ?? current.standard_estimate;
  const amountLabel = current.quote_version !== null ? 'Итог действующего КП'
    : current.offer_total !== null ? 'Итог при принятии предложения' : 'Базовый расчёт';
  const difference = active?.total != null && earlier?.total != null
    ? Number(active.total) - Number(earlier.total) : null;

  return <>
    <div className="qc-comparison">
      <section className="qc-column qc-previous" aria-label="Было">
        <div className="qc-column-head">
          <h3>{active && earlier ? 'Предыдущая версия' : 'Последнее выпущенное КП'}</h3>
          {earlier && <small>Версия {earlier.version} · устарела</small>}
        </div>
        {earlier ? <>
          <Items items={earlier.items} />
          <IssuedDetails quote={earlier} />
          <p className="qc-total"><span>Итог версии {earlier.version}</span><strong>{amount(earlier.total)}</strong></p>
        </> : <p className="qc-muted">{active
          ? 'Это первое выпущенное КП. Предыдущей версии пока нет.'
          : 'КП по этой заявке ещё не выпускалось.'}</p>}
      </section>
      <section className="qc-column qc-current" aria-label="Сейчас">
        <div className="qc-column-head">
          <h3>Текущая заявка</h3>
          {active && <small>Версия {active.version} · действует</small>}
        </div>
        <Items items={current.items} />
        <Terms terms={current.terms} />
        {active && <IssuedDetails quote={active} />}
        <p className="qc-total"><span>{amountLabel}</span><strong>{amount(currentAmount)}</strong></p>
      </section>
    </div>
    {earlier && <div className="qc-diff">
      <h3>Изменения заявки</h3>
      {earlier.items.some(item => item.sku === null) &&
        <p className="qc-muted">В старом КП сохранились не все SKU. Сравнение может быть неполным.</p>}
      {changes.length > 0 || earlier.items.every(item => item.sku !== null) ?
        <ChangeList changes={changes} label="Изменения относительно предыдущего КП" /> : null}
      {difference !== null && <p className="qc-total">
        <span>Разница между итогами версий</span>
        <strong>{difference > 0 ? '+' : ''}{formatMoney(difference.toFixed(2))}</strong>
      </p>}
    </div>}
  </>;
}

function Preview({ result }: { result: QuotePreview }) {
  const { projected, changes, live_quote_version } = result;
  return <div className="qc-preview" role="status">
    <h3>Пробный расчёт</h3>
    <ChangeList changes={changes} label="Было / станет" />
    <p className="qc-total"><span>Базовая сумма по каталогу</span><strong>{amount(projected.standard_estimate)}</strong></p>
    {projected.standard_estimate === null &&
      <p className="qc-muted">Для расчёта нужны подтверждённые позиции, количество, цены и период согласно каталогу.</p>}
    {result.requires_review && <p className="qc-warning">{changes.length
      ? 'После изменения в клиентском чате потребуется повторное согласование.'
      : 'Текущая заявка уже ожидает решения менеджера.'}</p>}
    {projected.status === 'offer' &&
      <p className="qc-warning">Ожидается ответ клиента на встречное предложение.</p>}
    <Terms terms={projected.terms} />
    <p className="qc-muted">{live_quote_version !== null
      ? 'КП версии ' + live_quote_version + ' остаётся действующим.' : 'Пробный расчёт не выпускает КП.'}</p>
  </div>;
}

function PreviewForm({ state, refresh }: { state: QuoteCheckState; refresh: () => void }) {
  const [sku, setSku] = useState('');
  const [quantity, setQuantity] = useState<string | null>(null);
  const [preview, setPreview] = useState<QuotePreview | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const item = state.current.items.find(line => line.sku === sku) ?? state.current.items[0];
  if (!item) return <p className="qc-muted">Пробный расчёт появится, когда в заявке будет позиция.</p>;
  const value = quantity ?? (item.quantity === null ? '' : String(item.quantity));

  async function submit(event: FormEvent, selectedSku: string) {
    event.preventDefault();
    setPreview(null);
    const next = Number(value);
    if (!Number.isInteger(next) || next < 1 || next > 10_000) {
      setError('Укажите целое количество от 1 до 10 000.');
      return;
    }
    setBusy(true);
    setError('');
    try {
      const result = await previewQuote(state.session_id, selectedSku, next);
      if (result.revision !== state.revision) {
        refresh();
      } else {
        setPreview(result);
      }
    } catch (failure) {
      setError(errorText(failure));
    } finally {
      setBusy(false);
    }
  }

  return <div className="qc-sandbox">
    <h3>Попробовать изменение</h3>
    <form className="qc-form" onSubmit={event => void submit(event, item.sku)}>
      <label>Позиция<select value={item.sku} disabled={busy} onChange={event => {
        setSku(event.target.value);
        setQuantity(null);
        setPreview(null);
        setError('');
      }}>
        {state.current.items.map(line => <option key={line.sku} value={line.sku}>{line.name} · {line.sku}</option>)}
      </select></label>
      <label>Новое количество<input type="number" inputMode="numeric" required min={1} max={10_000}
        step={1} disabled={busy} value={value} onChange={event => {
          setQuantity(event.target.value);
          setPreview(null);
          setError('');
        }} /></label>
      <button disabled={busy}>{busy ? 'Считаем…' : 'Рассчитать'}</button>
    </form>
    {error && <p className="qc-error" role="alert">{error}</p>}
    {preview && <Preview result={preview} />}
  </div>;
}

function QuoteCheckCase({ sessionId }: { sessionId: string }) {
  const [state, setState] = useState<QuoteCheckState | null>(null);
  const [error, setError] = useState('');
  const [attempt, setAttempt] = useState(0);
  const refresh = () => {
    setState(null);
    setError('');
    setAttempt(value => value + 1);
  };

  useEffect(() => {
    let active = true;
    void readQuoteCheck(sessionId).then(result => {
      if (active) setState(result);
    }).catch(failure => {
      if (active) setError(errorText(failure));
    });
    return () => { active = false; };
  }, [sessionId, attempt]);

  return <section className="quote-check" aria-label="Проверка КП">
    <header className="qc-heading">
      <h2>Проверка КП</h2>
      {state && <span className={'qc-status qc-status-' + state.current.status}>{statusLabels[state.current.status]}</span>}
    </header>
    {!state && !error && <p className="qc-muted" role="status">Загружаем состояние заявки…</p>}
    {error && <div className="qc-error" role="alert">
      <p>{error}</p><button type="button" className="secondary" onClick={refresh}>Повторить</button>
    </div>}
    {state && <>
      <Comparison state={state} />
      <dl className="qc-checks">
        {state.checks.map(check => <div key={check.code}>
          <dt>{checkLabels[check.code]} <small>{checkStates[check.state]}</small></dt>
          <dd>{check.message}</dd>
        </div>)}
      </dl>
      <PreviewForm state={state} refresh={refresh} />
    </>}
  </section>;
}

export function QuoteCheck({ sessionId, revision }: { sessionId: string; revision: number }) {
  return <QuoteCheckCase key={sessionId + ':' + revision} sessionId={sessionId} />;
}
