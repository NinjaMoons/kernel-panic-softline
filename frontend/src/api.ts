export type AccessState = { mode: 'local' | 'protected'; manager_authenticated: boolean };
export type Status = 'collecting' | 'review' | 'offer' | 'ready';
export type Decision = 'approve' | 'reject';
export type ManagerDecision = Decision | 'counter';
export type Role = 'customer' | 'assistant' | 'manager';
export type Condition = 'discount' | 'postpay' | 'priority';
export type Term = { status: 'pending' | 'approved' | 'rejected'; description: string };
export type Counteroffer = { id: string; terms: Partial<Record<Condition, string>>; total: string | null };
export type Message = { role: Role; text: string; created_at: string };
export type AuditEvent = { type: string; detail: string; created_at: string };
export type Draft = {
  id: string; session_id: string; title: string; body: string;
  status: 'draft' | 'published' | 'rejected';
};
export type Session = {
  id: string;
  solution?: {
    proposal_id: string;
    candidates: { id: string; total_rub: string; lines: { name: string; sku: string; quantity: number }[] }[];
    selected_id: string | null;
    confirmation_text: string | null;
    preview_standard_total_rub?: string | null;
  } | null;
  revision: number;
  status: Status;
  mode: 'demo' | 'llm';
  order: {
    product: { sku: string; name: string } | null;
    items: { sku: string; name: string; quantity: number | null; pricing_unit?: string | null }[];
    unresolved?: { label: string; quantity: number | null }[];
    quantity: number | null;
    period: 'annual' | 'unsupported' | null;
    payer: string | null;
    counteroffer: Counteroffer | null;
    terms: Partial<Record<Condition, Term>>;
    support: 'pending' | 'resolved' | null;
  };
  standard_estimate: string | null;
  commercial?: {
    catalog_revision: string;
    currency: string;
    base: string | null;
    policy_revision: string;
    pinned_catalog_revision: string | null;
    pinned_base: string | null;
    stale: boolean;
  };
  quote: {
    version: number; subtotal: string; discount: string; total: string;
    period: string; payment: string; delivery: string;
    documents: { quote: string | null; invoice: string | null };
    items?: { sku: string; name: string; quantity: number; unit_price: string; subtotal: string }[];
  } | null;
  messages: Message[];
};
export type Case = Session & { events: AuditEvent[] };
export type Deal = {
  revision: number;
  next_actions: { kind: string; description: string }[];
  catalog_sources: { sku: string; revision: string; unit_price_rub: string | null }[];
  conditions: { name: Condition; approval_blocker: string | null; allowed_decisions: ManagerDecision[] }[];
};
export type Timings = { p50_ms: number | null; p95_ms: number | null };
export type Metrics = {
  window: number;
  turns: number;
  demo_turns: number;
  llm_turns: number;
  agent: Timings;
  provider: Timings & { attempts: number; failed_attempts: number };
  usage: {
    reported_turns: number;
    prompt_tokens: number | null;
    completion_tokens: number | null;
    estimated_turns: number;
    estimated_cost_usd: string | null;
  };
};

export class ApiError extends Error {
  constructor(readonly status: number, message: string) {
    super(message);
  }
}

function detailText(detail: unknown): string {
  if (typeof detail === 'string') return detail;
  if (detail && typeof detail === 'object' && 'message' in detail) {
    const record = detail as { message?: unknown; base?: unknown; projected_total?: unknown };
    const message = typeof record.message === 'string' ? record.message : '';
    const extra = [
      typeof record.base === 'string' ? `Новая база ${record.base} ₽.` : '',
      typeof record.projected_total === 'string' ? `Новый итог при тех же условиях ${record.projected_total} ₽.` : '',
    ].filter(Boolean).join(' ');
    return [message, extra].filter(Boolean).join(' ') || 'Проверьте введённые данные и повторите попытку.';
  }
  return 'Проверьте введённые данные и повторите попытку.';
}

export const messageTimeoutMs = 90000;
const incompleteResponse = 'Сервер вернул неполный ответ. Повторите попытку.';

export async function api<T>(
  path: string, body?: object, timeoutMs = 20000, method: 'GET' | 'POST' | 'DELETE' = body ? 'POST' : 'GET',
): Promise<T> {
  let response: Response;
  try {
    response = await fetch(path, {
      cache: 'no-store',
      method,
      signal: AbortSignal.timeout(timeoutMs),
      ...(body ? {
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      } : {}),
    });
  } catch (error) {
    const timedOut = error instanceof Error && error.name === 'TimeoutError';
    throw new ApiError(0, timedOut
      ? 'Ответ занимает слишком много времени. Повторите отправку: тот же запрос не будет продублирован.'
      : 'Нет соединения с сервером. Проверьте, что приложение запущено, и повторите попытку.');
  }
  if (!response.ok) {
    const error: { detail?: unknown } = await response.json().catch(() => ({}));
    throw new ApiError(response.status, detailText(error.detail));
  }
  try {
    return await response.json() as T;
  } catch {
    throw new ApiError(response.status, incompleteResponse);
  }
}

export function requireSession(value: unknown): Session {
  if (!value || typeof value !== 'object') throw new ApiError(0, incompleteResponse);
  const session = value as Session;
  if (
    typeof session.id !== 'string'
    || typeof session.revision !== 'number'
    || !Array.isArray(session.messages)
    || !session.order
    || typeof session.order !== 'object'
  ) throw new ApiError(0, incompleteResponse);
  session.messages = session.messages.filter(message => Boolean(
    message && typeof message.text === 'string'
    && (message.role === 'customer' || message.role === 'assistant' || message.role === 'manager'),
  ));
  session.order.items ??= [];
  session.order.terms ??= {};
  return session;
}

export async function loadAccess(): Promise<AccessState> {
  try {
    return await api<AccessState>('/api/access');
  } catch (error) {
    if (error instanceof ApiError && error.status === 404) {
      return { mode: 'local', manager_authenticated: true };
    }
    throw error;
  }
}

export const errorText = (error: unknown) => (
  error instanceof Error ? error.message : 'Произошла ошибка.'
);

export const formatMoney = (value: string) => new Intl.NumberFormat('ru-RU', {
  style: 'currency', currency: 'RUB', minimumFractionDigits: 0,
}).format(Number(value));

export const formatTime = (stamp: string) => {
  const date = new Date(stamp);
  if (Number.isNaN(date.getTime())) return '';
  return new Intl.DateTimeFormat('ru-RU', {
    hour: '2-digit', minute: '2-digit',
  }).format(date);
};
