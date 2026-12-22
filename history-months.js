// Історія по місяцях — з архіву bitrix_history.json.
//
// Навіщо окремий файл. Живе вікно в Бітріксі — 90 днів, і таблиця
// «Замовлення по днях» глибше не бачить. Архів бачить усю історію порталу,
// але в ньому зовсім інший набір полів: день × менеджер, і тільки угоди,
// суми, ліди та брак. Ні каналу, ні сайту, ні категорії, ні товарних рядків
// там немає — тому «та сама таблиця, але за три роки» неможлива в принципі,
// і будувати треба окремий, чесніший блок.
//
// Сума тут ВАЛОВА (OPPORTUNITY), а в таблиці магазинів — за товарними
// рядками, без доставки й накладеного платежу. Це різні числа, і вони не
// зійдуться. Підписуємо прямо, щоб ніхто не шукав неіснуючу розбіжність.
//
// Файл підключається і на головній, і на сторінці CRM. Якщо контейнера на
// сторінці немає — скрипт мовчки нічого не робить.

const HIST_FROM = '2025-01';   // 2023-11 — міграційний дамп, 2024 не потрібен
const HIST_SHOW = 6;           // скільки останніх місяців видно до натискання кнопки

// Яку суму показувати: 'gross' — валова (поле «Сума» угоди, з доставкою,
// накладеним платежем, заносом і збіркою), 'goods' — тільки товарні рядки.
//
// За замовчуванням валова, і це не випадковість: вона порахована за всю
// історію, тож колонка «до торік» заповнена скрізь. Товарні суми архів
// добирає поступово, і поки бекфіл не пройшов, у режимі «товар» більшість
// місяців порожні. Коли добере — обидва режими стануть однаково повними.
//
// Чому взагалі два режими, а не одне «правильне» число. Для порівняння
// років валова нічим не гірша: послуги тримаються на 2,4% і в чисельнику,
// і в знаменнику, тож скорочуються. А для «скільки ми продали товару»
// потрібна саме товарна. Це два різні питання, і підміняти одне одним —
// рівно та помилка, через яку листопад колись розійшовся на 611 тисяч.
const HIST_MODE_KEY = 'hist-money-mode';

(function () {
  const host = document.getElementById('hist-months');
  if (!host) return;

  const style = document.createElement('style');
  style.textContent = `
    .hm-wrap{overflow-x:auto}
    table.hm{width:100%;border-collapse:collapse;font-size:13px}
    table.hm th{font-size:10.5px;text-transform:uppercase;letter-spacing:.7px;
      font-weight:600;color:var(--ink-dim);text-align:right;padding:0 10px 10px;white-space:nowrap}
    table.hm th:first-child{text-align:left}
    table.hm td{padding:9px 10px;border-top:1px solid var(--border);text-align:right;white-space:nowrap}
    table.hm td:first-child{text-align:left;color:var(--ink)}
    table.hm tr:hover td{background:rgba(255,255,255,.02)}
    .hm-bar{position:relative}
    .hm-bar i{position:absolute;left:10px;right:10px;bottom:3px;height:2px;
      background:rgba(255,255,255,.07);border-radius:2px;display:block}
    .hm-bar i b{position:absolute;left:0;top:0;bottom:0;border-radius:2px;
      background:linear-gradient(90deg,var(--accent),var(--accent-2));display:block}
    .hm-up{color:var(--good,#27E37A)} .hm-down{color:var(--bad,#FF5E6C)}
    .hm-part{color:var(--warning,#FFC84D);font-size:11px;font-weight:600}
    .hm-year td{border-top:1px solid var(--border-strong);font-weight:700;
      background:rgba(255,255,255,.025)}
    .hm-more{display:block;width:100%;margin-top:8px;padding:9px;font-family:inherit;
      font-size:12px;font-weight:600;color:var(--ink-dim);background:rgba(255,255,255,.03);
      border:1px solid var(--border);border-radius:12px;cursor:pointer;
      transition:color 160ms ease, background 160ms ease}
    .hm-more:hover{color:var(--ink);background:rgba(255,255,255,.06)}
    .hm-note{font-size:11.5px;color:var(--ink-dim);margin-top:10px;line-height:1.5}
    .hm-sw{display:inline-flex;gap:3px;padding:3px;margin:0 0 12px;
      background:rgba(255,255,255,.03);border:1px solid var(--border);border-radius:11px}
    .hm-sw button{font-family:inherit;font-size:12px;font-weight:600;color:var(--ink-dim);
      background:none;border:0;border-radius:8px;padding:6px 13px;cursor:pointer;
      transition:color 160ms ease, background 160ms ease}
    .hm-sw button:hover{color:var(--ink)}
    .hm-sw button.on{color:var(--ink);background:rgba(255,255,255,.09)}
  `;
  document.head.appendChild(style);

  const nf = n => new Intl.NumberFormat('uk-UA').format(Math.round(n || 0));
  const MON = ['січень','лютий','березень','квітень','травень','червень',
               'липень','серпень','вересень','жовтень','листопад','грудень'];

  const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g,
    c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));

  // «1 місяць», «2 місяці», «5 місяців» — у кнопці видно обидва числа,
  // тому неправильна форма одразу впадає в око.
  function plur(n, one, few, many) {
    const a = n % 10, b = n % 100;
    if (a === 1 && b !== 11) return one;
    if (a >= 2 && a <= 4 && (b < 12 || b > 14)) return few;
    return many;
  }
  const mon = n => plur(n, 'місяць', 'місяці', 'місяців');

  function daysInMonth(ym) {
    const y = +ym.slice(0, 4), m = +ym.slice(5, 7);
    return new Date(y, m, 0).getDate();
  }

  // Скільки днів цього місяця взагалі могли бути зібрані (для поточного —
  // до вчора). Порівнюємо з тим, скільки днів реально є в архіві: так
  // видно обрізані місяці, а не просто «мало продали».
  function expectedDays(ym) {
    const now = new Date();
    const cur = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}`;
    if (ym > cur) return 0;
    if (ym === cur) return Math.max(0, now.getDate() - 1);
    return daysInMonth(ym);
  }

  // Підпис під таблицею залежить від режиму: у кожному з них «оборот»
  // означає інше, і не сказати цього — найкоротший шлях до розбіжності,
  // яку потім шукають півдня.
  function noteText(mode, months, by) {
    if (mode === 'gross') {
      return 'Оборот — <b>валовий</b>: поле «Сума» угоди, разом із доставкою, '
           + 'накладеним платежем, заносом і збіркою. Саме тому він більший за '
           + 'оборот у таблиці «Замовлення по днях», де рахуються лише товарні '
           + 'рядки. Для порівняння років це не заважає: послуги тримаються '
           + 'близько 2,4% і в цьому році, і в торішньому.';
    }
    const bad = months.filter(ym => !by[ym].goods);
    if (!bad.length) {
      return 'Оборот — <b>за товарними рядками</b>, без доставки, накладеного платежу, '
           + 'заносу й збірки: те саме число, що в таблиці «Замовлення по днях».';
    }
    return 'Оборот — <b>за товарними рядками</b>, без доставки й накладеного платежу. '
         + 'Для ' + bad.length + ' місяців із ' + months.length + ' архів їх ще не '
         + 'порахував — там прочерк. Щоб добрати, запустіть воркфлоу '
         + '«Bitrix History Archive» з галочкою «Перерахувати вже зібрані місяці».';
  }

  function render(hist) {
    const done = new Set(hist.months_done || []);
    // Місяці, для яких архів уже порахував суму товарних рядків. Для решти
    // є тільки валова — і тоді ми це пишемо, а не видаємо одне за інше.
    const goods = new Set(hist.goods_months || []);
    const by = {};
    (hist.rows || []).forEach(r => {
      const ym = String(r.date || '').slice(0, 7);
      if (!ym || ym < HIST_FROM) return;
      const m = by[ym] || (by[ym] = {deals: 0, sum: 0, turnover: 0,
                                     leads: 0, lost: 0, days: new Set()});
      m.deals += r.deals || 0;
      m.sum += r.sum || 0;
      m.turnover += r.turnover || 0;
      m.leads += r.leads || 0;
      m.lost += r.leads_lost || 0;
      m.days.add(r.date);
    });
    Object.keys(by).forEach(ym => { by[ym].goods = goods.has(ym); });

    // Скільки грошей показує місяць у поточному режимі. null означає «цього
    // числа для місяця немає» — тоді не малюємо ні суму, ні чек, ні відсоток.
    // Нуль і «немає» — різні речі, і плутати їх не можна: нуль сказав би,
    // що місяць не продав нічого.
    const moneyOf = (m, mode) =>
      mode === 'goods' ? (m.goods ? m.turnover : null) : m.sum;

    const months = Object.keys(by).sort();
    if (!months.length) {
      host.innerHTML = '<div class="hm-note">Архів порожній або ще не зібраний.</div>';
      return;
    }
    let mode = 'gross';
    try {
      const saved = localStorage.getItem(HIST_MODE_KEY);
      if (saved === 'goods' || saved === 'gross') mode = saved;
    } catch (e) { /* приватне вікно — лишається типовий режим */ }

    // Каркас малюємо один раз, далі перемальовуємо тільки tbody і підписи —
    // інакше довелося б щоразу наново вішати обробники на кнопки.
    host.innerHTML = `<div class="hm-sw">
        <button type="button" data-mode="gross">Валова</button>
        <button type="button" data-mode="goods">Товар</button>
      </div>
      <div class="hm-wrap"><table class="hm">
      <thead><tr><th>Місяць</th><th>Угоди</th><th class="hm-money">Оборот</th><th>Чек</th>
      <th>Ліди</th><th>Брак</th><th>Конверсія</th><th>Оборот до торік</th></tr></thead>
      <tbody></tbody></table></div>
      <button type="button" class="hm-more" style="display:none"></button>
      <div class="hm-note"><span class="hm-note-mode"></span> Відмови, помилкові й рекламації
      не рахуються — та сама мірка, що в таблиці «Замовлення по днях» і на плитках.
      Розрізу по каналах, сайтах і категоріях в архіві немає.
      Дані з ${esc(hist.from || '—')} по ${esc(hist.to || '—')},
      зібрано ${esc(hist.generated_at || '—')}.</div>`;

    const body = host.querySelector('tbody');
    const btn = host.querySelector('.hm-more');
    let openAll = false;

    // Річний підсумок складає тільки ті місяці, у яких число в цьому режимі
    // є. Якщо склалися не всі — кажемо скільки, інакше рядок виглядав би як
    // повний рік, а був би частиною.
    // Річний підсумок грошей показуємо, тільки коли число є за ВСІ місяці
    // року. Часткова сума в рядку «2026 — разом» читається як рік, і саме
    // так народжуються цифри, які потім цитують у звітах.
    const yearRow = (y, a) => `<tr class="hm-year"><td>${y} — разом${
        a.missing ? ` <span class="hm-part" title="Товарні суми пораховані лише за ${
          a.have} ${mon(a.have)} із ${a.have + a.missing}">не всі місяці</span>` : ''}</td>
      <td>${nf(a.deals)}</td>
      <td>${a.missing ? '<span style="color:var(--ink-dim)">—</span>' : nf(a.money) + ' ₴'}</td>
      <td>${a.missing || !a.deals ? '—' : nf(a.money / a.deals) + ' ₴'}</td>
      <td>${nf(a.leads)}</td><td>${nf(a.lost)}</td>
      <td>${a.leads ? (a.deals / a.leads * 100).toFixed(1) : '—'}%</td><td></td></tr>`;

    function draw() {
      // Підписи, що залежать від режиму, оновлюємо тут же: інакше при
      // перемиканні цифри змінились би, а шапка лишилась від старого.
      host.querySelectorAll('.hm-sw button').forEach(b =>
        b.classList.toggle('on', b.dataset.mode === mode));
      host.querySelector('.hm-money').textContent =
        mode === 'goods' ? 'Оборот · товар' : 'Оборот · валова';
      host.querySelector('.hm-note-mode').innerHTML = noteText(mode, months, by);

      // Масштаб смужки — по найбільшому з доступних у цьому режимі.
      const vals = months.map(ym => moneyOf(by[ym], mode)).filter(v => v != null);
      const maxSum = Math.max(1, ...vals);

      // Згорнутий вигляд — тільки останні місяці й без річних підсумків:
      // рядок «2026 — разом» поруч із шістьма місяцями виглядав би як
      // сума видимого, а він рахується по всьому року.
      const shown = openAll ? months : months.slice(-HIST_SHOW);
      const rows = [];
      let curYear = null, acc = null;

      shown.forEach(ym => {
        const y = ym.slice(0, 4);
        const v = by[ym];
        const money = moneyOf(v, mode);

        if (openAll) {
          if (curYear !== null && y !== curYear) { rows.push(yearRow(curYear, acc)); acc = null; }
          if (!acc) { curYear = y; acc = {deals: 0, money: 0, leads: 0, lost: 0,
                                          have: 0, missing: 0}; }
          // Угоди, ліди й брак — це робота відділу, вона не залежить від
          // того, яку суму ми зараз дивимось: сумуємо за весь рік завжди.
          // Інакше конверсія рахувалась би від угод двох місяців і лідів
          // дванадцяти — спіймано на перевірці, 5,8% замість 30%.
          acc.deals += v.deals; acc.leads += v.leads; acc.lost += v.lost;
          if (money == null) { acc.missing += 1; }
          else { acc.have += 1; acc.money += money; }
        }

        const prev = by[`${+y - 1}-${ym.slice(5, 7)}`];
        const prevMoney = prev ? moneyOf(prev, mode) : null;
        let yoy = '<span style="color:var(--ink-dim)">—</span>';
        // Обидва боки — в одному режимі, тож порівнюється однакове з
        // однаковим завжди. Прочерк лишається тільки там, де в котромусь
        // році числа немає зовсім.
        if (prevMoney && money != null) {
          const d = (money / prevMoney - 1) * 100;
          yoy = `<span class="${d >= 0 ? 'hm-up' : 'hm-down'}">${d >= 0 ? '+' : ''}${d.toFixed(0)}%</span>`;
        }

        // Місяць неповний, якщо днів у архіві менше, ніж могло бути. Саме так
        // видно липень–серпень 2026, де між архівом і живим вікном діра.
        const exp = expectedDays(ym);
        const have = v.days.size;
        const partial = exp > 0 && have < exp - 1;
        const mark = partial
          ? ` <span class="hm-part" title="В архіві лише ${have} днів із ${exp}">неповний</span>`
          : (!done.has(ym) ? ' <span class="hm-part" title="Місяць ще не закрито">триває</span>' : '');

        const cell = money == null
          ? '<span style="color:var(--ink-dim)" title="Архів ще не рахував товарні '
            + 'рядки за цей місяць">ще не пораховано</span>'
          : `${nf(money)} ₴<i><b style="width:${(money / maxSum * 100).toFixed(1)}%"></b></i>`;

        rows.push(`<tr>
          <td>${MON[+ym.slice(5, 7) - 1]} ${y}${mark}</td>
          <td>${nf(v.deals)}</td>
          <td class="hm-bar">${cell}</td>
          <td>${money == null ? '—' : nf(money / Math.max(1, v.deals)) + ' ₴'}</td>
          <td>${nf(v.leads)}</td>
          <td>${nf(v.lost)}</td>
          <td>${v.leads ? (v.deals / v.leads * 100).toFixed(1) : '—'}%</td>
          <td>${yoy}</td>
        </tr>`);
      });
      if (openAll && acc) rows.push(yearRow(curYear, acc));

      body.innerHTML = rows.join('');
      btn.style.display = months.length > HIST_SHOW ? '' : 'none';
      btn.textContent = openAll
        ? `− Згорнути до ${HIST_SHOW} ${mon(HIST_SHOW)}`
        : `+ Показати всі ${months.length} ${mon(months.length)} і підсумки по роках`;
    }

    btn.addEventListener('click', () => { openAll = !openAll; draw(); });

    host.querySelector('.hm-sw').addEventListener('click', e => {
      const b = e.target.closest('button[data-mode]');
      if (!b || b.dataset.mode === mode) return;
      mode = b.dataset.mode;
      // Вибір запам'ятовуємо: хто дивиться на товарні суми, дивиться на них
      // щодня, і перемикати при кожному відкритті сторінки — зайва робота.
      try { localStorage.setItem(HIST_MODE_KEY, mode); } catch (err) {}
      draw();
    });

    draw();
  }

  fetch('bitrix_history.json?_=' + Date.now())
    .then(r => { if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); })
    .then(render)
    .catch(e => {
      host.innerHTML = `<div class="hm-note">Архів історії не завантажився
        (${esc(e.message)}). Він збирається окремим воркфлоу
        «Bitrix History Archive» і лежить у файлі bitrix_history.json.</div>`;
    });
})();
