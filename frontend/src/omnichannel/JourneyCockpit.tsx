import { FormEvent, useEffect, useState } from 'react';
import { api, ApiError, errorText } from '../api';
import './journey.css';

type Fact = {
  id: string; key: string; status: string; value: unknown; source_kind: string;
  source_id: string; revision: number;
};
type Conflict = { id: string; key: string; left: string; right: string; status: string };
type Step = { stage: string; channel: string; at: string; detail: string; excerpt?: string };
type CaseList = { id: string; title: string; stage: string; revision: number; legal_name?: string; open?: boolean };
type OrderCard = {
  session_id: string; revision: number; quote_version: number | null;
  payer: string | null; payer_id?: string | null;
  items: { sku?: string; name?: string; quantity?: number | null }[];
  documents: { kind: string; version: number; href: string }[];
  source: string;
};
type Timeline = {
  case_id: string; organization: string; stage: string; revision: number;
  participants: { name: string; role: string; address: string | null }[];
  sessions: string[];
  confirmed: Fact[]; proposed: Fact[]; conflicts: Conflict[];
  unknown: string[]; open_questions: string[];
  quote_version_ref: number | null;
  next_action: { action: string; basis?: string };
  orders?: OrderCard[];
  timeline: Step[];
  outbound: { id: string; kind: string; status: string; subject: string; attempts: number }[];
};

export function JourneyCockpit() {
  const [cases, setCases] = useState<CaseList[]>([]);
  const [selected, setSelected] = useState('');
  const [card, setCard] = useState<Timeline | null>(null);
  const [password, setPassword] = useState('');
  const [reply, setReply] = useState('');
  const [error, setError] = useState('');
  const [needsLogin, setNeedsLogin] = useState(false);

  async function loadCases() {
    const rows = await api<CaseList[]>('/api/omni/manager/cases');
    setCases(rows);
    setNeedsLogin(false);
    if (!selected && rows[0]) setSelected(rows[0].id);
  }

  async function loadCase(id: string) {
    setCard(await api<Timeline>('/api/omni/manager/cases/' + id));
  }

  useEffect(() => {
    loadCases().catch(reason => {
      if (reason instanceof ApiError && reason.status === 401) setNeedsLogin(true);
      else setError(errorText(reason));
    });
  }, []);

  useEffect(() => {
    if (!selected) return;
    loadCase(selected).catch(reason => setError(errorText(reason)));
  }, [selected]);

  async function login(event: FormEvent) {
    event.preventDefault();
    setError('');
    try {
      await api('/api/manager/login', { password });
      await loadCases();
    } catch (reason) {
      setError(errorText(reason));
    }
  }

  async function act(path: string, body: object) {
    setError('');
    try {
      await api(path, body);
      if (selected) await loadCase(selected);
    } catch (reason) {
      setError(errorText(reason));
    }
  }

  if (needsLogin) {
    return <main className="journey">
      <form onSubmit={login}>
        <h1>Путь обращения</h1>
        <label>Пароль менеджера
          <input type="password" value={password} onChange={event => setPassword(event.target.value)} />
        </label>
        <button>Войти</button>
        {error ? <p role="alert">{error}</p> : null}
      </form>
    </main>;
  }

  const factValue = (id: string) => {
    const fact = [...(card?.confirmed ?? []), ...(card?.proposed ?? [])].find(item => item.id === id);
    return fact ? `${fact.key}: ${JSON.stringify(fact.value)}` : id.slice(0, 8);
  };

  return <main className="journey">
    <h1>Путь обращения</h1>
    {error ? <p role="alert">{error}</p> : null}
    <div className="journey-layout">
      <ul aria-label="Обращения">
        {cases.map(item => <li key={item.id}>
          <button className={item.id === selected ? '' : 'secondary'} onClick={() => setSelected(item.id)}>
            {item.open ? 'открыто · ' : ''}{item.legal_name ? item.legal_name + ' · ' : ''}{item.title}
          </button>
        </li>)}
        {!cases.length ? <li>Открытых обращений нет.</li> : null}
      </ul>
      {card ? <article>
        <p>{card.organization} · {card.stage} · ревизия {card.revision}</p>
        <p>Участники: {card.participants.map(person => `${person.name} (${person.role}${person.address ? ', ' + person.address : ''})`).join('; ') || 'нет'}</p>
        <p>Подтверждённые каналы: {card.participants.filter(person => person.address).map(person => person.address).join(', ') || 'нет'}</p>
        <p>Диалоги: {card.sessions.join(', ') || 'не связаны'}</p>
        <p>Версия КП: {card.quote_version_ref ?? 'ещё нет'}</p>
        <p>Дальше: {card.next_action.action}{card.next_action.basis ? ` — ${card.next_action.basis}` : ''}</p>
        {(card.orders ?? []).map(order => <section key={order.session_id}>
          <h2>Заказ · источник {order.source}</h2>
          <p>Ревизия {order.revision} · плательщик {order.payer || order.payer_id || 'не указан'}</p>
          <ul>{order.items.map((item, index) => <li key={item.sku ?? index}>
            {item.sku} · {item.name} · {item.quantity ?? 'количество не задано'}
          </li>)}</ul>
          <ul>{order.documents.map(document => <li key={document.href}>
            <a href={document.href}>{document.kind} v{document.version}</a>
          </li>)}</ul>
        </section>)}
        {card.unknown.length ? <p>Неизвестно: {card.unknown.join(', ')}</p> : null}
        {card.open_questions.length ? <p>Открытые вопросы: {card.open_questions.join(' ')}</p> : null}
        <ol aria-label="Ход обращения">
          {card.timeline.map((step, index) => <li key={index} className={'channel channel-' + step.channel}>
            <strong>{step.stage}</strong> · <span>{step.channel}</span>
            <div>{step.detail}</div>
            {step.excerpt ? <div>{step.excerpt}</div> : null}
          </li>)}
        </ol>
        <h2>Предложенные требования</h2>
        <ul>
          {card.proposed.map(fact => <li key={fact.id}>
            {fact.key} = {JSON.stringify(fact.value)} · {fact.source_kind}
            <button onClick={() => void act(
              `/api/omni/manager/cases/${card.case_id}/facts/${fact.id}/reject`,
              { expected_revision: fact.revision },
            )}>Отклонить</button>
          </li>)}
        </ul>
        <h2>Конфликты</h2>
        <ul>
          {card.conflicts.map(conflict => <li key={conflict.id}>
            {conflict.key}
            <button onClick={() => void act(
              `/api/omni/manager/cases/${card.case_id}/conflicts/${conflict.id}/resolve`,
              { keep_fact_id: conflict.left },
            )}>Оставить {factValue(conflict.left)}</button>
            <button onClick={() => void act(
              `/api/omni/manager/cases/${card.case_id}/conflicts/${conflict.id}/resolve`,
              { keep_fact_id: conflict.right },
            )}>Оставить {factValue(conflict.right)}</button>
          </li>)}
        </ul>
        <h2>Подтверждённое</h2>
        <ul>{card.confirmed.map(fact => <li key={fact.id}>{fact.key} = {JSON.stringify(fact.value)}</li>)}</ul>
        <form onSubmit={event => {
          event.preventDefault();
          void act(`/api/omni/manager/cases/${card.case_id}/replies`, { body: reply }).then(() => setReply(''));
        }}>
          <label>Черновик ответа, без отправки
            <textarea value={reply} onChange={event => setReply(event.target.value)} />
          </label>
          <button>Сохранить черновик</button>
          <button type="button" onClick={() => void act(`/api/omni/manager/cases/${card.case_id}/follow-up`, {})}>
            Черновик следующего шага
          </button>
        </form>
        <ul aria-label="Исходящие">
          {card.outbound.map(item => <li key={item.id}>
            {item.subject} · {item.status} · попыток {item.attempts}
            {item.status === 'held' ? <button onClick={() => void act('/api/omni/manager/replies/' + item.id + '/approve', {})}>Отправить</button> : null}
            {item.status === 'failed' ? <button onClick={() => void act('/api/omni/manager/replies/' + item.id + '/retry', {})}>Повторить</button> : null}
          </li>)}
        </ul>
      </article> : null}
    </div>
  </main>;
}
