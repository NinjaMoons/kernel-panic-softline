import { isSessionUuid } from './sessionJournal';

const QUOTE_REQUEST_STORAGE_KEY = 'softline.quote.requestId';
let epoch = 0;

export function currentReceiptEpoch() { return epoch; }

export function readStoredQuoteRequestId(): string | undefined {
  try {
    const value = sessionStorage.getItem(QUOTE_REQUEST_STORAGE_KEY);
    if (isSessionUuid(value)) return value;
    if (value != null) sessionStorage.removeItem(QUOTE_REQUEST_STORAGE_KEY);
  } catch {
    // Storage may be disabled in the browser.
  }
  return undefined;
}

export function rememberVerifiedQuoteRequestId(requestId: string, requestEpoch: number) {
  if (requestEpoch !== epoch || !isSessionUuid(requestId)) return;
  try {
    sessionStorage.setItem(QUOTE_REQUEST_STORAGE_KEY, requestId);
  } catch {
    // The current view can still show the receipt.
  }
}

export function forgetStoredQuoteRequestId(requestId: string) {
  try {
    if (sessionStorage.getItem(QUOTE_REQUEST_STORAGE_KEY) === requestId) {
      sessionStorage.removeItem(QUOTE_REQUEST_STORAGE_KEY);
    }
  } catch {
    // Ignore storage failures for an unavailable receipt.
  }
}

export function discardQuoteReceiptLink() {
  epoch += 1;
  try {
    sessionStorage.removeItem(QUOTE_REQUEST_STORAGE_KEY);
  } catch {
    // A reset also retires all in-flight work in this tab.
  }
}
