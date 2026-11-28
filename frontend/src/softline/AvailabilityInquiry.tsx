/** One explicit manager check for a displayed card. Does not confirm stock or prepare a quote. */
export const AVAILABILITY_INQUIRY = 'Попросить менеджера проверить наличие выбранной позиции';

export type AvailabilityInquiryProps = {
  available?: boolean | null;
  onRequest?: () => void;
  disabled?: boolean;
};

function captionFor(available: boolean | null | undefined): string | undefined {
  if (available === null) return 'Уточнить наличие у менеджера';
  if (available === false) return 'Уточнить поставку у менеджера';
  return undefined;
}

export function AvailabilityInquiry({ available, onRequest, disabled }: AvailabilityInquiryProps) {
  const caption = captionFor(available);
  if (!caption || typeof onRequest !== 'function') return null;
  const inactive = disabled === true;
  return <button type="button" className="secondary" disabled={inactive}
    onClick={() => { if (!inactive) onRequest(); }}>{caption}</button>;
}
