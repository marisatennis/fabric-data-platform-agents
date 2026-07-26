/* Agent conversation view — filtering, search and prompt visibility.
   The page is fully server-rendered by web/build.py; this only hides and
   shows what is already there, so the transcript reads fine with JS off. */
(function () {
  const root = document.querySelector('[data-conversation]');
  if (!root) return;

  const turns = Array.from(root.querySelectorAll('.cv-turn'));
  const agentFilters = Array.from(document.querySelectorAll('.cv-filter[data-agent]'));
  const search = document.querySelector('.cv-search');
  const briefToggle = document.querySelector('#cv-show-brief');
  const counter = document.querySelector('.cv-count');
  const empty = document.querySelector('.cv-none');

  // Agent filter state: empty set === show everything (the common case, and
  // the state the page is server-rendered in).
  const muted = new Set();

  function apply() {
    const q = (search && search.value || '').trim().toLowerCase();
    let shown = 0;
    for (const t of turns) {
      const byAgent = !muted.has(t.dataset.agent);
      const byText = !q || (t.dataset.search || '').includes(q);
      const on = byAgent && byText;
      t.classList.toggle('hide', !on);
      if (on) shown++;
    }
    // An artifact divider with nothing under it is noise — hide it too.
    for (const div of root.querySelectorAll('.cv-artifact')) {
      let node = div.nextElementSibling, any = false;
      while (node && !node.classList.contains('cv-artifact')) {
        if (node.classList.contains('cv-turn') && !node.classList.contains('hide')) {
          any = true; break;
        }
        node = node.nextElementSibling;
      }
      div.classList.toggle('hide', !any);
      div.style.display = any ? '' : 'none';
    }
    if (counter) {
      counter.textContent = shown === turns.length
        ? `${turns.length} turns`
        : `${shown} of ${turns.length} turns`;
    }
    if (empty) empty.style.display = shown ? 'none' : '';
  }

  for (const btn of agentFilters) {
    btn.addEventListener('click', () => {
      const key = btn.dataset.agent;
      if (muted.has(key)) { muted.delete(key); } else { muted.add(key); }
      btn.classList.toggle('off', muted.has(key));
      btn.classList.toggle('on', !muted.has(key) && muted.size > 0);
      // Back to "all on" — drop the highlight so nothing looks selected.
      if (muted.size === 0) agentFilters.forEach(b => b.classList.remove('on'));
      apply();
    });
  }

  if (search) search.addEventListener('input', apply);

  if (briefToggle) {
    const sync = () => root.classList.toggle('cv-hidebrief', !briefToggle.checked);
    briefToggle.addEventListener('change', sync);
    sync();
  }

  apply();
})();
