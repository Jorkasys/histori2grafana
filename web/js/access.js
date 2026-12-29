import { clear, el, get, post, put, fail, shared, grafanaBase, toast, confirmDialog } from './core.js';
import { field, input, select, date, button } from './balance_fields.js';
import { table } from './system.js';

const roles = {viewer:'Наблюдатель', analyst:'Аналитик', engineer:'Инженер', admin:'Администратор'};
const rights = {
  viewer:'Только переход к панелям Grafana. Для просмотра нужна отдельная запись Viewer в Grafana.',
  analyst:'Графики, выгрузка данных и проверка скриптов без изменения общих формул.',
  engineer:'Работа с аналитикой, общими скриптами, расчётами, схемами и публикацией панелей. Подключения и копирование закрыты.',
  admin:'Все разделы, управление пользователями, подключениями и сбросом истории.',
};
export function allowed(page) {
  const role = shared.user.role;
  if (page==='account' || role==='admin') return true;
  if (role==='viewer') return false;
  if (['charts','scripts'].includes(page)) return true;
  return role==='engineer' && ['assets','materials','balances','events','tags','boards','calendar','calculations','diagrams','links'].includes(page);
}

const password = (current=false) => input('',{type:'password',required:true,maxlength:128,
  minlength:current?1:12,autocomplete:current?'current-password':'new-password'});
const username = () => input('',{required:true,minlength:2,maxlength:48,autocomplete:'username',autocapitalize:'none'});
const action = text => el('button',{class:'primary',type:'submit'},text);
const grafana = () => el('a',{href:grafanaBase(shared.info),target:'_blank',rel:'noopener'},'Открыть Grafana ↗');

export function lock() {
  try { sessionStorage.removeItem('historian2grafana.'+shared.user.user_id+'.scripts'); } catch {}
  document.body.classList.add('locked');
  document.querySelectorAll('dialog[open]').forEach(n=>n.close());
  clear(document.getElementById('modal-root'));
  clear(document.getElementById('view'));
  location.reload();
}

export function signIn(setup) {
  const view = document.getElementById('entry');
  const login = username(), pass = password(true), submit = action('Войти');
  const error = el('div',{role:'alert',class:'login-error'});
  const form = el('form',{class:'access-form'},field('Логин',login),field('Пароль',pass),error,submit);
  form.onsubmit = async e => {
    e.preventDefault();
    submit.disabled=true;
    try {
      await post('/auth/login',{login:login.value,password:pass.value});
      location.reload();
    } catch (err) {
      error.textContent=err.message;
      pass.value=''; pass.focus(); submit.disabled=false;
    }
  };
  clear(view).append(el('div',{class:'entry-brand'},el('img',{src:'favicon.svg',width:36,height:36,alt:''}),'historian2grafana'),
    el('h1',{},setup?'Первый вход':'Вход в приложение'),
    setup ? el('div',{},el('p',{},'Администратор ещё не создан. На машине установки остановите комплект, запустите admin.bat и задайте логин и пароль.'),
      el('p',{},'После запуска через start.bat обновите эту страницу.'),
      button('Проверить ещё раз',()=>location.reload())) : form,
    el('footer',{},el('span',{},'Только просмотр панелей'),grafana()));
  if (!setup) login.focus();
}

export function accountPage(view) {
  const {login,role} = shared.user;
  const old = password(true), next=password(), repeat=password();
  const submit=action('Сменить пароль');
  const form=el('form',{class:'access-form'},el('h2',{},'Смена пароля приложения'),
    input(login,{autocomplete:'username',hidden:true,readonly:true}),
    field('Текущий пароль',old),field('Новый пароль · от 12 символов',next),field('Повторите пароль',repeat),submit);
  form.onsubmit=async e=>{
    e.preventDefault();
    if (next.value!==repeat.value) return toast('Пароли не совпадают','bad');
    submit.disabled=true;
    try { await post('/auth/password',{current:old.value,password:next.value}); lock(); }
    catch (err) { fail(err); submit.disabled=false; }
  };
  const logout = async()=>{
    try { await post('/auth/logout'); lock(); } catch(err) { fail(err); }
  };
  view.append(el('div',{class:'page-head'},el('h1',{},login),button('Выйти из приложения',logout)),
    el('section',{class:'card'},el('h2',{},roles[role]),el('p',{},rights[role]),grafana(),
      el('p',{class:'hint'},'Вход и выход из Grafana выполняются отдельно. На общем компьютере выйдите из обеих систем.')),
    el('section',{class:'card'},form));
}

export async function usersPage(view) {
  const editor=el('section',{class:'account-editor'}), list=el('section',{}), log=el('section',{});
  view.append(el('div',{class:'page-head'},el('h1',{},'Пользователи'),
    button('Обновить',()=>load().catch(fail)),
    el('button',{class:'primary',onclick:()=>edit()},'Добавить пользователя')),
    el('p',{class:'hint'},'Здесь действуют роли приложения. Для просмотра панелей достаточно создать пользователя Viewer в Grafana.'),
    editor,list,log);
  function edit(item=null) {
    const name=username(), pass=password(), repeat=password();
    const role=select(Object.entries(roles),item?.role||'viewer');
    const hint=el('p',{class:'hint'},rights[role.value]);
    const enabled=el('input',{type:'checkbox',checked:item?.enabled??true});
    const save=action(item?'Сохранить':'Создать');
    role.onchange=()=>{hint.textContent=rights[role.value];};
    if (item) {
      name.value=item.login;
      name.readOnly=true;
      pass.required=repeat.required=false;
    }
    const form=el('form',{class:'card'},el('h2',{},item?'Изменить доступ':'Новый пользователь'),
      el('div',{class:'fields'},field('Логин',name),field('Роль',role),
        field(item?'Новый пароль · можно оставить пустым':'Пароль · от 12 символов',pass),
        field('Повторите пароль',repeat)),
      hint,el('div',{class:'row'},item&&el('label',{class:'check'},enabled,'Доступ разрешён'),
        save,button('Отмена',()=>clear(editor))));
    form.onsubmit=async e=>{
      e.preventDefault();
      if (pass.value!==repeat.value) return toast('Пароли не совпадают','bad');
      if (role.value==='admin' && role.value!==item?.role && !await confirmDialog('Дать права администратора?',
        'Пользователь сможет менять подключения, удалять историю и управлять доступом.','Дать права')) return;
      save.disabled=true;
      try {
        const body={role:role.value,password:pass.value||undefined};
        if (item) await put('/v2/users/'+item.user_id,{...body,revision:item.revision,enabled:enabled.checked});
        else await post('/v2/users',{...body,login:name.value});
        clear(editor);
        toast(item?'Права обновлены. Предыдущие сеансы завершены.':'Пользователь создан','ok');
        await load();
      } catch(err){fail(err);save.disabled=false;}
    };
    clear(editor).append(form);
    (item?role:name).focus();
  }
  async function load() {
    const [users,audit]=await Promise.all([get('/v2/users'),get('/v2/audit')]);
    clear(list).append(table(['Логин','Роль','Доступ','Последний вход','Действие'],users.items.map(a=>[
      a.login,roles[a.role],a.enabled?'Разрешён':'Отключён',date(a.last_login),
      a.user_id===shared.user.user_id?el('a',{href:'#/account'},'Мой профиль'):button('Изменить',()=>edit(a))])));
    const actions={login:'Вход',bootstrap:'Первый администратор',reset:'Сброс пароля',create:'Создание',update:'Изменение прав'};
    clear(log).append(el('h2',{},'Журнал действий'),el('p',{class:'hint'},'Последние 100 записей'),
      table(['Дата','Пользователь','Действие','Объект','Результат'],audit.items.map(a=>[
        date(a.happened_at),a.actor,actions[a.action]||a.action,a.target||'—',a.status<400?'Успешно':'Отказ · '+a.status])));
  }
  await load();
}
