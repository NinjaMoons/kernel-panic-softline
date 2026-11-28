import { useEffect, useState } from 'react';

const activity = {
  search: 'Поиск в каталоге выполнен.',
  read: 'Консультант прочитал поле карточки.',
  check: 'Консультант проверил условия по карточке.',
  draft: 'Данные для черновика КП рассчитаны.',
  handoff: 'Консультант готовит обращение к менеджеру.',
};

export function ConsultActivity({ session, request }: { session: string; request: string }) {
  const [label, setLabel] = useState('');
  useEffect(() => {
    const controller = new AbortController();
    let timer: number;
    async function update() {
      let again = true;
      if (document.visibilityState === 'visible') {
        try {
          const url = `/api/softline/journal/sessions/${encodeURIComponent(session)}/requests/${encodeURIComponent(request)}/progress`;
          const response = await fetch(url, {
            credentials: 'same-origin', cache: 'no-store', signal: controller.signal,
          });
          if (response.ok) {
            const data = await response.json();
            if (controller.signal.aborted) return;
            again = data.status === 'pending';
            if (again) {
              const tool = data.last_tool;
              setLabel(typeof tool === 'string' && Object.hasOwn(activity, tool)
                ? activity[tool as keyof typeof activity] : 'Консультант получил вопрос и готовит ответ.');
            } else {
              setLabel('');
            }
          } else if ([401, 403, 428].includes(response.status)) {
            again = false;
          }
        } catch {
          // The ongoing consultation and its saved receipt have their own recovery path.
        }
      }
      if (again && !controller.signal.aborted) timer = window.setTimeout(() => void update(), 2400);
    }
    timer = window.setTimeout(() => void update(), 1600);
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [session, request]);
  return label ? <p role="status" className="muted" data-consult-activity>{label}</p> : null;
}
