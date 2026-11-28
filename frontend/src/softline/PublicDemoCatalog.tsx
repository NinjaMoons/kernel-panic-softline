import { BrandMark } from './brand/BrandMark';
import catalog from './publicDemoCatalog.json';
import './catalogResults.css';
import './publicDemoCatalog.css';

const sourceUrl = new URL('./publicDemoCatalog.json', import.meta.url).href;
const rubles = new Intl.NumberFormat('ru-RU', { style: 'currency', currency: 'RUB' });

export default function PublicDemoCatalog() {
  return <main className="sl-public-demo">
    <nav aria-label="Рабочие места">
      <BrandMark width={142} />
      <a href="/softline">Вернуться к консультации</a>
    </nav>
    <header>
      <h1>Учебный каталог</h1>
      <p>Пять синтетических позиций для демонстрации консультанта. По артикулу можно сверить характеристики, цену и наличие с ответом в чате.</p>
      <a href={sourceUrl} download="public-demo-catalog.json">Скачать исходные данные (JSON)</a>
      <p className="demo-revision">Версия снимка <code>{catalog.revision}</code></p>
    </header>
    <section className="demo-cards" aria-label="Учебные позиции">
      {catalog.offers.map(offer => <article key={offer.offer_id} id={offer.offer_id}>
        <code>{offer.offer_id}</code>
        <h2>{offer.name}</h2>
        <dl>
          <div><dt>Цена</dt><dd>{offer.price === null ? 'Не указана' : rubles.format(Number(offer.price))}</dd></div>
          <div><dt>Наличие</dt><dd>{offer.available ? 'В наличии' : 'Нет в наличии'}</dd></div>
          {offer.version && <div><dt>Версия</dt><dd>{offer.version}</dd></div>}
          {Object.entries(offer.attrs ?? {}).map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}
        </dl>
        <details>
          <summary>Посмотреть запись источника</summary>
          <pre>{JSON.stringify(offer, null, 2)}</pre>
        </details>
      </article>)}
    </section>
  </main>;
}
