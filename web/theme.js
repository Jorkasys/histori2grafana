(() => {
  const root = document.documentElement;
  const modeKey = 'historian2grafana.theme';
  const styleKey = 'historian2grafana.appearance';
  const preferred = matchMedia('(prefers-color-scheme: dark)');
  const looks = [
    ['indigo','Глубокий индиго','Golos Text'],
    ['graphite','Графит','IBM Plex Sans'],
    ['ink','Чернила','Manrope'],
    ['dusk','Сумерки','Onest'],
    ['ultra','Ультрамарин','Roboto Condensed'],
    ['slate','Сланец','Commissioner'],
    ['terminal','Терминал','JetBrains Mono'],
    ['cobalt','Кобальт','Source Sans 3']
  ];
  const fonts = [...looks.map(item=>item[2]),'Системный'];
  let choice, saved, preview;
  function read() {
    try {
      choice = localStorage.getItem(modeKey);
      saved = JSON.parse(localStorage.getItem(styleKey));
    } catch { saved = null; }
    if (!looks.some(([key])=>key===saved?.look)) saved = {look:looks[0][0]};
    if (!fonts.includes(saved.font)) saved.font = '';
  }
  function apply() {
    const {look,font,mode} = preview || {...saved,mode:choice};
    const dark = mode==='dark' || (mode!=='light' && preferred.matches);
    const face = font || looks.find(([key])=>key===look)[2];
    root.dataset.look = look;
    root.dataset.theme = dark ? 'dark' : 'light';
    root.dataset.face = face;
    document.getElementById('theme-toggle')?.setAttribute('aria-pressed',String(dark));
    document.dispatchEvent(new Event('theme-change'));
  }

  read();
  apply();
  preferred.addEventListener('change',apply);
  window.addEventListener('storage',event=>{
    if (event.key===modeKey || event.key===styleKey || event.key===null) { read(); apply(); }
  });
  document.addEventListener('DOMContentLoaded',()=>{
    document.getElementById('theme-toggle')?.addEventListener('click',()=>{
      choice = root.dataset.theme==='dark'?'light':'dark';
      try { localStorage.setItem(modeKey,choice); } catch { /* только в этой вкладке */ }
      apply();
    });
    apply();
    const dialog = document.getElementById('appearance');
    if (!dialog) return;
    const form=dialog.querySelector('form');
    const font=form.elements.typeface, mode=form.elements.brightness;
    const list=dialog.querySelector('fieldset');
    fonts.forEach(name=>font.add(new Option(name,name)));
    for (const [key,label,face] of looks) {
      const row=document.createElement('label');
      row.dataset.look=key;
      const radio=document.createElement('input');
      radio.type='radio'; radio.name='look'; radio.value=key;
      const chips=document.createElement('span');
      chips.setAttribute('aria-hidden','true');
      const name=document.createElement('b');
      name.textContent=label;
      const sample=document.createElement('small');
      sample.textContent=face;
      sample.dataset.face=face;
      row.append(radio,chips,name,sample);
      list.append(row);
    }
    const change=()=>{
      preview={look:form.elements.look.value,font:font.value,mode:mode.value};
      apply();
    };
    document.getElementById('appearance-toggle').onclick=()=>{
      form.elements.look.value=saved.look;
      font.value=saved.font;
      mode.value=['light','dark'].includes(choice)?choice:'auto';
      dialog.showModal();
      list.querySelector(':checked').focus();
    };
    form.onchange=event=>{
      if (event.target.name==='look') font.value='';
      change();
    };
    dialog.querySelector('[data-cancel]').onclick=()=>dialog.close();
    dialog.onclose=()=>{preview=null;apply();};
    dialog.onkeydown=event=>event.stopPropagation();
    form.onsubmit=event=>{
      event.preventDefault();
      change();
      saved={look:preview.look,font:preview.font};
      choice=preview.mode;
      try {
        localStorage.setItem(styleKey,JSON.stringify(saved));
        localStorage.setItem(modeKey,choice);
      } catch {
        document.dispatchEvent(new Event('appearance-local-only'));
      }
      dialog.close();
    };
  });
})();