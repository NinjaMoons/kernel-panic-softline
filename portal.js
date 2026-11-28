// Only the release operator can publish this file's same-origin endpoint manifest.
async function showDemo() {
  try {
    const res = await fetch('./endpoint.json', {cache: 'no-store'});
    if (!res.ok) return;
    const manifest = await res.json();
    const url = new URL(manifest.url);
    if (manifest.status !== 'verified' || url.protocol !== 'https:' ||
        url.username || url.password || url.port || url.pathname !== '/softline' ||
        url.search || url.hash || !/^[a-z0-9-]+\.(?:app\.lhr\.life|ngrok-free\.(?:app|dev)|trycloudflare\.com)$/.test(url.hostname)) return;
    const link = document.getElementById('demo');
    link.href = url.href;
    link.hidden = false;
    document.getElementById('mode').textContent = 'Внешний стенд показывает пять учебных карточек в режиме каталога. Полный цикл с менеджером доступен в локальной сборке.';
  } catch { /* Offline materials and source links stay available. */ }
}
void showDemo();
