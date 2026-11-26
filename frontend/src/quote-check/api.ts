import { api } from '../api';
import type { Condition, Status, Term } from '../api';

export type QuoteItem = {
  sku: string | null;
  name: string | null;
  quantity: number | null;
  unit_price: string | null;
  subtotal: string | null;
};

export type CurrentItem = QuoteItem & { sku: string; name: string };

export type Current = {
  status: Status;
  items: CurrentItem[];
  terms: Partial<Record<Condition, Term>>;
  standard_estimate: string | null;
  quote_version: number | null;
  quote_total: string | null;
  offer_total: string | null;
};

export type IssuedQuote = {
  version: number;
  current: boolean;
  items: QuoteItem[];
  subtotal: string | null;
  discount: string | null;
  total: string | null;
  payment: string | null;
  delivery: string | null;
};

export type Change = {
  sku: string;
  before_quantity: number | null;
  after_quantity: number | null;
  kind: 'added' | 'removed' | 'quantity_changed';
};

type Check = {
  code: 'catalog_prices' | 'terms' | 'documents';
  state: 'ok' | 'pending' | 'missing';
  message: string;
};

export type QuoteCheckState = {
  session_id: string;
  revision: number;
  current: Current;
  issued: IssuedQuote[];
  changes: Change[];
  checks: Check[];
};

export type QuotePreview = {
  session_id: string;
  revision: number;
  projected: Current;
  changes: Change[];
  requires_review: boolean;
  live_quote_version: number | null;
};

const path = (id: string) => '/api/manager/cases/' + encodeURIComponent(id) + '/quote-check';

export const readQuoteCheck = (id: string) => api<QuoteCheckState>(path(id));
export const previewQuote = (id: string, sku: string, quantity: number) =>
  api<QuotePreview>(path(id) + '/preview', { sku, quantity });
