import { useEffect, useLayoutEffect, useRef, useState } from 'react';

type Result = { isFinal: boolean; 0: { transcript: string } };
type Recognition = {
  lang: string; continuous: boolean; interimResults: boolean;
  start(): void; abort(): void;
  onresult: ((event: { results: ArrayLike<Result> }) => void) | null;
  onerror: ((event: { error: string }) => void) | null;
  onend: (() => void) | null;
};
type SpeechWindow = Window & {
  SpeechRecognition?: new () => Recognition;
  webkitSpeechRecognition?: new () => Recognition;
};
type Props = {
  disabled: boolean;
  onFinal: (text: string, onAnswer: (answer?: string) => void) => Promise<boolean>;
};
type Phase = 'closed' | 'consent' | 'listening' | 'waiting' | 'speaking';
const labels = { listening: 'Микрофон включён. Говорите.', waiting: 'Ждём ответ консультанта…', speaking: 'Консультант отвечает.' };

export function BrowserCall(props: Props) {
  const [phase, setPhase] = useState<Phase>('closed');
  const [transcript, setTranscript] = useState('');
  const [notice, setNotice] = useState('');
  const latest = useRef(props);
  useLayoutEffect(() => { latest.current = props; });
  const generation = useRef(0);
  const listener = useRef<Recognition>();
  const utterance = useRef<SpeechSynthesisUtterance>();
  const speechWindow = window as SpeechWindow;
  const Recognizer = speechWindow.SpeechRecognition ?? speechWindow.webkitSpeechRecognition;

  function release() {
    ++generation.current;
    const old = listener.current;
    listener.current = undefined;
    if (old) {
      old.onresult = old.onerror = old.onend = null;
      old.abort();
    }
    if (utterance.current) {
      utterance.current.onend = utterance.current.onerror = null;
      utterance.current = undefined;
      window.speechSynthesis?.cancel();
    }
  }
  function finish(message = '') {
    release();
    setPhase('closed');
    setTranscript('');
    setNotice(message);
  }
  useEffect(() => {
    const background = () => { if (document.hidden) finish(); };
    document.addEventListener('visibilitychange', background);
    return () => { document.removeEventListener('visibilitychange', background); release(); };
  }, []);
  useEffect(() => {
    if (props.disabled && listener.current) finish();
  }, [props.disabled]);

  function listen() {
    if (!Recognizer || latest.current.disabled || document.hidden) return finish();
    const session = ++generation.current;
    const current = () => generation.current === session;
    const rec = new Recognizer();
    listener.current = rec;
    rec.lang = 'ru-RU';
    rec.continuous = false;
    rec.interimResults = true;
    setPhase('listening');
    setTranscript('');
    setNotice('');
    rec.onend = () => { if (current() && listener.current === rec) finish('Речь не распознана. Можно начать ещё раз.'); };
    rec.onerror = event => {
      if (!current() || listener.current !== rec) return;
      finish(event.error === 'not-allowed' || event.error === 'service-not-allowed'
        ? 'Браузер не разрешил голосовой ввод. Проверьте разрешение микрофона или напишите сообщение.'
        : 'Распознавание недоступно. Можно повторить попытку или написать сообщение.');
    };
    rec.onresult = event => {
      if (!current() || listener.current !== rec || latest.current.disabled) return;
      const results = Array.from(event.results);
      const text = results.map(result => result[0].transcript).join(' ').trim();
      setTranscript(text);
      if (!text || !results.every(result => result.isFinal)) return;
      listener.current = undefined;
      rec.onresult = rec.onerror = rec.onend = null;
      rec.abort();
      if (text.length > 1000) return finish('Реплика длиннее 1000 символов. Произнесите её по частям.');
      setPhase('waiting');
      let answered = false;
      void latest.current.onFinal(text, answer => {
        if (!current() || answered) return;
        answered = true;
        if (!answer) return finish('Ответ пока недоступен. Проверьте состояние сообщения в чате.');
        if (!window.speechSynthesis || !window.SpeechSynthesisUtterance) return finish('Ответ доступен в чате. Озвучивание в этом браузере недоступно.');
        const speech = new SpeechSynthesisUtterance(answer);
        speech.lang = 'ru-RU';
        utterance.current = speech;
        speech.onend = () => {
          if (!current()) return;
          utterance.current = undefined;
          listen();
        };
        speech.onerror = () => { if (current()) finish('Озвучивание прервано. Ответ доступен в чате.'); };
        setPhase('speaking');
        try { window.speechSynthesis.speak(speech); }
        catch { finish('Озвучивание недоступно. Ответ доступен в чате.'); }
      }).then(waiting => {
        if (current() && !answered && !waiting) finish('Откройте сообщение в чате, чтобы повторить отправку.');
      }).catch(() => { if (current()) finish('Голосовой разговор прерван. Продолжите в чате.'); });
    };
    try { rec.start(); } catch { finish('Микрофон недоступен. Проверьте настройки браузера.'); }
  }
  const active = phase !== 'closed' && phase !== 'consent';
  return <div aria-label="Голосовая консультация" className="sl-browser-call">
    {phase === 'closed' && <button type="button" className="secondary" disabled={props.disabled}
      onClick={() => { setNotice(''); if (Recognizer) setPhase('consent'); else setNotice('Этот браузер не поддерживает распознавание речи. Введите сообщение в чате.'); }}>
      Голосовая консультация</button>}
    {phase === 'consent' && <>
      <p>Браузер может передать звук своему сервису распознавания, а текст ответа — сервису озвучивания. Распознанная фраза отправится в этот чат. После озвучивания ответа микрофон включится снова до завершения разговора.</p>
      <button type="button" disabled={props.disabled} onClick={listen}>Разрешить и начать</button>{' '}
      <button type="button" className="secondary" onClick={() => finish()}>Отмена</button>
    </>}
    {active && <>
      <span role="status">{labels[phase]}</span>{' '}
      <button type="button" className="secondary" onClick={() => finish()}>Завершить разговор</button>
      {transcript && <p aria-label="Распознанная речь">{transcript}</p>}
    </>}
    {notice && <p role="status">{notice}</p>}
  </div>;
}
