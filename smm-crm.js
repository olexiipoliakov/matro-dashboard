/* smm-crm.js — блок «Факт із CRM» на сторінці SMM (index.html).
 *
 * Питання, на яке відповідає блок: кабінет показує свою кількість покупок
 * (піксель), а скільки з них реально стало угодами в Бітриксі і яка
 * справжня ціна покупки.
 *
 * Зв'язок між кабінетом і CRM — НАЗВА КАМПАНІЇ. Агенція ставить її в
 * utm_campaign, і в Бітриксі угода приходить із міткою
 * «DDA+|+конверсії+общ+матраси+++кроваті+|+29.09.2026», яка після
 * нормалізації збігається з «DDA | конверсії общ матраси + кроваті |
 * 29.09.2026» у кабінеті. Цього достатньо: назви кампаній унікальні.
 *
 * ВАЖЛИВО про utm_source. Спокуса брати тільки записи з «facebook» чи
 * «instagram» у джерелі — хибна: основний кабінет розмічено джерелом
 * «dda» (за назвою агенції), і фільтр по соцмережевих словах викидає
 * майже весь платний трафік. Тому збіг назви кампанії тут головний, а
 * джерело не перевіряється взагалі.
 *
 * Блок не дає однієї цифри «правда», бо її немає. Він показує три речі
 * окремо, і кожна підписана тим, що в неї входить:
 *   1. Кампанії — витрати проти угод, які можна довести міткою.
 *   2. Лід-форми, Messenger і Direct (FNB_META) — угоди є, UTM немає
 *      ніколи, тому до конкретної кампанії їх не прив'язати.
 *   3. Органіка з соцмереж (referral) — переходи з постів і профілю,
 *      тобто продажі без грошей.
 *
 * Угоди й оборот рахуються ТАК САМО, як картки на головній: відмови
 * ('отказ клиента', 'ошибочный', 'рекламация') відкидаються, оборот
 * береться з товарних рядків (deal_categories), а не з поля суми. Якщо
 * тут завести власну арифметику, дашборд почне сам собі суперечити.
 *
 * Підключати ПІСЛЯ основного скрипта index.html: файл спирається на його
 * глобальні CAMPS / curFrom / curTo / DATA / CUR і підміняє його render().
 */
(function () {
  'use strict';

  var CRM = null;          // bitrix_data.json
  var CRM_STATE = 'wait';  // wait | ok | err
  var CRM_MSG = '';

  // Відмови — ті самі назви, що в home.html (KPI_DROP_NAMES). Один список
  // на дві сторінки: інакше «угод» на головній і тут не збіжиться.
  var DROP_NAMES = ['отказ клиента', 'ошибочный', 'рекламация'];

  // Канали за джерелом — ті самі списки, що в bitrix.html і shop-table.js.
  // Потрібні лише для таблиці покриття мітками: вона показує, у якій точці
  // входу мітка губиться, а точки входу на дашборді названі саме так.
  var MCH = [
    {k: 'bot',   label: 'Чат-бот',  src: ['FNB_SIMPLER', 'FNB_MUA', 'FNB_MCOM', 'WEBFORM']},
    {k: 'call',  label: 'Дзвінки',  src: ['CALL']},
    {k: 'cart',  label: 'Кошик',    src: ['UC_5B6PJK', 'UC_8AMYMZ', '7']},
    {k: 'form',  label: 'Форма',    src: ['CALLBACK', 'WEB - Зворотний дзвінок', 'Обратный звонок',
                                          'RC_GENERATOR', 'UC_HYAP6C', 'OTHER', '']},
    {k: 'rozet', label: 'Розетка',  src: ['UC_S1T3W0', 'UC_9LCW2A']},
    {k: 'meta',  label: 'Meta',     src: ['FNB_META', '1', 'STORE']},
    {k: 'other', label: 'Інше',     src: null}
  ];
  var MCH_BY_SRC = (function () {
    var m = {};
    MCH.forEach(function (c) { (c.src || []).forEach(function (s) { m[s] = c.k; }); });
    return m;
  })();
  var chanOf = function (id) { return MCH_BY_SRC[id == null ? '' : id] || 'other'; };

  var lc = function (v) { return String(v == null ? '' : v).trim().toLowerCase(); };
  // Соцмережеве джерело — тільки для органіки. Платний трафік упізнається
  // за назвою кампанії, а не за цим списком.
  var SOC = /facebook|instagram|^ig$|^fb$|meta/;
  var isSoc = function (r) { return SOC.test(lc(r.utm_source)); };
  var isRef = function (r) { return lc(r.utm_medium) === 'referral'; };
  var bySrc = function (list) {
    return function (r) { return list.indexOf(r.source_id) >= 0; };
  };

  // Джерела Бітрикса, які і є соцмережі. Назви — ті, що портал показує сам
  // (lead_sources у файлі): FNB_META там підписано «Meta», '1' — «Instagram»,
  // 'STORE' — «Facebook», UC_HUMW6M — «Тик-ток». У всіх них UTM порожній
  // майже завжди: діалог починається в застосунку, а не на сайті, і рядка
  // адреси з мітками просто немає.
  var OFFCAMP = [
    {label: 'Meta — Direct, Messenger, лід-форми', src: ['FNB_META'], paid: true,
     note: 'джерело «Meta» в Бітриксі'},
    {label: 'Instagram', src: ['1'], paid: true, note: 'окреме джерело в Бітриксі'},
    {label: 'Facebook', src: ['STORE'], paid: true, note: 'окреме джерело в Бітриксі'},
    {label: 'TikTok', src: ['UC_HUMW6M'], paid: false, note: 'джерело «Тик-ток»'}
  ];

  // Мітка з рядка адреси приходить закодованою і з «+» замість пробілів, а
  // назва кампанії в кабінеті — живим текстом. Щоб вони зіставились, обидві
  // зводимо до одного вигляду: розкодувати, у нижній регістр, прибрати все,
  // що не літера й не цифра.
  function normCamp(s) {
    var t = String(s == null ? '' : s);
    try { t = decodeURIComponent(t.replace(/\+/g, ' ')); }
    catch (e) { t = t.replace(/\+/g, ' '); }   // битий %-escape — беремо як є
    t = t.toLowerCase().replace(/[^0-9a-zа-яіїєґё]+/g, ' ').trim();
    return t.replace(/\s+/g, ' ');
  }

  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  var nf = function (n) {
    try { return new Intl.NumberFormat('uk-UA').format(Math.round(n || 0)); }
    catch (e) { return String(Math.round(n || 0)); }
  };
  var nf2 = function (n) {
    try {
      return new Intl.NumberFormat('uk-UA',
        {minimumFractionDigits: 2, maximumFractionDigits: 2}).format(n || 0);
    } catch (e) { return (n || 0).toFixed(2); }
  };
  var nf1 = function (n) {
    try {
      return new Intl.NumberFormat('uk-UA',
        {minimumFractionDigits: 1, maximumFractionDigits: 1}).format(n || 0);
    } catch (e) { return (n || 0).toFixed(1); }
  };
  var pct = function (a, b) { return b ? (a / b * 100) : 0; };

  // Відмінок після числа. «2 угод» і «22 кампаній» ріжуть око на сторінці,
  // яку щодня читає людина, а не скрипт.
  function plural(n, one, few, many) {
    var a = Math.abs(Math.round(n || 0)), d = a % 10, h = a % 100;
    if (d === 1 && h !== 11) return one;
    if (d >= 2 && d <= 4 && (h < 12 || h > 14)) return few;
    return many;
  }
  var wUgoda = function (n) { return plural(n, 'угода', 'угоди', 'угод'); };
  var wLid   = function (n) { return plural(n, 'лід', 'ліди', 'лідів'); };
  var wCamp  = function (n) { return plural(n, 'кампанія', 'кампанії', 'кампаній'); };

  // ── розмітка ───────────────────────────────────────────────────────────
  // Вставляємо її звідси, а не в index.html, щоб уся логіка блоку лежала в
  // одному файлі: правити доведеться одне місце, а не два.
  function mount() {
    if (document.getElementById('crm-fact')) return true;
    var anchor = document.getElementById('ai-camps');
    if (!anchor || !anchor.parentNode) return false;

    var st = document.createElement('style');
    st.textContent = [
      '.cf-box .cf-tiles{display:grid;gap:12px;margin:0 0 16px;',
      '  grid-template-columns:repeat(auto-fit,minmax(195px,1fr))}',
      '.cf-box .cf-t{background:rgba(255,255,255,.03);border:1px solid var(--border);',
      '  border-radius:12px;padding:14px 15px}',
      '.cf-box .cf-t.lead{border-color:rgba(255,140,66,.3);background:rgba(255,140,66,.06)}',
      '.cf-box .cf-t.px{border-color:rgba(50,216,255,.26);background:rgba(50,216,255,.05)}',
      '.cf-box .cf-t.fact{border-color:rgba(39,227,122,.3);background:rgba(39,227,122,.06)}',
      // Директ — свій колір, щоб його плитки не плутались із конверсійними
      // при прокрутці: цифри поруч схожі, а змісту в них різний.
      '.cf-box .cf-t.dir{border-color:rgba(155,127,232,.32);background:rgba(155,127,232,.07)}',
      '.cf-box .cf-t.dir .cf-v{color:#C3B1F5}',
      '.cf-box .cf-l{font-size:10.5px;text-transform:uppercase;letter-spacing:.9px;',
      '  color:var(--ink-dim);font-weight:600;margin-bottom:8px}',
      '.cf-box .cf-v{font-size:25px;font-weight:700;letter-spacing:-.6px;line-height:1;',
      '  white-space:nowrap}',
      '.cf-box .cf-v small{font-size:14px;color:var(--ink-dim);font-weight:400}',
      '.cf-box .cf-s{font-size:11.5px;color:var(--ink-soft);margin-top:7px;line-height:1.55}',
      '.cf-box .cf-note{font-size:11.5px;color:var(--ink-dim);line-height:1.65;margin:12px 0 0}',
      '.cf-box .cf-wrap{overflow-x:auto;margin-top:8px}',
      '.cf-box h3{font-size:13px;font-weight:600;color:var(--ink-soft);',
      '  margin:26px 0 2px;letter-spacing:-.1px}',
      '.cf-box .cf-sub{font-size:10.5px;text-transform:uppercase;letter-spacing:.9px;',
      '  color:var(--ink-dim);font-weight:600;margin:0 0 9px}',
      '.cf-box .cf-sub + .cf-tiles{margin-bottom:20px}',
      // td у сторінці — nowrap, а назви кампаній довгі й налазили на сусідню
      // колонку. Для текстових комірок переносимо рядок.
      '.cf-box td.nm{text-align:left;color:var(--ink);max-width:290px;',
      '  white-space:normal;word-break:break-word;line-height:1.45}',
      '.cf-box td.goal{text-align:left;color:var(--ink-soft)}',
      '.cf-box th.nm,.cf-box th.goal{text-align:left}',
      '.cf-box th{cursor:default}',
      // Колонки-оцінки приглушені навмисно: вони не факт, і виглядати як
      // факт не повинні.
      '.cf-box td.est,.cf-box tr.est td{color:var(--ink-soft);font-style:italic}',
      '.cf-box th.est{color:var(--ink-soft)}',
      '.cf-box .cf-cap{display:block;font-weight:400;text-transform:none;',
      '  letter-spacing:0;font-size:9.5px;color:var(--ink-dim);margin-top:3px;',
      '  white-space:normal;max-width:120px;margin-left:auto}',
      '.cf-box tr.sum td.est{color:var(--ink-soft)}',
      '.cf-box tr.gap td{color:var(--warning)}',
      '.cf-box tr.sum td{border-top:1px solid var(--border-strong);font-weight:700}',
      '.cf-box .cf-bad{color:var(--danger)}',
      '.cf-box .cf-ok{color:var(--success)}',
      '.cf-box .cf-warn{color:var(--warning)}',
      '.cf-box .cf-empty{padding:14px 2px;color:var(--ink-dim);font-size:12.5px}'
    ].join('');
    document.head.appendChild(st);

    // Плитки живуть НАГОРІ сторінки, таблиці — внизу.
    //
    // Спершу все лежало одним блоком після графіків, і щоб побачити головні
    // цифри, доводилось прокручувати всю сторінку. Цифри дивляться щодня,
    // таблиці — коли треба розібратись, тому вони й розʼїхались: підсумок
    // одразу під KPI кабінету, деталізація там, де була.
    var topAnchor = null;
    var view = document.getElementById('view-camps');
    if (view) topAnchor = view.querySelector('.sec-head');
    if (topAnchor) {
      var topHead = document.createElement('div');
      topHead.className = 'sec-head';
      topHead.innerHTML = '<span class="n">✦</span><h2>Факт із CRM: ' +
        'витрати → реальні продажі</h2><span class="ln"></span>';
      var topPanel = document.createElement('div');
      topPanel.className = 'panel cf-box';
      topPanel.id = 'crm-top';
      topPanel.innerHTML =
        '<div class="cf-sub">Конверсії — кампанії на сайт</div>' +
        '<div class="cf-tiles" id="cf-tiles"></div>' +
        '<div class="cf-sub">Директ, Messenger, лід-форми</div>' +
        '<div class="cf-tiles" id="cf-dir-tiles"></div>' +
        '<div class="cf-note" id="cf-denom"></div>';
      topAnchor.parentNode.insertBefore(topHead, topAnchor);
      topAnchor.parentNode.insertBefore(topPanel, topAnchor);
    }

    var head = document.createElement('div');
    head.className = 'sec-head';
    head.innerHTML = '<span class="n">3</span><h2>Факт із CRM: деталізація</h2>' +
                     '<span class="ln"></span>';
    var panel = document.createElement('div');
    panel.className = 'panel cf-box';
    panel.id = 'crm-fact';
    panel.innerHTML =
      (topAnchor ? '' : '<div class="cf-tiles" id="cf-tiles"></div>' +
                        '<div class="cf-note" id="cf-denom"></div>') +
      '<h3>Рентабельність напрямів: конверсії проти Директа</h3>' +
      '<div class="cf-wrap"><table id="cf-roi"></table></div>' +
      '<div class="cf-note" id="cf-roi-note"></div>' +
      '<h3>Кампанії: витрати проти фактичних угод</h3>' +
      '<div class="cf-wrap"><table id="cf-camp"></table></div>' +
      '<div class="cf-note" id="cf-camp-note"></div>' +
      '<h3>Відмови по конверсійних кампаніях</h3>' +
      '<div class="cf-wrap"><table id="cf-rej-st"></table></div>' +
      '<div class="cf-wrap"><table id="cf-rej"></table></div>' +
      '<div class="cf-note" id="cf-rej-note"></div>' +
      '<h3>Директ по кампаніях: факт кабінету й оцінка продажів</h3>' +
      (topAnchor ? '' : '<div class="cf-tiles" id="cf-dir-tiles"></div>') +
      '<div class="cf-wrap"><table id="cf-dir"></table></div>' +
      '<div class="cf-note" id="cf-dir-note"></div>' +
      '<h3>Ці ж угоди — за точкою входу</h3>' +
      '<div class="cf-wrap"><table id="cf-entry"></table></div>' +
      '<div class="cf-note" id="cf-entry-note"></div>' +
      '<h3>Поза кампаніями: що приносить Meta без мітки</h3>' +
      '<div class="cf-wrap"><table id="cf-off"></table></div>' +
      '<div class="cf-note" id="cf-off-note"></div>' +
      '<h3>Покриття мітками: де губиться джерело</h3>' +
      '<div class="cf-wrap"><table id="cf-cover"></table></div>' +
      '<div class="cf-note" id="cf-cover-note"></div>';
    anchor.parentNode.insertBefore(head, anchor);
    anchor.parentNode.insertBefore(panel, anchor);
    return true;
  }

  // ── дані CRM ───────────────────────────────────────────────────────────
  function loadCrm() {
    return fetch('bitrix_data.json?_=' + Date.now())
      .then(function (r) {
        if (!r.ok) throw new Error('HTTP ' + r.status);
        return r.json();
      })
      .then(function (j) {
        if (!j || !Array.isArray(j.deals) || !Array.isArray(j.leads)) {
          throw new Error('формат файлу не той');
        }
        CRM = j; CRM_STATE = 'ok';
      })
      .catch(function (e) {
        CRM_STATE = 'err'; CRM_MSG = e && e.message ? e.message : String(e);
      });
  }

  // ── розрахунок ─────────────────────────────────────────────────────────
  function compute() {
    var from = (typeof curFrom !== 'undefined' && curFrom) ? curFrom : null;
    var to   = (typeof curTo   !== 'undefined' && curTo)   ? curTo   : null;
    var camps = (typeof CAMPS !== 'undefined' && CAMPS) ? CAMPS : [];

    // Фільтр кампаній зі списку вище (клік по рядку) поважаємо: інакше
    // блок показував би весь кабінет під вибраною кампанією.
    if (typeof activeCamps !== 'undefined' && activeCamps && activeCamps.size > 0) {
      camps = camps.filter(function (c) { return activeCamps.has(c.campaign); });
    }

    var out = {
      from: from, to: to, camps: camps,
      spend: camps.reduce(function (a, c) { return a + (c.spend || 0); }, 0),
      pxSpend: 0, pxBuy: 0, chatSpend: 0,
      leads: 0, deals: 0, turn: 0,
      off: [], offPaid: null, camprows: [], entry: [], cover: [],
      crmFrom: null, crmTo: null, gapWarn: false
    };
    camps.forEach(function (c) {
      if (c.goal === 'Покупки') { out.pxSpend += c.spend || 0; out.pxBuy += c.leads || 0; }
      // Кампанії на листування й звернення — це саме те, що годує Direct
      // і лід-форми. Їхні витрати тримаємо окремо, щоб було з чим
      // порівняти угоди, які приходять без мітки.
      if (c.goal === 'Переписки') out.chatSpend += c.spend || 0;
    });
    if (!CRM) return out;

    out.crmFrom = CRM.period_from || null;
    out.crmTo = CRM.generated_date || null;
    if (out.crmFrom && from && from < out.crmFrom) out.gapWarn = true;

    var stages = (CRM.meta && CRM.meta.stages) || {};
    var dropped = function (d) {
      return DROP_NAMES.indexOf(lc((stages[d.stage_id] || {}).name)) >= 0;
    };
    var turnById = {};
    (CRM.deal_categories || []).forEach(function (c) {
      turnById[c.deal_id] = c.turnover || 0;
    });
    var inRange = function (x) {
      return (!from || x.date >= from) && (!to || x.date <= to);
    };

    var leads = (CRM.leads || []).filter(inRange);
    var deals = (CRM.deals || []).filter(inRange).filter(function (d) { return !dropped(d); });

    // ── 1. по кампаніях ──
    var byCamp = {};
    camps.forEach(function (c) {
      var k = normCamp(c.campaign);
      if (!k) return;
      if (!byCamp[k]) {
        byCamp[k] = {campaign: c.campaign, goal: c.goal || '—', spend: 0, px: 0,
                     leads: 0, deals: 0, turn: 0};
      }
      byCamp[k].spend += c.spend || 0;
      byCamp[k].px += c.leads || 0;
    });
    leads.forEach(function (l) {
      var b = byCamp[normCamp(l.utm_campaign)];
      if (b) { b.leads++; out.leads++; }
    });
    deals.forEach(function (d) {
      var b = byCamp[normCamp(d.utm_campaign)];
      if (b) {
        var t = turnById[d.id] || 0;
        b.deals++; b.turn += t; out.deals++; out.turn += t;
      }
    });
    out.camprows = Object.keys(byCamp).map(function (k) { return byCamp[k]; })
      .filter(function (b) { return b.spend > 0 || b.deals > 0; })
      .sort(function (a, b) { return b.spend - a.spend; });

    // Витрати й результат за напрямом. «Конверсії» — кампанії, що ведуть на
    // сайт, їхні угоди ловляться міткою. «Листування» — кампанії, що ведуть
    // у Direct: мітки там немає, тому результат беремо не з них, а з джерел
    // Бітрикса (нижче, offPaid). Решта цілей (ліди, трафік) у порівняння не
    // йде — там вакансії та трафік у магазини, до інтернет-продажів це не
    // має стосунку, але витрати існують, і сховати їх не можна.
    // Тільки «Переписки». Ціль «Обращения» сюди НЕ входить, хоч і схожа за
    // назвою: такі кампанії — охоплення й запрошення в офлайн-магазини, і
    // їхній «результат» рахується тисячами взаємодій, а не діалогів. На
    // вкладці Matro одна така кампанія давала 10 557 «звернень» — якщо
    // підмішати їх до Директа, і знаменник, і розподіл угод стають вигадкою.
    var GOAL_CHAT = ['Переписки'];
    out.byGoal = {buy: {spend: 0, leads: 0, deals: 0, turn: 0},
                  chat: {spend: 0, leads: 0, deals: 0, turn: 0},
                  other: {spend: 0, leads: 0, deals: 0, turn: 0}};
    out.camprows.forEach(function (b) {
      var k = b.goal === 'Покупки' ? 'buy'
            : (GOAL_CHAT.indexOf(b.goal) >= 0 ? 'chat' : 'other');
      var g = out.byGoal[k];
      g.spend += b.spend; g.leads += b.leads; g.deals += b.deals; g.turn += b.turn;
    });

    // Відмови саме по конверсійних кампаніях.
    //
    // Сенс блоку — не в самому списку причин, а в порівнянні з рештою CRM.
    // Абсолютна цифра «нет связи — 96» нічого не каже: може, так скрізь.
    // А от те, що в платного трафіку ця причина зустрічається вдвічі
    // частіше за середню, — це вже привід щось робити.
    var buySet = {};
    Object.keys(byCamp).forEach(function (k) {
      if (byCamp[k].goal === 'Покупки') buySet[k] = true;
    });
    var convLeads = leads.filter(function (l) {
      return !!buySet[normCamp(l.utm_campaign)];
    });
    var stNames = (CRM.meta && CRM.meta.lead_statuses) || {};
    var stCnt = {};
    convLeads.forEach(function (l) {
      var k = l.status_id == null ? '' : l.status_id;
      stCnt[k] = (stCnt[k] || 0) + 1;
    });
    out.rejTotal = convLeads.length;
    out.rejStatus = Object.keys(stCnt).map(function (k) {
      return {id: k, label: stNames[k] || k || '(без статусу)', n: stCnt[k]};
    }).sort(function (a, b) { return b.n - a.n; });

    var reasonOf = function (l) { return (l.reject_reason_name || '').trim(); };
    var cr = {}, crN = 0;
    convLeads.forEach(function (l) {
      var r = reasonOf(l); if (!r) return;
      cr[r] = (cr[r] || 0) + 1; crN++;
    });
    // Фон для порівняння — усі ліди того самого періоду, щоб сезон і акції
    // впливали на обидві колонки однаково.
    var br = {}, brN = 0;
    leads.forEach(function (l) {
      var r = reasonOf(l); if (!r) return;
      br[r] = (br[r] || 0) + 1; brN++;
    });
    out.rejWith = crN;
    out.rejBaseN = brN;
    var all = Object.keys(cr).map(function (r) {
      var mine = pct(cr[r], crN), base = pct(br[r] || 0, brN);
      return {label: r, n: cr[r], share: mine, base: base,
              // Відхилення на двох лідах — не сигнал, а шум: один запис
              // легко дає «÷16». Рахуємо його лише там, де є на чому.
              ratio: (base && cr[r] >= 5) ? mine / base : null};
    }).sort(function (a, b) { return b.n - a.n; });
    var head = all.filter(function (r) { return r.n >= 3; });
    var tail = all.filter(function (r) { return r.n < 3; });
    if (tail.length) {
      head.push({
        label: 'Інші причини — ' + tail.length + ' ' +
               plural(tail.length, 'вид', 'види', 'видів') + ' по одному-два ліди',
        n: tail.reduce(function (a, r) { return a + r.n; }, 0),
        share: tail.reduce(function (a, r) { return a + r.share; }, 0),
        base: tail.reduce(function (a, r) { return a + r.base; }, 0),
        ratio: null, faint: true});
    }
    out.rejRows = head;

    // Ті самі угоди, але розкладені за точкою входу. Питання «а дзвінки й
    // чати ти врахував» має мати відповідь на екрані, а не на словах:
    // по кампаніях ми НЕ фільтруємо за джерелом, тому сюди потрапляє все,
    // що принесло мітку, — і кошик, і дзвінок, і чат-бот.
    var srcNames = (CRM.meta && CRM.meta.lead_sources) || {};
    var ent = {};
    var slot = function (id) {
      var k = id == null ? '' : id;
      if (!ent[k]) {
        ent[k] = {id: k, label: srcNames[k] || (k || 'без джерела'),
                  leads: 0, deals: 0, turn: 0};
      }
      return ent[k];
    };
    leads.forEach(function (l) {
      if (byCamp[normCamp(l.utm_campaign)]) slot(l.source_id).leads++;
    });
    deals.forEach(function (d) {
      if (byCamp[normCamp(d.utm_campaign)]) {
        var s = slot(d.source_id);
        s.deals++; s.turn += turnById[d.id] || 0;
      }
    });
    out.entry = Object.keys(ent).map(function (k) { return ent[k]; })
      .sort(function (a, b) { return b.deals - a.deals || b.leads - a.leads; });

    // ── 2. поза кампаніями ──
    // Ці угоди не належать жодному кабінету окремо: лід-форми й Direct
    // годуються кампаніями на листування з УСІХ кабінетів, а органіка —
    // взагалі не рекламою. Тому їх не ділимо на витрати цієї вкладки.
    var pack = function (f) {
      var dd = deals.filter(f), ll = leads.filter(f);
      var t = dd.reduce(function (a, d) { return a + (turnById[d.id] || 0); }, 0);
      return {deals: dd.length, leads: ll.length, turn: t,
              apruv: pct(dd.length, ll.length),
              cheque: dd.length ? t / dd.length : 0};
    };
    out.off = OFFCAMP.map(function (o) {
      var v = pack(bySrc(o.src));
      v.label = o.label; v.note = o.note; v.paid = o.paid;
      return v;
    });
    var org = pack(function (r) { return isSoc(r) && isRef(r); });
    org.label = 'Органіка з соцмереж'; org.note = 'переходи з постів і профілю';
    org.paid = false;
    out.off.push(org);
    // Платна частина без мітки — те, що реально оплачене кампаніями на
    // листування. Органіку й TikTok у неї не беремо: перша безкоштовна,
    // другий рекламою з цих кабінетів не годується.
    out.offPaid = out.off.filter(function (v) { return v.paid; })
      .reduce(function (a, v) {
        a.leads += v.leads; a.deals += v.deals; a.turn += v.turn; return a;
      }, {leads: 0, deals: 0, turn: 0});

    // Стеля для цього кабінету.
    //
    // Угоди каналу Бітрикс віддає одним списком на всі кабінети, а витрати
    // ми бачимо лише по відкритій вкладці. Ділити весь канал на витрати
    // одного кабінету — найгірший вид брехні в дашборді: на вкладці Matro
    // це давало «2 $ за угоду», бо там на листування йде 152 $ проти 120
    // тисяч гривень у Plume.
    //
    // Межа береться з самих даних: кабінет не міг привести більше заявок,
    // ніж у ньому було переписок. Якщо переписок менше, ніж лідів у каналі,
    // кабінету належить щонайбільше їхня частка. Там, де переписок із
    // запасом (Plume), множник дорівнює одиниці й нічого не змінює.
    out.chatPx = 0;
    out.camprows.forEach(function (b) {
      if (b.goal === 'Переписки') out.chatPx += b.px || 0;
    });
    var f = out.offPaid.leads ? Math.min(1, out.chatPx / out.offPaid.leads) : 0;
    out.dir = {factor: f, capped: f < 0.999,
               leads: out.offPaid.leads * f, deals: out.offPaid.deals * f,
               turn: out.offPaid.turn * f};

    // ── 3. покриття мітками ──
    // Рахуємо за ВСІМ вікном CRM, а не за вибраним періодом: питання
    // «де губиться мітка» не про тиждень.
    var allL = CRM.leads || [];
    var allD = (CRM.deals || []).filter(function (d) { return !dropped(d); });
    var hasUtm = function (r) {
      var s = lc(r.utm_source);
      return !!s && s !== '<none>' && s !== '(not set)' && s !== '(none)';
    };
    var cov = {};
    MCH.forEach(function (c) { cov[c.k] = {label: c.label, lt: 0, lu: 0, dt: 0, du: 0}; });
    allL.forEach(function (l) { var c = cov[chanOf(l.source_id)]; c.lt++; if (hasUtm(l)) c.lu++; });
    allD.forEach(function (d) { var c = cov[chanOf(d.source_id)]; c.dt++; if (hasUtm(d)) c.du++; });
    out.cover = MCH.map(function (c) { return cov[c.k]; })
      .filter(function (r) { return r.lt || r.dt; })
      .sort(function (a, b) { return b.lt - a.lt; });

    return out;
  }

  // ── малювання ──────────────────────────────────────────────────────────
  function cur() {
    var c = (typeof CUR !== 'undefined' && CUR) ? CUR : '';
    if (!c && typeof DATA !== 'undefined' && DATA && DATA.currency) c = DATA.currency;
    return c;
  }

  // Оборот у гривні, витрати — у валюті кабінету. Якщо валюта гривня, це
  // звичайний ROAS; якщо ні, чесніше написати «₴ на 1 $», ніж мовчки
  // ділити різні валюти й називати це коефіцієнтом.
  function roasCell(turn, spend, C) {
    if (!spend) return '—';
    var v = turn / spend;
    return (C === 'грн' || C === '₴')
      ? nf2(v)
      : nf(v) + ' <small style="color:var(--ink-dim)">₴/' + esc(C) + '</small>';
  }
  function roasHead(C) {
    return (C === 'грн' || C === '₴') ? 'ROAS' : 'Оборот на 1 ' + esc(C);
  }

  function renderFact() {
    if (!mount()) return;
    var tiles = document.getElementById('cf-tiles');
    if (!tiles) return;
    var denom = document.getElementById('cf-denom');
    var ct = document.getElementById('cf-camp'), cn = document.getElementById('cf-camp-note');
    var ot = document.getElementById('cf-off'),  on = document.getElementById('cf-off-note');
    var cv = document.getElementById('cf-cover'), vn = document.getElementById('cf-cover-note');
    var blank = function (msg, cls) {
      tiles.innerHTML = '<div class="cf-empty ' + (cls || '') + '">' + msg + '</div>';
      ['cf-roi', 'cf-camp', 'cf-rej-st', 'cf-rej', 'cf-dir-tiles', 'cf-dir',
       'cf-entry', 'cf-off', 'cf-cover'].forEach(function (id) {
        var e = document.getElementById(id); if (e) e.innerHTML = '';
      });
      ['cf-denom', 'cf-roi-note', 'cf-camp-note', 'cf-rej-note', 'cf-dir-note',
       'cf-entry-note', 'cf-off-note', 'cf-cover-note']
        .forEach(function (id) {
          var e = document.getElementById(id); if (e) e.textContent = '';
        });
    };

    if (CRM_STATE === 'wait') { blank('Завантажую CRM…'); return; }
    if (CRM_STATE === 'err') {
      blank('Не вдалося прочитати <code>bitrix_data.json</code>: ' + esc(CRM_MSG) +
            '. Факт із CRM показати нічим — цифри кабінету вище не постраждали.', 'cf-bad');
      return;
    }

    var C = cur(), d = compute();

    // ── плитки ──
    var html = '<div class="cf-t lead"><div class="cf-l">Витрати за період</div>' +
      '<div class="cf-v">' + nf(d.spend) + ' <small>' + esc(C) + '</small></div>' +
      '<div class="cf-s">' + nf(d.camps.length) + ' ' + wCamp(d.camps.length) +
      ' · на покупки ' + nf(d.pxSpend) + ' ' + esc(C) + '</div></div>';

    html += '<div class="cf-t px"><div class="cf-l">Покупок за пікселем</div>' +
      '<div class="cf-v">' + nf(d.pxBuy) + '</div>' +
      '<div class="cf-s">ціна ' + (d.pxBuy ? nf2(d.pxSpend / d.pxBuy) : '—') + ' ' + esc(C) +
      '<br>так рахує кабінет</div></div>';

    html += '<div class="cf-t fact"><div class="cf-l">Угод у CRM за мітками</div>' +
      '<div class="cf-v">' + nf(d.deals) + ' <small>' + wUgoda(d.deals) + '</small></div>' +
      '<div class="cf-s">' + nf(d.leads) + ' ' + wLid(d.leads) + ' · апрув ' +
      nf2(pct(d.deals, d.leads)) + '%<br>чек ' +
      nf(d.deals ? d.turn / d.deals : 0) + ' ₴</div></div>';

    html += '<div class="cf-t fact"><div class="cf-l">Реальна ціна угоди</div>' +
      '<div class="cf-v">' + (d.deals ? nf2(d.spend / d.deals) : '—') +
      ' <small>' + esc(C) + '</small></div>' +
      '<div class="cf-s">усі витрати кабінету ÷ угоди з міткою' +
      // Кампанії на листування теж у знаменнику, хоч їхній результат іде в
      // Direct без мітки. Тому поруч — ціна тільки по кампаніях на покупки:
      // без неї продажні кампанії виглядають дорожчими, ніж вони є.
      (d.deals && d.pxSpend && Math.round(d.pxSpend) !== Math.round(d.spend)
        ? '<br>лише кампанії на покупки: <b>' + nf2(d.pxSpend / d.deals) + ' ' +
          esc(C) + '</b>'
        : '') +
      (d.pxBuy && d.deals
        ? '<br>піксель бачить у ' + nf2(d.pxBuy / d.deals) + '× більше покупок'
        : '') + '</div></div>';

    html += '<div class="cf-t fact"><div class="cf-l">Оборот із цих угод</div>' +
      '<div class="cf-v">' + nf(d.turn) + ' <small>₴</small></div>' +
      '<div class="cf-s">' + roasHead(C) + ': <b>' + roasCell(d.turn, d.spend, C) + '</b>' +
      (d.turn && d.pxSpend && Math.round(d.pxSpend) !== Math.round(d.spend)
        ? '<br>лише на покупки: <b>' + roasCell(d.turn, d.pxSpend, C) + '</b>'
        : '') + '</div></div>';
    tiles.innerHTML = html;

    var dn = ['Угода зараховується кампанії за збігом <code>utm_campaign</code> із назвою ' +
              'кампанії кабінету. <code>utm_source</code> навмисно не перевіряється: ' +
              'основний кабінет розмічено джерелом <code>dda</code> (за назвою агенції), і ' +
              'фільтр по словах «facebook/instagram» викинув би майже весь платний трафік.'];
    dn.push('Угоди й оборот рахуються як на головній: відмови й рекламації відкинуті, ' +
            'оборот — із товарних рядків угоди. Оборот завжди в гривні, витрати — у валюті ' +
            'кабінету.');
    if (d.crmFrom) {
      dn.push('CRM віддає останні дні: <b>' + esc(d.crmFrom) + '</b> — <b>' +
              esc(d.crmTo || '—') + '</b>.');
    }
    if (d.gapWarn) {
      dn.push('<span class="cf-warn">Вибраний період починається раніше, ніж CRM зберігає ' +
              'деталізацію, — угоди за ті дні тут не враховані, а витрати враховані. ' +
              'Реальна ціна на цьому відрізку завищена.</span>');
    }
    denom.innerHTML = dn.join('<br>');

    // ── рентабельність напрямів ──
    // Головна таблиця блоку: той самий рахунок, що й по конверсіях, але
    // поруч із Директом. Знаменник у кожного рядка свій — витрати саме тих
    // кампаній, які цей напрям ведуть.
    var rt = document.getElementById('cf-roi');
    var rn = document.getElementById('cf-roi-note');
    var bg = d.byGoal || {buy: {}, chat: {}, other: {}};
    var opd = d.offPaid || {leads: 0, deals: 0, turn: 0};
    var dcap = d.dir || {factor: 1, capped: false, leads: opd.leads,
                         deals: opd.deals, turn: opd.turn};
    var dirs = [
      {label: 'Конверсії — кампанії на сайт',
       hint: 'угоди знайдені за міткою кампанії',
       spend: bg.buy.spend || 0, leads: bg.buy.leads || 0,
       deals: bg.buy.deals || 0, turn: bg.buy.turn || 0, cmp: true},
      {label: 'Директ, Messenger, лід-форми',
       hint: dcap.capped
         ? 'частка каналу за переписками цього кабінету — ' +
           nf2(dcap.factor * 100) + '%'
         : 'витрати — кампанії на листування, угоди — джерела Бітрикса',
       spend: bg.chat.spend || 0, leads: dcap.leads, deals: dcap.deals,
       turn: dcap.turn, cmp: true, est: dcap.capped}
    ];
    if ((bg.other.spend || 0) > 0) {
      dirs.push({label: 'Інші цілі — ліди, трафік, охоплення',
                 hint: 'вакансії та запрошення в офлайн-магазини, не інтернет-продажі',
                 spend: bg.other.spend, leads: bg.other.leads || 0,
                 deals: bg.other.deals || 0, turn: bg.other.turn || 0, cmp: false});
    }
    var orgRow = null;
    (d.off || []).forEach(function (v) {
      if (v.label === 'Органіка з соцмереж') orgRow = v;
    });

    // Дешевший напрям підсвічуємо — заради цього порівняння все й робилось.
    var best = null;
    dirs.forEach(function (r) {
      if (!r.cmp || !r.deals || !r.spend) return;
      var c = r.spend / r.deals;
      if (best === null || c < best) best = c;
    });

    var rrow = function (r, cls) {
      var cost = r.deals ? r.spend / r.deals : 0;
      var win = r.cmp && r.deals && r.spend && best !== null &&
                Math.abs(cost - best) < 0.005;
      // Рядок, порахований через стелю, — оцінка: дробове число угод тут не
      // огріх, а чесний знак того, що це розподіл, а не підрахунок.
      var e = r.est ? ' class="est"' : '';
      var dnum = r.est ? nf1(r.deals) : nf(r.deals);
      return '<tr' + (cls ? ' class="' + cls + '"' : '') + '>' +
        '<td class="nm">' + esc(r.label) +
        (r.hint ? '<br><span style="color:var(--ink-dim);font-size:11px">' +
                  esc(r.hint) + '</span>' : '') + '</td>' +
        '<td>' + (r.spend ? nf(r.spend) : '—') + '</td>' +
        '<td' + e + '>' + (r.leads ? nf(r.leads) : '—') + '</td>' +
        '<td' + e + '>' + (r.deals ? '<b>' + dnum + '</b>' : '0') + '</td>' +
        '<td' + e + '>' + (r.turn ? nf(r.turn) : '—') + '</td>' +
        '<td' + (win ? ' class="cf-ok"' : '') + '>' +
        (r.deals && r.spend ? '<b>' + nf(cost) + '</b>' : '—') + '</td>' +
        '<td>' + (r.deals ? nf(r.turn / r.deals) : '—') + '</td>' +
        '<td>' + (r.leads ? nf2(pct(r.deals, r.leads)) + '%' : '—') + '</td>' +
        '<td' + (win ? ' class="cf-ok"' : '') + '>' +
        (r.turn && r.spend ? '<b>' + roasCell(r.turn, r.spend, C) + '</b>' : '—') +
        '</td></tr>';
    };

    var rh = '<thead><tr><th class="nm">Напрям</th><th>Витрати, ' + esc(C) + '</th>' +
      '<th>Лідів</th><th>Угод</th><th>Оборот, ₴</th><th>Ціна угоди</th>' +
      '<th>Чек, ₴</th><th>Апрув</th><th>' + roasHead(C) + '</th></tr></thead>';
    var rb = dirs.map(function (r) { return rrow(r); }).join('');
    var tot = dirs.reduce(function (a, r) {
      a.spend += r.spend; a.leads += r.leads; a.deals += r.deals; a.turn += r.turn;
      if (r.est) a.est = true;
      return a;
    }, {spend: 0, leads: 0, deals: 0, turn: 0, label: 'Разом платне', hint: '', cmp: false});
    rb += rrow(tot, 'sum');
    if (orgRow && (orgRow.deals || orgRow.leads)) {
      rb += rrow({label: 'Довідково: органіка з соцмереж',
                  hint: 'реклама за це не платила', spend: 0,
                  leads: orgRow.leads, deals: orgRow.deals, turn: orgRow.turn,
                  cmp: false});
    }
    rt.innerHTML = rh + '<tbody>' + rb + '</tbody>';

    var rnp = [];
    var cb = (bg.buy.deals && bg.buy.spend) ? bg.buy.spend / bg.buy.deals : 0;
    var cc = (dcap.deals && bg.chat.spend) ? bg.chat.spend / dcap.deals : 0;
    if (cb && cc) {
      var cheap = cc < cb, ratio = cheap ? cb / cc : cc / cb;
      var share = pct(bg.chat.spend, bg.buy.spend + bg.chat.spend);
      rnp.push('<b>' + (cheap ? 'Директ дешевший' : 'Конверсії дешевші') + ' у ' +
        nf2(ratio) + '×</b>: ' + nf(Math.min(cb, cc)) + ' проти ' +
        nf(Math.max(cb, cc)) + ' ' + esc(C) + ' за угоду. ' +
        'На листування йде ' + nf2(share) + '% платного бюджету цих двох напрямів' +
        (cheap && share < 50 ? ' — тобто дешевший напрям ще й недофінансований.' : '.'));
    }
    rnp.push('Знаменники різні й навмисно: у конверсій — витрати кампаній на ' +
      'покупки, у Директа — витрати кампаній на листування. Ділити весь кабінет ' +
      'на один напрям було б неправильно.');
    if (dcap.capped) {
      rnp.push('<span class="cf-warn">Рядок Директа — оцінка.</span> Угоди каналу ' +
        'Бітрикс віддає одним списком на всі кабінети, тому цьому віднесено ' +
        nf2(dcap.factor * 100) + '% — стільки, скільки дозволяє кількість його ' +
        'переписок (' + nf(d.chatPx) + ' проти ' + nf(opd.leads) + ' заявок у каналі). ' +
        'Звідси дробове число угод.');
    } else {
      rnp.push('<span class="cf-warn">Ціна Директа — нижня межа.</span> Угоди в цьому ' +
        'рядку Бітрикс віддає одним списком на всі кабінети, а кампанії на листування ' +
        'крутяться не лише тут. Якщо інші кабінети теж їх ведуть, справжня ціна вища.');
    }
    rn.innerHTML = rnp.join('<br>');

    // ── таблиця кампаній ──
    var rows = d.camprows || [];
    if (!rows.length) {
      ct.innerHTML = '<tbody><tr><td class="cf-empty">За цей період у кабінеті немає ' +
        'кампаній із витратами.</td></tr></tbody>';
    } else {
      var th = '<thead><tr><th class="nm">Кампанія</th><th class="goal">Ціль</th>' +
        '<th>Витрати, ' + esc(C) + '</th><th>Піксель</th><th>Лідів CRM</th>' +
        '<th>Угод CRM</th><th>Оборот, ₴</th><th>Ціна угоди</th><th>' +
        roasHead(C) + '</th></tr></thead>';
      var tb = rows.slice(0, 30).map(function (b) {
        // Підсвічуємо розрив ТІЛЬКИ в кампаній на покупки: у кампанії на
        // звернення «результат» — це переписки, і нуль угод там нормальний.
        var gap = b.goal === 'Покупки' && b.px > 0 && b.deals === 0 && b.spend > 0;
        return '<tr' + (gap ? ' class="gap"' : '') + '>' +
          '<td class="nm">' + esc(b.campaign) + '</td>' +
          '<td class="goal">' + esc(b.goal) + '</td>' +
          '<td>' + nf2(b.spend) + '</td>' +
          '<td>' + (b.goal === 'Покупки' ? nf(b.px) : '—') + '</td>' +
          '<td>' + nf(b.leads) + '</td>' +
          '<td>' + (b.deals ? '<b>' + nf(b.deals) + '</b>' : '0') + '</td>' +
          '<td>' + (b.turn ? nf(b.turn) : '—') + '</td>' +
          '<td>' + (b.deals ? nf2(b.spend / b.deals) : '—') + '</td>' +
          '<td>' + (b.deals ? roasCell(b.turn, b.spend, C) : '—') + '</td></tr>';
      }).join('');
      var ts = rows.reduce(function (a, b) {
        a.spend += b.spend; a.px += (b.goal === 'Покупки' ? b.px : 0);
        a.leads += b.leads; a.deals += b.deals; a.turn += b.turn;
        return a;
      }, {spend: 0, px: 0, leads: 0, deals: 0, turn: 0});
      tb += '<tr class="sum"><td class="nm">Разом' +
        (rows.length > 30 ? ' (у таблиці перші 30 із ' + nf(rows.length) + ')' : '') +
        '</td><td class="goal"></td><td>' + nf2(ts.spend) + '</td><td>' + nf(ts.px) +
        '</td><td>' + nf(ts.leads) + '</td><td>' + nf(ts.deals) + '</td><td>' +
        nf(ts.turn) + '</td><td>' + (ts.deals ? nf2(ts.spend / ts.deals) : '—') +
        '</td><td>' + (ts.deals ? roasCell(ts.turn, ts.spend, C) : '—') + '</td></tr>';
      ct.innerHTML = th + '<tbody>' + tb + '</tbody>';
    }
    cn.innerHTML = '<span class="cf-warn">Жовтим</span> — кампанія на покупки, де піксель ' +
      'бачить покупки, а в CRM угод із її міткою немає жодної. Це або втрачена мітка, ' +
      'або покупка не дожила до угоди.<br>' +
      'Кампанії на листування закономірно дають нуль угод із міткою: переписка йде в ' +
      'Direct, і UTM туди не передається. Їхній результат — у таблиці нижче.';

    // ── поза кампаніями ──
    // ── відмови по конверсійних кампаніях ──
    var rst = document.getElementById('cf-rej-st');
    var rjt = document.getElementById('cf-rej');
    var rjn = document.getElementById('cf-rej-note');
    var rejN = d.rejTotal || 0;
    if (!rejN) {
      rst.innerHTML = '<tbody><tr><td class="cf-empty">За цей період лідів із ' +
        'мітками конверсійних кампаній немає.</td></tr></tbody>';
      rjt.innerHTML = ''; rjn.textContent = '';
    } else {
      var sh = '<thead><tr><th class="nm">Статус ліда</th><th>Лідів</th>' +
        '<th>Частка</th></tr></thead>';
      var sb = (d.rejStatus || []).map(function (r) {
        var good = r.id === 'CONVERTED';
        var bad = r.id === 'JUNK';
        return '<tr><td class="nm">' + esc(r.label) + '</td>' +
          '<td>' + nf(r.n) + '</td>' +
          '<td class="' + (good ? 'cf-ok' : (bad ? 'cf-bad' : '')) + '">' +
          nf2(pct(r.n, rejN)) + '%</td></tr>';
      }).join('');
      sb += '<tr class="sum"><td class="nm">Разом лідів</td><td>' + nf(rejN) +
        '</td><td>100,00%</td></tr>';
      rst.innerHTML = sh + '<tbody>' + sb + '</tbody>';

      var rows = d.rejRows || [];
      if (!rows.length) {
        rjt.innerHTML = '<tbody><tr><td class="cf-empty">Причина відмови не ' +
          'заповнена в жодного ліда за цей період.</td></tr></tbody>';
      } else {
        var rh = '<thead><tr><th class="nm">Причина відмови</th><th>Лідів</th>' +
          '<th>Частка відмов</th><th>У середньому по CRM</th>' +
          '<th>Відхилення</th></tr></thead>';
        var rb = rows.map(function (r) {
          var cls = '', txt = '—';
          if (r.ratio !== null) {
            txt = (r.ratio >= 1 ? '×' + nf2(r.ratio) : '÷' + nf2(1 / r.ratio));
            if (r.ratio >= 1.3) cls = 'cf-bad';
            else if (r.ratio <= 0.77) cls = 'cf-ok';
          }
          return '<tr' + (r.faint ? ' class="est"' : '') + '>' +
            '<td class="nm">' + esc(r.label) + '</td>' +
            '<td>' + nf(r.n) + '</td>' +
            '<td>' + nf2(r.share) + '%</td>' +
            '<td>' + nf2(r.base) + '%</td>' +
            '<td class="' + cls + '">' + txt + '</td></tr>';
        }).join('');
        rb += '<tr class="sum"><td class="nm">Разом із причиною</td><td>' +
          nf(d.rejWith) + '</td><td>100,00%</td><td>100,00%</td><td></td></tr>';
        rjt.innerHTML = rh + '<tbody>' + rb + '</tbody>';
      }

      var rjp = ['Ліди тих самих кампаній на покупки, що у таблиці вище. ' +
        'Причину відмови заповнено в <b>' + nf(d.rejWith) + '</b> із <b>' + nf(rejN) +
        '</b> — решта або ще в роботі, або причину не поставили.'];
      rjp.push('Колонка «у середньому по CRM» — та сама причина серед <b>усіх</b> ' +
        'відмов за цей самий період, з усіх каналів. Період один і той самий ' +
        'навмисно: інакше сезон і акції зсували б порівняння. ' +
        '<span class="cf-bad">Червоним</span> — причина, яка в платного трафіку ' +
        'зустрічається помітно частіше за середню, <span class="cf-ok">зеленим</span> — ' +
        'рідше. Саме червоні рядки й відрізняють рекламний трафік від решти.');
      rjp.push('Відхилення рахується лише там, де причина трапилась хоча б пʼять ' +
        'разів: на двох лідах воно показувало б «÷16» і вводило в оману. Рідкісні ' +
        'причини зведені в останній рядок.');
      rjn.innerHTML = rjp.join('<br>');
    }

    // ── Директ по кампаніях ──
    // Факт тут тільки лівий бік: витрати й переписки, це дані кабінету.
    // Продажі по кампаніях НЕ існують у природі — заявка з Direct приходить
    // у Бітрикс без жодного сліду оголошення (перевірено: ні мітки, ні
    // назви кампанії в картці немає, у полі «назва» лежить імʼя клієнта).
    // Тому праві три колонки — розподіл угод каналу пропорційно кількості
    // переписок. Це припущення: вважаємо, що переписка з однієї кампанії
    // закривається так само часто, як з іншої. Підписано це як оцінка, і
    // колонки навмисно приглушені, щоб ніхто не прийняв їх за факт.
    var dt = document.getElementById('cf-dir');
    var dnote = document.getElementById('cf-dir-note');
    var dtiles = document.getElementById('cf-dir-tiles');
    var dirRows = (d.camprows || []).filter(function (b) {
      return b.goal === 'Переписки' && b.spend > 0;
    });
    var pxAll = dirRows.reduce(function (a, b) { return a + (b.px || 0); }, 0);
    var spAll = dirRows.reduce(function (a, b) { return a + (b.spend || 0); }, 0);
    var byPx = pxAll > 0;    // якщо переписок нема — ділимо за витратами
    if (!dirRows.length) {
      dtiles.innerHTML = '<div class="cf-empty">У цьому кабінеті за вибраний період ' +
        'немає кампаній із ціллю «Переписки» — рахувати нема чого.</div>';
      dt.innerHTML = '';
      dnote.textContent = '';
    } else {
      // Той самий ряд плиток, що й угорі, тільки для Директа. Угорі —
      // конверсії: піксель проти CRM. Тут — переписки проти того ж CRM.
      var dCost = dcap.deals ? spAll / dcap.deals : 0;
      var est = dcap.capped ? ' class="est"' : '';
      var dh2 = '<div class="cf-t dir"><div class="cf-l">Витрати на листування</div>' +
        '<div class="cf-v">' + nf(spAll) + ' <small>' + esc(C) + '</small></div>' +
        '<div class="cf-s">' + nf(dirRows.length) + ' ' + wCamp(dirRows.length) +
        ' · частка кабінету ' + nf2(pct(spAll, d.spend)) + '%</div></div>';

      dh2 += '<div class="cf-t px"><div class="cf-l">Переписок за кабінетом</div>' +
        '<div class="cf-v">' + nf(pxAll) + '</div>' +
        '<div class="cf-s">ціна ' + (pxAll ? nf2(spAll / pxAll) : '—') + ' ' + esc(C) +
        '<br>так рахує кабінет</div></div>';

      dh2 += '<div class="cf-t dir"><div class="cf-l">Угод у CRM із каналу</div>' +
        '<div class="cf-v"' + est + '>' + (dcap.capped ? nf1(dcap.deals) : nf(dcap.deals)) +
        ' <small>' + wUgoda(dcap.deals) + '</small></div>' +
        // Коли спрацювала стеля, кількість лідів тут не показуємо: вона за
        // побудовою дорівнює кількості переписок, і поруч це читалось би як
        // «кожна переписка стала заявкою». Вона нею не стала — це межа.
        '<div class="cf-s">' +
        (dcap.capped
          ? '<span style="color:var(--warning)">стеля: ' + nf2(dcap.factor * 100) +
            '% каналу</span><br>апрув каналу ' + nf2(pct(dcap.deals, dcap.leads)) + '%'
          : nf(dcap.leads) + ' ' + wLid(dcap.leads) + ' · апрув ' +
            nf2(pct(dcap.deals, dcap.leads)) + '%') +
        '<br>чек ' + nf(dcap.deals ? dcap.turn / dcap.deals : 0) + ' ₴</div></div>';

      dh2 += '<div class="cf-t dir"><div class="cf-l">Реальна ціна угоди</div>' +
        '<div class="cf-v">' + (dCost ? nf2(dCost) : '—') + ' <small>' + esc(C) +
        '</small></div>' +
        '<div class="cf-s">витрати на листування ÷ угоди каналу' +
        (dCost && cb ? '<br><b>у ' + nf2(cb / dCost) + '× ' +
          (cb > dCost ? 'дешевше' : 'дорожче') + ' за конверсії</b> (' + nf(cb) + ' ' +
          esc(C) + ')' : '') +
        (pxAll && dcap.deals ? '<br>' + nf1(pxAll / dcap.deals) +
          ' переписок на одну угоду' : '') + '</div></div>';

      dh2 += '<div class="cf-t dir"><div class="cf-l">Оборот із цих угод</div>' +
        '<div class="cf-v"' + est + '>' + nf(dcap.turn) + ' <small>₴</small></div>' +
        '<div class="cf-s">' + roasHead(C) + ': <b>' + roasCell(dcap.turn, spAll, C) +
        '</b></div></div>';
      dtiles.innerHTML = dh2;

      var dh = '<thead><tr><th class="nm">Кампанія</th><th>Витрати, ' + esc(C) + '</th>' +
        '<th>Переписок</th><th>Ціна переписки</th><th>Частка</th>' +
        '<th class="est">≈ Угод<br><span class="cf-cap">розподіл, ' +
        'не підрахунок</span></th>' +
        '<th class="est">≈ Оборот, ₴</th><th class="est">≈ Ціна угоди</th></tr></thead>';
      var db = dirRows.map(function (b) {
        var sh = byPx ? (pxAll ? b.px / pxAll : 0) : (spAll ? b.spend / spAll : 0);
        var eD = dcap.deals * sh, eT = dcap.turn * sh;
        return '<tr><td class="nm">' + esc(b.campaign) + '</td>' +
          '<td>' + nf2(b.spend) + '</td>' +
          '<td>' + nf(b.px) + '</td>' +
          '<td>' + (b.px ? nf2(b.spend / b.px) : '—') + '</td>' +
          '<td>' + nf2(sh * 100) + '%</td>' +
          '<td class="est">' + nf1(eD) + '</td>' +
          '<td class="est">' + nf(eT) + '</td>' +
          '<td class="est">' + (eD >= 0.05 ? nf(b.spend / eD) : '—') + '</td></tr>';
      }).join('');
      db += '<tr class="sum"><td class="nm">Разом</td><td>' + nf2(spAll) + '</td>' +
        '<td>' + nf(pxAll) + '</td>' +
        '<td>' + (pxAll ? nf2(spAll / pxAll) : '—') + '</td><td>100,00%</td>' +
        '<td class="est">' + nf1(dcap.deals) + '</td>' +
        '<td class="est">' + nf(dcap.turn) + '</td>' +
        '<td class="est">' + (dcap.deals ? nf(spAll / dcap.deals) : '—') + '</td></tr>';
      dt.innerHTML = dh + '<tbody>' + db + '</tbody>';

      var dnp = ['<b>Ліві чотири колонки — факт кабінету.</b> Праві три зі знаком ≈ — ' +
        'розподіл ' + nf1(dcap.deals) + ' ' + wUgoda(dcap.deals) + ' каналу по кампаніях ' +
        (byPx ? 'пропорційно кількості переписок' : 'пропорційно витратам') +
        '. Це припущення, що переписка з будь-якої кампанії закривається однаково часто.'];
      if (dcap.capped) {
        dnp.push('Кабінету віднесено <b>' + nf2(dcap.factor * 100) + '%</b> каналу, ' +
          'не весь: тут було ' + nf(d.chatPx) + ' переписок проти ' + nf(opd.leads) +
          ' заявок у каналі, а більше заявок, ніж переписок, кабінет дати не міг. ' +
          'Решту привели кампанії інших кабінетів.');
      } else {
        dnp.push('Переписок у цьому кабінеті (' + nf(d.chatPx) + ') більше, ніж заявок ' +
          'у каналі (' + nf(opd.leads) + '), тому канал віднесено сюди цілком. Якщо ' +
          'інші кабінети теж ведуть кампанії на листування, частина цих угод їхня.');
      }
      dnp.push('<span class="cf-warn">Факту по кампаніях тут не буде, поки не доробимо ' +
        'інтеграцію.</span> Заявка з Direct приходить у Бітрикс без жодного сліду ' +
        'оголошення: ні мітки, ні назви кампанії, а в полі назви ліда лежить імʼя ' +
        'клієнта — перевірено по всьому вікну CRM. Meta вміє передавати мітку ' +
        'оголошення в параметрі <code>ref</code> на кнопці «Написати», і вона долітає ' +
        'у вебхук — але її має зберегти інтеграція Бітрикса.');
      dnote.innerHTML = dnp.join('<br>');
    }

    // ── точки входу тих самих угод ──
    var et = document.getElementById('cf-entry');
    var en = document.getElementById('cf-entry-note');
    var ents = d.entry || [];
    if (!ents.length) {
      et.innerHTML = '<tbody><tr><td class="cf-empty">За цей період угод із міткою ' +
        'кампанії немає.</td></tr></tbody>';
      en.textContent = '';
    } else {
      var eh = '<thead><tr><th class="nm">Точка входу</th><th>Лідів</th><th>Угод</th>' +
        '<th>Оборот, ₴</th><th>Чек, ₴</th><th>Апрув</th></tr></thead>';
      var eb = ents.map(function (r) {
        return '<tr><td class="nm">' + esc(r.label) + '</td>' +
          '<td>' + nf(r.leads) + '</td>' +
          '<td>' + (r.deals ? '<b>' + nf(r.deals) + '</b>' : '0') + '</td>' +
          '<td>' + (r.turn ? nf(r.turn) : '—') + '</td>' +
          '<td>' + (r.deals ? nf(r.turn / r.deals) : '—') + '</td>' +
          '<td>' + (r.leads ? nf2(pct(r.deals, r.leads)) + '%' : '—') + '</td></tr>';
      }).join('');
      var es = ents.reduce(function (a, r) {
        a.leads += r.leads; a.deals += r.deals; a.turn += r.turn; return a;
      }, {leads: 0, deals: 0, turn: 0});
      eb += '<tr class="sum"><td class="nm">Разом</td><td>' + nf(es.leads) + '</td><td>' +
        nf(es.deals) + '</td><td>' + nf(es.turn) + '</td><td>' +
        nf(es.deals ? es.turn / es.deals : 0) + '</td><td>' +
        nf2(pct(es.deals, es.leads)) + '%</td></tr>';
      et.innerHTML = eh + '<tbody>' + eb + '</tbody>';
    }
    en.innerHTML = 'Та сама сотня з гаком угод, що у таблиці вище, тільки розкладена по ' +
      'тому, як клієнт зайшов. За джерелом ми не фільтруємо нічого: якщо мітка кампанії ' +
      'дожила до картки, угода зараховується, хоч це кошик, хоч дзвінок, хоч чат.<br>' +
      '<span class="cf-warn">Чого тут майже немає — чати.</span> Jivosite віддає ' +
      '<code>utm_source</code> у 3% лідів, тому продажі з реклами, які закрилися в чаті, ' +
      'у цю таблицю не потрапляють. Дзвінки видно лише ті, у яких Бітрикс зберіг мітку ' +
      '(трохи більше за половину): решту можна дістати лише звіркою з Рінгостатом за ' +
      'номером телефону.';

    var oh = '<thead><tr><th class="nm">Джерело</th><th>Лідів</th><th>Угод</th>' +
      '<th>Оборот, ₴</th><th>Чек, ₴</th><th>Апрув</th></tr></thead>';
    var ob = (d.off || []).map(function (v) {
      return '<tr><td class="nm">' + esc(v.label) +
        '<br><span style="color:var(--ink-dim);font-size:11px">' + esc(v.note) + '</span></td>' +
        '<td>' + nf(v.leads) + '</td><td>' + (v.deals ? '<b>' + nf(v.deals) + '</b>' : '0') +
        '</td><td>' + (v.turn ? nf(v.turn) : '—') + '</td>' +
        '<td>' + (v.deals ? nf(v.cheque) : '—') + '</td>' +
        '<td>' + (v.leads ? nf2(v.apruv) + '%' : '—') + '</td></tr>';
    }).join('');
    var op = d.offPaid || {leads: 0, deals: 0, turn: 0};
    ob += '<tr class="sum"><td class="nm">Разом платні (без органіки й TikTok)</td>' +
      '<td>' + nf(op.leads) + '</td><td>' + nf(op.deals) + '</td><td>' + nf(op.turn) +
      '</td><td>' + nf(op.deals ? op.turn / op.deals : 0) + '</td><td>' +
      nf2(pct(op.deals, op.leads)) + '%</td></tr>';
    ot.innerHTML = oh + '<tbody>' + ob + '</tbody>';

    var onp = ['Діалог починається в застосунку, а не на сайті, тому рядка адреси з ' +
               'мітками там немає взагалі — до конкретної кампанії ці угоди не привʼязати. ' +
               'Зате джерело Бітрикс проставляє сам, і канал видно цілком.'];
    if (d.chatSpend > 0) {
      onp.push('Кампанії на листування й звернення в цьому кабінеті: <b>' +
        nf(d.chatSpend) + ' ' + esc(C) + '</b>. Проти них — <b>' + nf(op.deals) + ' ' +
        wUgoda(op.deals) + '</b> і <b>' + nf(op.turn) + ' ₴</b> обороту: ' +
        (op.deals ? '≈<b>' + nf(d.chatSpend / op.deals) + ' ' + esc(C) +
                    '</b> за угоду, ' + roasHead(C) + ' <b>' +
                    roasCell(op.turn, d.chatSpend, C) + '</b>.' : 'угод поки немає.'));
      onp.push('<span class="cf-warn">Це нижня межа ціни</span>: кампанії на листування ' +
        'крутяться не лише в цьому кабінеті, а угоди в таблиці — спільні для всіх. ' +
        'Скільки саме дав кожен кабінет, без мітки не розділити.');
    } else {
      onp.push('У цьому кабінеті кампаній на листування за вибраний період немає, ' +
        'тому ціну за таку угоду тут порахувати нема з чого. Цифри в таблиці — зріз CRM, ' +
        'він однаковий на всіх вкладках.');
    }
    on.innerHTML = onp.join('<br>');

    // ── покриття ──
    if (!d.cover.length) {
      cv.innerHTML = '<tbody><tr><td class="cf-empty">Немає даних.</td></tr></tbody>';
    } else {
      var ch = '<thead><tr><th class="nm">Точка входу</th><th>Лідів</th><th>із міткою</th>' +
        '<th>%</th><th>Угод</th><th>із міткою</th><th>%</th></tr></thead>';
      var cb = d.cover.map(function (r) {
        var p = pct(r.lu, r.lt), cls = p >= 70 ? 'cf-ok' : (p >= 35 ? 'cf-warn' : 'cf-bad');
        var p2 = pct(r.du, r.dt), cls2 = p2 >= 70 ? 'cf-ok' : (p2 >= 35 ? 'cf-warn' : 'cf-bad');
        return '<tr><td class="nm">' + esc(r.label) + '</td>' +
          '<td>' + nf(r.lt) + '</td><td>' + nf(r.lu) + '</td>' +
          '<td class="' + cls + '">' + (r.lt ? nf2(p) + '%' : '—') + '</td>' +
          '<td>' + nf(r.dt) + '</td><td>' + nf(r.du) + '</td>' +
          '<td class="' + cls2 + '">' + (r.dt ? nf2(p2) + '%' : '—') + '</td></tr>';
      }).join('');
      var cs = d.cover.reduce(function (a, r) {
        a.lt += r.lt; a.lu += r.lu; a.dt += r.dt; a.du += r.du; return a;
      }, {lt: 0, lu: 0, dt: 0, du: 0});
      cb += '<tr class="sum"><td class="nm">Разом</td><td>' + nf(cs.lt) + '</td><td>' +
        nf(cs.lu) + '</td><td>' + nf2(pct(cs.lu, cs.lt)) + '%</td><td>' + nf(cs.dt) +
        '</td><td>' + nf(cs.du) + '</td><td>' + nf2(pct(cs.du, cs.dt)) + '%</td></tr>';
      cv.innerHTML = ch + '<tbody>' + cb + '</tbody>';
    }
    vn.innerHTML = 'Мітка — це <code>utm_source</code> у ліді чи угоді. Без неї запис ' +
      'неможливо віднести до конкретної кампанії, скільком би реклама його не привела. ' +
      'Нуль у рядку «Meta» — не поломка: діалог починається в застосунку, і міток там ' +
      'не буває. А от «Форма» і «Чат-бот» мали б їх передавати.<br>' +
      'Таблиця — за всім вікном CRM, не за вибраним періодом.';
  }

  // ── підключення ────────────────────────────────────────────────────────
  function init() {
    mount();
    if (typeof window.render === 'function') {
      var orig = window.render;
      window.render = function () {
        var out = orig.apply(this, arguments);
        try { renderFact(); } catch (e) { console.warn('[smm-crm]', e); }
        return out;
      };
    }
    renderFact();
    loadCrm().then(function () {
      try { renderFact(); } catch (e) { console.warn('[smm-crm]', e); }
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
