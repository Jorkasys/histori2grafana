import { clear, el, get, fail } from './core.js';

const token = /"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|#[^\n]*|\b[A-Za-z_]\w*(?=\s*\()|\b\d+(?:\.\d+)?\b/g;

export function editorTools(code, help) {
  const paint = el('pre', { class: 'syntax', 'aria-hidden': 'true' });
  const box = el('div', { class: 'code-pane' }, paint, code);
  const choices = el('div', { class: 'code-choices', hidden: true });
  const sync = () => {
    paint.scrollTop = code.scrollTop;
    paint.scrollLeft = code.scrollLeft;
  };
  function render() {
    clear(paint);
    let cursor = 0;
    for (const match of code.value.matchAll(token)) {
      const t = match[0];
      const cls = t.startsWith('#') ? 'comment' : /^['"]/.test(t) ? 'string'
        : /^\d/.test(t) ? 'number' : 'fn';
      paint.append(code.value.slice(cursor, match.index), el('span', { class: cls }, t));
      cursor = match.index + t.length;
    }
    paint.append(code.value.slice(cursor), '\n');
    sync();
  }
  code.addEventListener('scroll', sync);
  const changed = () => code.dispatchEvent(new Event('input'));
  function suggest(force = false) {
    const pos = code.selectionStart;
    const prefix = code.value.slice(0, pos).match(/[a-z_]+$/i)?.[0] || '';
    const options = help().filter((h) => h.name.startsWith(prefix)).slice(0, 6);
    choices.hidden = (!force && prefix.length < 2) || !options.length;
    if (choices.hidden) return;
    clear(choices);
    for (const h of options) {
      choices.append(el('button', { type: 'button', class: 'small', title: h.text,
        onclick: () => {
          code.focus();
          const suffix = code.value[pos] === '(' ? '' : '()';
          code.setRangeText(h.name + suffix, pos - prefix.length, pos, 'end');
          if (suffix) code.selectionStart = code.selectionEnd = code.selectionEnd - 1;
          changed();
        } }, h.signature));
    }
  }
  code.addEventListener('input', () => { choices.hidden = true; });
  code.addEventListener('keyup', (e) => {
    if (!e.ctrlKey && /^[a-z_]$/i.test(e.key)) suggest();
  });
  code.addEventListener('keydown', (e) => {
    if (e.ctrlKey && e.code === 'Space') {
      e.preventDefault();
      suggest(true);
    } else if (e.key === 'Escape' || e.key.startsWith('Arrow')) choices.hidden = true;
  });
  code.addEventListener('click', () => { choices.hidden = true; });
  const format = el('button', { type: 'button', class: 'small', title: 'Пробелы после запятых и в конце строк',
    onclick: () => {
      if (/'''|"""|\\\n/.test(code.value)) {
        fail(new Error('Форматирование многострочных литералов отключено.'));
        return;
      }
      code.value = code.value.replace(/"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|#[^\n]*|,[ \t]*/g,
        (s) => s.startsWith(',') ? ', ' : s).replace(/[ \t]+$/gm, '');
      changed();
    } }, 'Форматировать');
  return { box, choices, render, format };
}

export function revisionTools(current, code, compare) {
  const panel = el('details', { class: 'card' }, el('summary', {}, 'История скрипта'));
  const content = el('div', {});
  panel.append(content);
  panel.ontoggle = async () => {
    if (!panel.open) return;
    const id = current().script_id;
    content.textContent = 'Загрузка версий…';
    try {
      const { items } = await get('/scripts/' + id + '/revisions');
      if (id !== current().script_id) return;
      const preview = el('pre', { class: 'output' });
      const versions = el('select', { 'aria-label': 'Версия скрипта', onchange: draw },
        items.map((v, i) => el('option', { value: i }, '№ ' + v.revision + ' · ' +
          new Date(v.saved_at).toLocaleString('ru') + ' · ' + v.name)));
      function draw() { preview.textContent = items[versions.value].code; }
      if (items.length > 1) versions.value = '1';
      draw();
      clear(content).append(el('div', { class: 'row' }, versions,
        el('button', { class: 'small', onclick: () => compare(preview.textContent) }, 'Сравнить с редактором'),
        el('button', { class: 'small', onclick: () => {
          code.focus();
          code.setRangeText(preview.textContent, code.selectionStart, code.selectionEnd, 'end');
          code.dispatchEvent(new Event('input'));
        } }, 'Вставить в выделение')), preview);
    } catch (e) { content.textContent = e.message; }
  };
  return panel;
}
