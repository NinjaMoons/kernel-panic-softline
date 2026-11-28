import { useEffect, useState } from 'react';

export type CatalogFieldReceipt = {
  offer_id: string; revision: string; url: string; locator: string; value: string; content_sha256: string;
};
type SourceUrl = (value?: string | null) => string | undefined;

const labels = new Map<string, string>([
  ['/version', 'Версия'], ['/name', 'Название'], ['/vendor', 'Производитель'], ['/category', 'Категория'],
  ['/offer_id', 'Артикул'], ['/vendor_code', 'Код производителя'], ['/price', 'Цена в карточке'],
  ['/currency', 'Валюта'], ['/available', 'Наличие в выгрузке'],
  ['/attrs/Операционная система', 'Операционная система'], ['/attrs/Тип лицензии', 'Тип лицензии'],
  ['/attrs/Срок действия', 'Срок действия'], ['/attrs/К-во пользователей', 'Число пользователей'],
  ['/attrs/К-во пользователей до', 'Верхняя граница числа пользователей'],
  ['/attrs/К-во устройств', 'Число устройств'], ['/attrs/Совместимая архитектура~1платформа', 'Совместимая архитектура или платформа'],
  ['/attrs/Единица лицензирования', 'Единица лицензирования'], ['/attrs/Единица измерения', 'Единица измерения'],
  ['/attrs/Тип продукта', 'Тип продукта'], ['/attrs/Конечный пользователь', 'Конечный пользователь'],
]);
const identifier = /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$/;
const unknownValue = /^(?:[-—–]|нет данных|не указан[аоы]?|не задано|не применимо|неизвестно|unknown|n\/a)$/i;

function storeLink(value: unknown): value is string {
  if (typeof value !== 'string' || value.length > 1024 || !/^https:\/\/store\.softline\.ru\//i.test(value)
      || /[\s\\%@?#]/u.test(value)) return false;
  try {
    const url = new URL(value);
    return url.origin === 'https://store.softline.ru' && !url.username && !url.password
      && url.pathname.length > 1 && !url.pathname.startsWith('//');
  } catch { return false; }
}

export function catalogFieldReceipts(raw: unknown): CatalogFieldReceipt[] {
  if (!Array.isArray(raw) || raw.length > 12) return [];
  const receipts: CatalogFieldReceipt[] = [];
  for (const src of raw) {
    if (!src || (src.kind !== undefined && src.kind !== 'catalog') || (src.status !== undefined && src.status !== 'verified')
        || src.revoked || src.withdrawn || typeof src.offer_id !== 'string' || !identifier.test(src.offer_id)
        || !storeLink(src.url) || typeof src.revision !== 'string' || !identifier.test(src.revision)
        || !labels.has(src.locator) || typeof src.value !== 'string' || !src.value.trim() || src.value.length > 320
        || /[\p{Cc}\p{Cf}]/u.test(src.value) || unknownValue.test(src.value.trim())
        || typeof src.content_sha256 !== 'string' || !/^[a-f0-9]{64}$/.test(src.content_sha256)) continue;
    receipts.push({ offer_id: src.offer_id, revision: src.revision, url: src.url, locator: src.locator,
      value: src.value, content_sha256: src.content_sha256 });
  }
  return receipts;
}

export async function verifiedCatalogFields(sources: readonly unknown[], sourceUrl: SourceUrl): Promise<CatalogFieldReceipt[]> {
  if (!globalThis.crypto?.subtle) return [];
  const checked = await Promise.all(catalogFieldReceipts(sources).map(async receipt => {
    if (sourceUrl(receipt.url) !== new URL(receipt.url).href) return undefined;
    const bytes = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(receipt.value));
    const digest = Array.from(new Uint8Array(bytes), byte => byte.toString(16).padStart(2, '0')).join('');
    return digest === receipt.content_sha256 ? receipt : undefined;
  }));
  const facts = new Map<string, CatalogFieldReceipt | null>();
  for (const item of checked) {
    if (!item) continue;
    const key = item.offer_id + '\n' + item.locator;
    if (!facts.has(key)) facts.set(key, item);
    else {
      const prior = facts.get(key);
      if (prior && (prior.content_sha256 !== item.content_sha256 || prior.revision !== item.revision || prior.url !== item.url)) {
        facts.set(key, null);
      }
    }
  }
  return Array.from(facts.values()).filter((item): item is CatalogFieldReceipt => item !== null);
}

export function quoteConflictSources(warnings: unknown, offer: string, revision: string) {
  if (!Array.isArray(warnings) || warnings.length > 5) return [];
  return catalogFieldReceipts(warnings.filter(w => w?.status === 'contradicted').map(w => w.source))
    .filter(source => source.offer_id === offer && source.revision === revision);
}

const catalogLink: SourceUrl = value => storeLink(value) ? new URL(value).href : undefined;

export function CatalogSourceFacts({ sources, sourceUrl = catalogLink, revisionLabel = 'Ревизия на момент ответа' }: {
  sources: readonly unknown[]; sourceUrl?: SourceUrl; revisionLabel?: string;
}) {
  const [checked, setChecked] = useState<{ sources: readonly unknown[]; items: CatalogFieldReceipt[] }>();
  useEffect(() => {
    let active = true;
    verifiedCatalogFields(sources, sourceUrl).then(items => { if (active) setChecked({ sources, items }); })
      .catch(() => { if (active) setChecked(undefined); });
    return () => { active = false; };
  }, [sources, sourceUrl]);
  if (!checked || checked.sources !== sources || !checked.items.length) return null;
  return <ul aria-label="Проверенные поля карточки">{checked.items.map(item =>
    <li key={item.offer_id + '\n' + item.locator}>
      <strong>{labels.get(item.locator)}</strong> — <bdi>{item.value}</bdi><br />
      <small><a href={item.url} target="_blank" rel="noreferrer">Артикул {item.offer_id}</a>
        {' · '}{revisionLabel} <code>{item.revision}</code></small>
    </li>)}</ul>;
}
