/* The day board. One job: decide where each serving goes.
   Spec: docs/superpowers/specs/2026-12-30-day-board-design.md */
(() => {
  'use strict';

  const MEALS = ['breakfast', 'lunch', 'snack', 'dinner'];
  const $ = id => document.getElementById(id);
  const state = {board: null, undo: null, busy: false, armed: null, justDragged: false};

  // ---------- helpers ----------
  const fmt = n => String(Math.round(n * 100) / 100);
  const dayOf = iso => new Date(iso + 'T12:00:00');
  const short = iso => dayOf(iso).toLocaleDateString(
    'en-US', {weekday: 'short', month: 'short', day: 'numeric'});
  function addDays(iso, n) {
    const d = dayOf(iso);
    d.setDate(d.getDate() + n);
    return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') +
      '-' + String(d.getDate()).padStart(2, '0');
  }
  function el(tag, props, ...kids) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(props || {})) {
      if (key === 'class') node.className = value;
      else if (key === 'text') node.textContent = value;
      else if (typeof value === 'function') node[key] = value;
      else node.setAttribute(key, value);
    }
    for (const kid of kids) if (kid) node.append(kid);
    return node;
  }

  // ---------- server ----------
  async function api(path, options) {
    const resp = await fetch(path, options);
    const body = await resp.json().catch(() => ({}));
    if (!resp.ok) throw new Error(body.error || body.reason || 'Something went wrong.');
    return body;
  }
  const send = (method, path, data) => api(path, {
    method, headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(data || {})});

  async function load(start) {
    try {
      state.board = await api('/api/day-board' +
        (start ? '?start=' + encodeURIComponent(start) : ''));
    } catch (err) {
      say("Couldn't load the plan. " + err.message, true);
      return;
    }
    // Keep the address honest, but never pin "today" to a date: a tab left
    // open overnight should open on the new today.
    const url = new URL(location.href);
    url.searchParams.delete('week');
    if (state.board.start === state.board.today) url.searchParams.delete('start');
    else url.searchParams.set('start', state.board.start);
    history.replaceState(null, '', url);
    render();
  }

  function say(text, isError) {
    $('db-status-text').textContent = text;
    $('db-status').classList.toggle('is-error', Boolean(isError));
    $('db-undo').hidden = Boolean(isError) || !state.undo;
  }
  function setBusy(on) {
    state.busy = on;
    $('board').classList.toggle('is-busy', on);
  }

  // ---------- render ----------
  function pill(cook, date) {
    const freeze = cook.keeps === 'freeze';
    const wrap = el('span', {class: 'db-tile-wrap'});
    wrap.append(el('button', {
      class: 'db-pill' + (freeze ? ' is-left' : ''), type: 'button',
      'data-kind': 'pile', 'data-cook': cook.id, 'data-count': cook.left,
      'data-date': date || '',
      text: freeze ? '+' + fmt(cook.left) + ' left' : fmt(cook.left) + ' on hand'}));
    if (freeze) {
      wrap.append(el('button', {class: 'db-freeze', type: 'button',
                                'data-freeze': cook.id, text: 'Freeze'}));
    }
    return wrap;
  }

  function tile(t) {
    const cook = state.board.cooks[t.cook_id];
    const wrap = el('div', {class: 'db-tile-wrap'});
    const button = el('button', {
      class: 'db-tile' + (t.cooked ? ' is-cooked' : '') + (t.count > 0 ? '' : ' is-empty'),
      type: 'button', 'data-kind': 'tile', 'data-cook': t.cook_id,
      'data-date': t.date, 'data-meal': t.meal, 'data-count': t.count,
      'aria-label': `${t.recipe}, ${t.meal}` + (t.cook_day ? ', cook day' : '') +
        (t.cooked ? ', cooked' : '')});
    button.append(el('span', {class: 'db-meal', text: t.meal}));
    const name = el('span', {class: 'db-name', text: (t.cook_day ? '🍳 ' : '') + t.recipe});
    if (t.count > 1) name.append(el('span', {class: 'db-count', text: ' ×' + fmt(t.count)}));
    button.append(name);
    wrap.append(button);
    if (t.pile) wrap.append(pill(cook, t.date));
    return wrap;
  }

  function legacyTile(meal) {
    const node = el('span', {class: 'db-tile is-legacy'});
    node.append(el('span', {class: 'db-meal', text: meal.meal}));
    node.append(el('span', {class: 'db-name', text: meal.name}));
    return node;
  }

  function dayRow(day) {
    const b = state.board;
    const isToday = day.date === b.today;
    const row = el('section', {
      class: 'db-row' + (isToday ? ' is-today' : ''),
      'data-drop': 'day', 'data-date': day.date, 'aria-label': short(day.date)});
    row.append(el('div', {class: 'db-day'},
      el('strong', {text: isToday ? 'Today' : day.day.slice(0, 3)}),
      el('span', {text: dayOf(day.date).toLocaleDateString(
        'en-US', {month: 'short', day: 'numeric'})})));
    const tiles = el('div', {class: 'db-tiles'});
    for (const t of day.tiles) tiles.append(tile(t));
    for (const meal of day.legacy_meals) tiles.append(legacyTile(meal));
    if (day.legacy_meals.length) {
      tiles.append(el('a', {class: 'db-btn',
                            href: '/meal-planner?view=grid&week=' + day.week,
                            text: 'Edit in Grid'}));
    }
    if (!day.tiles.length && !day.legacy_meals.length) {
      tiles.append(el('span', {class: 'db-empty', text: 'Nothing planned'}));
    }
    row.append(tiles);
    return row;
  }

  function onHandRow() {
    const b = state.board;
    if (!b.on_hand.length) return null;
    const row = el('section', {class: 'db-row db-onhand',
                               'aria-label': 'On hand from earlier'});
    row.append(el('div', {class: 'db-day'},
      el('strong', {text: 'On hand'}), el('span', {text: 'from earlier'})));
    const tiles = el('div', {class: 'db-tiles'});
    for (const id of b.on_hand) {
      const cook = b.cooks[id];
      const wrap = el('div', {class: 'db-tile-wrap'});
      wrap.append(el('span', {class: 'db-name', text: cook.recipe}));
      wrap.append(pill(cook, ''));
      tiles.append(wrap);
    }
    row.append(tiles);
    return row;
  }

  function render() {
    const b = state.board;
    window.KO_BOARD.week = b.days[0].week;       // what the tell-it bar reads
    $('db-label').textContent = b.label;
    $('db-grid').href = '/meal-planner?view=grid&week=' + b.days[0].week;
    $('db-freezer-count').textContent = fmt(b.freezer.count);
    const rows = $('db-rows');
    rows.replaceChildren();
    const onHand = onHandRow();
    if (onHand) rows.append(onHand);
    for (const day of b.days) rows.append(dayRow(day));
  }

  // ---------- moves ----------

  // ---------- sheets ----------

  // ---------- add meal ----------

  // ---------- wiring ----------
  $('db-prev').addEventListener('click', () => load(state.board.prev));
  $('db-next').addEventListener('click', () => load(state.board.next));
  $('db-today').addEventListener('click', () => load(''));

  // The tell-it bar says when it changed something.
  window.addEventListener('kitchenos:changed', event => {
    if (!state.board) return;
    event.preventDefault();
    state.undo = null;
    load(state.board.start);
  });

  load((window.KO_BOARD || {}).start || '');
})();
