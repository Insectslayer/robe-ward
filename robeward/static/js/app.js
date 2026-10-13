/* Robe Ward client-side helpers.
 *
 * - `RW.t(msgid, params)` / `RW.tn(singular, count, params)` translate using the catalog
 *   embedded in every page (#i18n-catalog, generated from robeward/i18n_js.py).
 * - Alpine components are registered with `RW.component(name, factory)`; they're added
 *   on `alpine:init` (Alpine is the CSP build, so components must be registered, not
 *   written inline in attributes).
 * - Other component files (static/js/*.js) load before Alpine and use RW.component.
 */
(function () {
  "use strict";

  let catalog = { locale: "en", number_locale: "en", messages: {}, plurals: {} };
  try {
    const el = document.getElementById("i18n-catalog");
    if (el) catalog = JSON.parse(el.textContent);
  } catch (e) {
    console.error("Robe Ward: could not read i18n catalog", e);
  }

  function interpolate(text, params) {
    if (!params) return text;
    return text.replace(/%\((\w+)\)[sd]/g, (m, key) =>
      Object.prototype.hasOwnProperty.call(params, key) ? String(params[key]) : m);
  }

  function t(msgid, params) {
    const text = Object.prototype.hasOwnProperty.call(catalog.messages, msgid)
      ? catalog.messages[msgid] : msgid;
    return interpolate(text, params);
  }

  let pluralRules;
  try {
    pluralRules = new Intl.PluralRules(catalog.locale);
  } catch (e) {
    pluralRules = new Intl.PluralRules("en");
  }

  function tn(singular, count, params) {
    const forms = catalog.plurals[singular] || {};
    const text = forms[pluralRules.select(count)] || forms.other || singular;
    return interpolate(text, Object.assign({ count: formatNumber(count) }, params || {}));
  }

  function formatNumber(value, digits) {
    const opts = digits === undefined ? {} :
      { minimumFractionDigits: digits, maximumFractionDigits: digits };
    try {
      return new Intl.NumberFormat(catalog.number_locale, opts).format(value);
    } catch (e) {
      return String(value);
    }
  }

  // Parse user-entered numbers: '.' and ',' are both decimal separators (matches the server).
  function parseNumber(text) {
    if (text === null || text === undefined) return null;
    const s = String(text).replace(/[\s  ]/g, "").replace(",", ".");
    if (s === "") return null;
    if (!/^[+-]?(\d+(\.\d*)?|\.\d+)$/.test(s)) return NaN;
    return Number(s);
  }

  const components = {};
  function component(name, factory) {
    components[name] = factory;
  }

  document.addEventListener("alpine:init", () => {
    for (const [name, factory] of Object.entries(components)) {
      window.Alpine.data(name, factory);
    }
  });

  window.RW = { t, tn, formatNumber, parseNumber, component, catalog };
})();
