import { useCallback, useEffect, useRef, useState } from 'react';

const maxMs = 86_400_000;
let pauseCurrent: (() => void) | null = null;

export function useReplyTimer() {
  const elapsed = useRef(0);
  const started = useRef<number | null>(null);
  const optedIn = useRef(false);
  const [running, setRunning] = useState(false);
  const [seconds, setSeconds] = useState<number | null>(null);

  const read = useCallback(() => Math.min(maxMs, elapsed.current +
    (started.current === null ? 0 : performance.now() - started.current)), []);

  const pause = useCallback(() => {
    const ms = read();
    elapsed.current = ms;
    started.current = null;
    if (pauseCurrent === pause) pauseCurrent = null;
    const value = optedIn.current ? Math.floor(ms / 1000) : null;
    setRunning(false);
    setSeconds(value);
    return value;
  }, [read]);

  function start() {
    if (document.hidden || started.current !== null || elapsed.current >= maxMs) return;
    pauseCurrent?.();
    pauseCurrent = pause;
    optedIn.current = true;
    started.current = performance.now();
    setSeconds(Math.floor(elapsed.current / 1000));
    setRunning(true);
  }

  function clear() {
    pause();
    optedIn.current = false;
    elapsed.current = 0;
    setSeconds(null);
  }

  useEffect(() => {
    if (!running) return;
    const hidden = () => { if (document.hidden) pause(); };
    const tick = window.setInterval(() => {
      const ms = read();
      if (ms >= maxMs) pause();
      else setSeconds(Math.floor(ms / 1000));
    }, 250);
    document.addEventListener('visibilitychange', hidden);
    window.addEventListener('blur', pause);
    window.addEventListener('pagehide', pause);
    // Also covers a page hidden between starting and installing the listener.
    hidden();
    return () => {
      window.clearInterval(tick);
      document.removeEventListener('visibilitychange', hidden);
      window.removeEventListener('blur', pause);
      window.removeEventListener('pagehide', pause);
      if (pauseCurrent === pause) pauseCurrent = null;
    };
  }, [running, pause, read]);

  return { running, seconds, start, pause, clear };
}

export function ReplyTimer({ timer, disabled }: { timer: ReturnType<typeof useReplyTimer>; disabled: boolean }) {
  return <fieldset disabled={disabled}>
    <legend>Добровольный замер работы над ответом</legend>
    {timer.seconds !== null && <span>Учтено секунд — {timer.seconds} </span>}
    <button type="button" disabled={timer.seconds === maxMs / 1000}
      onClick={timer.running ? timer.pause : timer.start}>
      {timer.running ? 'Приостановить замер' : timer.seconds === null ? 'Начать замер' : 'Продолжить замер'}
    </button>
    {timer.seconds !== null && <button type="button" onClick={timer.clear}>Сбросить замер</button>}
  </fieldset>;
}
