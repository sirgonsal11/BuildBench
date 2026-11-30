// Step panel for the assembly guide: renders the current step, tracks which
// steps are done (per build, in localStorage) and tells the 3D scene
// (assembly-scene.js) which step to show via a `guide:step` event.
(() => {
  const data = JSON.parse(document.getElementById('guide-data').textContent);
  const steps = data.steps;
  const storageKey = 'buildbench.guide.' + new URLSearchParams(location.search).toString();
  const $ = (id) => document.getElementById(id);

  function load() {
    try {
      const saved = JSON.parse(localStorage.getItem(storageKey) || 'null');
      if (saved && Array.isArray(saved.done)) return saved;
    } catch (e) { /* storage unavailable or corrupt */ }
    return { current: 0, done: [] };
  }

  const saved = load();
  const done = new Set(saved.done.filter((id) => steps.some((s) => s.id === id)));
  const fromHash = steps.findIndex((s) => '#' + s.id === location.hash);
  let current = fromHash >= 0 ? fromHash : Math.min(Math.max(saved.current | 0, 0), steps.length - 1);

  function save() {
    try {
      localStorage.setItem(storageKey, JSON.stringify({ current, done: [...done] }));
    } catch (e) { /* storage unavailable */ }
  }

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function renderList() {
    const list = $('step-list');
    list.replaceChildren();
    steps.forEach((step, i) => {
      const li = el('li');
      const btn = el('button', 'step-link');
      btn.type = 'button';
      if (i === current) btn.setAttribute('aria-current', 'step');
      if (done.has(step.id)) btn.classList.add('is-done');
      btn.append(el('span', 'step-link-index', String(i + 1).padStart(2, '0')), el('span', '', step.title));
      btn.addEventListener('click', () => go(i));
      li.append(btn);
      list.append(li);
    });
  }

  function render() {
    const step = steps[current];
    const stage = step.stage === 'bench' ? 'On the bench' : 'In the case';
    $('step-eyebrow').textContent = `Step ${current + 1} of ${steps.length} · ${stage}`;
    $('step-title').textContent = step.title;
    $('step-summary').textContent = step.summary;

    const list = $('step-instructions');
    list.replaceChildren(...step.instructions.map((text) => el('li', '', text)));

    const warnings = $('step-warnings');
    warnings.replaceChildren(...step.warnings.map((text) => {
      const box = el('p', 'step-warning');
      box.append(el('strong', '', 'Common mistake'), document.createTextNode(text));
      return box;
    }));

    $('step-tip').textContent = step.tip ? 'Tip: ' + step.tip : '';
    $('step-tip').hidden = !step.tip;
    $('step-done').checked = done.has(step.id);
    $('step-ask').href = '/?q=' + encodeURIComponent(`How do I ${step.title.toLowerCase()} when building a PC?`);

    $('prev').disabled = current === 0;
    $('next').textContent = current === steps.length - 1 ? 'Finish' : 'Next step';

    const pct = Math.round((done.size / steps.length) * 100);
    $('progress-bar').style.width = pct + '%';
    $('progress-text').textContent = done.size === steps.length
      ? 'All steps done — enjoy your PC!'
      : `${done.size} of ${steps.length} steps done`;

    renderList();
    history.replaceState(null, '', '#' + step.id);
    window.buildbenchGuide = { index: current };
    document.dispatchEvent(new CustomEvent('guide:step', { detail: { index: current } }));
    save();
  }

  function go(index) {
    if (index < 0 || index >= steps.length) return;
    current = index;
    render();
    if (window.matchMedia('(max-width: 860px)').matches) {
      $('step-card').scrollIntoView({ block: 'nearest' });
    }
  }

  $('prev').addEventListener('click', () => go(current - 1));
  $('next').addEventListener('click', () => {
    done.add(steps[current].id);
    if (current < steps.length - 1) go(current + 1);
    else render();
  });
  $('step-done').addEventListener('change', (event) => {
    const id = steps[current].id;
    if (event.target.checked) done.add(id); else done.delete(id);
    render();
  });
  document.addEventListener('keydown', (event) => {
    if (event.target.closest('input[type=text], textarea') || event.metaKey || event.ctrlKey || event.altKey) return;
    if (event.key === 'ArrowRight') go(current + 1);
    if (event.key === 'ArrowLeft') go(current - 1);
  });

  render();
})();
