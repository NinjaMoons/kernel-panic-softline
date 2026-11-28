export type Effort = {
  timed_replies: number;
  untimed_replies: number;
  observed_active_seconds: number | null;
  first_replies_with_wait: number;
  mean_wait_to_first_reply_seconds: number | null;
};

export function ManagerEffort({ data }: { data: Effort }) {
  return <section aria-label="Время менеджера">
    <h3>Время менеджера</h3>
    <dl>
      <div><dt>Работа по добровольному таймеру</dt>
      <dd>{data.observed_active_seconds === null ? 'Нет замеров' : data.observed_active_seconds + ' с'}</dd></div>
      <div><dt>Ответы с замером / всего</dt>
      <dd>{data.timed_replies} / {data.timed_replies + data.untimed_replies}</dd></div>
      <div><dt>Среднее ожидание первого ответа</dt>
      <dd>{data.mean_wait_to_first_reply_seconds === null ? 'Нет данных'
        : data.mean_wait_to_first_reply_seconds.toLocaleString('ru-RU') + ' с'}</dd></div>
    </dl>
    {data.first_replies_with_wait > 0 && <p>Число первых ответов в замере — {data.first_replies_with_wait}.</p>}
  </section>;
}
