/* nav.js — спільна шапка дашборда: меню, статус інтеграцій, кнопка оновлення.
 *
 * Один файл на всі сторінки. Раніше навігація жила в розмітці кожної
 * сторінки окремо (бічна панель із іконками), і будь-яка зміна означала
 * вісім однакових правок. Після того як панель прибрали, внутрішні
 * сторінки лишились узагалі без навігації — звідти можна було піти тільки
 * на головну.
 *
 * Тепер розмітки на сторінках немає зовсім: капсула збирається тут і
 * вставляється першим елементом у .wrap. Додати сторінку = один рядок у
 * PAGES. Нова сторінка одразу отримує і меню, і статус, і оновлення.
 *
 * Статус інтеграцій береться з /api/data/status — це кілька сотень байт
 * про вік файлів на диску. Навмисно НЕ з самих файлів даних: seo_data.json
 * важить 15 МБ, bitrix_data.json — майже 4 МБ, і тягнути їх на кожній
 * сторінці заради зеленої крапки було б божевіллям.
 */
(function () {
'use strict';

// Повний список — запасний варіант на випадок, коли /api/me не відповів.
// Справжній список приходить із сервера: він знає, які сторінки відкриті
// саме цій людині, і малювати решту означало б показувати двері, за
// якими її зустріне «немає доступу».
//
// Приховані пункти — ввічливість, а не захист. Захист стоїть на сервері
// (requires_page), і сторінка не відкриється, навіть якщо адресу ввести
// руками.
var PAGES = [
  {href: 'home.html',      label: 'Головна'},
  {href: 'index.html',     label: 'SMM'},
  {href: 'seo.html',       label: 'SEO'},
  {href: 'bitrix.html',    label: 'CRM'},
  {href: 'managers.html',  label: 'Менеджери'},
  {href: 'ringostat.html', label: 'Дзвінки'},
  {href: 'rozetka.html',   label: 'Rozetka'},
  {href: 'audit.html',     label: 'Аудит'},
  // Без .html: це не файл, а маршрут Flask (/dumping) — сторінку віддає
  // окремий обробник, бо в неї свій, вужчий доступ.
  {href: '/dumping',       label: 'Демпінг'}
];
var ME = null;

// Поріг свіжості в хвилинах у кожного свій, бо джерела живуть із різною
// швидкістю. CRM і дзвінки пересобираються що півгодини — якщо файлу
// шість годин, щось справді зламалось. Реклама й Search Console
// оновлюються раз на кілька годин, а Rozetka взагалі раз на добу, і
// червоніти через це не можна.
var SYS = [
  {key: 'data.json',          name: 'Meta Ads',       warn: 1800},
  {key: 'seo_data.json',      name: 'Search Console', warn: 1800},
  {key: 'bitrix_data.json',   name: 'Bitrix24 CRM',   warn: 360},
  {key: 'ringostat_data.json', name: 'Ringostat',     warn: 360},
  {key: 'rozetka_data.json',  name: 'Rozetka',        warn: 1800}
];

function esc(s) {
  return String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;')
    .replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

// Світла сторінка чи темна. Сторінка дзвінків досі на світлій темі, і
// темна капсула на ній виглядала б чужорідною плямою. Замість того щоб
// тримати два файли, дивимось на фон і підбираємо кольори.
function isLight() {
  try {
    var bg = getComputedStyle(document.body).backgroundColor || '';
    var m = bg.match(/\d+/g);
    if (!m || m.length < 3) return false;
    var lum = (0.299 * +m[0] + 0.587 * +m[1] + 0.114 * +m[2]) / 255;
    return lum > 0.5;
  } catch (e) { return false; }
}

function css(light) {
  var surface = light ? '#ffffff' : 'rgba(16,21,34,.92)';
  var line    = light ? 'rgba(26,23,20,.10)' : 'rgba(255,255,255,.07)';
  var lineStr = light ? 'rgba(26,23,20,.18)' : 'rgba(255,255,255,.16)';
  var ink     = light ? '#1a1714' : '#F7F8FB';
  var soft    = light ? '#5c534a' : '#95A0BF';
  var hover   = light ? 'rgba(26,23,20,.05)' : 'rgba(255,255,255,.06)';
  var accent  = light ? '#7d5fd6' : '#FF8C42';
  var accBg   = light ? 'rgba(125,95,214,.14)' : 'rgba(255,140,66,.16)';
  var shadow  = light ? '0 6px 20px rgba(26,23,20,.08)' : '0 10px 36px rgba(0,0,0,.4)';
  var drop    = light ? '#ffffff' : '#121828';
  return [
    // Шапка на всю ширину контенту: .wrap уже обмежений максимальною
    // шириною сторінки, тож достатньо розтягнутись у ньому. Раніше
    // капсула тулилась по центру й не збігалася з краями таблиць під нею.
    '.mnav{position:relative;margin:0 0 26px}',
    '.mnav-cap{display:flex;align-items:center;gap:8px;width:100%;',
    '  padding:9px 12px 9px 18px;border-radius:16px;background:' + surface + ';',
    '  border:1px solid ' + line + ';box-shadow:' + shadow + ';backdrop-filter:blur(14px)}',
    '.mnav-logo{font-size:16px;font-weight:700;letter-spacing:-.4px;white-space:nowrap;',
    '  color:' + ink + ';text-decoration:none;flex-shrink:0}',
    '.mnav-logo i{color:' + accent + ';font-style:normal}',
    '.mnav-links{display:flex;gap:2px;align-items:center;min-width:0;overflow-x:auto;',
    '  scrollbar-width:none;-ms-overflow-style:none}',
    '.mnav-links::-webkit-scrollbar{display:none}',
    '.mnav-links a{font-size:13px;font-weight:500;color:' + soft + ';text-decoration:none;',
    '  padding:7px 13px;border-radius:999px;white-space:nowrap;transition:all .16s}',
    '.mnav-links a:hover{color:' + ink + ';background:' + hover + '}',
    '.mnav-links a.on{color:' + accent + ';background:' + accBg + ';font-weight:600}',
    // Розпірка відтискає статус і оновлення до правого краю.
    '.mnav-grow{flex:1;min-width:8px}',
    '.mnav-sep{width:1px;height:20px;background:' + line + ';flex-shrink:0}',
    '.mnav-dots{display:flex;gap:7px;align-items:center;padding:0 2px;flex-shrink:0}',
    '.mnav-d{position:relative;display:flex}',
    '.mnav-dot{width:7px;height:7px;border-radius:50%;display:block;',
    '  background:#5A6A8A;transition:background .2s}',
    '.mnav-dot.ok{background:#27E37A;box-shadow:0 0 0 3px rgba(39,227,122,.14)}',
    '.mnav-dot.warn{background:#FFC84D;box-shadow:0 0 0 3px rgba(255,200,77,.14)}',
    '.mnav-dot.off{background:#FF5E6C;box-shadow:0 0 0 3px rgba(255,94,108,.14)}',
    // Підказка тримається правого краю, інакше в останньої крапки вона
    // вилазить за межі екрана.
    '.mnav-tip{position:absolute;top:calc(100% + 9px);right:-6px;',
    '  background:#1a2033;color:#F7F8FB;border:1px solid rgba(255,255,255,.16);',
    '  border-radius:9px;padding:6px 10px;font-size:11.5px;white-space:nowrap;',
    '  opacity:0;pointer-events:none;transition:opacity .15s;z-index:60;font-weight:500}',
    '.mnav-d:hover .mnav-tip{opacity:1}',
    '.mnav-btn{width:32px;height:32px;border-radius:999px;border:1px solid ' + line + ';',
    '  background:transparent;color:' + soft + ';display:grid;place-items:center;',
    '  cursor:pointer;flex-shrink:0;transition:all .16s;font-family:inherit;padding:0}',
    '.mnav-btn:hover{color:' + ink + ';border-color:' + lineStr + ';background:' + hover + '}',
    '.mnav-btn:disabled{opacity:.55;cursor:default}',
    '.mnav-btn svg{width:15px;height:15px}',
    '.mnav-spin{animation:mnavsp .9s linear infinite}',
    '@keyframes mnavsp{to{transform:rotate(360deg)}}',
    // ── бутерброд ──
    '.mnav-burger{display:none;width:34px;height:34px;border-radius:10px;',
    '  border:1px solid ' + line + ';background:transparent;color:' + ink + ';',
    '  cursor:pointer;place-items:center;flex-shrink:0;padding:0;font-family:inherit}',
    '.mnav-burger:hover{background:' + hover + '}',
    '.mnav-burger svg{width:17px;height:17px}',
    '.mnav-drop{display:none;position:absolute;left:0;right:0;top:calc(100% + 8px);',
    '  background:' + drop + ';border:1px solid ' + lineStr + ';border-radius:16px;',
    '  padding:8px;z-index:70;box-shadow:0 20px 50px rgba(0,0,0,.45)}',
    '.mnav-drop.open{display:block}',
    '.mnav-drop a{display:block;font-size:14.5px;font-weight:500;color:' + soft + ';',
    '  text-decoration:none;padding:12px 14px;border-radius:11px}',
    '.mnav-drop a.on{color:' + accent + ';background:' + accBg + ';font-weight:600}',
    '.mnav-drop a:active{background:' + hover + '}',
    '@media(max-width:860px){',
    '  .mnav{margin-bottom:18px}',
    '  .mnav-cap{padding:8px 10px;border-radius:14px}',
    '  .mnav-burger{display:grid}',
    '  .mnav-links{display:none}',
    '  .mnav-logo{font-size:15px}',
    '}'
  ].join('');
}

var ICON_BURGER = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" ' +
  'stroke-width="2" stroke-linecap="round"><path d="M4 7h16"/><path d="M4 12h16"/>' +
  '<path d="M4 17h16"/></svg>';

var ICON_REFRESH = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" ' +
  'stroke-width="2" stroke-linecap="round" stroke-linejoin="round">' +
  '<path d="M21 12a9 9 0 1 1-2.6-6.4"/><path d="M21 3v6h-6"/></svg>';

function currentFile() {
  var p = (location.pathname || '').split('/').pop();
  return p || 'home.html';
}

// Посилання в списку бувають двох видів: файл (home.html) і маршрут
// сервера (/dumping). Порівнюємо без початкового слеша, щоб підсвітка
// працювала для обох.
function isHere(href, here) {
  return href.replace(/^\//, '') === here;
}

function build() {
  var here = currentFile();
  var links = PAGES.map(function (p) {
    var on = isHere(p.href, here) ? ' class="on"' : '';
    return '<a href="' + p.href + '"' + on + '>' + esc(p.label) + '</a>';
  }).join('');
  var dots = SYS.map(function (s) {
    return '<span class="mnav-d" data-k="' + esc(s.key) + '">' +
           '<span class="mnav-dot"></span>' +
           '<span class="mnav-tip">' + esc(s.name) + ' — перевіряю…</span></span>';
  }).join('');

  // Той самий список двічі: у рядку для великого екрана і в випадайці
  // для телефона. Генерується з одного PAGES, тож розійтись вони не можуть.
  var drop = PAGES.map(function (p) {
    var on = isHere(p.href, here) ? ' class="on"' : '';
    return '<a href="' + p.href + '"' + on + '>' + esc(p.label) + '</a>';
  }).join('');

  var wrap = document.createElement('div');
  wrap.className = 'mnav';
  wrap.innerHTML =
    '<div class="mnav-cap">' +
      '<button class="mnav-burger" id="mnav-burger" aria-label="Меню">' +
        ICON_BURGER + '</button>' +
      '<a href="home.html" class="mnav-logo">Matro<i>.</i></a>' +
      '<nav class="mnav-links">' + links + '</nav>' +
      '<span class="mnav-grow"></span>' +
      '<span class="mnav-sep"></span>' +
      '<span class="mnav-dots">' + dots + '</span>' +
      '<button class="mnav-btn" id="mnav-refresh" title="Оновити CRM і дзвінки">' +
        ICON_REFRESH + '</button>' +
    '</div>' +
    '<div class="mnav-drop" id="mnav-drop">' + drop + '</div>';
  return wrap;
}

function fmtAge(min) {
  if (min == null) return '';
  if (min < 60) return Math.round(min) + ' хв тому';
  var h = Math.round(min / 60);
  if (h < 48) return h + ' год тому';
  return Math.round(h / 24) + ' дн тому';
}

function paintStatus() {
  fetch('/api/data/status?_=' + Date.now())
    .then(function (r) { return r.ok ? r.json() : null; })
    .then(function (j) {
      var files = (j && j.files) || {};
      SYS.forEach(function (s) {
        var el = document.querySelector('.mnav-d[data-k="' + s.key + '"]');
        if (!el) return;
        var dot = el.querySelector('.mnav-dot');
        var tip = el.querySelector('.mnav-tip');
        var f = files[s.key];
        var cls, txt;
        if (!f || !f.exists) {
          cls = 'off'; txt = 'файлу немає — збір не проходив';
        } else if (f.age_minutes != null && f.age_minutes > s.warn) {
          cls = 'warn'; txt = 'дані застаріли · ' + fmtAge(f.age_minutes);
        } else {
          cls = 'ok'; txt = 'онлайн · оновлено ' + fmtAge(f.age_minutes);
        }
        dot.className = 'mnav-dot ' + cls;
        tip.textContent = s.name + ' — ' + txt;
      });
    })
    .catch(function () {
      // Сервер не відповів: чесніше лишити крапки сірими, ніж показати
      // зелені. Сіре читається як «не знаю», і це правда.
      document.querySelectorAll('.mnav-d').forEach(function (el) {
        el.querySelector('.mnav-tip').textContent = 'статус недоступний';
      });
    });
}

// Кнопка просить сервер перезібрати CRM і дзвінки — саме вони міняються
// протягом дня. Реклама й SEO оновлюються на боці Google і Meta раз на
// кілька годин, смикати їх вручну сенсу немає.
function hookRefresh() {
  var b = document.getElementById('mnav-refresh');
  if (!b) return;
  b.addEventListener('click', function () {
    if (b.disabled) return;
    var svg = b.querySelector('svg');
    b.disabled = true; svg.classList.add('mnav-spin');
    b.title = 'Оновлюю…';

    var kick = function (u) {
      // 409 — «вже виконується», це не помилка.
      return fetch(u, {method: 'POST'})
        .then(function (r) { return r.ok || r.status === 409; })
        .catch(function () { return false; });
    };
    var done = function (ok) {
      svg.classList.remove('mnav-spin');
      b.disabled = false;
      b.title = ok ? 'Оновити CRM і дзвінки' : 'Не вдалося оновити';
      if (ok) location.reload();
    };

    Promise.all([kick('/api/bitrix/refresh?days=2'),
                 kick('/api/ringostat/refresh?days=2')]).then(function (r) {
      if (!r[0] && !r[1]) { done(false); return; }
      var tries = 0;
      var poll = setInterval(function () {
        tries++;
        if (tries > 75) { clearInterval(poll); done(true); return; }   // 5 хв стелі
        Promise.all([
          fetch('/api/bitrix/refresh/status?_=' + Date.now()).then(function (x) { return x.json(); }).catch(function () { return {}; }),
          fetch('/api/ringostat/refresh/status?_=' + Date.now()).then(function (x) { return x.json(); }).catch(function () { return {}; })
        ]).then(function (st) {
          if (!st[0].running && !st[1].running) { clearInterval(poll); done(true); }
        });
      }, 4000);
    });
  });
}

function hookBurger() {
  var b = document.getElementById('mnav-burger');
  var d = document.getElementById('mnav-drop');
  if (!b || !d) return;
  b.addEventListener('click', function (e) {
    e.stopPropagation();
    d.classList.toggle('open');
  });
  // Клік повз меню закриває його. Без цього на телефоні випадайка
  // лишалась висіти поверх сторінки, і закрити її можна було лише
  // повторним тиком точно по бутерброду.
  document.addEventListener('click', function (e) {
    if (d.classList.contains('open') && !d.contains(e.target)) {
      d.classList.remove('open');
    }
  });
}

function mount() {
  var host = document.querySelector('.wrap') || document.body;
  var st = document.createElement('style');
  st.textContent = css(isLight());
  document.head.appendChild(st);
  host.insertBefore(build(), host.firstChild);
  paintStatus();
  hookRefresh();
  hookBurger();
  // Сторінку тримають відкритою годинами — крапки мають жити.
  setInterval(paintStatus, 120000);
}

function init() {
  if (document.querySelector('.mnav')) return;
  // Спершу питаємо сервер, що цій людині відкрито, і лише потім малюємо.
  // Намалювати повне меню, а потім прибрати зайве — означає на частку
  // секунди показати пункти, яких людина бачити не повинна.
  fetch('/api/me', {headers: {'Accept': 'application/json'}})
    .then(function (r) { return r.ok ? r.json() : null; })
    .then(function (d) {
      if (d && Array.isArray(d.menu) && d.menu.length) {
        ME = d;
        PAGES = d.menu.map(function (p) { return {href: p.href, label: p.label}; });
        if (d.admin) PAGES.push({href: '/admin', label: 'Доступи'});
      }
    })
    .catch(function () { /* не відповів — лишаємо повний список */ })
    .then(function () { if (!document.querySelector('.mnav')) mount(); });
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', init);
} else { init(); }
})();
