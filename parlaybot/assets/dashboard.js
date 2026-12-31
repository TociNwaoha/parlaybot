// Page behaviour shared by every dashboard page: arrival motion, filters, chart tooltips,
// the tip-off clock, and refreshing in place. Server text only ever arrives as parsed HTML.
(() => {
  const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
  const calm = matchMedia('(prefers-reduced-motion: reduce)').matches;
  const main = document.querySelector('main');
  if (!main) return;

  // Blocks that refresh on their own; a page without any refreshes as a whole.
  const blocksOf = root => { const found = $$('[data-live]', root); return found.length ? found : [root]; };
  const served = new Map(blocksOf(main).map(block => [block.id, block.innerHTML]));

  /* Arrival */
  if (!calm) {
    for (const group of $$('.rail,.kpis,.tiles,.parlays,#leg-list,#lines,.hero-copy,.legacy')) {
      [...group.children].forEach((child, index) => child.style.setProperty('--i', Math.min(index, 10)));
    }
    setTimeout(() => document.documentElement.classList.remove('enter'), 2100);
    for (const figure of $$('.kpi .v,.tile b')) countUp(figure);
  }
  function countUp(node) {
    const text = node.textContent, match = text.match(/^([^\d]*)(\d[\d,]*)(\.\d+)?([%x]?)$/);
    if (!match) return;                                   // records, dashes and words stay put
    const end = parseFloat((match[2] + (match[3] || '')).replaceAll(',', '')), places = (match[3] || '.').length - 1;
    if (!end) return;
    const start = performance.now();
    requestAnimationFrame(function step(now) {
      const t = Math.min((now - start) / 800, 1);
      if (t >= 1) { node.textContent = text; return; }
      node.textContent = match[1] + (end * (1 - (1 - t) ** 3)).toLocaleString('en-US', { minimumFractionDigits: places, maximumFractionDigits: places }) + match[4];
      requestAnimationFrame(step);
    });
  }

  /* Tip-off clock */
  function tick() {
    for (const clock of $$('[data-countdown]')) {
      const left = Math.floor((Date.parse(clock.dataset.countdown) - Date.now()) / 1000);
      clock.hidden = !(left > 0);
      if (!(left > 0)) continue;
      const parts = { d: Math.floor(left / 86400), h: Math.floor(left / 3600) % 24, m: Math.floor(left / 60) % 60, s: left % 60 };
      for (const cell of $$('[data-u]', clock)) {
        cell.textContent = String(parts[cell.dataset.u]).padStart(2, '0');
        if (cell.dataset.u === 'd') cell.parentElement.hidden = !parts.d;
      }
    }
  }
  tick(); setInterval(tick, 1000);

  /* Filters. Choices live here, so they survive a refresh. */
  const chosen = { game: '', strategy: 'all', statusFilter: 'all', tierFilter: 'all', statFilter: 'all' };
  function applyFilters() {
    const fits = (want, value) => want === 'all' || want === value;
    const show = (rows, emptyId, test) => {
      let shown = 0;
      for (const row of rows) { row.hidden = !test(row.dataset); if (!row.hidden) shown++; }
      const empty = document.getElementById(emptyId);
      if (empty) empty.hidden = shown > 0 || !rows.length;
    };
    show($$('[data-card]'), 'parlay-filter-empty', d => fits(chosen.strategy, d.strategy) && fits(chosen.statusFilter, d.status)
      && (!chosen.game || (d.games || '').split(',').includes(chosen.game)));
    show($$('[data-board-row]'), 'board-filter-empty', d => fits(chosen.tierFilter, d.tier) && fits(chosen.statFilter, d.stat)
      && (!chosen.game || d.game === chosen.game));
    const scope = document.getElementById('parlay-scope');
    if (scope) scope.textContent = chosen.game ? 'Selected game' : 'All games';
    for (const button of $$('button.game[data-game]')) button.setAttribute('aria-pressed', String(button.dataset.game === chosen.game));
    for (const key of ['strategy', 'statusFilter', 'tierFilter', 'statFilter']) {
      for (const button of $$('button.fbtn')) if (key in button.dataset) button.setAttribute('aria-pressed', String(button.dataset[key] === chosen[key]));
    }
    const find = document.getElementById('find-player');
    if (find) {
      const words = find.value.trim().toLocaleLowerCase(), players = $$('.ln-player');
      for (const player of players) player.hidden = !player.dataset.player.toLocaleLowerCase().includes(words);
      const none = document.getElementById('find-empty');
      if (none) none.hidden = !words || players.some(player => !player.hidden);
    }
  }
  document.addEventListener('input', event => { if (event.target.id === 'find-player') applyFilters(); });
  let stopped = false;
  document.addEventListener('click', event => {
    const button = event.target.closest('button');
    if (!button) return;
    if (button.matches('.game[data-game]')) chosen.game = chosen.game === button.dataset.game ? '' : button.dataset.game;
    else if (button.matches('.fbtn')) for (const key in chosen) { if (key in button.dataset) chosen[key] = button.dataset[key]; }
    else if (button.matches('.tick-stop')) { stopped = !stopped; showTicker(); return; }
    else return;
    applyFilters();
  });
  function showTicker() {
    for (const ticker of $$('.ticker')) {
      ticker.classList.toggle('stopped', stopped);
      ticker.querySelector('.tick-stop').textContent = stopped ? 'Play' : 'Pause';
    }
  }

  /* Starting a run costs AI credits, so the button asks once before it goes */
  document.addEventListener('submit', event => {
    const form = event.target.closest('form[data-confirm]');
    if (!form || form.dataset.sure) return;
    event.preventDefault();
    const button = form.querySelector('button'), label = button.textContent;
    form.dataset.sure = 'yes'; button.textContent = form.dataset.confirm;
    setTimeout(() => { delete form.dataset.sure; button.textContent = label; }, 5000);
  });
  document.addEventListener('change', event => { if (event.target.matches('form[data-auto] select')) event.target.form.requestSubmit(); });
  // "/" jumps to the player search, as on most sites with one
  document.addEventListener('keydown', event => {
    const find = document.getElementById('find-player');
    if (event.key !== '/' || !find || event.ctrlKey || event.metaKey || event.target.matches('input,select,textarea')) return;
    event.preventDefault(); find.focus();
  });
  // Long rows open at the game or stat on screen
  for (const row of $$('.rail,.stats')) {
    const current = row.querySelector('[aria-current=true]');
    if (current) row.scrollLeft = current.offsetLeft - row.offsetLeft - 16;
  }
  if (location.search.includes('started=1')) history.replaceState(null, '', location.pathname);

  /* Chart tooltips: the nearest point to the pointer */
  const tip = document.createElement('div');
  tip.id = 'tip'; tip.hidden = true; document.body.append(tip);
  document.addEventListener('pointermove', event => {
    const chart = event.target.closest?.('svg[data-chart]');
    if (!chart) { tip.hidden = true; return; }
    let best = null, distance = Infinity;
    for (const mark of $$('[data-tip]', chart)) {
      const box = mark.getBoundingClientRect(), gap = Math.abs(box.x + box.width / 2 - event.clientX);
      if (gap < distance) { best = mark; distance = gap; }
    }
    if (!best) return;
    tip.textContent = best.dataset.tip; tip.hidden = false;
    const x = Math.max(8, Math.min(event.clientX + 14, innerWidth - tip.offsetWidth - 8));
    tip.style.transform = `translate(${x}px,${Math.max(8, event.clientY - tip.offsetHeight - 12)}px)`;
  });

  /* Refresh in place */
  const prices = root => new Map($$('[data-price]', root).map(cell => [cell.dataset.price, parseFloat(cell.textContent)]));
  const offline = document.getElementById('ln-offline');
  let timer;
  async function refresh() {
    clearTimeout(timer);
    try {
      if (document.hidden) return;
      const reply = await fetch(location.href, { cache: 'no-store' });
      if (!reply.ok) throw new Error(reply.status);
      const page = new DOMParser().parseFromString(await reply.text(), 'text/html'), next = page.querySelector('main');
      if (!next) throw new Error('no page');
      for (const fresh of blocksOf(next)) {
        const old = fresh === next ? main : document.getElementById(fresh.id), html = fresh.innerHTML;
        if (!old || served.get(fresh.id) === html || old.contains(document.activeElement) && document.activeElement.matches('input,select')) continue;
        served.set(fresh.id, html);
        const folds = new Map($$('details[data-key]', old).map(d => [d.dataset.key, d.open]));
        const slid = $$('.rail,.stats,.scroll', old).map(row => row.scrollLeft), before = prices(old);
        const at = document.activeElement?.closest?.('a,button,summary'), index = old.contains(at) ? $$('a,button,summary', old).indexOf(at) : -1;
        old.replaceChildren(...fresh.childNodes);
        for (const d of $$('details[data-key]', old)) if (folds.has(d.dataset.key)) d.open = folds.get(d.dataset.key);
        $$('.rail,.stats,.scroll', old).forEach((row, i) => { row.scrollLeft = slid[i] || 0; });
        if (index >= 0) $$('a,button,summary', old)[index]?.focus({ preventScroll: true });
        for (const cell of $$('[data-price]', old)) {
          const was = before.get(cell.dataset.price), now = parseFloat(cell.textContent);
          if (was !== now && was >= 0 && now >= 0) cell.classList.add(now > was ? 'flash-up' : 'flash-down');
        }
      }
      if (page.body.dataset.refresh) document.body.dataset.refresh = page.body.dataset.refresh;
      else delete document.body.dataset.refresh;
      applyFilters(); showTicker(); tick();
      if (offline) offline.hidden = true;
    } catch (error) {
      if (offline) offline.hidden = false;
    } finally { schedule(); }
  }
  function schedule() {
    clearTimeout(timer);
    const seconds = Number(document.body.dataset.refresh);
    if (seconds) timer = setTimeout(refresh, seconds * 1000);
  }
  document.addEventListener('visibilitychange', () => { if (!document.hidden && document.body.dataset.refresh) refresh(); });
  schedule();
})();
