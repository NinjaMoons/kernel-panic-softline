export type CatalogPrice = {
  display_price?: { amount: string; currency: string } | null;
  price?: string | number | null;
  currency?: string | null;
};

/** Display the server's unit price. Older receipts can contain a plain catalog value only. */
export function catalogPrice(offer: CatalogPrice): string | null {
  const current = 'display_price' in offer;
  const raw = current ? offer.display_price?.amount : offer.price;
  const currency = current ? offer.display_price?.currency : offer.currency;
  if (typeof raw !== 'string' && typeof raw !== 'number') return null;
  const amount = String(raw);
  if (!/^[0-9]{1,12}(?:\.[0-9]{1,2})?$/.test(amount) || Number(amount) <= 0) return null;
  if (typeof currency !== 'string' || !['RUB', 'USD', 'EUR', 'CNY'].includes(currency)) return null;
  return `${amount} ${currency}`;
}
