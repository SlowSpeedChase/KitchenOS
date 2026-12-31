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
  function sourceOf(node) {
    const cook_id = Number(node.dataset.cook);
    if (node.dataset.kind === 'pile') {
      return {kind: 'pile', cook_id, left: Number(node.dataset.count),
              date: node.dataset.date || null};
    }
    return {kind: 'tile', cook_id, date: node.dataset.date, meal: node.dataset.meal,
            count: Number(node.dataset.count)};
  }

  async function move(source, target, count) {
    if (state.busy) return;
    setBusy(true);
    const body = {
      source: {kind: source.kind, cook_id: source.cook_id,
               date: source.date, meal: source.meal},
      target, start: state.board.start};
    if (count != null) body.count = count;
    try {
      const board = await send('POST', '/api/day-board/move', body);
      state.board = board;
      state.undo = board.undo;
      render();
      say(board.undo.label);
    } catch (err) {
      // A TypeError is the network, not the server: nothing reached the ledger.
      say(err instanceof TypeError ? "Couldn't save. Nothing moved." : err.message, true);
      await load(state.board.start);
    } finally {
      setBusy(false);
    }
  }

  async function undo() {
    if (!state.undo || state.busy) return;
    const id = state.undo.command_id;
    state.undo = null;
    setBusy(true);
    try {
      await send('POST', `/api/command/${id}/undo`);
      await load(state.board.start);
      say('Undone.');
    } catch (err) {
      await load(state.board.start);
      say(err instanceof TypeError ? "Couldn't reach KitchenOS. Nothing changed."
                                   : "Can't undo: this meal changed since.", true);
    } finally {
      setBusy(false);
    }
  }

  // Where a source goes. Drags and the tap sheet both end here.
  function place(source, dest, point) {
    let target;
    if (dest.zone === 'day') target = {kind: 'day', date: dest.date};
    else if (dest.zone === 'later') {
      target = {kind: 'day', date: addDays(source.date || state.board.today, 7)};
    } else target = {kind: dest.zone};                 // freezer, bin, pile
    if (source.kind === 'tile') {
      if (target.kind === 'day' && target.date === source.date) return;
      if (target.kind !== 'day' && !(source.count > 0)) {
        say('Nothing on this tile to move.', true);
        return;
      }
      move(source, target);
      return;
    }
    if (source.left <= 1) {
      move(source, target, source.left);
      return;
    }
    askHowMany(source, target, dest.zone === 'day', point);
  }

  function choice(label, onClick) {
    return el('button', {class: 'db-btn', type: 'button', text: label, onclick: onClick});
  }

  function closeBubble() {
    const bubble = $('db-bubble');
    if (bubble) bubble.remove();
  }

  // How many servings of a pile go to `target`. `onDay` is true for a visible
  // day: only there is "1 a day" offered, and only there is 1 the default.
  function askHowMany(source, target, onDay, point) {
    closeBubble();
    const left = source.left;
    const half = Math.floor(left / 2);
    const options = [{n: 1, label: '1'}];
    if (left > 2) options.push({n: 2, label: '2'});
    if (half > 2) options.push({n: half, label: 'Half · ' + fmt(half)});
    options.push({n: left, label: 'All · ' + fmt(left)});

    const bubble = el('div', {class: 'db-bubble', id: 'db-bubble', role: 'dialog',
                              'aria-label': 'How many servings?'});
    bubble.append(el('p', {text: 'How many?'}));
    const preferred = onDay ? 1 : left;
    for (const option of options) {
      const button = choice(option.label, () => {
        closeBubble();
        move(source, target, option.n);
      });
      if (option.n === preferred) button.classList.add('is-default');
      bubble.append(button);
    }
    if (onDay) {
      const dates = state.board.dates.filter(d => d >= target.date)
        .slice(0, Math.floor(left));
      if (dates.length > 1) {
        bubble.append(choice(`1 a day · ${dates.length} days`, () => {
          closeBubble();
          move(source, {kind: 'spread', dates});
        }));
      }
    }
    bubble.append(choice('Cancel', closeBubble));
    document.body.append(bubble);

    const width = bubble.offsetWidth, height = bubble.offsetHeight;
    bubble.style.left =
      Math.max(8, Math.min(point.x - width / 2, innerWidth - width - 8)) + 'px';
    bubble.style.top = (point.y + height + 16 > innerHeight
      ? Math.max(8, point.y - height - 12) : point.y + 12) + 'px';
    const first = bubble.querySelector('.is-default');
    if (first) first.focus();
  }

  function onRowsClick(e) {
    if (state.justDragged || state.busy) return;
    if (state.armed) {
      const day = e.target.closest('[data-drop="day"]');
      if (!day) return;
      const run = state.armed.run;
      disarm();
      run(day.dataset.date);
      return;
    }
    const freeze = e.target.closest('[data-freeze]');
    if (freeze) {
      const cook = state.board.cooks[freeze.dataset.freeze];
      move({kind: 'pile', cook_id: cook.id}, {kind: 'freezer'}, cook.left);
      return;
    }
    const node = e.target.closest('[data-kind]');
    if (node) openSheet(sourceOf(node));
  }

  // Pointer Events, no library. A press that travels 6 px is a drag; less is a tap.
  let drag = null;
  function onDown(e) {
    if ($('db-bubble') && !e.target.closest('#db-bubble')) closeBubble();
    if (state.busy || state.armed || e.button > 0 || !state.board) return;
    const node = e.target.closest('[data-kind]');
    if (!node) return;
    drag = {node, id: e.pointerId, x0: e.clientX, y0: e.clientY,
            moved: false, over: null, ghost: null};
  }
  function onMove(e) {
    if (!drag || e.pointerId !== drag.id) return;
    if (!drag.moved) {
      if (Math.hypot(e.clientX - drag.x0, e.clientY - drag.y0) < 6) return;
      drag.moved = true;
      drag.ghost = drag.node.cloneNode(true);
      drag.ghost.classList.add('db-ghost');
      drag.ghost.removeAttribute('data-kind');
      drag.ghost.setAttribute('aria-hidden', 'true');
      document.body.append(drag.ghost);
      drag.node.classList.add('is-dragging');
      document.body.classList.add('db-dragging');
    }
    e.preventDefault();
    drag.ghost.style.transform = `translate(${e.clientX}px, ${e.clientY}px)`;
    const under = document.elementFromPoint(e.clientX, e.clientY);
    const zone = under ? under.closest('[data-drop]') : null;
    if (zone !== drag.over) {
      if (drag.over) drag.over.classList.remove('is-over');
      if (zone) zone.classList.add('is-over');
      drag.over = zone;
    }
  }
  function endDrag() {
    if (!drag) return null;
    const done = drag;
    drag = null;
    if (done.ghost) done.ghost.remove();
    if (done.over) done.over.classList.remove('is-over');
    done.node.classList.remove('is-dragging');
    document.body.classList.remove('db-dragging');
    return done;
  }
  function onUp(e) {
    if (!drag || e.pointerId !== drag.id) return;
    const done = endDrag();
    if (!done.moved) return;                     // a tap: the click handler has it
    // The click that follows a mouse drag must not open the sheet.
    state.justDragged = true;
    setTimeout(() => { state.justDragged = false; }, 0);
    if (!done.over) return;
    place(sourceOf(done.node),
          {zone: done.over.dataset.drop, date: done.over.dataset.date},
          {x: e.clientX, y: e.clientY});
  }

  // ---------- sheets ----------
  function arm(label, run) {
    state.armed = {run};
    $('db-banner-text').textContent = label;
    $('db-banner').hidden = false;
    document.body.classList.add('db-armed');
  }
  function disarm() {
    state.armed = null;
    $('db-banner').hidden = true;
    document.body.classList.remove('db-armed');
  }

  // Actions on the meal itself, through the routes the grid already uses.
  async function cookCall(method, cook, data, done) {
    if (state.busy) return;
    setBusy(true);
    try {
      await send(method, '/api/cooks/' + cook.id, data);
      state.undo = null;
      await load(state.board.start);
      say(done);
    } catch (err) {
      say(err instanceof TypeError ? "Couldn't save. Nothing changed." : err.message, true);
    } finally {
      setBusy(false);
    }
  }
  function rescale(cook, delta) {
    const scale = Math.min(4, Math.max(0.5, Math.round((cook.scale + delta) * 2) / 2));
    if (scale === cook.scale) return;
    cookCall('PATCH', cook,
             {scale, servings_produced: cook.servings_produced / cook.scale * scale},
             `${cook.recipe} is now a ${fmt(scale)}× batch`);
  }
  function markCooked(cook) {
    cookCall('PATCH', cook, {cooked_at: new Date().toISOString()},
             `Marked ${cook.recipe} cooked`);
  }
  function removeCook(cook) {
    const all = fmt(cook.servings_produced);
    if (!confirm(`Delete ${cook.recipe} and all ${all} of its servings?`)) return;
    cookCall('DELETE', cook, null, `Deleted ${cook.recipe}`);
  }

  function openSheet(source) {
    const b = state.board;
    const cook = b.cooks[source.cook_id];
    const sheet = $('db-sheet');
    sheet.replaceChildren();
    const then = fn => () => { sheet.close(); fn(); };
    const centre = {x: innerWidth / 2, y: innerHeight / 2};

    sheet.append(el('h2', {text: cook.recipe}));
    sheet.append(el('p', {class: 'db-sub', text: source.kind === 'tile'
      ? `${short(source.date)} · ${source.meal}` +
        (source.count > 1 ? ` · ×${fmt(source.count)}` : '')
      : `${fmt(source.left)} not on a day yet`}));

    sheet.append(el('h3', {text: 'Move to…'}));
    const moves = el('div', {class: 'db-choices'});
    for (const day of b.days) {
      if (source.kind === 'tile' && day.date === source.date) continue;
      moves.append(choice(day.date === b.today ? 'Today' : short(day.date),
        then(() => place(source, {zone: 'day', date: day.date}, centre))));
    }
    moves.append(choice('Later (next week)', then(() => place(source, {zone: 'later'}, centre))));
    moves.append(choice('Freezer', then(() => place(source, {zone: 'freezer'}, centre))));
    moves.append(choice('Bin', then(() => place(source, {zone: 'bin'}, centre))));
    if (source.kind === 'tile' && source.count > 0) {
      moves.append(choice('Take off this day', then(() => place(source, {zone: 'pile'}, centre))));
    }
    sheet.append(moves);

    if (source.kind === 'tile') {
      sheet.append(el('h3', {text: 'Meal'}));
      const meals = el('div', {class: 'db-choices'});
      for (const meal of MEALS) {
        const button = choice(meal, then(() =>
          move(source, {kind: 'day', date: source.date, meal})));
        button.setAttribute('aria-pressed', String(meal === source.meal));
        button.disabled = meal === source.meal;
        meals.append(button);
      }
      sheet.append(meals);
    }

    sheet.append(el('h3', {text: 'This meal'}));
    const more = el('div', {class: 'db-choices'});
    more.append(choice('Batch −', then(() => rescale(cook, -0.5))));
    more.append(el('span', {text: fmt(cook.scale) + '×'}));
    more.append(choice('Batch +', then(() => rescale(cook, 0.5))));
    if (!cook.cooked_at) {
      more.append(choice('Mark cooked (uses up ingredients)', then(() => markCooked(cook))));
    }
    more.append(el('a', {class: 'db-btn', text: 'Open recipe',
                         href: '/recipe/' + encodeURIComponent(cook.recipe)}));
    const remove = choice('Delete meal', then(() => removeCook(cook)));
    remove.classList.add('db-danger');
    more.append(remove);
    sheet.append(more);

    sheet.append(el('div', {class: 'db-sheet-foot'}, choice('Close', () => sheet.close())));
    sheet.showModal();
  }

  function openFreezer() {
    const sheet = $('db-sheet');
    sheet.replaceChildren();
    sheet.append(el('h2', {text: 'Freezer'}));
    const items = state.board.freezer.items;
    if (!items.length) {
      sheet.append(el('p', {class: 'db-sub',
                            text: 'Nothing frozen yet. Drag food here to freeze it.'}));
    }
    for (const item of items) {
      const line = el('div', {class: 'db-choices'});
      line.append(el('span', {class: 'db-name', text: `${item.recipe} ×${fmt(item.count)}`}));
      line.append(choice('Put on a day', () => {
        sheet.close();
        arm(`Tap a day for ${item.recipe}`, date => move(
          {kind: 'freezer', cook_id: item.cook_id}, {kind: 'day', date},
          Math.min(1, item.count)));
      }));
      sheet.append(line);
    }
    sheet.append(el('div', {class: 'db-sheet-foot'}, choice('Close', () => sheet.close())));
    sheet.showModal();
  }

  // ---------- add meal ----------
  let recipes = null;

  function mealFor(recipe) {
    const dish = String(recipe.dish_type || '').toLowerCase();
    if (dish === 'breakfast') return 'breakfast';
    return dish === 'dessert' || dish === 'snack' ? 'snack' : 'dinner';
  }

  async function addMeal(recipe, date) {
    if (state.busy) return;
    setBusy(true);
    try {
      const day = state.board.days.find(d => d.date === date);
      await send('POST', '/api/cooks',
                 {recipe: recipe.name, week: day.week, date, meal: mealFor(recipe)});
      state.undo = null;
      await load(state.board.start);
      say(`Added ${recipe.name} on ${short(date)}`);
    } catch (err) {
      say(err instanceof TypeError ? "Couldn't save. Nothing added." : err.message, true);
    } finally {
      setBusy(false);
    }
  }

  function listRecipes(term) {
    const list = $('db-recipes');
    list.replaceChildren();
    const needle = term.trim().toLowerCase();
    const shown = (recipes || [])
      .filter(r => !needle || r.name.toLowerCase().includes(needle)).slice(0, 60);
    for (const recipe of shown) {
      list.append(el('li', null, el('button', {
        class: 'db-btn', type: 'button', text: recipe.display_name || recipe.name,
        'aria-label': recipe.name,
        onclick: () => {
          $('db-panel').hidden = true;
          arm(`Tap a day for ${recipe.name}`, date => addMeal(recipe, date));
        }})));
    }
  }

  async function openAdd() {
    $('db-panel').hidden = false;
    $('db-search').value = '';
    $('db-search').focus();
    if (!recipes) {
      try {
        recipes = await api('/api/recipes');
      } catch (err) {
        recipes = null;
        say("Couldn't load the recipes.", true);
      }
    }
    listRecipes($('db-search').value);           // typed while the list was loading
  }

  // ---------- wiring ----------
  $('db-add').addEventListener('click', openAdd);
  $('db-panel-close').addEventListener('click', () => { $('db-panel').hidden = true; });
  $('db-search').addEventListener('input', e => listRecipes(e.target.value));
  $('db-freezer').addEventListener('click', () => {
    if (!state.justDragged && !state.busy && state.board) openFreezer();
  });
  $('db-banner-cancel').addEventListener('click', disarm);
  $('db-rows').addEventListener('click', onRowsClick);
  document.addEventListener('pointerdown', onDown);
  document.addEventListener('pointermove', onMove, {passive: false});
  document.addEventListener('pointerup', onUp);
  document.addEventListener('pointercancel', endDrag);
  $('db-undo').addEventListener('click', undo);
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
