/* static/day-macros.js — one browser renderer for a Day record from lib/day_summary.
 *
 * Pages that draw a day's calories, protein, carbs and fat feed this the Day records
 * they were given (GET /api/day-macros, the week board's day_macros) and insert what
 * it returns. It does no arithmetic and no rounding: every number is printed exactly
 * as the server sent it. Tests read data-macro / data-total / data-target and the
 * visible text (tests/e2e/_totals.py READ_DAYS_JS).
 */
(() => {
  const UNITS = {calories: 'kcal', protein: 'g protein', carbs: 'g carbs', fat: 'g fat'};
  const FLAGS = {calories: ['calories_over', 'over'], protein: ['protein_low', 'low']};
  const esc = value => String(value).replace(/[&<>"']/g, c => (
    {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  const isSet = value => value !== null && value !== undefined;

  function line(day, macro) {
    const total = esc(day.totals[macro]);
    const target = isSet(day.targets[macro]) ? esc(day.targets[macro]) : null;
    const flag = FLAGS[macro] && day.flags[FLAGS[macro][0]] ? FLAGS[macro][1] : '';
    const rough = macro === 'calories' && day.rough
      ? '<span class="day-macros-rough" title="Includes a rough estimate">~</span>' : '';
    const warn = macro === 'calories' && day.incomplete
      ? ' <span class="day-macros-warn" title="Some recipes were not counted">⚠ incomplete</span>' : '';
    return `<div class="day-macros-line${flag ? ' is-' + flag : ''}" data-macro="${macro}"` +
      ` data-total="${total}"${target === null ? '' : ` data-target="${target}"`}>` +
      `${rough}<span class="day-macros-num">${total}${target === null ? '' : ' / ' + target}</span>` +
      ` ${UNITS[macro]}${flag ? ` <span class="day-macros-flag">${flag}</span>` : ''}${warn}</div>`;
  }

  function notes(day) {
    const out = [];
    const unset = Object.keys(UNITS).filter(m => !isSet(day.targets[m]));
    if (unset.length) {
      out.push(`<div class="day-macros-note day-macros-no-target">no target set: ${esc(unset.join(', '))}</div>`);
    }
    if (day.meals_planned < day.meals_total) {
      out.push(`<div class="day-macros-note day-macros-meals">${esc(day.meals_planned)} of ${esc(day.meals_total)} meals planned</div>`);
    }
    if (day.rough_recipes.length) {
      out.push(`<div class="day-macros-note day-macros-rough-note">rough: ${esc(day.rough_recipes.join(', '))}</div>`);
    }
    day.excluded.forEach(e => out.push(
      `<div class="day-macros-note day-macros-excluded" data-recipe="${esc(e.recipe)}">` +
      `not counted: <span class="day-macros-recipe">${esc(e.recipe)}</span> — ${esc(e.why)}</div>`));
    return out.join('');
  }

  /** HTML for one Day record. A missing record or one with `error` says it could not be read. */
  function renderDay(day) {
    if (!day || day.error) {
      return '<div class="day-macros day-macros-unreadable">couldn’t read this day’s plan</div>';
    }
    if (!day.planned || !day.totals) return '<span class="day-macros-empty">—</span>';
    return `<div class="day-macros" data-date="${esc(day.date)}">` +
      Object.keys(UNITS).map(m => line(day, m)).join('') + notes(day) + '</div>';
  }

  window.KitchenDayMacros = {renderDay};
})();
