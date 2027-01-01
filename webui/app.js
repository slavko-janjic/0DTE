/* 0DTE Console frontend.

   The DOM is the mockup's; this file only fills it from /api/*. Every page
   fetches on show and the visible page re-polls on a ~12s cadence (the same
   rhythm the Streamlit fragments used), while the header polls always.
*/
(function () {
  'use strict';

  var A = window.API, Charts = window.Charts;
  var POLL_MS = 12000;
  var ET = 'America/New_York';
  var SLOW_POLL_MS = 60000;   // the fallback cadence once the SSE stream is live

  var state = {
    page: 'home',
    ticker: null,
    // Lab / Trades / Autopilot show every ticker ('all') or the selected one
    // ('ticker'). Signals, Cost and Tuning are always per-ticker.
    scope: 'all',
    tickers: [],
    botsPage: 'autopilot',     // the Bots view last looked at
    forum: { view: 'all', bot: '', ticker: '', quiet: false, days: 7 },
    homeSort: 'return_pct',
    allRows: {},               // long tables shown in full
    labEra: 'honest',     // 'honest' (since the fill fix) | 'delayed' (before it)
    range: 'session',
    calendar: { year: null, month: null },
    autopilotMode: null,
    exitOptions: [null, 5, 10, 20, 30, 40, 50],
    pendingAmountEdit: false
  };

  function $(id) { return document.getElementById(id); }
  function q(selector, root) { return (root || document).querySelector(selector); }
  function qa(selector, root) { return Array.prototype.slice.call((root || document).querySelectorAll(selector)); }

  function toast(message, kind) {
    var el = document.createElement('div');
    el.className = 'toast' + (kind ? ' ' + kind : '');
    el.innerHTML = message;
    $('toasts').appendChild(el);
    setTimeout(function () { el.remove(); }, 6000);
  }

  /* The app's own yes/no box: ask('Title', 'What happens', 'Button').then(yes) */
  function ask(title, text, action) {
    var box = $('ask');
    $('ask-title').textContent = title;
    $('ask-text').textContent = text;
    $('ask-yes').textContent = action;
    box.returnValue = '';                       // Escape leaves the last answer in place
    box.showModal();
    return new Promise(function (resolve) {
      box.addEventListener('close', function done() {
        if (box.open) { return; }               // a late event from the previous question
        box.removeEventListener('close', done);
        resolve(box.returnValue === 'yes');
      });
    });
  }

  function fail(target, error) {
    if (target) {
      target.innerHTML = '<div class="empty">Couldn\'t load this right now — ' +
        A.escapeHtml(error && error.message ? error.message : 'connection lost') + '.</div>';
    }
  }

  /* ---- theme (3-way: system / light / dark) ------------------------- */

  var SUN = '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="4.2"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/></svg>';
  var MOON = '<svg viewBox="0 0 24 24"><path d="M21 12.8A9 9 0 1111.2 3a7 7 0 009.8 9.8z"/></svg>';
  var SYS = '<svg viewBox="0 0 24 24"><rect x="3" y="4" width="18" height="12" rx="2"/><path d="M8 20h8M12 16v4"/></svg>';
  var THEMES = [{ k: 'system', l: 'System', i: SYS }, { k: 'light', l: 'Light', i: SUN }, { k: 'dark', l: 'Dark', i: MOON }];

  function initTheme() {
    var root = document.documentElement;
    var index = 0;
    try {
      var saved = localStorage.getItem('0dte-theme');
      if (saved) {
        var found = THEMES.findIndex(function (t) { return t.k === saved; });
        if (found >= 0) { index = found; }
      }
    } catch (e) { /* private mode: fall back to system */ }
    var button = $('theme');
    // On a phone there is no theme button (styles.css hides it), so the theme
    // always follows the system there; a light/dark choice made on desktop
    // keeps applying at desktop widths only.
    var phone = window.matchMedia ? window.matchMedia('(max-width:760px)') : null;
    function apply() {
      var theme = THEMES[index];
      if (theme.k === 'system' || (phone && phone.matches)) { root.removeAttribute('data-theme'); }
      else { root.setAttribute('data-theme', theme.k); }
      button.innerHTML = theme.i + '<span>' + theme.l + '</span>';
    }
    if (phone && phone.addEventListener) { phone.addEventListener('change', apply); }
    button.addEventListener('click', function () {
      index = (index + 1) % THEMES.length;
      try { localStorage.setItem('0dte-theme', THEMES[index].k); } catch (e) { /* ignore */ }
      apply();
    });
    apply();
  }

  /* ---- routing ------------------------------------------------------- */

  var TITLES = {
    home: 'Home', trades: 'Trades', autopilot: 'Bots', rulebots: 'Bots', agents: 'Bots', forum: 'Bots', market: 'Market',
    signals: 'Signals', lab: 'Lab', cost: 'Cost', tuning: 'Tuning', more: 'More'
  };
  var BOTS_PAGES = ['autopilot', 'rulebots', 'agents', 'forum'];     // one tab, four views
  var RESEARCH_PAGES = ['signals', 'lab', 'cost', 'tuning'];
  var SCOPED_PAGES = ['trades', 'autopilot', 'lab'];        // one ticker or all of them
  var TICKER_PAGES = ['signals', 'cost', 'tuning'];         // always one ticker

  function isPage(page) { return page === 'bots' || Object.prototype.hasOwnProperty.call(TITLES, page); }

  function showPage(page, skipLoad) {
    if (page === 'bots') { page = state.botsPage; }
    if (BOTS_PAGES.indexOf(page) >= 0) { state.botsPage = page; }
    state.page = page;
    var tab = BOTS_PAGES.indexOf(page) >= 0 ? 'bots' : page;
    qa('#nav a').forEach(function (a) {
      // a phone has no Research links, so "More" stands in for them there
      var on = a.dataset.p === tab || (a.dataset.p === 'more' && RESEARCH_PAGES.indexOf(page) >= 0);
      a.classList.toggle('on', on);
      if (a.dataset.p === tab) { a.setAttribute('aria-current', 'page'); } else { a.removeAttribute('aria-current'); }
    });
    qa('.page').forEach(function (section) { section.hidden = section.dataset.page !== page; });
    $('bots-nav').hidden = tab !== 'bots';
    qa('#bots-nav button').forEach(function (b) { b.classList.toggle('on', b.dataset.go === page); });
    $('page-title').textContent = TITLES[page];
    renderStrip();
    // per tab, so a reload stays put but opening the app starts at Home
    try {
      sessionStorage.setItem('0dte-page', page);
      localStorage.setItem('0dte-bots', state.botsPage);
    } catch (e) { /* ignore */ }
    if (!skipLoad) { loadPage(); }
  }

  /* A page the user opened: it gets its own address, so Back returns to the last one. */
  function openPage(page) {
    showPage(page);
    if (window.location.hash !== '#' + state.page) { history.pushState(null, '', '#' + state.page); }
    window.scrollTo({ top: 0, behavior: 'instant' });
  }

  /* Links and buttons that open another page: data-go, optionally on one agent. */
  function goTo(link) {
    if (link.dataset.pick) { state.agentFilter = link.dataset.pick; }
    openPage(link.dataset.go);
  }

  /* ---- ticker scope (Lab / Trades / Autopilot) ----------------------- */

  /* The ticker those pages are narrowed to, or null for "all tickers". */
  function scopedTicker() { return state.scope === 'ticker' ? state.ticker : null; }

  function scopeQuery() {
    var ticker = scopedTicker();
    return ticker ? '?ticker=' + encodeURIComponent(ticker) : '';
  }

  function setScope(scope) {
    state.scope = scope === 'all' ? 'all' : 'ticker';
    try { localStorage.setItem('0dte-scope', state.scope); } catch (e) { /* ignore */ }
    renderStrip();
    loadPage();
  }

  function loadPage() {
    if (state.page === 'home') { loadHome(); }
    else if (state.page === 'signals') { loadSignal(); loadHistory(); }
    else if (state.page === 'market') { loadMarket(); }
    else if (state.page === 'agents') { loadLlmAgents(); }
    else if (state.page === 'forum') { loadForum(); }
    else if (state.page === 'lab') { loadLab(); }
    else if (state.page === 'cost') { loadCost(); }
    else if (state.page === 'trades') { loadSignal(); loadPositions(); loadTradeHistory(); loadCalendar(); }
    else if (state.page === 'autopilot' || state.page === 'rulebots') { loadAutopilot(); }
    else if (state.page === 'tuning') { loadCalibration(); }
  }

  /* ---- header: strip, clock, rail, worker health --------------------- */

  /* The ticker picker: only on pages where it changes something, with "All"
     where the page can show every ticker at once. */
  function renderStrip() {
    var scoped = SCOPED_PAGES.indexOf(state.page) >= 0;
    var strip = $('senti');
    strip.hidden = !scoped && TICKER_PAGES.indexOf(state.page) < 0;
    function chip(attrs, label, on) {
      return '<button class="senti' + (on ? ' sel' : '') + '" aria-pressed="' + on + '" ' + attrs + '>' +
        A.escapeHtml(label) + '</button>';
    }
    strip.innerHTML = (scoped ? chip('data-scope="all"', 'All', state.scope === 'all') : '') +
      state.tickers.map(function (ticker) {
        return chip('data-tk="' + A.escapeHtml(ticker) + '"', ticker,
          ticker === state.ticker && !(scoped && state.scope === 'all'));
      }).join('');
    qa('.scopename').forEach(function (node) { node.textContent = scopedTicker() || 'all tickers'; });
  }

  function setTickers(rows) {
    var names = rows.map(function (row) { return row.ticker; });
    if (names.join() !== state.tickers.join()) {
      state.tickers = names;
      $('pt-ticker').innerHTML = names.map(function (ticker) {
        return '<option>' + A.escapeHtml(ticker) + '</option>';
      }).join('');
    }
    // a remembered ticker that's no longer tracked (e.g. NVDA, dropped 2026-10-20)
    // falls back to the first one instead of asking the API for it
    if (names.indexOf(state.ticker) < 0 && names.length) { selectTicker(names[0], !state.ticker); }
    $('pt-ticker').value = state.ticker || '';
    renderStrip();
  }

  function stat(value, label, tone) {
    return '<div class="stat"><div class="n num ' + (tone || '') + '">' + value + '</div><div class="l">' + label + '</div></div>';
  }

  function renderWallets(wallet) {
    $('wallet-trades').innerHTML =
      stat(A.money(wallet.balance), 'Balance') +
      stat(A.signedMoney(wallet.realized_today), 'Today', A.tone(wallet.realized_today)) +
      stat(A.signedMoney(wallet.realized_total), 'All time') +
      stat(A.money(wallet.open_exposure), 'In open trades');
  }

  /* "opens 15:30 your time", in the clock of whoever is looking. */
  function opensText(market) {
    if (!market.next_open) { return ''; }
    var open = new Date(market.next_open), close = new Date(market.next_close), now = new Date();
    var clock = function (d) { return d.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' }); };
    var sameDay = open.toDateString() === now.toDateString();
    var local = open.toLocaleTimeString('en-GB') === open.toLocaleTimeString('en-GB', { timeZone: ET });
    return 'opens ' + (sameDay ? '' : open.toLocaleDateString('en-US', { weekday: 'short' }) + ' ') + clock(open) +
      (local ? '' : ' your time') + (close - open < 6 * 3600 * 1000 ? ', early close ' + clock(close) : '');
  }

  function renderHealth(worker, autopilot, market) {
    var banner = $('worker-banner');
    var down = worker.status !== 'up';
    banner.hidden = !down;
    if (down) { banner.innerHTML = '<b>Worker</b> ' + A.escapeHtml(worker.message); }

    var rows = [];
    if (down) { rows.push('<div class="sd"><span class="dot"></span>worker down</div>'); }
    if (autopilot.mode === 'off') { rows.push('<div class="sd"><span class="dot"></span>autopilot off</div>'); }
    var sysdown = $('sysdown');
    sysdown.innerHTML = rows.join('');
    sysdown.hidden = rows.length === 0;
    q('#nav a[data-p="home"]').classList.toggle('alert', down);
    q('#nav a[data-p="bots"]').classList.toggle('alert', autopilot.mode === 'off');

    var badge = $('nav-ap-badge');
    badge.hidden = !autopilot.trades_today;
    badge.textContent = autopilot.trades_today || '';
    badge.title = 'autopilot trades today';

    $('rail-fill').style.width = (market.progress * 100).toFixed(2) + '%';
    $('rail-fill').className = market.urgency === 'calm' ? '' : market.urgency;
    $('rail').title = market.label;
    $('clock').innerHTML = '<span class="dot ' + (down ? 'off' : (market.open ? 'ok' : 'warn')) + '"></span><span>' +
      (market.open ? 'Market open · ' + A.escapeHtml(market.label)
        : '<span class="p-hide">Market closed</span><span class="p-only">Closed</span> · ' + A.escapeHtml(opensText(market))) + '</span>';
  }

  /* hand-maintained catalyst / holiday calendars running out (warn) or
     already out, which stands the autopilot down (bad) */
  function renderCalendar(entries) {
    var banner = $('calendar-banner');
    entries = entries || [];
    banner.hidden = !entries.length;
    if (!entries.length) { return; }
    var expired = entries.some(function (entry) { return entry.status === 'expired'; });
    banner.className = 'banner ' + (expired ? 'bad' : 'warn');
    banner.innerHTML = '<b>Calendar</b> ' + entries.map(function (entry) {
      return '<span>' + A.escapeHtml(entry.message) + '</span>';
    }).join(' ');
  }

  function loadOverview() {
    return A.get('/api/overview').then(function (data) {
      state.market = data.market;
      state.overview = data;
      setTickers(data.tickers);
      renderWallets(data.wallet);
      renderAccount();
      renderHealth(data.worker, data.autopilot, data.market);
      renderCalendar(data.calendar);
      state.autopilotMode = data.autopilot.mode;
      state.balance = data.wallet.balance;
      state.startingBalance = data.wallet.starting_balance;
      renderBuyState();
      checkAlerts(data.autopilot);
    }).catch(function (error) {
      $('clock').innerHTML = '<span class="dot off"></span>API unreachable';
      console.error(error);
    });
  }

  /* ---- home ------------------------------------------------------------ */

  var MODE_TEXT = { off: 'Off', day: 'On for one day', continuous: 'On every day' };

  /* "NKE 2026-12-18 34C × 1" -> "NKE 34 call, Dec 18 × 1" */
  function plainInstrument(text) {
    return String(text || '').replace(/^(\S+) (\d{4})-(\d\d)-(\d\d) ([\d.]+)([CP])/, function (_, sym, y, m, d, strike, side) {
      var month = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'][Number(m) - 1];
      return sym + ' ' + strike + (side === 'C' ? ' call, ' : ' put, ') + month + ' ' + Number(d);
    });
  }

  /* The account card needs both the overview (balance) and the home payload
     (which day the result is for); whichever arrives last completes it. */
  function renderAccount() {
    var home = state.home, over = state.overview;
    if (!home || !over) { return; }
    var wallet = over.wallet, pilot = over.autopilot;
    $('home-balance').textContent = A.money(wallet.balance);
    $('home-account').innerHTML =
      stat(A.signedMoney(home.account.day_pnl), A.escapeHtml(home.day.label), A.tone(home.account.day_pnl)) +
      stat(A.signedMoney(wallet.realized_total), 'All time') +
      stat(A.money(wallet.open_exposure), 'In open trades');
    renderAccountChart(home.account.trend || []);
    $('home-autopilot').innerHTML = '<span><b>Autopilot</b> · ' + (MODE_TEXT[pilot.mode] || pilot.mode) +
      ' · <span class="num">' + A.signedMoney(home.account.autopilot_day_pnl) +
      '</span> ' + (home.day.is_today ? 'today' : 'on ' + A.escapeHtml(home.day.label)) + '</span><span aria-hidden="true">›</span>';
  }

  /* Profit and loss from closed trades, not the balance itself: the balance can
     be set by hand, and its past values aren't kept. */
  function renderAccountChart(trend) {
    $('home-chart-note').hidden = trend.length < 2;
    if (trend.length < 2) { Charts.clear($('home-chart'), ''); return; }
    var values = trend.map(function (p) { return p[1]; });
    var lo = Math.min.apply(null, values), hi = Math.max.apply(null, values), pad = (hi - lo) * 0.06 || 1;
    $('home-chart-note').textContent = 'Profit and loss from closed trades since ' + A.day(trend[0][0]);
    Charts.render($('home-chart'), {
      label: 'Profit and loss from closed trades since ' + A.day(trend[0][0]) + ', now ' + A.signedMoney(values[values.length - 1]) +
        ', between ' + A.signedMoney(lo) + ' and ' + A.signedMoney(hi) + '. Use the arrow keys to read each day.',
      count: trend.length,
      xText: function (i) { return A.day(trend[i][0]); },
      tip: function (i) {
        var change = i ? trend[i][1] - trend[i - 1][1] : 0;
        return [A.signedMoney(trend[i][1]), A.day(trend[i][0]) + (change ? ' · ' + A.signedMoney(change) + ' that day' : ' · no closed trades')];
      },
      panels: [{ height: 104, values: values, color: 'var(--accent)', lo: lo - pad, hi: hi + pad, base: 0, tickCount: 3,
        format: function (v, d) { return A.signedMoney(v, d); } }]
    });
  }

  function renderHomeOpen(rows) {
    $('home-open-sub').textContent = rows.length ? 'every account' : '';
    $('home-open').innerHTML = rows.length
      ? '<ul class="openlist">' + rows.map(function (row) {
          return '<li><a href="#' + row.page + '" data-go="' + row.page + '"><span class="o-what">' + A.escapeHtml(plainInstrument(row.what)) +
            '<span class="sub">' + A.escapeHtml(row.owner) + '</span></span><span class="o-pnl num"><b class="' + A.tone(row.pnl) + '">' +
            A.signedMoney(row.pnl) + '</b><span class="sub">' + (A.isNum(row.value) ? 'worth ' + A.money(row.value) : 'no price yet') +
            '</span></span></a></li>';
        }).join('') + '</ul>'
      : '<div class="empty padded">Nothing is open in any account.</div>';
  }

  function renderHomeBots() {
    var home = state.home, key = state.homeSort;
    qa('#home-sort button').forEach(function (b) { b.classList.toggle('on', b.dataset.sort === key); });
    $('home-sort-day').textContent = home.day.label;
    var idle = home.bots.filter(function (bot) { return !bot.trades && !bot.open; });
    var rows = home.bots.filter(function (bot) { return idle.indexOf(bot) < 0; }).sort(function (a, b) {
      return (A.isNum(b[key]) ? b[key] : -Infinity) - (A.isNum(a[key]) ? a[key] : -Infinity) || 0;
    });
    var day = A.escapeHtml(home.day.label);
    // only the figure the list is ranked by is large and coloured
    function result(field, text, label) {
      return field === key ? { text: text, cls: 'key ' + A.tone(this[field]), label: label } : { text: text, cls: '', label: label };
    }
    function cell(c, extra) {
      return '<td class="num ' + c.cls + '" data-l="' + c.label + '">' + c.text + (extra || '') + '</td>';
    }
    function nameCell(bot) {
      return '<td class="main"><a class="botlink" href="#' + bot.page + '" data-go="' + bot.page + '"' +
        (bot.page === 'agents' ? ' data-pick="' + A.escapeHtml(bot.name) + '"' : '') + '>' + botIcon(bot) + '<span><b>' + A.escapeHtml(bot.label) +
        '</b><span class="sub">' + bot.kind + (bot.open ? ' · ' + bot.open + ' open' : '') + (bot.paused ? ' · paused' : '') + '</span></span></a></td>';
    }
    $('home-bots').innerHTML = '<table class="stack bots"><thead><tr><th>Bot</th><th class="p-hide trendcol">Trend</th><th class="num">Return</th>' +
      '<th class="num">vs SPY</th><th class="num">' + day + '</th><th class="num">Balance</th><th class="num">Trades</th><th class="num">Win rate</th></tr></thead><tbody>' +
      rows.map(function (bot) {
        var trend = Charts.spark(bot.trend), small = '<span class="p-only sparkline">' + trend + '</span>';
        var cells = [result.call(bot, 'return_pct', A.signedPct(bot.return_pct, 1), 'Return'),
          result.call(bot, 'vs_spy_pts', points(bot.vs_spy_pts), 'vs SPY'),
          result.call(bot, 'day_pnl', A.signedMoney(bot.day_pnl), day)];
        return '<tr' + (bot.kind === 'Control' ? ' class="control"' : '') + '>' + nameCell(bot) + '<td class="p-hide trendcol">' + trend + '</td>' +
          cells.map(function (c) { return cell(c, c.cls ? small : ''); }).join('') +
          cell({ text: A.money(bot.equity), cls: '', label: 'Balance' }) +
          cell({ text: bot.trades, cls: 'p-hide', label: 'Trades' }) +
          cell({ text: A.pct(bot.win_rate_pct), cls: 'p-hide', label: 'Win rate' }) + '</tr>';
      }).join('') +
      (idle.length ? '<tr class="group"><th colspan="8" scope="rowgroup">No trades yet</th></tr>' + idle.map(function (bot) {
        return '<tr class="idle">' + nameCell(bot) + '<td class="p-hide trendcol"></td><td class="p-hide" colspan="3"></td><td class="num key plain">' + A.money(bot.equity) +
          '</td><td class="p-hide" colspan="2"></td></tr>';
      }).join('') : '') + '</tbody></table>';
  }

  function points(value) {
    return A.isNum(value) ? (value < 0 ? A.MINUS : '+') + Math.abs(value).toFixed(1) + ' pts' : '—';
  }

  function loadHome() {
    return A.get('/api/home').then(function (payload) {
      state.home = payload;
      renderAccount();
      renderHomeOpen(payload.open);
      renderHomeBots();
    }).catch(function (error) { fail($('home-bots'), error); });
  }

  /* ---- signals page --------------------------------------------------- */

  function selectTicker(ticker, quiet) {
    state.ticker = ticker;
    qa('.tkname').forEach(function (node) { node.textContent = ticker; });
    $('pt-ticker').value = ticker;
    try { localStorage.setItem('0dte-ticker', ticker); } catch (e) { /* ignore */ }
    renderStrip();
    if (quiet) { return; }
    // the ticker is a global context: whichever page is open reloads for it
    loadPage();
  }

  function optionMarkup(options, selected, sign) {
    return A.exitChoices(options, selected).map(function (value) {
      var label = value === null ? 'Off' : (sign < 0 ? A.MINUS : '+') + value + '%';
      var chosen = (value === null && selected === null) || (value !== null && selected === value);
      return '<option value="' + (value === null ? '' : value) + '"' + (chosen ? ' selected' : '') +
        '>' + label + '</option>';
    }).join('');
  }

  /* Today's pre-registered morning signals (the lab's morning family) - what
     to mirror by hand at 10:00 / 10:30, with the autopilot's exits. */
  function morningReadings(rows) {
    if (!rows || !rows.length) {
      return '<div class="sub" style="margin-top:12px">The morning signals appear just after 10:00 New York time.</div>';
    }
    return '<div style="margin-top:12px;display:flex;flex-direction:column;gap:7px;font-size:13px">' +
      '<h3>Morning signals</h3>' +
      rows.map(function (r) {
        var tone = r.side === 'call' ? 'up' : (r.side === 'put' ? 'down' : '');
        return '<div class="cfg"><span>' + A.escapeHtml(r.time + ' · ' + r.label) + '</span><b class="num ' + tone + '">' +
          (r.side === 'stand aside' ? 'stand aside' : r.side.toUpperCase() + (A.isNum(r.score) ? ' ' + A.signedNum(r.score) : '')) +
          '</b></div>';
      }).join('') + '</div>';
  }

  function cfgRow(label, value, tone) {
    return '<div class="cfg"><span>' + A.escapeHtml(label) + '</span><b class="num ' + (tone || '') + '">' + A.escapeHtml(value) + '</b></div>';
  }

  function duration(minutes) {
    return minutes < 90 ? minutes + ' min' : (minutes / 60).toFixed(1) + ' hours';
  }

  function renderSignal(signal) {
    state.exitOptions = signal.exit_pct_options || state.exitOptions;
    var body = $('sig-body');
    if (!signal.available) {
      $('sig-live').textContent = '';
      body.innerHTML = '<div class="empty">' + A.escapeHtml(signal.message || 'No signal yet.') + '</div>';
      $('subscores').innerHTML = '<div class="empty">No subscores yet.</div>';
    } else {
      $('sig-live').innerHTML = '<span class="num">' + (A.isNum(signal.spot_price) ? '$' + A.num(signal.spot_price) : '—') +
        '</span> · ' + A.escapeHtml(signal.stale ? signal.day_et : signal.time_et + ' ET');
      $('sig-live').className = 'sig-live' + (signal.stale ? ' stale' : '');
      body.innerHTML =
        '<div class="sig-big"><span class="d sig-dir ' + signal.tone + '">' +
          A.escapeHtml(signal.direction.charAt(0).toUpperCase() + signal.direction.slice(1)) + '</span>' +
        '<span class="c sig-conf num">' + A.pct(signal.confidence) + '</span></div>' +
        '<p class="sub">Background only: our research found this reading is no better than a coin flip. ' +
          'The morning signals are what is being tested.</p>' +
        '<div class="cfglist">' +
          (A.isNum(signal.raw_confidence) ? cfgRow('Before correcting for past accuracy', A.pct(signal.raw_confidence)) : '') +
          (signal.streak ? cfgRow('Has read ' + signal.direction + ' for', duration(signal.streak.minutes)) : '') +
          cfgRow('Updated', signal.age_text) +
        '</div>' +
        (signal.gamma ? '<p class="sub"><b>' + A.escapeHtml(signal.gamma.label) + '</b>: ' +
          A.escapeHtml(signal.gamma.blurb) + '.</p>' : '');

      $('subscores').innerHTML = signal.subscores.map(function (score) {
        return '<div class="ss"><div class="ss-h"><b>' + A.escapeHtml(score.name) + '</b><span class="num">' +
          A.signedNum(score.value) + '</span></div><div class="meter"><i class="' + score.tone +
          '" style="width:' + (score.meter_pct || 50).toFixed(0) + '%"></i></div><p class="sub">' +
          A.escapeHtml(score.description) + ' Counts for ' + A.pct(score.weight_pct) + '.</p></div>';
      }).join('');
    }

    var setup = signal.day_setup;
    if (!setup) {
      $('setup-body').innerHTML = '<div class="empty">Nothing yet. It fills in during the 90 minutes before the open.</div>';
    } else {
      var gapTone = A.isNum(setup.gap_pct) ? A.tone(setup.gap_pct) : '';
      var levels = [];
      if (A.isNum(setup.overnight_low) || A.isNum(setup.overnight_high)) {
        levels.push('Overnight range ' + A.num(setup.overnight_low, 1) + ' – ' + A.num(setup.overnight_high, 1));
      }
      levels.push(setup.catalysts.length
        ? 'Today: ' + setup.catalysts.map(function (c) {
            return c.label + (c.time ? ' @ ' + c.time + ' ET' : '');
          }).join(', ')
        : 'No big scheduled news today');
      $('setup-body').innerHTML =
        '<div class="stat-row" style="margin-top:12px;gap:22px">' +
          '<div class="stat"><div class="n ' + gapTone + '">' + A.signedPct(setup.gap_pct, 2) + '</div><div class="l">Gap</div></div>' +
          '<div class="stat"><div class="n num">' + A.num(setup.prior_close, 1) + '</div><div class="l">Last close</div></div>' +
        '</div>' +
        '<div class="sub" style="margin-top:12px">' + A.escapeHtml(levels.join(' · ')) + '</div>' +
        morningReadings(setup.morning) +
        (setup.catalysts.length ? '<div class="banner warn" style="margin-top:12px">The autopilot won\'t trade close to today\'s news.</div>' : '');
    }

    // trade form: pre-filled from the signal, still fully editable
    if (signal.suggested_type && !state.pendingAmountEdit) {
      $('pt-type').value = signal.suggested_type;
    }
    $('pt-strike').value = A.isNum(signal.suggested_strike) ? signal.suggested_strike : '';
    if (!state.pendingAmountEdit && !$('pt-amount').value) {
      $('pt-amount').value = Math.round(signal.default_amount);
    }
    if (!$('pt-target').options.length) {
      var targets = signal.autopilot_targets || { profit_target_pct: 50, stop_loss_pct: -35 };
      $('pt-target').innerHTML = optionMarkup(state.exitOptions, targets.profit_target_pct, 1);
      $('pt-stop').innerHTML = optionMarkup(state.exitOptions, Math.abs(targets.stop_loss_pct), -1);
    }
    refreshQuote();
  }

  function loadSignal() {
    if (!state.ticker) { return Promise.resolve(); }
    return A.get('/api/signal/' + state.ticker).then(renderSignal)
      .catch(function (error) { fail($('sig-body'), error); });
  }

  /* ---- price + score chart ------------------------------------------- */

  /* composite accuracy only counts calls since its current definition */
  function sinceText(data) {
    return data.composite_since ? ' since ' + A.escapeHtml(A.day(data.composite_since)) : '';
  }

  function buildChart(data) {
    var points = data.points || [];
    if (!points.length) {
      Charts.clear($('chart'), '<div class="empty">' + A.escapeHtml(data.message || 'No data in this range yet.') + '</div>');
      $('chart-legend').innerHTML = '';
      return;
    }
    var prices = points.map(function (p) { return p.price; }), known = prices.filter(A.isNum);
    var lo = Math.min.apply(null, known), hi = Math.max.apply(null, known);
    if (hi === lo) { hi = lo + 0.5; lo = lo - 0.5; }
    // Levels never widen the price scale: one outside the traded range would
    // flatten the price line (the server's visible_levels filter agrees).
    var levels = (data.levels || []).filter(function (level) { return A.isNum(level.value) && level.value >= lo && level.value <= hi; });
    var scores = points.map(function (p) { return A.isNum(p.score) ? Math.max(-1, Math.min(1, p.score)) : null; });
    // the reading's scale fits its size, or a quiet day is a flat line in an empty box
    var low = Math.min.apply(null, scores.concat(0)) * 1.08, high = Math.max.apply(null, scores.concat(0)) * 1.08;
    if (high - low < 0.25) { if (-low > high) { low = high - 0.25; } else { high = low + 0.25; } }
    var pad = (hi - lo) * 0.05, last = points[points.length - 1];
    var events = (data.events || []).map(function (event) {
      var index = points.findIndex(function (p) { return p.iso >= event.iso; });
      return { i: index < 0 ? points.length - 1 : index, color: event.kind === 'Entry' ? 'var(--up)' : 'var(--down)', label: event.label };
    });
    Charts.render($('chart'), {
      label: 'Share price, $' + A.num(lo) + ' to $' + A.num(hi) + ', and the market reading below it, from ' + A.day(points[0].t) + ' to ' + A.day(last.t) +
        ' New York time. Use the arrow keys to read each point.',
      count: points.length,
      events: events,
      xText: function (i) { return A.day(points[i].t); },
      tip: function (i) {
        var p = points[i];
        return ['$' + A.num(p.price), A.day(p.t) + ' · reading ' + A.signedNum(p.score) + ', ' + p.direction + ' ' + A.pct(p.confidence)];
      },
      panels: [
        { name: 'Share price', height: 170, values: prices, color: 'var(--line-price)', lo: lo - pad, hi: hi + pad, levels: levels, tickCount: 5,
          format: function (v, d) { return '$' + A.num(v, d && 2); } },
        { name: 'Reading: above zero is bullish', height: 74, values: scores, color: 'var(--accent)', lo: low, hi: high, base: 0, tickCount: 2,
          format: function (v, d) { return v === 0 ? '0' : A.signedNum(v, d); } }
      ]
    });

    var accuracy = A.isNum(data.accuracy_pct)
      ? 'Right ' + A.pct(data.accuracy_pct) + ' of the time, ' + data.horizon_minutes + ' min later (' +
        data.graded_count.toLocaleString('en-US') + ' checks' + sinceText(data) + ')'
      : 'Readings are checked ' + data.horizon_minutes + ' min later. None checked yet';
    $('chart-legend').innerHTML =
      (events.length ? '<span><i style="background:var(--up)"></i>Trade opened</span><span><i style="background:var(--down)"></i>Trade closed</span>' : '') +
      '<span>New York time</span>' +
      '<span>' + A.escapeHtml(accuracy) + '</span>';

    var daily = data.daily || [];
    $('daily-drawer').hidden = !daily.length;
    if (daily.length) {
      $('daily-table').innerHTML =
        '<table><thead><tr><th>Date</th><th class="num">Graded</th><th class="num">Correct</th>' +
        '<th class="num">Accuracy</th></tr></thead><tbody>' +
        daily.map(function (day) {
          return '<tr><td class="num">' + A.escapeHtml(A.day(day.date)) + '</td>' +
            '<td class="num">' + day.total + '</td>' +
            '<td class="num">' + day.hits + '</td>' +
            '<td class="num">' + A.pct(day.accuracy_pct) + '</td></tr>';
        }).join('') + '</tbody></table>';
    }

  }

  function loadHistory() {
    if (!state.ticker) { return Promise.resolve(); }
    return A.get('/api/signal/' + state.ticker + '/history?range=' + state.range)
      .then(buildChart).catch(function (error) { fail($('chart'), error); });
  }

  /* ---- place a trade -------------------------------------------------- */

  function selectedTargets() {
    var target = $('pt-target').value === '' ? null : Number($('pt-target').value);
    var stop = $('pt-stop').value === '' ? null : -Math.abs(Number($('pt-stop').value));
    return { profit_target_pct: target, stop_loss_pct: stop };
  }

  /* Nothing can be bought while the market is closed: the "quote" would be an
     expired contract at its last price. */
  function marketOpen() { return Boolean(state.market && state.market.open); }

  function renderBuyState() {
    $('pt-buy').disabled = !marketOpen();
    if (!marketOpen()) {
      $('pt-quote').textContent = 'The market is closed. Buying ' + opensText(state.market) + '.';
      lastQuote.key = null;
    } else if (!lastQuote.key) { refreshQuote(); }
  }

  var quoteTimer = null;
  var lastQuote = { key: null, at: 0 };
  function refreshQuote(force) {
    clearTimeout(quoteTimer);
    quoteTimer = setTimeout(function () {
      var amount = Number($('pt-amount').value || 0);
      if (!marketOpen()) { return; }
      if (!state.ticker || !amount) { $('pt-quote').textContent = ''; return; }
      var key = state.ticker + $('pt-type').value + amount;
      if (!force && key === lastQuote.key && Date.now() - lastQuote.at < 60000) { return; }
      lastQuote = { key: key, at: Date.now() };
      A.get('/api/quote/' + state.ticker + '?option_type=' + $('pt-type').value + '&amount=' + amount)
        .then(function (quote) {
          if (!quote.available) { $('pt-quote').textContent = quote.message || ''; return; }
          $('pt-strike').value = quote.strike;
          $('pt-quote').innerHTML = quote.contracts
            ? A.escapeHtml(quote.contracts + ' × ' + state.ticker + ' ' + quote.strike + ' ' +
                quote.option_type + ' @ $' + A.num(quote.entry_price) + ' ask = ' + A.money(quote.cost) +
                ' · spread ' + A.pct(quote.spread_pct, 1) + ' · exp ' + quote.expiration)
            : 'Not enough for one contract at $' + A.num(quote.entry_price) + '.';
        }).catch(function () { $('pt-quote').textContent = ''; });
    }, 250);
  }

  function placeTrade() {
    var amount = Number($('pt-amount').value || 0);
    if (!amount) { toast('Enter how much to risk.', 'bad'); return; }
    var targets = selectedTargets();
    var button = $('pt-buy');
    button.disabled = true;
    A.post('/api/trade', {
      ticker: state.ticker, option_type: $('pt-type').value, amount: amount,
      profit_target_pct: targets.profit_target_pct, stop_loss_pct: targets.stop_loss_pct
    }).then(function (result) {
      toast(A.escapeHtml(result.message), 'good');
      loadOverview();
      if (state.page === 'trades') { renderPositions(result.positions); }
    }).catch(function (error) {
      toast(A.escapeHtml(error.message), 'bad');
    }).then(renderBuyState);
  }

  /* ---- trades page ---------------------------------------------------- */

  function sourceTag(openedBy) {
    return '<span class="src ' + (openedBy === 'auto' ? 'auto">autopilot' : 'you">you') + '</span>';
  }

  /* "12-22" / "2025-12-22" -> "Dec 22" / "Dec 22, 2025" */
  function renderPositions(payload) {
    state.exitOptions = payload.exit_pct_options || state.exitOptions;
    (payload.auto_closed || []).forEach(function (closed) {
      toast('Auto-closed ' + A.escapeHtml(closed.ticker + ' ' + closed.option_type) +
        ' (' + A.escapeHtml(closed.reason) + ')', 'good');
    });
    var all = payload.positions || [];
    var ticker = scopedTicker();
    var rows = ticker ? all.filter(function (row) { return row.ticker === ticker; }) : all;
    // never let the ticker filter hide an open position without saying so
    var hidden = all.length - rows.length;
    $('pos-hidden').hidden = !hidden;
    if (hidden) {
      var others = all.filter(function (row) { return row.ticker !== ticker; })
        .map(function (row) { return row.ticker; })
        .filter(function (tk, i, list) { return list.indexOf(tk) === i; });
      $('pos-hidden').innerHTML = '<span>' + hidden + ' more open in ' +
        A.escapeHtml(others.join(', ')) + '.</span> ' +
        '<button class="btn ghost small" data-scope="all">Show all tickers</button>';
    }
    if (!rows.length) {
      $('positions').innerHTML = '<div class="empty" style="padding:0 17px 16px">No open positions' +
        (ticker ? ' in ' + A.escapeHtml(ticker) : '') + '.</div>';
      return;
    }
    $('positions').innerHTML =
      '<table class="stack"><thead><tr><th>Trade</th><th class="num">P&amp;L</th><th class="num">Paid</th>' +
      '<th class="num">Now</th><th>Take profit</th><th>Stop loss</th><th></th></tr></thead><tbody>' +
      rows.map(function (row) {
        var stop = A.isNum(row.stop_loss_pct) ? Math.abs(row.stop_loss_pct) : null;
        var extras = [];
        if (A.isNum(row.spread_pct)) { extras.push('spread ' + A.pct(row.spread_pct, 1)); }
        if (A.isNum(row.peak_pct)) { extras.push('peak +' + A.pct(row.peak_pct)); }
        if (row.suggested_exit_reason) { extras.push('suggested exit: ' + row.suggested_exit_reason.replace(/_/g, ' ')); }
        return '<tr data-id="' + row.id + '">' +
          '<td class="main"><b>' + A.escapeHtml(row.ticker) + ' ' + A.num(row.strike, 0) + ' ' + A.escapeHtml(row.option_type) + '</b> × ' + row.contracts +
            ' ' + sourceTag(row.opened_by) + '<div class="sub">' + A.escapeHtml(['expires ' + A.day(row.expiration)].concat(extras).join(' · ')) + '</div></td>' +
          '<td class="num key ' + A.tone(row.pnl) + '">' + A.signedMoney(row.pnl) +
            (A.isNum(row.pnl_pct) ? '<div class="sub">' + A.signedPct(row.pnl_pct) + '</div>' : '') + '</td>' +
          '<td class="num" data-l="Paid">' + A.num(row.entry_price) + '</td>' +
          '<td class="num" data-l="Now">' + A.num(row.current_price) + '</td>' +
          '<td class="tgt" data-l="Take profit"><select aria-label="Take profit" data-target="profit" class="' + (A.isNum(row.profit_target_pct) ? 'set' : '') + '">' +
              optionMarkup(state.exitOptions, row.profit_target_pct, 1) + '</select></td>' +
          '<td class="tgt" data-l="Stop loss"><select aria-label="Stop loss" data-target="stop" class="' + (stop !== null ? 'set' : '') + '">' +
              optionMarkup(state.exitOptions, stop, -1) + '</select></td>' +
          '<td class="act"><button class="closebtn">Close</button></td></tr>';
      }).join('') + '</tbody></table>';
  }

  function loadPositions() {
    return A.get('/api/positions').then(function (payload) {
      renderPositions(payload);
      if (payload.auto_closed && payload.auto_closed.length) { loadOverview(); loadTradeHistory(); }
    }).catch(function (error) { fail($('positions'), error); });
  }

  /* Long tables start with the newest rows and a button for the rest. */
  var FIRST_ROWS = 12;

  function capped(id, rows) { return state.allRows[id] ? rows : rows.slice(0, FIRST_ROWS); }

  function moreRows(id, rows) {
    return rows.length > FIRST_ROWS && !state.allRows[id]
      ? '<div class="more-rows"><button class="btn ghost small" data-allrows="' + id + '">Show all ' + rows.length + '</button></div>' : '';
  }

  function loadTradeHistory() {
    var ticker = scopedTicker();
    return A.get('/api/history' + scopeQuery()).then(function (payload) {
      var rows = payload.trades || [];
      if (!rows.length) {
        $('history').innerHTML = '<div class="empty" style="padding:0 17px 16px">No closed trades' +
          (ticker ? ' in ' + A.escapeHtml(ticker) : '') + ' yet.</div>';
        return;
      }
      $('history').innerHTML =
        '<table class="stack"><thead><tr><th>Trade</th><th class="num">P&amp;L</th><th>Closed</th><th>Why it closed</th>' +
        '<th>Opened by</th><th class="num">Reading at entry</th></tr></thead><tbody>' +
        capped('history', rows).map(function (row) {
          return '<tr><td class="main"><b>' + A.escapeHtml(row.ticker + ' ' + A.num(row.strike, 0) + ' ' + row.option_type) + '</b> × ' + row.contracts + '</td>' +
            '<td class="num key ' + A.tone(row.pnl) + '">' + A.signedMoney(row.pnl) + '</td>' +
            '<td class="nowrap" data-l="Closed">' + A.escapeHtml(A.day(row.date)) + '</td>' +
            '<td data-l="Why">' + A.escapeHtml(row.exit_reason.charAt(0).toUpperCase() + row.exit_reason.slice(1)) + '</td>' +
            '<td data-l="Opened by">' + sourceTag(row.opened_by) + '</td>' +
            '<td class="num p-hide">' + A.signedNum(row.score) + '</td></tr>';
        }).join('') + '</tbody></table>' + moreRows('history', rows);
    }).catch(function (error) { fail($('history'), error); });
  }

  function loadCalendar() {
    var query = state.calendar.year
      ? '?year=' + state.calendar.year + '&month=' + state.calendar.month : '';
    return A.get('/api/calendar' + query).then(function (payload) {
      state.calendar = { year: payload.year, month: payload.month };
      $('cal-title').textContent = payload.label;
      var cells = ['Su', 'Mo', 'Tu', 'We', 'Th', 'Fr', 'Sa'].map(function (day) {
        return '<div class="wd">' + day + '</div>';
      });
      payload.weeks.forEach(function (week) {
        week.forEach(function (cell) {
          if (!cell.in_month) { cells.push('<div class="cell empty"></div>'); return; }
          var klass = 'cell' + (A.isNum(cell.pnl) ? (cell.pnl >= 0 ? ' pos' : ' neg') : '') +
            (cell.today ? ' today' : '');
          cells.push('<div class="' + klass + '"><span class="dn">' + cell.day + '</span>' +
            (A.isNum(cell.pnl) ? '<span class="pl">' + A.signedMoney(cell.pnl) + '</span>' : '') + '</div>');
        });
      });
      $('calendar').innerHTML = cells.join('');
      $('cal-total').innerHTML = A.escapeHtml(payload.short_label) + ' total: <b class="' +
        A.tone(payload.month_total) + '">' + A.signedMoney(payload.month_total) + '</b>';
    }).catch(function (error) { fail($('calendar'), error); });
  }

  function shiftMonth(delta) {
    var index = state.calendar.year * 12 + (state.calendar.month - 1) + delta;
    state.calendar = { year: Math.floor(index / 12), month: (index % 12) + 1 };
    loadCalendar();
  }

  /* ---- strategy lab ---------------------------------------------------- */

  function renderLabEra(payload) {
    var pills = $('lab-era');
    if (!payload.cutover) { pills.hidden = true; $('lab-era-note').textContent = ''; return; }
    var since = A.day(payload.cutover);
    pills.hidden = false;
    pills.innerHTML =
      '<button data-era="honest" class="' + (payload.era === 'honest' ? 'on' : '') + '">Since ' +
        A.escapeHtml(since) + '</button>' +
      '<button data-era="delayed" class="' + (payload.era === 'delayed' ? 'on' : '') + '">Before</button>';
    $('lab-era-note').textContent = payload.era === 'delayed'
      ? 'Before ' + since + ' trades were priced from quotes 15 minutes old, which made some ideas look ' +
        'better than they were. Kept for reference only.'
      : 'Counting trades since ' + since + ', when prices became accurate.';
  }

  /* "vs coin": a strategy's edge over the blind trade on the same days -
     what the null test is actually asking. */
  function vsNullCell(v) {
    if (!v) { return '<td class="num" data-l="vs coin flip">—</td>'; }
    if (!A.isNum(v.mean_pct)) {
      return '<td class="num" data-l="vs coin flip">' + (v.days ? v.days + ' of 5 days' : '—') + '</td>';
    }
    return '<td class="num" data-l="vs coin flip">' +
      A.signedPct(v.mean_pct, 1) + '</td>';
  }

  function familyNote(payload) {
    var f = payload.family;
    if (!f) { return ''; }
    var body = A.isNum(f.mean_pct)
      ? '<b class="' + A.tone(f.mean_pct) + '">' + A.signedPct(f.mean_pct, 1) + '</b> a day against the coin flip over ' +
        f.days + ' days' + (A.isNum(f.t) ? ' (certainty ' + A.signedNum(f.t) + (Math.abs(f.t) >= 2 ? '' : ', could still be luck') + ')' : '')
      : 'needs 5 days alongside the coin flip (' + (f.days || 0) + ' so far)';
    return '<p class="sub cardfoot">The morning ideas make much the same bet, so read them as one (' +
      A.escapeHtml((payload.family_labels || payload.family_members || []).join(', ')) + '): ' + body + '.</p>';
  }

  /* The scorecard's verdicts, in words. */
  function verdictText(verdict) {
    var warming = /^warming up \((\d+)\/(\d+)\)$/.exec(verdict);
    if (warming) { return 'Too early, ' + warming[1] + ' of ' + warming[2] + ' trades'; }
    return { 'EDGE (+)': 'Winning', 'EDGE (-)': 'Losing', 'no edge': 'Not proven', 'no trades yet': 'No trades yet' }[verdict] ||
      verdict.charAt(0).toUpperCase() + verdict.slice(1);
  }

  function labTable(rows, payload) {
    return '<table class="stack"><thead><tr><th>Strategy</th><th class="num">Total P&amp;L</th><th class="num">Trades</th>' +
      '<th class="num">Win rate</th><th class="num">vs coin flip</th><th class="num">Certainty</th>' +
      '<th class="num">Trades needed</th><th>Verdict</th></tr></thead><tbody>' +
      rows.map(function (row) {
        return '<tr><td class="main"><b>' + A.escapeHtml(row.label || row.name) + '</b><div class="sub">' + A.escapeHtml(row.name) +
            (row.open ? ' · ' + row.open + ' open' : '') + '</div></td>' +
          '<td class="num key ' + A.tone(row.total_pnl) + '">' + A.signedMoney(row.total_pnl) + '</td>' +
          '<td class="num" data-l="Trades">' + row.trades + '</td>' +
          '<td class="num" data-l="Win rate">' + A.pct(row.win_rate_pct) + '</td>' +
          vsNullCell(row.name === payload.null ? null : row.vs_null) +
          '<td class="num" data-l="Certainty">' + A.signedNum(row.t_stat) + '</td>' +
          '<td class="num" data-l="Trades needed">' + (row.trades_needed ? row.trades_needed.toLocaleString('en-US') : '—') + '</td>' +
          '<td data-l="Verdict"><span class="badge b-' + row.verdict_tone + '">' + A.escapeHtml(verdictText(row.verdict)) + '</span></td></tr>';
      }).join('') + '</tbody></table>';
  }

  function loadLab() {
    var query = scopeQuery();
    query += (query ? '&' : '?') + 'era=' + encodeURIComponent(state.labEra);
    return A.get('/api/lab' + query).then(function (payload) {
      renderLabEra(payload);
      var rows = payload.rows || [];
      if (!rows.length) {
        $('lab-table').innerHTML = '<div class="empty">' + A.escapeHtml(payload.message || 'No strategies yet.') + '</div>';
        return;
      }
      var active = rows.filter(function (row) { return !row.retired; });
      var retired = rows.filter(function (row) { return row.retired; });
      var drawer = q('#lab-table details');
      $('lab-table').innerHTML = (active.length ? labTable(active, payload) : '<div class="empty padded">Nothing is running in this period.</div>') +
        familyNote(payload) +
        (retired.length ? '<details class="drawer"' + (drawer && drawer.open ? ' open' : '') + '><summary>Retired strategies (' + retired.length +
          ')</summary>' + labTable(retired, payload) + '</details>' : '');
    }).catch(function (error) { fail($('lab-table'), error); });
  }

  /* ---- cost of trading -------------------------------------------------- */

  function buildCostChart(payload) {
    var curve = (payload.curve || []).filter(function (point) { return A.isNum(point.median_pct); });
    if (!curve.length) {
      Charts.clear($('cost-chart'), '<div class="empty">' + A.escapeHtml(payload.message || 'No quotes yet.') + '</div>');
      return;
    }
    var values = curve.map(function (point) { return point.median_pct; });
    var cheapest = values.indexOf(Math.min.apply(null, values));
    Charts.render($('cost-chart'), {
      label: 'Cost to buy and sell by time of day, lowest ' + A.pct(values[cheapest], 1) + ' at ' + curve[cheapest].clock +
        '. Use the arrow keys to read each time.',
      count: curve.length,
      xText: function (i) { return curve[i].clock; },
      tip: function (i) { return [A.pct(values[i], 1), curve[i].clock + ' New York time' + (i === cheapest ? ' · cheapest' : '')]; },
      panels: [{ height: 190, values: values, color: 'var(--accent)', lo: 0, hi: Math.max(3, Math.max.apply(null, values) * 1.06), base: 0, tickCount: 4,
        format: function (v) { return v + '%'; } }]
    });

    $('cost-cheapest').textContent = payload.cheapest.length
      ? 'Cheapest times after the open: ' + payload.cheapest.map(function (window) {
          return window.label.replace('-', '–').replace(/m$/, ' min') + ' (' + A.pct(window.median_pct, 1) + ')';
        }).join(', ')
      : '';
    $('cost-stats').innerHTML =
      '<div class="stat"><div class="n">' + A.pct(payload.at_open, 1) + '</div><div class="l">At the open</div></div>' +
      '<div class="stat"><div class="n">' + A.pct(payload.lowest_pct, 1) + '</div><div class="l">' +
        A.escapeHtml(payload.lowest_clock ? 'Cheapest ' + payload.lowest_clock : 'Cheapest') + '</div></div>';
  }

  function loadCost() {
    if (!state.ticker) { return Promise.resolve(); }
    return A.get('/api/cost/' + state.ticker).then(function (payload) {
      buildCostChart(payload);
      $('cost-table').innerHTML =
        '<table><thead><tr><th>Ticker</th><th class="num">Latest</th><th class="num">Typical</th>' +
        '<th class="num">Best</th><th class="num">Worst</th><th class="num p-hide">Quotes</th></tr></thead><tbody>' +
        payload.rows.map(function (row) {
          return '<tr><td class="tkcell">' + A.escapeHtml(row.ticker) + '</td>' +
            '<td class="num">' + A.pct(row.now_pct, 1) + '</td>' +
            '<td class="num">' + A.pct(row.median_pct, 1) + '</td>' +
            '<td class="num">' + A.pct(row.best_pct, 1) + '</td>' +
            '<td class="num">' + A.pct(row.worst_pct, 1) + '</td>' +
            '<td class="num p-hide">' + row.samples.toLocaleString('en-US') + '</td></tr>';
        }).join('') + '</tbody></table>';
    }).catch(function (error) { fail($('cost-chart'), error); });
  }

  /* ---- market briefing ------------------------------------------------- */

  /* The digest cards are a headline line plus "- " bullets; render just that
     much Markdown (bold, bullets, paragraphs) after escaping everything. */
  function miniMarkdown(text) {
    var html = [], list = false;
    String(text || '').split(/\r?\n/).forEach(function (line) {
      // the cards are written with ISO dates; show them like every other date
      var safe = A.escapeHtml(line.trim().replace(/\b\d{4}-\d\d-\d\d\b/g, function (d) { return A.day(d); })).replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>');
      var bullet = /^[-*] /.test(line.trim());
      if (bullet && !list) { html.push('<ul>'); list = true; }
      if (!bullet && list) { html.push('</ul>'); list = false; }
      if (bullet) { html.push('<li>' + safe.slice(2) + '</li>'); }
      else if (safe) { html.push('<p>' + safe + '</p>'); }
    });
    if (list) { html.push('</ul>'); }
    return html.join('');
  }

  function ageText(minutes) {
    if (minutes == null) { return 'never'; }
    if (minutes < 60) { return minutes + ' min ago'; }
    if (minutes < 48 * 60) { return Math.round(minutes / 60) + ' h ago'; }
    return Math.round(minutes / 1440) + ' d ago';
  }

  function loadMarket() {
    return A.get('/api/market').then(function (payload) {
      var u = payload.usage_24h;
      $('mkt-usage').textContent = u.calls
        ? u.calls + ' model calls · ' + Math.round((u.tokens_in + u.tokens_out) / 1000) + 'k tokens / 24h' +
          (u.failed ? ' · ' + u.failed + ' failed' : '')
        : 'no model calls yet';
      $('mkt-sub').textContent = 'A small AI model writes these cards from the feeds below and the app\'s own data. The AI agents ' +
        'read the same cards. Updated at ' + (payload.schedule.join(', ') || '—') + ' New York time on trading days.';
      $('mkt-feeds').innerHTML = payload.feeds.length ? payload.feeds.map(function (f) {
        return '<span class="feed ' + f.state + '"><i></i>' + A.escapeHtml(f.label) + '<span class="sub">' +
          ageText(f.last_ok_minutes) + (f.error ? ' · ' + A.escapeHtml(f.error) : '') + '</span></span>';
      }).join('') : '<div class="empty">The feeds runner hasn\'t run yet.</div>';
      $('mkt-cards').innerHTML = payload.cards.map(function (c) {
        return '<div class="card digest"><h2>' + A.escapeHtml(c.title) + '</h2>' +
          (c.content ? '<div class="md">' + miniMarkdown(c.content) + '</div>'
                     : '<div class="empty">Not built yet.</div>') +
          (c.last_error ? '<div class="err">Last rebuild failed: ' + A.escapeHtml(c.last_error) + '</div>' : '') +
          '<div class="foot">' + (c.built_at ? 'Written ' + ageText(c.age_minutes) : '') + '</div></div>';
      }).join('');
      $('mkt-crowd').innerHTML = payload.crowd.length
        ? '<table><thead><tr><th class="num">#</th><th>Ticker</th><th class="num">Mentions</th>' +
          '<th class="num">Day before</th><th class="num">Change</th><th class="num p-hide">Rank day before</th></tr></thead><tbody>' +
          payload.crowd.map(function (r) {
            var ch = r.change_pct == null ? '—' : A.signedPct(r.change_pct, 0);
            return '<tr><td class="num">' + r.rank + '</td><td class="tkcell">' + A.escapeHtml(r.ticker) +
              '<div class="sub">' + A.escapeHtml(r.name || '') + '</div></td>' +
              '<td class="num">' + r.mentions + '</td><td class="num">' + (r.mentions_24h_ago == null ? '—' : r.mentions_24h_ago) + '</td>' +
              '<td class="num">' + ch + '</td><td class="num p-hide">' + (r.rank_24h_ago == null ? '—' : r.rank_24h_ago) + '</td></tr>';
          }).join('') + '</tbody></table>'
        : '<div class="empty" style="padding:0 17px 14px">No Reddit snapshot yet.</div>';
    }).catch(function (error) { fail($('mkt-cards'), error); });
  }

  /* Agent return minus an index's return over the same stretch, in points. */
  function vsText(agentPct, indexPct) {
    return A.isNum(agentPct) && A.isNum(indexPct) ? points(agentPct - indexPct) : null;
  }

  /* ---- LLM agents ------------------------------------------------------ */

  function when(iso) {
    if (!iso) { return '—'; }
    var d = new Date(iso);
    // New York time, like every other clock in the app
    return d.toLocaleDateString('en-US', { month: 'short', day: 'numeric', timeZone: ET }) + ', ' +
      d.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit', timeZone: ET });
  }

  /* An agent's face, drawn like the menu's line icons: one tint per agent, its
     eyes (and glasses or a raised brow) from the config, its mouth from the day's
     result. The coin flip and the rule bots get a plain grey tile of the same size. */
  var EYES = {
    dot: '<path d="M18 22h.01M30 22h.01" stroke-width="5"/>',
    tall: '<path d="M18 19.5v5M30 19.5v5"/>',
    narrow: '<path d="M15.5 22h5M27.5 22h5"/>',
    wide: '<circle cx="18" cy="22" r="3.2"/><circle cx="30" cy="22" r="3.2"/>',
    glance: '<path d="M20 20.5h.01M32 20.5h.01" stroke-width="5"/>',
    asleep: '<path d="M15 21.5q3 2.6 6 0M27 21.5q3 2.6 6 0"/>'
  };
  var MOUTH = { happy: 'M18 31.5q6 5 12 0', sad: 'M18.5 34q5.5-4.5 11 0', neutral: 'M19 32.5h10', asleep: 'M21.5 32.5h5' };
  var EXTRA = {
    glasses: '<circle cx="17.5" cy="22" r="5.6"/><circle cx="30.5" cy="22" r="5.6"/><path d="M23.1 21.5q.9-.7 1.8 0"/>',
    brow: '<path d="M26.5 15.5q3.5-2.5 7-.5"/>'
  };

  function agentFace(av, mood, cls) {
    return '<svg class="' + (cls || 'face') + '" viewBox="0 0 48 48" aria-hidden="true" style="--c:' + A.escapeHtml(av.color) + '">' +
      '<rect class="tile" width="48" height="48" rx="13"/><g class="lines">' + (EYES[mood === 'asleep' ? 'asleep' : av.eyes] || EYES.dot) +
      (EXTRA[av.accessory] || '') + '<path d="' + (MOUTH[mood] || MOUTH.neutral) + '"/></g></svg>';
  }

  function botIcon(bot) {
    if (bot.avatar) { return agentFace(bot.avatar, bot.mood, 'tface'); }
    return '<svg class="tface" viewBox="0 0 48 48" aria-hidden="true"><rect class="tile" width="48" height="48" rx="13"/><g class="lines">' +
      (bot.kind === 'Control'
        ? '<circle cx="24" cy="24" r="10.5"/><path d="M24 18.5v11M27 20.8h-4.3a2 2 0 000 3.7h2.6a2 2 0 010 3.7H20.8"/>'
        : '<rect x="13.5" y="19" width="21" height="14.5" rx="4"/><path d="M24 19v-5.5M20 26h.01M28 26h.01"/>') + '</g></svg>';
  }

  function orderLine(o) {
    var what = (o.side || '') + ' ' + (o.qty || '') + ' ' + (o.instrument || '');
    if (o.status === 'filled' || o.status === 'dry_run') {
      return (o.status === 'dry_run' ? 'PRACTICE ' : 'FILLED ') + what + ' @ ' + o.price;
    }
    return 'REJECTED ' + what + ' — ' + (o.rule || '') + ': ' + (o.detail || '');
  }

  // "live" in the config means it buys with paper money; nothing here is real money
  var MODE_NAME = { live: 'paper', dry_run: 'practice', off: 'off' };

  function renderAgentCard(a, selected) {
    var s = a.stats, ret = s.return_pct || 0;
    // paper money is the norm, so only the exceptions get a label
    var tag = a.mode === 'live' ? '' : '<span class="badge b-mut">' + (MODE_NAME[a.mode] || A.escapeHtml(a.mode)) + '</span>';
    if (a.book && a.book.paused) { tag += '<span class="badge b-down">paused</span>'; }
    var idle = !s.trades && !s.open_positions, vs = vsText(ret, s.spy_pct);
    return '<div class="acard' + (selected ? ' on' : '') + '" role="button" tabindex="0" aria-pressed="' + selected + '" data-agent="' + A.escapeHtml(a.name) + '">' +
      '<div class="ahead">' + agentFace(a.avatar, a.mood) + '<div class="nm">' + A.escapeHtml(a.label) + tag + '</div></div>' +
      '<div class="ret ' + (idle ? 'idle' : A.tone(ret)) + '">' + (idle ? 'No trades yet' : A.signedPct(ret, 1)) + '</div>' +
      '<div class="sub">' + A.money(s.equity == null ? a.starting_balance : s.equity) + '</div><div class="sub">' + (vs === null || idle ? '' : vs + ' vs SPY') + '</div>' +
      '<div class="mini"><div>Trades<b>' + s.trades + '</b></div>' +
      '<div>Win rate<b>' + (s.win_rate_pct == null ? '—' : Math.round(s.win_rate_pct) + '%') + '</b></div>' +
      '<div>Open<b>' + s.open_positions + '</b></div></div></div>';
  }

  function renderAgentDetail(a) {
    var b = a.book;
    var positions = b && b.positions.length
      ? '<table class="stack"><thead><tr><th>Holding</th><th class="num">P&amp;L</th><th class="num">Quantity</th><th class="num">Paid</th>' +
        '<th class="num">Now</th><th class="num">Value</th></tr></thead><tbody>' + b.positions.map(function (p) {
          return '<tr><td class="main"><b>' + A.escapeHtml(plainInstrument(p.instrument)) + '</b></td>' +
            '<td class="num key ' + A.tone(p.unrealized) + '">' + A.signedMoney(p.unrealized) + '</td>' +
            '<td class="num" data-l="Quantity">' + p.qty + '</td>' +
            '<td class="num" data-l="Paid">' + A.num(p.avg_cost) + '</td><td class="num" data-l="Now">' + A.num(p.price) + '</td>' +
            '<td class="num" data-l="Value">' + A.money(p.value) + '</td></tr>';
        }).join('') + '</tbody></table>'
      : '<div class="empty">No open positions.</div>';
    var runs = a.runs.length ? '<table><thead><tr><th>Wake-up</th><th>Result</th><th class="num">Orders</th>' +
      '<th class="num">Tokens</th></tr></thead><tbody>' + a.runs.map(function (r) {
        return '<tr><td class="num">' + when(r.started_at) + (r.mode === 'dry_run' ? ' <span class="badge b-mut">practice</span>' : '') +
          '</td><td>' + A.escapeHtml(r.status === 'ok' ? (r.summary || 'ok') : r.status + ': ' + (r.error || '')) + '</td>' +
          '<td class="num">' + r.orders + '</td><td class="num">' + (r.tokens ? Math.round(r.tokens / 1000) + 'k' : '—') + '</td></tr>';
      }).join('') + '</tbody></table>' : '<div class="empty">Hasn\'t woken up yet.</div>';
    var entries = a.journal.length ? a.journal.map(function (e) {
      var plan = [e.confidence != null ? 'confidence ' + e.confidence : null, e.stop != null ? 'stop ' + e.stop : null,
        e.target != null ? 'target ' + e.target : null, e.hold_until ? 'hold until ' + e.hold_until : null]
        .filter(Boolean).join(' · ');
      return '<div class="jentry"><div class="meta">' + when(e.at) + ' · <b>' + A.escapeHtml(e.action) + '</b>' +
        (e.ticker ? ' ' + A.escapeHtml(e.ticker) : '') + (plan ? ' · ' + A.escapeHtml(plan) : '') + '</div>' +
        A.escapeHtml(e.thesis) + (e.evidence ? '<div class="ev">' + A.escapeHtml(e.evidence) + '</div>' : '') +
        e.orders.map(function (o) { return '<div class="ord">' + A.escapeHtml(orderLine(o)) + '</div>'; }).join('') + '</div>';
    }).join('') : '<div class="empty">No journal entries yet.</div>';
    var rejected = a.rejections.length ? a.rejections.map(function (r) {
      return '<div class="ord">' + when(r.at) + ' · ' + A.escapeHtml(r.rule) + ': ' + A.escapeHtml(r.detail || '') + '</div>';
    }).join('') : '<div class="empty">None.</div>';
    var s = a.stats;
    var facts = [['Cash', b ? A.money(b.cash) : A.money(a.starting_balance)],
      ['Drawdown', s.drawdown_pct == null ? '—' : A.pct(s.drawdown_pct, 1)],
      ['Trades', s.trades], ['Practice trades', s.dry_trades], ['Closed', s.closed], ['Avg win', s.avg_win == null ? '—' : A.signedMoney(s.avg_win)],
      ['Avg loss', s.avg_loss == null ? '—' : A.signedMoney(s.avg_loss)], ['Last wake-up', when(s.last_wake)],
      ['SPY since start', s.spy_pct == null ? '—' : A.signedPct(s.spy_pct, 1)],
      ['VWCE since start', s.vwce_pct == null ? '—' : A.signedPct(s.vwce_pct, 1)]].filter(function (f) { return f[1] !== '—'; });
    return '<div class="card agent"><div class="hd"><div><h2>' + A.escapeHtml(a.label) + '</h2>' +
      '<div class="sub">' + A.escapeHtml(a.about || '') + '</div><div class="sub">Wakes at ' + a.schedule.join(', ') +
      ' New York time · ' + A.escapeHtml(a.model) + '</div></div></div>' +
      '<div class="stats">' + facts.map(function (f) { return '<div>' + f[0] + '<b>' + f[1] + '</b></div>'; }).join('') + '</div>' +
      '<h4>Positions</h4><div style="overflow-x:auto">' + positions + '</div>' +
      '<h4>Journal</h4>' + entries + '<h4>Wake-ups</h4><div style="overflow-x:auto">' + runs + '</div>' +
      '<h4>Rejected orders</h4>' + rejected + '</div>';
  }

  function renderAgentTrades(payload) {
    var byName = {};
    payload.agents.forEach(function (a) { byName[a.name] = a; });
    var pick = state.agentFilter && byName[state.agentFilter] ? state.agentFilter : null;
    var rows = payload.trades.filter(function (t) { return !pick || t.agent === pick; });
    $('trade-filter').innerHTML = pick
      ? '<button class="chip" data-agent="' + A.escapeHtml(pick) + '" aria-label="Show all agents">' + A.escapeHtml(byName[pick].label) + ' &times;</button>' : '';
    $('agent-trades').innerHTML = rows.length
      ? '<table class="stack trades"><thead><tr><th>Trade</th><th class="num">P&amp;L</th><th class="num">Price</th><th>Agent</th>' +
        '<th>When</th><th>Why</th></tr></thead><tbody>' + capped('agents', rows).map(function (t) {
          var a = byName[t.agent];
          return '<tr><td class="main"><b>' + A.escapeHtml(t.side.charAt(0).toUpperCase() + t.side.slice(1)) + '</b> ' + t.qty + ' × ' +
              A.escapeHtml(plainInstrument(t.instrument)) + (t.dry_run ? ' <span class="badge b-mut">practice</span>' : '') + '</td>' +
            '<td class="num key ' + A.tone(t.realized) + '">' + A.signedMoney(t.realized) + '</td>' +
            '<td class="num" data-l="Price">' + A.num(t.price) + '</td>' +
            '<td class="nowrap" data-l="Agent">' + (a ? agentFace(a.avatar, a.mood, 'tface') + A.escapeHtml(a.label) : A.escapeHtml(t.agent)) + '</td>' +
            '<td class="num nowrap left" data-l="When">' + when(t.at) + '</td>' +
            '<td class="wide">' + (t.reason ? '<button class="tr-reason" aria-expanded="false">' + A.escapeHtml(t.reason) + '</button>' : '') + '</td></tr>';
        }).join('') + '</tbody></table>' + moreRows('agents', rows)
      : '<div class="empty" style="padding:0 17px 14px">No trades yet' + (pick ? ' for this agent' : '') + '.</div>';
  }

  function renderLlmAgents(payload) {
    state.agentsPayload = payload;
    if (!payload.agents.length) {
      $('agent-cards').innerHTML = '<div class="card"><div class="empty">No AI agents are set up (settings.yaml, llm_agents).</div></div>';
      $('agent-detail').innerHTML = '';
      $('agent-trades').innerHTML = '';
      return;
    }
    $('agent-cards').innerHTML = payload.agents.map(function (a) { return renderAgentCard(a, a.name === state.agentFilter); }).join('');
    var sel = payload.agents.filter(function (a) { return a.name === state.agentFilter; })[0];
    $('agent-detail').innerHTML = sel ? renderAgentDetail(sel) : '';
    renderAgentTrades(payload);
  }

  function loadLlmAgents() {
    return A.get('/api/llm-agents').then(function (payload) {
      // an unchanged refresh would fold up the reason being read
      var key = state.agentFilter + JSON.stringify(payload);
      if (key === state.agentsKey) { return; }
      state.agentsKey = key;
      renderLlmAgents(payload);
    })
      .catch(function (error) { fail($('agent-cards'), error); });
  }

  /* ---- Forum ------------------------------------------------------------ */

  /* One post: an agent's journal entry, something it said after the close, or a
     rule bot's trade. `small` is a reply inside a thread. */
  function forumPost(t, writers, small, author) {
    var w = writers[t.by] || { label: t.by, kind: '' };
    var orders = (t.orders || []).map(function (o) { return '<div class="ord">' + A.escapeHtml(orderLine(o)) + '</div>'; }).join('');
    var plan = [t.stop != null ? 'stop ' + t.stop : null, t.target != null ? 'target ' + t.target : null,
      t.hold_until ? 'hold until ' + A.day(t.hold_until) : null, t.confidence != null && !t.quiet && t.kind !== 'No trade' ? t.confidence + '% sure' : null]
      .filter(Boolean).join(' · ');
    var long = t.id.charAt(0) === 'J';
    return '<div class="fpost' + (small ? ' reply' : '') + '">' + botIcon({ avatar: w.avatar, mood: 'neutral', kind: w.kind }) +
      '<div class="fbody"><div class="fhead"><b>' + A.escapeHtml(w.label) + '</b><span class="badge b-mut">' + A.escapeHtml(t.kind) + '</span>' +
        (t.ticker ? '<span class="ftick">' + A.escapeHtml(t.ticker) + '</span>' : '') +
        (A.isNum(t.pnl) ? '<span class="num fpnl ' + A.tone(t.pnl) + '">' + A.signedMoney(t.pnl) + '</span>' : '') +
        '<time class="num" datetime="' + A.escapeHtml(t.at) + '">' + when(t.at) + '</time></div>' +
      (small && t.to && t.to !== author ? '<div class="fto">to ' + A.escapeHtml((writers[t.to] || { label: t.to }).label) + '</div>' : '') +
      (long ? '<button class="tr-reason" aria-expanded="false">' + A.escapeHtml(t.text) +
          (t.evidence ? '<span class="fev">' + A.escapeHtml(t.evidence) + '</span>' : '') + '</button>'
        : '<p>' + A.escapeHtml(t.text) + '</p>') +
      (plan ? '<div class="ord">' + A.escapeHtml(plan.charAt(0).toUpperCase() + plan.slice(1)) + '</div>' : '') + orders + '</div></div>';
  }

  function forumMatches(t, f) {
    var all = [t].concat(t.replies);
    if (f.bot && !all.some(function (p) { return p.by === f.bot; })) { return false; }
    if (f.ticker && !all.some(function (p) { return p.ticker === f.ticker; })) { return false; }
    if (f.view === 'talk') { return t.replies.length > 0 || t.id.charAt(0) === 'P'; }
    if (f.view === 'trades') { return t.id.charAt(0) === 'T' || (t.orders || []).length > 0; }
    return true;
  }

  function options(select, first, rows, value) {
    select.innerHTML = '<option value="">' + first + '</option>' + rows.map(function (r) {
      return '<option value="' + A.escapeHtml(r[0]) + '">' + A.escapeHtml(r[1]) + '</option>';
    }).join('');
    select.value = value;
  }

  function renderForum(payload) {
    var f = state.forum, writers = payload.writers, talk = payload.discussion;
    $('forum-sub').textContent = 'What every bot did and why, in New York time.' + (talk.enabled
      ? ' The AI agents discuss it after the close' + (talk.last ? ' (last on ' + A.day(talk.last.day) + ')' : '') +
        (talk.quant ? ', and the Quant checks their facts' : '') + '. Only the Forum trader reads this before trading.' : '');
    var names = {}, tickers = {};
    payload.threads.forEach(function (t) {
      [t].concat(t.replies).forEach(function (p) { names[p.by] = 1; if (p.ticker) { tickers[p.ticker] = 1; } });
    });
    if (f.bot) { names[f.bot] = 1; }
    if (f.ticker) { tickers[f.ticker] = 1; }
    options($('forum-bot'), 'All bots', Object.keys(names).map(function (n) { return [n, (writers[n] || { label: n }).label]; })
      .sort(function (a, b) { return a[1].localeCompare(b[1]); }), f.bot);
    options($('forum-ticker'), 'All tickers', Object.keys(tickers).sort().map(function (t) { return [t, t]; }), f.ticker);
    qa('#forum-view button').forEach(function (b) {
      b.classList.toggle('on', b.dataset.view === f.view);
      b.setAttribute('aria-pressed', String(b.dataset.view === f.view));
    });

    var hits = payload.threads.filter(function (t) { return forumMatches(t, f); });
    var quiet = hits.filter(function (t) { return t.quiet; }).length;
    var rows = f.quiet ? hits : hits.filter(function (t) { return !t.quiet; });
    var html = rows.map(function (t) {
      return '<article class="thread">' + forumPost(t, writers, false) + (t.replies.length ? '<div class="replies">' +
        t.replies.map(function (r) { return forumPost(r, writers, true, t.by); }).join('') + '</div>' : '') + '</article>';
    }).join('');
    if (!rows.length) {
      html = '<div class="empty padded">' + (f.view === 'talk' && !talk.last
        ? 'No discussion yet. The first one is ' + talk.minutes_after_close + ' minutes after the next close.'
        : 'Nothing here in the last ' + payload.days + ' days.') + '</div>';
    }
    $('forum-feed').innerHTML = html + '<div class="cardfoot forum-more">' +
      (quiet ? '<button class="btn ghost small" data-forum="quiet">' + (f.quiet ? 'Hide' : 'Show') + ' ' + quiet + ' “no trade” posts</button>' : '') +
      (payload.days < 90 ? '<button class="btn ghost small" data-forum="older">Show older</button>' : '') + '</div>';
  }

  function loadForum() {
    var days = state.forum.days;
    return A.get('/api/forum?days=' + days).then(function (payload) {
      if (days !== state.forum.days) { return; }
      var key = JSON.stringify(payload);
      if (key === state.forumKey) { return; }        // an unchanged refresh would fold up the post being read
      state.forumKey = key;
      state.forumPayload = payload;
      renderForum(payload);
    }).catch(function (error) { fail($('forum-feed'), error); });
  }

  function setForum(key, value) {
    state.forum[key] = value;
    if (state.forumPayload) { renderForum(state.forumPayload); }
  }
  $('forum-view').addEventListener('click', function (event) {
    var b = event.target.closest('[data-view]');
    if (b) { setForum('view', b.dataset.view); }
  });
  $('forum-bot').addEventListener('change', function () { setForum('bot', this.value); });
  $('forum-ticker').addEventListener('change', function () { setForum('ticker', this.value); });
  $('forum-feed').addEventListener('click', function (event) {
    var b = event.target.closest('[data-forum]');
    if (!b) { return; }
    if (b.dataset.forum === 'quiet') { setForum('quiet', !state.forum.quiet); return; }
    state.forum.days = state.forum.days < 30 ? 30 : 90;
    b.disabled = true;
    loadForum();
  });

  /* tap a card (or the filter chip) to filter the trades and open the detail; tap again to clear */
  document.addEventListener('click', function (event) {
    var all = event.target.closest('[data-allrows]');
    if (all) {
      state.allRows[all.dataset.allrows] = true;
      if (all.dataset.allrows === 'history') { loadTradeHistory(); } else { renderAgentTrades(state.agentsPayload); }
      return;
    }
    var reason = event.target.closest('.tr-reason');
    if (reason) { reason.setAttribute('aria-expanded', String(reason.classList.toggle('open'))); return; }
    var hit = event.target.closest('#llm-agents [data-agent]');
    if (!hit || !state.agentsPayload) { return; }
    var name = hit.dataset.agent, focused = document.activeElement === hit;
    state.agentFilter = state.agentFilter === name ? null : name;
    renderLlmAgents(state.agentsPayload);
    state.agentsKey = null;
    if (focused) { var card = q('.acard[data-agent="' + name + '"]'); if (card) { card.focus(); } }
  });
  document.addEventListener('keydown', function (event) {
    if ((event.key === 'Enter' || event.key === ' ') && event.target.matches && event.target.matches('.acard')) {
      event.preventDefault();
      event.target.click();
    }
  });

  /* ---- autopilot -------------------------------------------------------- */

  function renderAutopilot(payload) {
    state.autopilotMode = payload.mode;
    qa('#ap-mode button').forEach(function (button) {
      var on = button.dataset.mode === payload.mode;
      button.classList.toggle('on', on);
      button.classList.toggle('off', on && payload.mode === 'off');
    });
    $('ap-mode-help').textContent = {
      off: 'It makes no trades. You can still trade by hand.',
      day: 'It may trade' + (payload.armed_date ? ' on ' + A.day(payload.armed_date) : ' for one day') + ', then turns itself off.',
      continuous: 'It may trade any day its checks pass, between ' + payload.window.label.replace(' ET', ' New York time') + '.'
    }[payload.mode] || '';
    $('ap-window').textContent = payload.market.open
      ? (payload.window.open ? 'can buy now' : 'buys ' + payload.window.label)
      : 'market closed';
    $('ap-window').className = 'badge num ' + (payload.window.open ? 'b-acc' : 'b-mut');

    // narrowed to one ticker: its own intent, or a plain note when the
    // autopilot doesn't trade it at all
    var ticker = scopedTicker();
    var traded = payload.traded_tickers || [];
    var notTraded = ticker && traded.indexOf(ticker) < 0;
    var intents = (payload.intents || []).filter(function (intent) {
      return !ticker || intent.ticker === ticker;
    });
    $('ap-intents').innerHTML = notTraded
      ? '<div class="empty">The autopilot doesn\'t trade ' + A.escapeHtml(ticker) +
'. It only trades ' + A.escapeHtml(traded.join(', ')) + '.</div>'
      : intents.length
      ? intents.map(function (intent) {
          var badge = A.isNum(intent.confidence_pct)
            ? '<span class="badge ' + (intent.would_enter ? 'b-acc' : 'b-mut') + '">' +
              A.pct(intent.confidence_pct) + (intent.would_enter && A.isNum(intent.min_confidence_pct)
                ? ' ≥ ' + A.pct(intent.min_confidence_pct) : '') + '</span>'
            : '';
          return '<div class="intent' + (intent.would_enter ? ' armed' : '') + '">' +
            '<span class="tk">' + A.escapeHtml(intent.ticker) + '</span>' +
            '<div class="msg">' + intent.message + '</div>' +
            '<div class="rt">' + badge + '</div></div>';
        }).join('')
      : '<div class="empty">' + (payload.mode === 'off'
          ? 'It is off, so it will not buy anything.'
          : 'The market is closed, so it is waiting for the next trading day.') + '</div>';

    $('ap-config').innerHTML = payload.config.map(function (row) {
      return '<div class="cfg"><span>' + A.escapeHtml(row.label) + '</span><b class="num">' +
        A.escapeHtml(row.value) + '</b></div>';
    }).join('');

    var record = payload.record;
    if (!record.trades) {
      $('ap-record').innerHTML = '<div class="empty">No auto trades' +
        (ticker ? ' in ' + A.escapeHtml(ticker) : '') + ' yet.</div>';
      $('ap-record-sub').textContent = '';
    } else {
      $('ap-record').innerHTML =
        '<div class="stat"><div class="n ' + A.tone(record.total_pnl) + '">' + A.signedMoney(record.total_pnl) + '</div><div class="l">Total</div></div>' +
        '<div class="stat"><div class="n">' + A.pct(record.win_rate_pct) + '</div><div class="l">Win rate</div></div>' +
        '<div class="stat"><div class="n">' + record.trades + '</div><div class="l">Trades</div></div>';
      $('ap-record-sub').textContent = 'Best ' + A.signedMoney(record.best) + ' · worst ' +
        A.signedMoney(record.worst) + ' · avg ' + A.signedMoney(record.avg) + ' a trade · ' +
        payload.today.trades_today + ' of ' + payload.today.trades_cap + ' trades used today' +
        (payload.today.circuit_breaker ? ' · stopped for today: daily loss limit reached' : '');
    }
  }

  function renderPromotion(p) {
    var box = $('ap-promotion');
    if (!p) { box.innerHTML = '<div class="empty">No switch rule configured.</div>'; return; }
    function check(ok, label, value) {
      return '<div class="cfg"><span>' + (ok ? '✓ ' : '○ ') + A.escapeHtml(label) + '</span><b class="num ' +
        (ok ? 'up' : '') + '">' + value + '</b></div>';
    }
    var tText = A.isNum(p.t) ? A.signedNum(p.t) : '—';
    var name = A.escapeHtml(p.candidate_label || p.candidate);
    box.innerHTML =
      '<p class="sub">It switches to <b>' + name + '</b> only if all three checks pass. The rule was fixed in advance, and ' +
        'the switch itself is always your decision.</p>' +
      '<div class="cfglist">' +
        check(p.checks.days, 'Days traded alongside the coin flip', p.days + ' of ' + p.min_days) +
        check(p.checks.t, 'Morning ideas beat the coin flip' + (A.isNum(p.edge_pct) ? ' (now ' + A.signedPct(p.edge_pct, 1) + ' a day)' : ''),
          'certainty ' + tText + ' of ' + A.signedNum(p.min_t)) +
        check(p.checks.net, (p.candidate_label || p.candidate) + ' makes money after costs', A.isNum(p.candidate_avg_pnl)
          ? A.signedMoney(p.candidate_avg_pnl) + ' a trade, ' + p.candidate_trades + ' trades' : 'no trades yet') +
      '</div>' +
      '<div class="banner ' + (p.met ? 'good' : 'info') + '">' +
        (p.met ? 'All checks pass: the evidence supports switching to ' + name + '.'
               : 'Not met yet, so the autopilot keeps its current rule.') + '</div>' +
      '<p class="sub">These checks are better at catching a loser than proving a winner. Even a real edge of the expected size ' +
        'would pass them only about 1 time in 20.</p>';
  }

  /* Agents: lab strategies trading their own money, beside the autopilot's
     own auto trades over the same stretch. */
  function renderAgents(p) {
    var box = $('ap-agents');
    if (!p || !(p.agents || []).length) {
      box.innerHTML = '<div class="empty padded">No rule bots are set up (settings.yaml, agents).</div>';
      return;
    }
    function cell(value, fmt, toned, label, cls) {
      return '<td class="num ' + (cls || '') + (toned && A.isNum(value) ? ' ' + A.tone(value) : '') + '" data-l="' + label + '">' +
        (A.isNum(value) ? fmt(value) : '—') + '</td>';
    }
    var rows = p.agents.slice().sort(function (a, b) { return (b.return_pct || 0) - (a.return_pct || 0); }).map(function (agent) {
      var open = agent.open.map(function (o) {
        return o.side ? (o.side === 'long' ? 'Long ' : 'Short ') + o.shares + ' ' + o.ticker + ' shares'
          : 'Holds ' + o.contracts + ' × ' + o.ticker + ' ' + o.strike + ' ' + o.option_type;
      });
      return '<tr><td class="main"><b>' + A.escapeHtml(agent.label) + '</b>' +
          (agent.about ? '<div class="sub about">' + A.escapeHtml(agent.about) + '</div>' : '') +
          (open.length ? '<div class="sub"><b>' + A.escapeHtml(open.join(' · ')) + '</b></div>' : '') +
          (typeof agent.enabled === 'boolean' ? '<div class="sub"><button type="button" class="btn small' + (agent.enabled ? '' : ' ghost') +
            '" data-bot="' + A.escapeHtml(agent.name) + '" data-on="' + (agent.enabled ? '1' : '0') + '" aria-pressed="' + agent.enabled +
            '">New trades: ' + (agent.enabled ? 'on' : 'off') + '</button></div>' : '') + '</td>' +
        cell(agent.return_pct, function (v) { return A.signedPct(v, 1); }, true, 'Return', 'key') +
        cell(A.isNum(agent.spy_pct) ? agent.return_pct - agent.spy_pct : null, points, false, 'vs SPY') +
        cell(agent.today, A.signedMoney, false, 'Today') +
        cell(agent.equity, function (v) { return A.money(v); }, false, 'Balance') +
        cell(agent.trades, String, false, 'Trades') +
        cell(agent.win_rate_pct, A.pct, false, 'Win rate') +
        cell(agent.avg_pnl, A.signedMoney, false, 'Per trade') + '</tr>';
    });
    box.innerHTML = '<table class="stack"><thead><tr><th>Bot</th><th class="num">Return</th><th class="num">vs SPY</th>' +
      '<th class="num">Today</th><th class="num">Balance</th><th class="num">Trades</th><th class="num">Win rate</th>' +
      '<th class="num">Per trade</th></tr></thead><tbody>' + rows.join('') + '</tbody></table>';
  }

  function loadAutopilot() {
    return A.get('/api/autopilot' + scopeQuery())
      .then(function (payload) {
        renderAutopilot(payload); renderPromotion(payload.promotion); renderAgents(payload.agents);
      })
      .catch(function (error) { fail($('ap-intents'), error); });
  }


  /* ---- ARMED / OPENED alerts ------------------------------------------ */

  /* Edge-triggered from the header poll, so an alert fires on whichever page
     is open - the whole point is catching it in time to mirror the trade. */
  var alerts = { sound: false, notify: false, push: false, ready: false, armed: [], openIds: [] };

  function loadAlertPrefs() {
    try {
      alerts.sound = localStorage.getItem('0dte-alert-sound') === '1';
      alerts.notify = localStorage.getItem('0dte-alert-notify') === '1';
    } catch (e) { /* ignore */ }
    renderAlertButtons();
  }

  function renderAlertButtons() {
    $('alert-sound').textContent = 'Sound: ' + (alerts.sound ? 'on' : 'off');
    $('alert-sound').classList.toggle('ghost', !alerts.sound);
    $('alert-notify').textContent = 'Notifications: ' +
      (alerts.notify ? (alerts.push ? 'on · push' : 'on · while open') : 'off');
    $('alert-notify').classList.toggle('ghost', !alerts.notify);
  }

  function beep() {
    if (!alerts.sound) { return; }
    try {
      var Ctx = window.AudioContext || window.webkitAudioContext;
      if (!Ctx) { return; }
      var ctx = new Ctx();
      [0, 0.18].forEach(function (offset) {
        var osc = ctx.createOscillator(), gain = ctx.createGain();
        osc.type = 'sine';
        osc.frequency.value = 880;
        gain.gain.setValueAtTime(0.0001, ctx.currentTime + offset);
        gain.gain.exponentialRampToValueAtTime(0.25, ctx.currentTime + offset + 0.01);
        gain.gain.exponentialRampToValueAtTime(0.0001, ctx.currentTime + offset + 0.14);
        osc.connect(gain); gain.connect(ctx.destination);
        osc.start(ctx.currentTime + offset);
        osc.stop(ctx.currentTime + offset + 0.16);
      });
      setTimeout(function () { ctx.close(); }, 800);
    } catch (e) { /* audio blocked until the page has been interacted with */ }
  }

  function systemNotification(title, message) {
    if (!alerts.notify || !window.Notification || Notification.permission !== 'granted') { return; }
    if (alerts.push && title !== 'Test alert') { return; }   // the server's push shows this one
    var options = { body: message, tag: title + message,
                    icon: '/icons/icon-192.png', badge: '/icons/icon-192.png' };
    function direct() { try { new Notification(title, options); } catch (e) { /* no-op */ } }
    // Android only shows notifications through the service worker; desktop
    // browsers accept either, so the worker is tried first everywhere.
    if (navigator.serviceWorker && navigator.serviceWorker.getRegistration) {
      navigator.serviceWorker.getRegistration().then(function (registration) {
        if (registration) { registration.showNotification(title, options); } else { direct(); }
      }).catch(direct);
    } else {
      direct();
    }
  }

  function fireAlert(title, message) {
    toast('<b>' + A.escapeHtml(title) + '</b> — ' + A.escapeHtml(message), 'good');
    beep();
    systemNotification(title, message);
  }

  function base64UrlToBytes(value) {
    var padded = value + '==='.slice((value.length + 3) % 4);
    var raw = atob(padded.replace(/-/g, '+').replace(/_/g, '/'));
    var bytes = new Uint8Array(raw.length);
    for (var i = 0; i < raw.length; i += 1) { bytes[i] = raw.charCodeAt(i); }
    return bytes;
  }

  function sameKey(buffer, bytes) {
    if (!buffer) { return false; }
    var existing = new Uint8Array(buffer);
    if (existing.length !== bytes.length) { return false; }
    for (var i = 0; i < bytes.length; i += 1) { if (existing[i] !== bytes[i]) { return false; } }
    return true;
  }

  /* Subscribe this device to the server's Web Push, so ARMED / OPENED arrive
     with the app closed. Resolves true when push is live, false when it isn't
     available here (then notifications still work while the app is open). A
     subscription made under an old server key is replaced, not reused. */
  var PUSH_TIMEOUT_MS = 15000;

  function enablePush() {
    if (!navigator.serviceWorker) { return Promise.resolve(false); }
    // Registering with the push service can stall indefinitely when it's
    // unreachable; give up after a while and fall back to in-app alerts.
    var timeout = new Promise(function (resolve) {
      setTimeout(function () { resolve(false); }, PUSH_TIMEOUT_MS);
    });
    return Promise.race([subscribePush(), timeout]);
  }

  function subscribePush() {
    return A.get('/api/push/key').then(function (info) {
      if (!info.available) { return false; }
      var key = base64UrlToBytes(info.public_key);
      return navigator.serviceWorker.ready.then(function (registration) {
        if (!registration.pushManager) { return false; }
        return registration.pushManager.getSubscription().then(function (existing) {
          if (existing && sameKey(existing.options && existing.options.applicationServerKey, key)) {
            return existing;
          }
          var cleared = existing ? existing.unsubscribe() : Promise.resolve();
          return cleared.then(function () {
            return registration.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: key });
          });
        }).then(function (subscription) {
          return A.post('/api/push/subscribe', { subscription: subscription.toJSON() })
            .then(function () { return true; });
        });
      });
    }).catch(function (error) {
      console.warn('push subscription failed', error);
      return false;
    });
  }

  function disablePush() {
    if (!navigator.serviceWorker) { return Promise.resolve(); }
    return navigator.serviceWorker.ready.then(function (registration) {
      if (!registration.pushManager) { return null; }
      return registration.pushManager.getSubscription();
    }).then(function (subscription) {
      if (!subscription) { return null; }
      var endpoint = subscription.endpoint;
      return subscription.unsubscribe().then(function () {
        return A.post('/api/push/unsubscribe', { endpoint: endpoint });
      });
    }).catch(function (error) { console.warn('push unsubscribe failed', error); });
  }

  function isIOS() {
    return /iPad|iPhone|iPod/.test(navigator.userAgent) ||
      (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
  }

  function isInstalled() {
    return window.navigator.standalone === true ||
      (window.matchMedia && window.matchMedia('(display-mode: standalone)').matches);
  }

  /* Why notifications can't be turned on here, or null if they can. The two
     phone-specific causes get their own message, since the fix differs. */
  function notificationBlocker() {
    if (!window.isSecureContext) {
      return 'Notifications need HTTPS. Open the app at its https://….ts.net address ' +
        '(see SETUP.md, "tailscale serve"). The sound alert works without it.';
    }
    if (isIOS() && !isInstalled()) {
      return 'On iPhone, first tap Share → Add to Home Screen, then turn notifications on ' +
        'from the installed app.';
    }
    if (!window.Notification) { return 'This browser has no notification support.'; }
    return null;
  }

  function checkAlerts(autopilot) {
    var armed = (autopilot.armed || []).map(function (row) { return row.ticker; });
    var openIds = (autopilot.auto_open || []).map(function (row) { return row.id; });
    if (alerts.ready) {
      (autopilot.armed || []).forEach(function (row) {
        if (alerts.armed.indexOf(row.ticker) < 0) {
          fireAlert(row.ticker + ': ready to buy',
            'The autopilot would buy ' + row.lean + 's now (' + A.pct(row.confidence_pct) + ').');
        }
      });
      (autopilot.auto_open || []).forEach(function (row) {
        if (alerts.openIds.indexOf(row.id) < 0) {
          fireAlert(row.ticker + ': bought', 'The autopilot bought the ' + row.strike + ' ' + row.option_type + '.');
        }
      });
    }
    alerts.armed = armed;
    alerts.openIds = openIds;
    alerts.ready = true;
  }

  /* ---- wallet settings -------------------------------------------------- */

  function wireWalletSettings() {
    $('wallet-settings-btn').addEventListener('click', function () {
      var panel = $('wallet-settings');
      panel.hidden = !panel.hidden;
      this.setAttribute('aria-expanded', String(!panel.hidden));
      if (!panel.hidden && !$('bal-input').value) { $('bal-input').value = Math.round((state.balance || 0) * 100) / 100; }
    });

    function setBalance(value) {
      A.post('/api/wallet/balance', { balance: value }).then(function (wallet) {
        state.balance = wallet.balance;
        $('bal-input').value = wallet.balance;
        toast('Balance set to ' + A.money(wallet.balance, 2), 'good');
        loadOverview();
      }).catch(function (error) { toast(A.escapeHtml(error.message), 'bad'); });
    }

    function askBalance(value) {
      ask('Change the paper balance?', 'It goes from ' + A.money(state.balance, 2) + ' to ' + A.money(value, 2) +
        '. The app does not keep the old balance.', 'Change balance').then(function (yes) { if (yes) { setBalance(value); } });
    }

    $('bal-set').addEventListener('click', function () {
      if ($('bal-input').value === '') { toast('Enter a balance first.', 'bad'); return; }
      askBalance(Number($('bal-input').value));
    });
    $('bal-reset').addEventListener('click', function () {
      askBalance(state.startingBalance || 10000);
    });
    $('hist-clear').addEventListener('click', function () {
      ask('Delete the trade history?', 'Every closed trade record is deleted for good. Open trades and the balance stay as they are.',
        'Delete history').then(function (yes) {
        if (!yes) { return; }
        A.post('/api/wallet/clear-history', {}).then(function () {
          toast('Trade history cleared.', 'good');
          loadTradeHistory();
          loadCalendar();
        }).catch(function (error) { toast(A.escapeHtml(error.message), 'bad'); });
      });
    });
  }

  /* ---- tuning page ------------------------------------------------------ */

  function accuracyTable(rows, firstHeader, cells) {
    if (!rows.length) { return '<div class="empty" style="padding:0 17px 16px">Not enough graded calls yet.</div>'; }
    return '<table><thead><tr><th>' + firstHeader + '</th>' +
      cells.map(function (cell) { return '<th class="num">' + cell.header + '</th>'; }).join('') +
      '</tr></thead><tbody>' + rows.map(function (row) {
        return '<tr><td>' + cells[0].first(row) + '</td>' +
          cells.map(function (cell) { return '<td class="num">' + cell.value(row) + '</td>'; }).join('') +
          '</tr>';
      }).join('') + '</tbody></table>';
  }

  function renderCalibration(payload) {
    state.calibrationEnabled = payload.enabled;
    qa('#cal-toggle button').forEach(function (button) {
      var on = (button.dataset.enabled === '1') === payload.enabled;
      button.classList.toggle('on', on);
      button.classList.toggle('no', on && !payload.enabled);
    });
    $('cal-status').innerHTML =
      'Last run: <b>' + A.escapeHtml(payload.last_run ? A.day(payload.last_run) : 'never') + '</b> · learning rate ' +
      A.pct(payload.learning_rate_pct) + '/day · graded ' + payload.graded_count.toLocaleString('en-US') +
      ' calls at ' + payload.horizon_minutes + ' min' + sinceText(payload) +
      (A.isNum(payload.overall_accuracy_pct) ? ' (' + A.pct(payload.overall_accuracy_pct) + ' right)' : '') +
      (A.isNum(payload.window_days) ? ' · signals over ' + payload.window_days + ' days' : '') +
      ' · auto-inverted for ' + A.escapeHtml(payload.ticker) + ': ' +
      (payload.inversions.length
        ? payload.inversions.map(function (row) { return A.escapeHtml(row.name); }).join(', ')
        : 'none');

    $('cal-events').innerHTML = payload.events.length
      ? '<table><thead><tr><th>When</th><th>Ticker</th><th>Action</th><th>Detail</th></tr></thead><tbody>' +
        payload.events.map(function (event) {
          return '<tr><td class="num">' + A.escapeHtml(A.day(event.when)) + '</td>' +
            '<td class="tkcell">' + A.escapeHtml(event.ticker) + '</td>' +
            '<td>' + A.escapeHtml(event.action.charAt(0).toUpperCase() + event.action.slice(1)) + '</td>' +
            '<td>' + A.escapeHtml(event.detail.replace(/^(\d+) band\(s\)$/, function (_, n) { return n + (n === '1' ? ' band' : ' bands'); })) + '</td></tr>';
        }).join('') + '</tbody></table>'
      : '<div class="empty" style="padding:0 17px 16px">No calibration adjustments yet.</div>';

    $('cal-bands').innerHTML = accuracyTable(payload.confidence_bands, 'Predicted', [
      { header: 'Graded', first: function (row) { return A.escapeHtml(row.band); },
        value: function (row) { return row.count.toLocaleString('en-US'); } },
      { header: 'Observed', value: function (row) { return A.pct(row.observed_accuracy_pct); } }
    ]);

    $('cal-categories').innerHTML = accuracyTable(payload.categories, 'Signal', [
      { header: 'Weight',
        first: function (row) {
          return '<span title="' + A.escapeHtml(row.description) + '">' + A.escapeHtml(row.name) +
            (row.inverted ? ' <span class="badge b-mut">inverted</span>' : '') + '</span>';
        },
        value: function (row) { return A.pct(row.weight_pct); } },
      { header: 'Graded', value: function (row) { return row.graded.toLocaleString('en-US'); } },
      { header: 'Independent', value: function (row) { return row.independent === null || row.independent === undefined ? '—' : row.independent; } },
      { header: 'Accuracy', value: function (row) { return A.pct(row.accuracy_pct); } }
    ]);

    var context = payload.context;
    $('cal-context').innerHTML = [
      ['By time of day (ET)', context.time_of_day],
      ['By volatility regime', context.volatility],
      ['By signal persistence', context.streak]
    ].map(function (pair) {
      var rows = pair[1];
      return '<div class="ctx"><h4>' + A.escapeHtml(pair[0]) + '</h4>' +
        (rows.length
          ? rows.map(function (row) {
              return '<div class="row"><span>' + A.escapeHtml(row.label) + ' · ' + row.graded.toLocaleString('en-US') +
                ' graded</span><b>' + A.pct(row.accuracy_pct) + '</b></div>';
            }).join('')
          : '<div class="row"><span>Not enough graded calls yet.</span></div>') + '</div>';
    }).join('');

    var suggestion = payload.suggestion;
    // nothing to apply when the suggestion equals the current weights
    $('weights-apply').disabled = !(suggestion && suggestion.changes);
    $('weights-revert').disabled = !(suggestion && suggestion.applied_at);
    if (!suggestion) {
      $('cal-weights').innerHTML = '<div class="empty">No category has ' + payload.min_graded +
        ' independent graded calls yet — weights stay at the config defaults until one does.</div>';
      $('cal-weights-sub').textContent = '';
    } else {
      $('cal-weights').innerHTML =
        '<table><thead><tr><th>Signal</th><th class="num">Current</th><th class="num">Suggested</th>' +
        '<th class="num">Independent calls</th></tr></thead><tbody>' +
        suggestion.rows.map(function (row) {
          // a signal is only reweighted once it has min_graded independent calls
          var calls = row.eligible ? String(row.independent)
            : row.independent + ' of ' + payload.min_graded;
          return '<tr><td>' + A.escapeHtml(row.name) + '</td>' +
            '<td class="num">' + A.pct(row.current_pct) + '</td>' +
            '<td class="num">' + A.pct(row.suggested_pct) + '</td>' +
            '<td class="num"' + (row.eligible ? '' : ' style="color:var(--muted)"') + '>' +
              calls + '</td></tr>';
        }).join('') + '</tbody></table>' +
        (suggestion.note ? '<div class="banner info" style="margin:12px 17px 16px">' +
          A.escapeHtml(suggestion.note) + '</div>' : '');
      $('cal-weights-sub').textContent = 'Applies to ' + payload.ticker + ' only — each ticker ' +
        'keeps its own weights. Currently: ' + suggestion.source +
        (suggestion.applied_at ? ' (applied ' + when(suggestion.applied_at) + ')' : '') +
        '. The worker picks changes up on its next cycle.';
    }

    var candidates = payload.inversion_candidates || [];
    $('cal-candidates').hidden = !candidates.length;
    if (candidates.length) {
      $('cal-candidates').innerHTML = '<b>Consider inverting:</b> ' +
        candidates.map(function (row) { return A.escapeHtml(row.name); }).join(', ') +
        ' — reliably wrong over enough graded calls that the opposite of the call has been ' +
        'the better bet. Self-calibration does this on its own when it is on.';
    }
  }

  function loadCalibration() {
    if (!state.ticker) { return Promise.resolve(); }
    return A.get('/api/calibration/' + state.ticker).then(renderCalibration)
      .catch(function (error) { fail($('cal-events'), error); });
  }

  function wireTuning() {
    $('cal-toggle').addEventListener('click', function (event) {
      var button = event.target.closest('button[data-enabled]');
      if (!button) { return; }
      var enabled = button.dataset.enabled === '1';
      if (enabled === state.calibrationEnabled) { return; }
      A.post('/api/calibration/enabled', { enabled: enabled }).then(function () {
        toast('Auto-calibration ' + (enabled ? 'on' : 'off') + '.', 'good');
        loadCalibration();
      }).catch(function (error) { toast(A.escapeHtml(error.message), 'bad'); });
    });

    $('cal-revert').addEventListener('click', function () {
      ask('Undo all adjustments?', 'Every weight change, flipped signal and confidence correction the app made by itself is cleared, ' +
        'for all tickers.', 'Undo all').then(function (yes) {
        if (!yes) { return; }
        A.post('/api/calibration/revert', {}).then(function () {
          toast('All adjustments undone, for all tickers.', 'good');
          loadCalibration();
        }).catch(function (error) { toast(A.escapeHtml(error.message), 'bad'); });
      });
    });

    function weights(action) {
      A.post('/api/weights/' + state.ticker, { action: action }).then(function (payload) {
        renderCalibration(payload);
        toast(action === 'apply' ? 'Weights applied to ' + state.ticker + '.'
          : state.ticker + ' reverted to config defaults.', 'good');
      }).catch(function (error) { toast(A.escapeHtml(error.message), 'bad'); });
    }
    $('weights-apply').addEventListener('click', function () { weights('apply'); });
    $('weights-revert').addEventListener('click', function () { weights('revert'); });
  }

  function wireAlerts() {
    $('alert-sound').addEventListener('click', function () {
      alerts.sound = !alerts.sound;
      try { localStorage.setItem('0dte-alert-sound', alerts.sound ? '1' : '0'); } catch (e) { /* ignore */ }
      renderAlertButtons();
      if (alerts.sound) { beep(); }   // also unlocks audio for later, unprompted alerts
    });

    $('alert-notify').addEventListener('click', function () {
      var blocker = notificationBlocker();
      if (blocker) { toast(A.escapeHtml(blocker), 'bad'); return; }
      if (alerts.notify) {
        alerts.notify = false;
        alerts.push = false;
        disablePush();
      } else {
        Notification.requestPermission().then(function (permission) {
          alerts.notify = permission === 'granted';
          if (!alerts.notify) { toast('Notifications were blocked in the browser.', 'bad'); }
          try { localStorage.setItem('0dte-alert-notify', alerts.notify ? '1' : '0'); } catch (e) { /* ignore */ }
          renderAlertButtons();
          if (!alerts.notify) { return; }
          enablePush().then(function (live) {
            alerts.push = live;
            renderAlertButtons();
            toast(live ? 'Notifications on — pushed to this device even with the app closed.'
              : 'Notifications on while the app is open (push isn\'t available here).', 'good');
          });
        });
        return;
      }
      try { localStorage.setItem('0dte-alert-notify', '0'); } catch (e) { /* ignore */ }
      renderAlertButtons();
    });

    $('alert-test').addEventListener('click', function () {
      if (!alerts.push) {
        fireAlert('Test alert', 'if you heard a sound (and saw a popup, if enabled), you are set.');
        return;
      }
      // local toast + sound, and the notification itself via the push service,
      // which proves the whole server -> phone chain
      toast('<b>Test alert</b> — sent through the push service…', 'good');
      beep();
      A.post('/api/push/test', {}).then(function (result) {
        toast('Pushed to ' + result.sent + ' device' + (result.sent === 1 ? '' : 's') +
          (result.failed ? ' · ' + result.failed + ' failed' : ''), result.sent ? 'good' : 'bad');
      }).catch(function (error) { toast(A.escapeHtml(error.message), 'bad'); });
    });
  }

  /* ---- live updates: SSE, with the poll as a fallback ------------------- */

  function connectStream() {
    if (!window.EventSource) { return; }
    var source;
    try { source = new EventSource('/api/stream'); } catch (e) { return; }
    source.addEventListener('changed', function () {
      state.streaming = true;
      loadOverview().then(loadPage);
    });
    source.onopen = function () { state.streaming = true; };
    source.onerror = function () {
      // EventSource retries on its own; the slow poll covers the gap meanwhile
      state.streaming = false;
    };
  }

  /* ---- wiring ----------------------------------------------------------- */

  function wire() {
    $('nav').addEventListener('click', function (event) {
      var link = event.target.closest('a[data-p]');
      if (!link) { return; }
      event.preventDefault();
      openPage(link.dataset.p);
    });

    // every other link or button that opens a page
    document.addEventListener('click', function (event) {
      var link = event.target.closest('[data-go]');
      if (!link) { return; }
      event.preventDefault();
      goTo(link);
    });

    $('home-sort').addEventListener('click', function (event) {
      var button = event.target.closest('button[data-sort]');
      if (!button || !state.home) { return; }
      state.homeSort = button.dataset.sort;
      renderHomeBots();
    });

    $('pt-ticker').addEventListener('change', function () { selectTicker(this.value); });

    $('senti').addEventListener('click', function (event) {
      var button = event.target.closest('button[data-tk]');
      if (!button) { return; }
      // stay on the current page - it reloads for the picked ticker
      if (SCOPED_PAGES.indexOf(state.page) >= 0 && state.scope === 'all') {
        selectTicker(button.dataset.tk, true);
        setScope('ticker');
      } else { selectTicker(button.dataset.tk); }
    });

    // "All" in the ticker picker, plus the "show all" link in the positions note
    document.addEventListener('click', function (event) {
      var button = event.target.closest('button[data-scope]');
      if (button) { setScope(button.dataset.scope); }
    });

    $('lab-era').addEventListener('click', function (event) {
      var button = event.target.closest('button[data-era]');
      if (!button) { return; }
      state.labEra = button.dataset.era === 'delayed' ? 'delayed' : 'honest';
      loadLab();
    });

    $('range-pills').addEventListener('click', function (event) {
      var button = event.target.closest('button[data-range]');
      if (!button) { return; }
      state.range = button.dataset.range;
      qa('#range-pills button').forEach(function (b) { b.classList.toggle('on', b === button); });
      loadHistory();
    });

    $('pt-buy').addEventListener('click', placeTrade);
    $('pt-type').addEventListener('change', function () {
      state.pendingAmountEdit = true;   // stop the poll from re-picking the lean
      refreshQuote(true);
    });
    $('pt-amount').addEventListener('input', function () {
      state.pendingAmountEdit = true;
      refreshQuote(true);
    });
    $('pt-chips').addEventListener('click', function (event) {
      var button = event.target.closest('button');
      if (!button) { return; }
      var amount = button.dataset.amt
        ? Number(button.dataset.amt)
        : Math.round((state.balance || 0) * Number(button.dataset.pct) / 100);
      $('pt-amount').value = amount;
      state.pendingAmountEdit = true;
      refreshQuote(true);
    });

    $('positions').addEventListener('click', function (event) {
      var button = event.target.closest('.closebtn');
      if (!button) { return; }
      var id = button.closest('tr').dataset.id;
      button.disabled = true;
      A.post('/api/position/' + id + '/close', {}).then(function (result) {
        toast(A.escapeHtml(result.message), 'good');
        renderPositions(result.positions);
        loadOverview();
        loadTradeHistory();
        loadCalendar();
      }).catch(function (error) {
        toast(A.escapeHtml(error.message), 'bad');
        button.disabled = false;
      });
    });

    $('positions').addEventListener('change', function (event) {
      var select = event.target.closest('select[data-target]');
      if (!select) { return; }
      var row = select.closest('tr');
      // send only the one that changed, so the other can't be lost
      var change = {};
      change[select.dataset.target === 'profit' ? 'profit_target_pct' : 'stop_loss_pct'] =
        select.value === '' ? null : Number(select.value);
      A.post('/api/position/' + row.dataset.id + '/targets', change).then(function () {
        select.classList.toggle('set', select.value !== '');
        toast('Exit targets updated.', 'good');
      }).catch(function (error) { toast(A.escapeHtml(error.message), 'bad'); });
    });

    $('ap-mode').addEventListener('click', function (event) {
      var button = event.target.closest('button[data-mode]');
      if (!button || button.dataset.mode === state.autopilotMode) { return; }
      A.post('/api/autopilot/mode', { mode: button.dataset.mode }).then(function () {
        loadAutopilot();      // re-fetch with the page's ticker scope
        loadOverview();
        toast('Autopilot: ' + A.escapeHtml(button.textContent), 'good');
      }).catch(function (error) { toast(A.escapeHtml(error.message), 'bad'); });
    });

    $('ap-agents').addEventListener('click', function (event) {
      var button = event.target.closest('button[data-bot]');
      if (!button) { return; }
      var on = button.dataset.on !== '1';
      button.disabled = true;
      A.post('/api/bots/' + encodeURIComponent(button.dataset.bot) + '/enabled', { enabled: on }).then(function () {
        loadAutopilot();
        toast('New trades: ' + (on ? 'on' : 'off'), 'good');
      }).catch(function (error) {
        toast(A.escapeHtml(error.message), 'bad');
        button.disabled = false;
      });
    });

    $('cal-prev').addEventListener('click', function () { shiftMonth(-1); });
    $('cal-next').addEventListener('click', function () { shiftMonth(1); });
    $('cal-now').addEventListener('click', function () {
      state.calendar = { year: null, month: null };
      loadCalendar();
    });
  }

  function boot() {
    initTheme();
    wire();
    wireWalletSettings();
    wireTuning();
    wireAlerts();
    loadAlertPrefs();
    if ('serviceWorker' in navigator) {
      navigator.serviceWorker.register('/sw.js').catch(function (error) {
        console.warn('service worker not registered', error);
      });
      // a tapped notification asks an already-open window to switch page
      navigator.serviceWorker.addEventListener('message', function (event) {
        if (event.data && event.data.page && isPage(event.data.page)) {
          openPage(event.data.page);
        }
      });
      if (alerts.notify && window.Notification && Notification.permission === 'granted') {
        enablePush().then(function (live) { alerts.push = live; renderAlertButtons(); });
      }
    }
    try {
      state.ticker = localStorage.getItem('0dte-ticker') || null;
      if (localStorage.getItem('0dte-scope') === 'ticker') { state.scope = 'ticker'; }
      var bots = localStorage.getItem('0dte-bots');
      if (BOTS_PAGES.indexOf(bots) >= 0) { state.botsPage = bots; }
      var page = sessionStorage.getItem('0dte-page');
      if (page && isPage(page)) { state.page = page; }
    } catch (e) { /* ignore */ }
    var linked = window.location.hash.replace('#', '');
    if (linked && isPage(linked)) {
      state.page = linked;
    }
    // Back, Forward, or a link to #page typed or tapped while the app is open
    window.addEventListener('popstate', function () {
      var page = window.location.hash.replace('#', '') || 'home';
      if (isPage(page) && page !== state.page) { showPage(page); }
    });
    if (state.ticker) { selectTicker(state.ticker, true); }
    showPage(state.page, true);
    history.replaceState(null, '', '#' + state.page);
    connectStream();
    // With the stream connected this is only a safety net; without it, it is
    // the update mechanism.
    A.poll(function () {
      if (state.streaming && Date.now() - (state.lastPoll || 0) < SLOW_POLL_MS) { return; }
      state.lastPoll = Date.now();
      loadOverview().then(loadPage);
    }, POLL_MS);
  }

  boot();
})();
