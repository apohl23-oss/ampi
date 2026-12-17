'use strict';
// The print cost calculator of the project site: the same arithmetic as ampi/costs.py (estimate), in the browser,
// with the demo prices from costs-demo.json (written by contrib/build_site_costs.py). tests/test_site_costs.py runs
// this file under Node and compares every result with the Python engine, so change both together.
(function (root) {
  const PER_PIECE = ['filament', 'electricity', 'machine', 'wear', 'ai', 'failure'];
  const ALWAYS = ['filament', 'electricity', 'machine', 'wear'];

  // Round half up to d decimals on the number's shortest decimal form, like Decimal(repr(x)).quantize(ROUND_HALF_UP)
  function roundHalfUp(x, d) {
    if (!Number.isFinite(x)) return 0;
    const [m, e] = String(x).split('e');
    const shifted = Math.round(Number(m + 'e' + ((e ? Number(e) : 0) + d)));
    const [rm, re] = String(shifted).split('e');
    return Number(rm + 'e' + ((re ? Number(re) : 0) - d));
  }
  const decimalsOf = (data, cur) => (cur in data.decimals ? data.decimals[cur] : 2);
  const money = (data, x, cur) => roundHalfUp(x, decimalsOf(data, cur));
  function convert(data, amount, src, dst) {
    if (src === dst) return amount;
    return amount / data.rates[src] * data.rates[dst];
  }
  const rateValue = (data, x, cur, out) => (out in data.decimals ? money(data, convert(data, x, cur, out), out)
    : roundHalfUp(convert(data, x, cur, out), 4));
  function stepIn(data, rounding, cur, out) {
    if (rounding <= 0) return 0;
    const smallest = 10 ** -decimalsOf(data, out);
    if (out === cur) return Math.max(rounding, smallest);
    const value = convert(data, rounding, cur, out);
    const base = 10 ** Math.floor(Math.log10(value));
    const step = [5, 2, 1].map((m) => m * base).find((s) => s <= value * (1 + 1e-9));
    return Math.max(Number(step.toPrecision(10)), smallest);
  }
  const finite = (v) => (typeof v === 'number' && Number.isFinite(v) ? v : null);
  const clamp = (v, lo, hi) => Math.min(Math.max(v, lo), hi);

  // The demo settings of a currency with the visitor's changes, bounded like costs.normalize()
  function settingsFor(data, input) {
    const cur = data.currencies.includes(input.currency) ? input.currency : 'EUR';
    const s = JSON.parse(JSON.stringify(data.settings[cur]));
    const scale = Math.max(1, data.rates[cur]);
    const set = (key, value, hi) => { const v = finite(value); if (v !== null) s[key] = clamp(v, 0, hi); };
    set('markup_pct', input.markup_pct, 1000);
    set('electricity_per_kwh', input.electricity_per_kwh, 1000 * scale);
    set('labour_per_h', input.labour_per_h, 1000 * scale);
    const perKg = finite(input.filament_per_kg);
    if (perKg !== null && input.material) s.filament_per_kg[input.material] = clamp(perKg, 0, 10000 * scale);
    if (typeof input.small_business === 'boolean') s.small_business = input.small_business;
    return s;
  }

  // input: {currency, printer, material, grams, time_s, hot_bed, ai, quantity, markup_pct, small_business,
  //         filament_per_kg, electricity_per_kwh, labour_per_h}
  function estimate(data, input) {
    const s = settingsFor(data, input);
    const cur = s.currency, out = cur;
    const q = Math.max(1, Math.floor(finite(input.quantity) || 1));
    const timeS = clamp(finite(input.time_s) || 0, 0, 1e7);
    const hours = timeS / 3600;

    let filamentAmount = 0, totalGrams = 0, perKg = 0, abrasive = false;
    const grams = Math.min(finite(input.grams) || 0, 1e6);
    const key = input.material || '';
    if (grams > 0) {
      perKg = key in s.filament_per_kg ? s.filament_per_kg[key] : s.filament_default_per_kg;
      filamentAmount = grams / 1000 * perKg;
      totalGrams = grams;
      abrasive = key.endsWith('-CF') || /GF|GLOW/.test(key);
    }

    const profile = data.printers.find((p) => p.key === (input.printer || '')) || data.printers[data.printers.length - 1];
    const machinePerH = convert(data, profile.machine_per_h, 'EUR', cur);
    const wearPerH = convert(data, profile.wear_per_h, 'EUR', cur);
    const watts = input.hot_bed ? profile.power_w_hot : profile.power_w;
    const electricity = watts / 1000 * hours * s.electricity_per_kwh;
    const machine = hours * machinePerH;
    const factor = abrasive ? s.abrasive_factor : 1;
    const wear = hours * wearPerH * factor;

    let checks = 0, ai = 0;
    const interval = input.ai ? data.ai_interval_s : 0;
    if (interval > 0 && s.ai_per_check > 0) {
      checks = Math.ceil(hours * 3600 / interval);
      ai = checks * s.ai_per_check;
    }
    const failure = s.failure_pct / 100 * (filamentAmount + electricity + machine + wear + ai);
    const minutes = s.prep_min + s.post_min * q;
    const labour = minutes / 60 * s.labour_per_h;
    const h2 = roundHalfUp(hours, 2);

    const raw = [
      ['filament', filamentAmount, { grams: roundHalfUp(totalGrams, 1), per_kg: money(data, perKg, out) }],
      ['electricity', electricity, { watts, hours: h2, rate: rateValue(data, s.electricity_per_kwh, cur, out) }],
      ['machine', machine, { hours: h2, rate: money(data, machinePerH, out) }],
      ['wear', wear, { hours: h2, rate: money(data, wearPerH, out), factor }],
      ['ai', ai, { checks, rate: rateValue(data, s.ai_per_check, cur, out) }],
      ['failure', failure, { pct: s.failure_pct }],
      ['labour', labour, { minutes, rate: money(data, s.labour_per_h, out) }],
      ['packaging', s.packaging, {}],
      ['shipping', s.shipping, {}],
      ['setup', s.setup_fee, {}],
    ];
    const positions = [];
    for (const [k, amount, inputs] of raw) {
      const shown = money(data, convert(data, PER_PIECE.includes(k) ? amount * q : amount, cur, out), out);
      if (shown === 0 && !ALWAYS.includes(k)) continue;
      positions.push({ key: k, amount: shown, ...inputs });
    }
    const cost = money(data, positions.reduce((a, p) => a + p.amount, 0), out);
    const markup = money(data, cost * s.markup_pct / 100, out);
    const minimum = money(data, convert(data, s.minimum, cur, out), out);
    const base = Math.max(cost + markup, minimum);
    const vatPct = s.small_business ? 0 : s.vat_pct;
    const grossRaw = base * (1 + vatPct / 100);
    const step = stepIn(data, Number(s.rounding), cur, out);
    const gross = step ? money(data, Math.ceil(Number((grossRaw / step).toFixed(9))) * step, out) : money(data, grossRaw, out);
    const net = money(data, gross / (1 + vatPct / 100), out);
    const vat = money(data, gross - net, out);
    return {
      currency: out, quantity: q, hours: h2, positions, cost, markup_pct: s.markup_pct, markup, minimum,
      minimum_applied: minimum > cost + markup, net, vat_pct: vatPct, vat, gross, per_piece: money(data, gross / q, out),
      settings: s,
    };
  }

  const engine = { estimate, settingsFor, money, roundHalfUp, stepIn, PER_PIECE };
  if (typeof module === 'object' && module.exports) module.exports = engine;
  else root.AMPICosts = engine;

  // ---- The calculator on the page (browser only) ----
  if (typeof document === 'undefined') return;
  const form = document.getElementById('calc-form');
  const result = document.getElementById('calc-result');
  if (!form || !result) return;

  const TEXT = {
    de: {
      filament: 'Filament', electricity: 'Strom', machine: 'Maschine (Abschreibung)', wear: 'Verschleißteile',
      ai: 'KI-Überwachung', failure: 'Fehldruck-Zuschlag', labour: 'Arbeit', packaging: 'Verpackung',
      shipping: 'Versand', setup: 'Einrichtung', cost: 'Selbstkosten', markup: 'Aufschlag', minimum: 'Mindestpreis',
      net: 'Netto', vat: (p) => `MwSt. ${p} %`, noVat: 'ohne MwSt. (Kleinunternehmer)', gross: 'Brutto',
      perPiece: 'pro Stück', pieces: (n) => `${n} Stück`, other: 'Anderer Drucker (Durchschnitt)',
      abrasive: 'abrasiv', failureOf: (p, ai) => `${p} % auf Filament, Strom, Maschine, Verschleiß${ai ? ' und KI' : ''}`,
      checks: (n) => `${n} Prüfungen`, perOrder: 'pro Auftrag', minimumNote: 'netto, pro Auftrag',
      prepPost: (pre, post, q) => (q > 1 ? `(${pre} min + ${q} × ${post} min)` : `${pre + post} min`),
    },
    en: {
      filament: 'Filament', electricity: 'Electricity', machine: 'Machine (depreciation)', wear: 'Wear parts',
      ai: 'AI monitoring', failure: 'Misprint allowance', labour: 'Labour', packaging: 'Packaging',
      shipping: 'Shipping', setup: 'Setup fee', cost: 'Cost price', markup: 'Markup', minimum: 'Minimum price',
      net: 'Net', vat: (p) => `VAT ${p} %`, noVat: 'no VAT (small business)', gross: 'Gross',
      perPiece: 'per piece', pieces: (n) => `${n} pieces`, other: 'Other printer (average)',
      abrasive: 'abrasive', failureOf: (p, ai) => `${p} % of filament, energy, machine, wear${ai ? ' and AI' : ''}`,
      checks: (n) => `${n} checks`, perOrder: 'per order', minimumNote: 'net, per order',
      prepPost: (pre, post, q) => (q > 1 ? `(${pre} min + ${q} × ${post} min)` : `${pre + post} min`),
    },
  };
  const HOT_MATERIALS = ['ABS', 'ASA', 'PC', 'PA', 'PA-CF', 'HIPS'];
  const REGION_CURRENCY = { US: 'USD', GB: 'GBP', UK: 'GBP', CH: 'CHF', LI: 'CHF', PL: 'PLN', CZ: 'CZK', DK: 'DKK',
    SE: 'SEK', NO: 'NOK', JP: 'JPY', CA: 'CAD', AU: 'AUD', CN: 'CNY' };
  const field = (id) => document.getElementById(id);
  const lang = () => (document.documentElement.lang === 'en' ? 'en' : 'de');
  const locale = () => (lang() === 'de' ? 'de-DE' : 'en-GB');
  let data = null;

  function fmtMoney(x, cur, max) {
    const d = decimalsOf(data, cur);
    return new Intl.NumberFormat(locale(), { style: 'currency', currency: cur, minimumFractionDigits: d,
      maximumFractionDigits: Math.max(d, max || d) }).format(x);
  }
  const fmtNum = (x, max = 2) => new Intl.NumberFormat(locale(), { maximumFractionDigits: max }).format(x);

  function guessCurrency() {
    const tag = String(navigator.language || '').split('-');
    const region = (tag[1] || '').toUpperCase();
    return REGION_CURRENCY[region] || 'EUR';
  }

  function fillSelects() {
    const t = TEXT[lang()];
    const printer = field('calc-printer'), keep = printer.options.length ? printer.value : 'a1mini';
    printer.replaceChildren(...data.printers.map((p) => new Option(p.key ? p.name : t.other, p.key)));
    printer.value = keep;
    const material = field('calc-material');
    if (!material.options.length) {
      material.replaceChildren(...data.materials.map((m) => new Option(m, m)));
      material.value = 'PLA';
    }
    const currency = field('calc-currency');
    if (!currency.options.length) {
      currency.replaceChildren(...data.currencies.map((c) => new Option(`${c} · ${data.symbols[c]}`, c)));
      currency.value = guessCurrency();
    }
  }

  // The price fields start from the demo prices of the chosen currency and material
  function resetPrices(which) {
    const s = data.settings[field('calc-currency').value];
    const material = field('calc-material').value;
    if (which !== 'material') {
      field('calc-electricity').value = s.electricity_per_kwh;
      field('calc-labour').value = s.labour_per_h;
      field('calc-markup').value = s.markup_pct;
    }
    field('calc-filament-price').value = s.filament_per_kg[material] ?? s.filament_default_per_kg;
    const step = decimalsOf(data, s.currency) ? '0.01' : '1';
    field('calc-filament-price').step = step;
    field('calc-labour').step = step;
    qaUnit();
  }
  function qaUnit() {
    const symbol = data.symbols[field('calc-currency').value];
    document.querySelectorAll('[data-unit]').forEach((el) => { el.textContent = `${symbol}/${el.dataset.unit}`; });
  }

  const num = (id) => { const v = parseFloat(String(field(id).value).replace(',', '.')); return Number.isFinite(v) ? v : null; };
  function readInput() {
    const hours = Math.max(0, num('calc-hours') || 0), minutes = Math.max(0, num('calc-minutes') || 0);
    return {
      currency: field('calc-currency').value, printer: field('calc-printer').value,
      material: field('calc-material').value, grams: Math.max(0, num('calc-grams') || 0),
      time_s: hours * 3600 + minutes * 60, hot_bed: field('calc-hot').checked, ai: field('calc-ai').checked,
      quantity: num('calc-quantity'), markup_pct: num('calc-markup'), small_business: field('calc-small').checked,
      filament_per_kg: num('calc-filament-price'), electricity_per_kwh: num('calc-electricity'),
      labour_per_h: num('calc-labour'),
    };
  }

  function detail(p, r, t) {
    const cur = r.currency, m = (x, max) => fmtMoney(x, cur, max);
    switch (p.key) {
      case 'filament': return `${fmtNum(p.grams, 1)} g × ${m(p.per_kg)}/kg`;
      case 'electricity': return `${fmtNum(p.watts, 0)} W × ${fmtNum(p.hours)} h × ${m(p.rate, 4)}/kWh`;
      case 'machine': return `${fmtNum(p.hours)} h × ${m(p.rate)}/h`;
      case 'wear': return `${fmtNum(p.hours)} h × ${m(p.rate)}/h${p.factor > 1 ? ` × ${fmtNum(p.factor)} (${t.abrasive})` : ''}`;
      case 'ai': return `${t.checks(p.checks)} × ${m(p.rate, 4)}`;
      case 'failure': return t.failureOf(fmtNum(p.pct), r.positions.some((x) => x.key === 'ai'));
      case 'labour': {
        const s = r.settings;
        return `${t.prepPost(s.prep_min, s.post_min, r.quantity)} × ${m(p.rate)}/h`;
      }
      default: return t.perOrder;
    }
  }

  function row(label, note, amount, cls, cur) {
    const tr = document.createElement('tr');
    if (cls) tr.className = cls;
    const name = document.createElement('td');
    name.append(label);
    if (note) { const small = document.createElement('span'); small.className = 'detail'; small.textContent = note; name.append(small); }
    const value = document.createElement('td');
    value.className = 'amount';
    value.textContent = fmtMoney(amount, cur);
    tr.append(name, value);
    return tr;
  }

  function render() {
    if (!data) return;
    const t = TEXT[lang()];
    const r = estimate(data, readInput());
    const cur = r.currency;
    const body = document.createElement('tbody');
    for (const p of r.positions) {
      let note = detail(p, r, t);
      if (r.quantity > 1 && PER_PIECE.includes(p.key)) note += ` × ${t.pieces(r.quantity)}`;
      body.append(row(t[p.key], note, p.amount, '', cur));
    }
    body.append(row(t.cost, '', r.cost, 'sum', cur));
    body.append(row(t.markup, `${fmtNum(r.markup_pct)} %`, r.markup, '', cur));
    if (r.minimum_applied) body.append(row(t.minimum, t.minimumNote, r.minimum, '', cur));
    body.append(row(t.net, '', r.net, 'sum', cur));
    body.append(row(r.settings.small_business ? t.noVat : t.vat(fmtNum(r.vat_pct)), '', r.vat, '', cur));
    body.append(row(t.gross, r.quantity > 1 ? `${t.pieces(r.quantity)} · ${fmtMoney(r.per_piece, cur)} ${t.perPiece}` : '', r.gross, 'gross', cur));
    const table = document.createElement('table');
    table.append(body);
    result.replaceChildren(table);
  }

  async function start() {
    try {
      const response = await fetch('costs-demo.json', { cache: 'no-cache', credentials: 'same-origin' });
      if (!response.ok) throw new Error(String(response.status));
      data = await response.json();
    } catch {
      result.textContent = lang() === 'de' ? 'Die Demo-Preise konnten nicht geladen werden.' : 'The demo prices could not be loaded.';
      return;
    }
    fillSelects();
    field('calc-hot').checked = HOT_MATERIALS.includes(field('calc-material').value);
    resetPrices();
    form.addEventListener('input', render);
    form.addEventListener('submit', (e) => e.preventDefault());
    field('calc-currency').addEventListener('change', () => { resetPrices(); render(); });
    field('calc-material').addEventListener('change', () => {
      field('calc-hot').checked = HOT_MATERIALS.includes(field('calc-material').value);
      resetPrices('material');
      render();
    });
    field('calc-reset').addEventListener('click', () => { resetPrices(); render(); });
    document.addEventListener('ampi:language', () => { fillSelects(); render(); });
    render();
  }
  start();
})(typeof self !== 'undefined' ? self : this);
