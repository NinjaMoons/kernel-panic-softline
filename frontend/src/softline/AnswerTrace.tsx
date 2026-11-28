/** Public observations from journal._tool_observation. Never retain arguments, identifiers or field values. */
const outcomes = {
  search: {
    invalid_query: 'Проверить такой поисковый запрос не удалось.',
    restricted: 'Поиск по этому запросу ограничен.',
    search_failed: 'Не удалось выполнить поиск.',
    exact_not_found_in_snapshot: 'В этой версии каталога точного совпадения нет.',
    ambiguous: 'Найдено несколько возможных совпадений.',
    exact_found: 'Найдено точное совпадение.',
    results: 'Найдены варианты для проверки.',
    no_relevant_results: 'Подходящих результатов поиска нет.',
  },
  read: {
    verified: 'Значение подтверждено источником.',
    unknown: 'Значение подтвердить не удалось.',
    restricted: 'Чтение этого поля ограничено.',
  },
  check: { checked: 'Сверка выполнена.', unverified: 'Сверить карточку не удалось.' },
  draft: {
    preview_prepared: 'Предварительный расчёт подготовлен.',
    needs_manager: 'Для расчёта требуется менеджер.',
    unconfirmed: 'Основания для расчёта не подтверждены.',
  },
  handoff: { prepared: 'Подготовлена передача менеджеру.' },
  support_help: {
    verified: 'Ответ подтверждён справочными сведениями.',
    needs_manager: 'Требуется помощь менеджера.',
    existing_case: 'Найдено ранее созданное обращение.',
    unverified: 'Подтверждённых сведений недостаточно.',
  },
} as const;

const tools = {
  search: 'Поиск в каталоге', read: 'Чтение карточки', check: 'Сверка требований',
  draft: 'Черновик КП', handoff: 'Передача менеджеру', support_help: 'Справка поддержки',
  unknown: 'Запрошенная операция',
} as const;
const stages = {
  dispatch: 'Вызов инструмента', server_check: 'Проверка сервером', validation: 'Проверка перед вызовом',
} as const;
const verdicts = {
  supported: 'Проверенные требования подтверждены.',
  contradicted: 'Обнаружено несоответствие требованиям.',
  unknown: 'Недостаточно данных для вывода о соответствии.',
} as const;
const fields = {
  '/name': 'Название', '/version': 'Версия', '/vendor': 'Производитель', '/category': 'Категория',
  '/offer_id': 'Артикул', '/vendor_code': 'Код производителя', '/price': 'Цена в карточке',
  '/currency': 'Валюта', '/available': 'Наличие в выгрузке',
  '/attrs/Тип лицензии': 'Тип лицензии', '/attrs/Срок действия': 'Срок действия',
  '/attrs/Операционная система': 'Операционная система',
  '/attrs/Совместимая архитектура~1платформа': 'Совместимая архитектура или платформа',
  '/attrs/К-во пользователей': 'Число пользователей',
  '/attrs/К-во пользователей до': 'Верхняя граница числа пользователей',
  '/attrs/К-во устройств': 'Число устройств', '/attrs/Единица лицензирования': 'Единица лицензирования',
  '/attrs/Единица измерения': 'Единица измерения', '/attrs/Тип продукта': 'Тип продукта',
  '/attrs/Конечный пользователь': 'Конечный пользователь',
} as const;

type Observation = {
  name: keyof typeof tools;
  stage: keyof typeof stages;
  status: string;
  field?: keyof typeof fields;
  verdict?: keyof typeof verdicts;
};

function known<T extends object>(map: T, key: unknown): key is Extract<keyof T, string> {
  return typeof key === 'string' && Object.hasOwn(map, key);
}

export function safeToolObservations(raw: unknown): Observation[] {
  if (!Array.isArray(raw)) return [];
  const steps: Observation[] = [];
  for (const item of raw.slice(0, 6)) { // Same window as journal._approved_telemetry / MAX_STEPS.
    if (!item || typeof item !== 'object' || Array.isArray(item)) continue;
    const { name, stage, status, field, verdict } = item;
    if (!known(tools, name) || !known(stages, stage)) continue;
    if (stage === 'validation') {
      if (status === 'invalid_arguments') steps.push({ name, stage, status });
      continue;
    }
    if (name === 'unknown' || (stage === 'server_check' && name !== 'check' && name !== 'support_help')) continue;
    if (typeof status !== 'string' || !Object.hasOwn(outcomes[name], status)) continue;
    const step: Observation = { name, stage, status };
    if (name === 'read' && known(fields, field)) step.field = field;
    if (name === 'check' && known(verdicts, verdict) && (status === 'checked' || verdict === 'unknown')) {
      step.verdict = verdict;
    }
    steps.push(step);
  }
  return steps;
}

function outcomeText(step: Observation): string {
  if (step.stage === 'validation' || step.name === 'unknown') return 'Вызов отклонён до выполнения.';
  const messages: Readonly<Record<string, string>> = outcomes[step.name];
  return messages[step.status];
}

export function AnswerTrace({ observations }: { observations?: unknown }) {
  const steps = safeToolObservations(observations);
  if (!steps.length) return null;
  return <details className="sl-sources" data-answer-trace="">
    <summary>Как проверен ответ</summary>
    <ol>{steps.map((step, index) =>
      <li key={index} data-tool={step.name} data-stage={step.stage}>
        <strong>{tools[step.name]}{step.field ? ` · ${fields[step.field]}` : ''}</strong>
        {' — '}{stages[step.stage]}. {outcomeText(step)}{step.verdict ? ` ${verdicts[step.verdict]}` : ''}
      </li>,
    )}</ol>
  </details>;
}
