// Onglets CV / lettre
document.querySelectorAll('[data-tabs]').forEach(tabs => {
  tabs.querySelectorAll('button').forEach(b => b.addEventListener('click', () => {
    tabs.querySelectorAll('button').forEach(x => x.classList.toggle('on', x === b));
    document.querySelectorAll('[data-pane]').forEach(p => p.classList.toggle('on', p.dataset.pane === b.dataset.tab));
  }));
});
// Rafraîchissement automatique pendant un scan ou une génération
(function poll() {
  const gen = document.querySelector('[data-poll]');
  const scanPill = document.getElementById('scan-pill');
  if (!gen && !scanPill) return;
  const tick = async () => {
    try {
      const r = await fetch('/api/status', {cache: 'no-store'});
      if (!r.ok) return;
      const s = await r.json();
      if (gen && !s.generating.includes(Number(gen.dataset.poll))) { location.reload(); return; }
      if (scanPill && !s.scan_running) { location.reload(); return; }
    } catch (e) { /* réseau */ }
    setTimeout(tick, 5000);
  };
  setTimeout(tick, 5000);
})();
// Confirmation avant de quitter un éditeur modifié
document.querySelectorAll('form.docs').forEach(f => {
  let dirty = false;
  f.addEventListener('input', () => dirty = true);
  f.addEventListener('submit', () => dirty = false);
  window.addEventListener('beforeunload', e => { if (dirty) { e.preventDefault(); e.returnValue = ''; } });
});

// Description repliable sur mobile
(function () {
  const d = document.querySelector('[data-collapsible]');
  const b = document.querySelector('[data-readmore]');
  if (!d || !b) return;
  const mobile = window.matchMedia('(max-width: 760px)').matches;
  if (!mobile || d.scrollHeight <= 420) return;
  d.classList.add('collapsed'); b.hidden = false;
  b.addEventListener('click', () => { const open = d.classList.toggle('collapsed'); b.textContent = open ? 'Lire la suite' : 'Réduire'; });
})();

// Copier le message d'approche + compteur de caractères
document.querySelectorAll('[data-copy]').forEach(b => b.addEventListener('click', async () => {
  const ta = document.querySelector(`textarea[name="${b.dataset.copy}"]`);
  try { await navigator.clipboard.writeText(ta.value); b.textContent = 'Copié ✓'; setTimeout(() => b.textContent = 'Copier le message', 2000); }
  catch (e) { ta.select(); document.execCommand('copy'); b.textContent = 'Copié ✓'; }
}));
document.querySelectorAll('textarea[data-count]').forEach(ta => {
  const out = ta.closest('form').querySelector('[data-count-out]');
  const upd = () => { out.textContent = ta.value.length + ' caractères'; };
  ta.addEventListener('input', upd); upd();
});
