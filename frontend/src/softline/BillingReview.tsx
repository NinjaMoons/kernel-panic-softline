import { useState, type FormEvent } from 'react';
import { api, errorText } from '../api';

export type Bill = {
  proposal_id: string; accepted: boolean; total: string; vat: string; currency: string;
  basis: Record<string, string>;
  lines: Array<{sku: string; name: string; quantity: number; amount: string}>;
};

const fields = [
  ['supplier', 'Поставщик'], ['supplier_inn', 'ИНН поставщика'], ['bank', 'Банк поставщика'],
  ['bic', 'БИК'], ['account', 'Расчётный счёт'], ['buyer', 'Плательщик'], ['buyer_inn', 'ИНН плательщика'],
  ['discount_percent', 'Согласованная скидка, %'], ['vat_included_percent', 'Ставка НДС в цене, %'],
  ['due', 'Оплатить до'], ['source', 'Основание проверки реквизитов и условий'],
] as const;

export function BillingForm({ id, buyer, onSaved }: {id: string; buyer?: string; onSaved: () => void}) {
  const [notice, setNotice] = useState('');
  const [busy, setBusy] = useState(false);
  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    const values = Object.fromEntries(new FormData(event.currentTarget));
    setBusy(true);
    try {
      await api('/api/softline/quote/manager/requests/' + id + '/billing', values);
      setNotice('Расчёт передан покупателю для подтверждения.');
      onSaved();
    } catch (error) { setNotice(errorText(error)); }
    finally { setBusy(false); }
  }
  return <details><summary>Согласовать условия и подготовить счёт</summary>
    <form onSubmit={save}>{fields.map(([key, label]) => <label key={key}>{label}
      <input required name={key} defaultValue={key === 'buyer' ? buyer : undefined}
        type={key === 'due' ? 'date' : key.endsWith('percent') ? 'number' : 'text'}
        step={key.endsWith('percent') ? '0.01' : undefined} min={key.endsWith('percent') ? 0 : undefined}
        max={key.endsWith('percent') ? 100 : undefined} maxLength={200} /></label>)}
      <button disabled={busy} type="submit">Передать расчёт покупателю</button>
      {notice && <p role="status">{notice}</p>}
    </form></details>;
}

export function BillingSummary({bill}: {bill: Bill}) {
  return <section aria-label="Предложенные условия счёта"><h3>Условия счёта</h3>
    <p>{bill.basis.supplier} · ИНН {bill.basis.supplier_inn} → {bill.basis.buyer} · ИНН {bill.basis.buyer_inn}</p>
    <p>{bill.basis.bank} · БИК {bill.basis.bic} · счёт {bill.basis.account}</p>
    <ul>{bill.lines.map(line => <li key={line.sku}>{line.name} × {line.quantity} — {line.amount} {bill.currency}</li>)}</ul>
    <p>Итого {bill.total} {bill.currency}, в том числе НДС {bill.vat}. Скидка {bill.basis.discount_percent}%. Оплатить до {bill.basis.due}.</p>
    <p>Основание — {bill.basis.source}</p></section>;
}
