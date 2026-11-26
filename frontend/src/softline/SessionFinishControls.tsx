import { useEffect, useRef, useState } from 'react';
import { api, ApiError, errorText } from '../api';
import { parseMemoryStatus, type MemoryStatus } from './sessionJournal';

type Props = {
  sessionId: string;
  status: MemoryStatus;
  disabled: boolean;
  automatic: boolean;
  onUpdate: (status: MemoryStatus) => void;
  onRefresh: () => void;
};

export function SessionFinishControls({ sessionId, status, disabled, automatic, onUpdate, onRefresh }: Props) {
  const [submitted, setSubmitted] = useState(false);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState('');
  const active = useRef(false);
  const sending = useRef(false);
  const checks = useRef(0);

  useEffect(() => {
    active.current = true;
    return () => { active.current = false; };
  }, []);

  useEffect(() => {
    if (!automatic || disabled || !(submitted || status.state === 'running')
      || status.state === 'done' || status.state === 'failed' || checks.current >= 12) return;
    const timer = window.setInterval(() => {
      checks.current += 1;
      onRefresh();
      if (checks.current >= 12) window.clearInterval(timer);
    }, 2500);
    return () => window.clearInterval(timer);
  }, [automatic, disabled, onRefresh, status.state, submitted]);

  if (status.state === 'done' || status.state === 'failed') return null;

  async function finish() {
    if (disabled || sending.current) return;
    sending.current = true;
    setPending(true);
    setError('');
    try {
      const next = parseMemoryStatus(await api(`/api/softline/journal/sessions/${sessionId}/finish`, {
        watermark_event_id: status.watermark_event_id,
      }));
      if (!next || next.watermark_event_id !== status.watermark_event_id) {
        throw new ApiError(0, 'Сервер не подтвердил подготовку итога.');
      }
      if (active.current) {
        setSubmitted(true);
        onUpdate(next);
      }
    } catch (problem) {
      if (active.current) {
        setError(errorText(problem));
        if (problem instanceof ApiError && problem.status === 409) onRefresh();
      }
    } finally {
      sending.current = false;
      if (active.current) setPending(false);
    }
  }

  return <>
    {submitted || status.state === 'running'
      ? <button type="button" className="sl-reset secondary" disabled={disabled || pending}
          onClick={onRefresh}>Проверить итог</button>
      : <button type="button" className="sl-reset secondary" disabled={disabled || pending}
          onClick={() => void finish()}>{pending ? 'Готовим итог…' : 'Подготовить итог диалога'}</button>}
    {error && <p className="error" role="alert">{error}</p>}
  </>;
}
