/** Client helpers for optional Softline journal restore. sessionStorage holds only a dialog UUID. */
import { catalogFieldReceipts, type CatalogFieldReceipt } from './CatalogSourceFacts';
import { safeToolObservations } from './AnswerTrace';

export const SESSION_STORAGE_KEY = 'softline.journal.sessionId';

const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;

export type JournalEvent = {
  event_id?: string;
  session_id?: string;
  request_id?: string;
  created_at?: string;
  question?: unknown;
  answer?: unknown;
  outcome?: unknown;
  actor_role?: unknown;
  path?: unknown;
  sources?: unknown;
  telemetry?: { mode?: unknown; tool_observations?: unknown };
  reply_to_event_id?: string;
};

export type MemoryStatus = {
  state: 'pending' | 'running' | 'done' | 'failed';
  watermark_event_id: string;
  summary?: {
    version?: number;
    turn_count?: number;
    paths?: Record<string, number>;
    outcomes?: Record<string, number>;
    pending_topics?: { source_id: string; event_id: string }[];
  } | null;
};

export type RestoredTurn = {
  message: string;
  response: { answer: string; state: undefined; offers: []; sources?: CatalogFieldReceipt[];
    telemetry?: { tool_observations: ReturnType<typeof safeToolObservations> };
    journal?: { status: 'saved'; event_id: string; manager_request: true } };
  manager?: boolean;
  managerEventId?: string;
  replyToEventId?: string;
};

export function isSessionUuid(value: unknown): value is string {
  return typeof value === 'string' && UUID_RE.test(value);
}

export function readStoredSessionId(): string | undefined {
  try {
    const value = sessionStorage.getItem(SESSION_STORAGE_KEY);
    return isSessionUuid(value) ? value : undefined;
  } catch {
    return undefined;
  }
}

export function writeStoredSessionId(sessionId: string) {
  if (!isSessionUuid(sessionId)) return;
  try {
    sessionStorage.setItem(SESSION_STORAGE_KEY, sessionId);
  } catch {
    // Private mode or quota — chat still works without persistence.
  }
}

export function clearStoredSessionId() {
  try {
    sessionStorage.removeItem(SESSION_STORAGE_KEY);
  } catch {
    // Ignore storage failures.
  }
}

/** Map journal rows (newest-first from API) to chat turns oldest→newest. No catalog state. */
export function turnsFromJournalEvents(events: JournalEvent[]): RestoredTurn[] {
  if (!Array.isArray(events)) return [];
  const turns: RestoredTurn[] = [];
  for (let index = events.length - 1; index >= 0; index -= 1) {
    const event = events[index];
    if (!event) continue;
    const answer = typeof event.answer === 'string' ? event.answer : '';
    if (event.outcome === 'manager_reply' || event.actor_role === 'manager') {
      if (!answer.trim()) continue;
      turns.push({
        message: '',
        manager: true,
        managerEventId: typeof event.event_id === 'string' ? event.event_id : undefined,
        replyToEventId: event.reply_to_event_id,
        response: { answer, state: undefined, offers: [] },
      });
      continue;
    }
    if (typeof event.question !== 'string' || !event.question.trim()) continue;
    const catalogAnswer = event.path === 'C' && event.outcome === 'answered'
      && typeof event.telemetry?.mode === 'string'
      && ['catalog_rules', 'catalog_verified_fact', 'api_agent', 'api_degraded', 'open_weight_agent',
        'open_weight_degraded', 'open_weight_schema_agent'].includes(event.telemetry.mode);
    const receipts = catalogAnswer ? catalogFieldReceipts(event.sources) : [];
    const steps = safeToolObservations(event.telemetry?.tool_observations);
    turns.push({
      message: event.question,
      response: { answer, state: undefined, offers: [], ...(receipts.length ? { sources: receipts } : {}),
        ...(steps.length ? { telemetry: { tool_observations: steps } } : {}),
        ...(event.outcome === 'manager_request' && event.event_id
        ? { journal: { status: 'saved' as const, event_id: event.event_id, manager_request: true as const } } : {}) },
    });
  }
  return turns;
}

export function memoryStatusLabel(status: MemoryStatus | null | undefined): string | undefined {
  if (status == null) return undefined;
  switch (status.state) {
    case 'pending':
      return 'Память диалога: ожидает обработки';
    case 'running':
      return 'Память диалога: обрабатывается';
    case 'done': {
      const turns = status.summary?.turn_count;
      return typeof turns === 'number'
        ? `Память диалога: обработана (${turns} репл.)`
        : 'Память диалога: обработана';
    }
    case 'failed':
      return 'Память диалога: обработка не удалась';
    default:
      return undefined;
  }
}

export function parseMemoryStatus(value: unknown): MemoryStatus | null {
  if (value == null) return null;
  if (!value || typeof value !== 'object') return null;
  const row = value as Record<string, unknown>;
  const state = row.state;
  if (state !== 'pending' && state !== 'running' && state !== 'done' && state !== 'failed') {
    return null;
  }
  if (typeof row.watermark_event_id !== 'string' || !row.watermark_event_id) return null;
  const summary = row.summary;
  return {
    state,
    watermark_event_id: row.watermark_event_id,
    summary: summary && typeof summary === 'object' ? summary as MemoryStatus['summary'] : null,
  };
}
