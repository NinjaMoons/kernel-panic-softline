import { useEffect, useState } from 'react';
import { api, errorText } from '../api';

type Mode = 'OFF' | 'ASSIST' | 'AUTO';
type Capability = { id: string; version: string; risk_tier: string; default_mode: Mode; estimated_cost_usd: string };
type Health = {
  kill: boolean;
  model_calls: number;
  estimated_cost_usd: string;
  queued: number;
  capabilities: { id: string; effective: Mode }[];
  adapters: { email: string; crm: string; paid_model: string };
};
type Fact = { name: string; value: string | number; source: string };
type ChatTenant = { tenant_id: string; sessions: number };
type CaseView = {
  case_id: string;
  domain: string;
  state: string;
  next_action: string;
  reason: string;
  facts: { fields?: Fact[]; gaps?: string[]; clarifications?: string[] };
  facts_effect: string;
  quality: { findings?: { code: string; severity: string; detail: string }[]; effect?: string };
  suggestion: { next_action?: string; reason?: string; state?: string };
  sla: { status?: string; effect?: string };
};

const labels: Record<string, string> = {
  smart_intake: 'Разбор обращения',
  quality_inspector: 'Проверка качества',
  workflow_autopilot: 'Следующий шаг',
  sla_watchdog: 'Контроль срока',
};

export function AutomationCockpit() {
  const [tenant, setTenant] = useState('demo');
  const [caps, setCaps] = useState<Capability[]>([]);
  const [health, setHealth] = useState<Health | null>(null);
  const [domain, setDomain] = useState<'goods' | 'service'>('goods');
  const [text, setText] = useState('Нужно 12 шт SKU-ABC-1, доставка в Казань.');
  const [current, setCurrent] = useState<CaseView | null>(null);
  const [cases, setCases] = useState<CaseView[]>([]);
  const [discovered, setDiscovered] = useState<ChatTenant[]>([]);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  async function refresh(next = tenant) {
    const [listed, state, owners, existing] = await Promise.all([
      api<{ items: Capability[] }>('/api/automation/capabilities'),
      api<Health>('/api/automation/tenants/' + encodeURIComponent(next) + '/health'),
      api<{ items: ChatTenant[]; current_client?: string | null }>('/api/automation/chat-tenants'),
      api<{ items: CaseView[] }>('/api/automation/tenants/' + encodeURIComponent(next) + '/cases'),
    ]);
    setCaps(listed.items);
    setHealth(state);
    setDiscovered(owners.items);
    setCases(existing.items);
    if (next === 'demo') {
      const known = new Set(owners.items.map(item => item.tenant_id));
      const preferred = owners.current_client && known.has(owners.current_client)
        ? owners.current_client
        : owners.items.find(item => item.tenant_id !== 'demo')?.tenant_id;
      if (preferred) setTenant(preferred);
    }
  }

  useEffect(() => {
    void refresh().catch(reason => setError(errorText(reason)));
    const timer = window.setInterval(() => {
      void refresh().catch(reason => setError(errorText(reason)));
    }, 1000);
    return () => window.clearInterval(timer);
  }, [tenant]);

  async function setMode(id: string, mode: Mode) {
    setError('');
    setBusy(true);
    try {
      await api('/api/automation/tenants/' + encodeURIComponent(tenant) + '/policy', { capability_id: id, mode });
      await refresh();
    } catch (reason) {
      setError(errorText(reason));
    } finally {
      setBusy(false);
    }
  }

  async function kill(engaged: boolean) {
    setError('');
    setBusy(true);
    try {
      await api('/api/automation/tenants/' + encodeURIComponent(tenant) + '/kill', { engaged });
      await refresh();
    } catch (reason) {
      setError(errorText(reason));
    } finally {
      setBusy(false);
    }
  }

  async function submit(event: { preventDefault: () => void }) {
    event.preventDefault();
    setError('');
    setBusy(true);
    setCurrent(null);
    try {
      const created = await api<{ accepted: boolean; reason?: string; case: CaseView | null }>(
        '/api/automation/tenants/' + encodeURIComponent(tenant) + '/cases',
        { domain, text, idempotency_key: crypto.randomUUID(), sla_policy: null },
      );
      if (!created.accepted || !created.case) {
        setError(created.reason === 'off'
          ? 'Разбор выключен. Включите режим ASSIST или AUTO либо снимите аварийный стоп.'
          : 'Обращение не принято.');
        return;
      }
      for (let step = 0; step < 6; step += 1) {
        const tick = await api<{ count: number }>('/api/automation/worker/tick', { limit: 8 });
        if (!tick.count) break;
      }
      setCurrent(await api<CaseView>(
        '/api/automation/tenants/' + encodeURIComponent(tenant) + '/cases/' + created.case.case_id,
      ));
      await refresh();
    } catch (reason) {
      setError(errorText(reason));
    } finally {
      setBusy(false);
    }
  }

  const modeOf = (id: string) => health?.capabilities.find(item => item.id === id)?.effective ?? 'OFF';

  return <main className="page">
    <div className="page-heading">
      <div>
        <h1>Автономность</h1>
        <p className="muted">Синтетический стенд. По умолчанию всё выключено. Пока сервер запущен, сообщение клиента обрабатывается само. Письма, CRM и платный API не вызываются.</p>
      </div>
    </div>
    {error ? <p className="error" role="alert">{error}</p> : null}
    <section className="panel" aria-label="Режимы возможностей">
      <div className="panel-heading"><h2>Режимы</h2></div>
      <div className="pad">
        <label>Стенд
          <input value={tenant} maxLength={64} onChange={event => setTenant(event.target.value.trim())} />
        </label>
        <div className="button-row">
          {discovered.map(item => <button key={item.tenant_id} type="button" className="secondary"
            aria-pressed={item.tenant_id === tenant}
            onClick={() => setTenant(item.tenant_id)}>
            Клиент {item.tenant_id.slice(0, 8)}
          </button>)}
        </div>
        <button type="button" className="secondary" disabled={busy} onClick={() => void refresh().catch(reason => setError(errorText(reason)))}>Обновить</button>
        <p className="muted">
          Аварийный стоп: {health?.kill ? 'включён' : 'выключен'}.
          Очередь: {health?.queued ?? 0}. Вызовы модели: {health?.model_calls ?? 0}. Оценка стоимости: {health?.estimated_cost_usd ?? '0'}.
          Почта: {health?.adapters.email ?? 'disabled'}. CRM: {health?.adapters.crm ?? 'disabled'}.
        </p>
        <button type="button" disabled={busy} onClick={() => void kill(!health?.kill)}>{health?.kill ? 'Снять стоп' : 'Аварийный стоп'}</button>
        <ul>{caps.map(item => <li key={item.id}>
          <strong>{labels[item.id] ?? item.id}</strong>
          <span className="muted"> · {item.version} · риск {item.risk_tier} · сейчас {modeOf(item.id)}</span>
          <div className="button-row">{(['OFF', 'ASSIST', 'AUTO'] as Mode[]).map(mode =>
            <button key={mode} type="button" className="secondary" disabled={busy || modeOf(item.id) === mode}
              onClick={() => void setMode(item.id, mode)}>{mode}</button>)}
          </div>
        </li>)}</ul>
      </div>
    </section>
    <section className="panel" aria-label="Новое обращение">
      <div className="panel-heading"><h2>Обращение</h2></div>
      <form className="pad form-stack" onSubmit={event => void submit(event)}>
        <label>Домен
          <select value={domain} onChange={event => setDomain(event.target.value as 'goods' | 'service')}>
            <option value="goods">Товар</option>
            <option value="service">Услуга</option>
          </select>
        </label>
        <label>Текст
          <textarea value={text} maxLength={4000} required rows={4} onChange={event => setText(event.target.value)} />
        </label>
        <button disabled={busy || !text.trim()}>Разобрать</button>
      </form>
    </section>
    {cases.map(item => <section className="panel" key={item.case_id} aria-label="Разбор из чата">
      <div className="panel-heading"><h2>Из чата</h2></div>
      <div className="pad">
        <p>{item.domain} · состояние {item.state || 'received'} · эффект фактов {item.facts_effect}</p>
        <p>{item.reason || item.suggestion.reason || 'Черновик без перехода состояния.'}</p>
        <p className="muted">Следующий шаг: {item.next_action || item.suggestion.next_action || 'нет'}.</p>
      </div>
    </section>)}
    {current ? <section className="panel" aria-label="Результат разбора">
      <div className="panel-heading"><h2>Результат</h2></div>
      <div className="pad">
        <p>{current.domain} · состояние {current.state || 'received'} · эффект фактов {current.facts_effect}</p>
        <p>{current.reason || current.suggestion.reason || 'Черновик без перехода состояния.'}</p>
        <p className="muted">Следующий шаг: {current.next_action || current.suggestion.next_action || 'нет'}.</p>
        <ul>{(current.facts.fields ?? []).map(field =>
          <li key={field.name}>{field.name}: {String(field.value)} <span className="muted">({field.source})</span></li>)}
        </ul>
        {(current.facts.clarifications ?? []).map(question => <p key={question}>{question}</p>)}
        <ul>{(current.quality.findings ?? []).map(item =>
          <li key={item.code}>{item.severity}: {item.detail}</li>)}
        </ul>
        {current.sla.status ? <p className="muted">SLA: {current.sla.status} ({current.sla.effect || 'none'})</p> : null}
      </div>
    </section> : null}
  </main>;
}
