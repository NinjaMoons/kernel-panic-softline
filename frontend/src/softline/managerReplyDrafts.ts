/** In-memory reply drafts for the open manager tab. Not storage, not the server. */

export type ReplyDraft = {
  text: string;
  revision: number | null;
  activeSeconds: number | null;
};

const drafts = new Map<string, ReplyDraft>();
let accepting = true;
const limit = 86_400;

export function openReplyDrafts() {
  accepting = true;
}

export function sealReplyDrafts() {
  accepting = false;
  drafts.clear();
}

export function replyDraft(eventId: string): ReplyDraft | undefined {
  return accepting ? drafts.get(eventId) : undefined;
}

export function rememberReplyDraft(eventId: string, draft: ReplyDraft) {
  if (!accepting || !eventId) return;
  const text = draft.text.slice(0, 1200);
  if (!text.trim() && draft.activeSeconds === null) {
    drafts.delete(eventId);
    return;
  }
  drafts.set(eventId, {
    text,
    revision: draft.revision,
    activeSeconds: draft.activeSeconds,
  });
}

export function forgetReplyDraft(eventId: string) {
  drafts.delete(eventId);
}

export function keptActiveSeconds(earlier: number | null, visit: number | null): number | null {
  if (visit === null) return earlier;
  if (earlier === null) return visit;
  if (!Number.isInteger(earlier) || !Number.isInteger(visit) || earlier < 0 || visit < 0) return visit;
  return Math.min(limit, earlier + visit);
}
