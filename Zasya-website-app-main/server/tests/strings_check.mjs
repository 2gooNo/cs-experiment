// Helper for test_strings.py: loads the website's strings (web/i18n.js, run in a sandbox that has
// only `window`) and the app's (mobile/src/i18n.js, imported as a module) and prints them as JSON.
//
// stdout: {"web": {"mn": table, "en": table}, "mobile": {"STRINGS": {"mn", "en"}, "TAGS", "TAG_LABELS",
//          "exports": [names]}}. A table is {"keys": [names, in order], "values": {name: value}}: strings,
// and nested tables (such as tag_label) as tables; functions only show up in "keys".
import { readFileSync } from 'node:fs';
import vm from 'node:vm';

const root = new URL('../../', import.meta.url);
const source = (path) => readFileSync(new URL(path, root), 'utf8');

function table(value) {
  if (Array.isArray(value)) return value.map(table);
  if (value === null || typeof value !== 'object') return typeof value === 'function' ? null : value;
  const keys = Object.keys(value);
  return { keys, values: Object.fromEntries(keys.filter((k) => typeof value[k] !== 'function').map((k) => [k, table(value[k])])) };
}

const sandbox = { window: {} };
vm.runInNewContext(source('web/i18n.js'), sandbox);
const W = sandbox.window.I18N;
const M = await import('data:text/javascript;base64,' + Buffer.from(source('mobile/src/i18n.js')).toString('base64'));

process.stdout.write(JSON.stringify({
  web: { mn: table(W.mn), en: table(W.en) },
  mobile: {
    STRINGS: { mn: table(M.STRINGS.mn), en: table(M.STRINGS.en) },
    TAGS: M.TAGS,
    TAG_LABELS: { mn: table(M.TAG_LABELS.mn), en: table(M.TAG_LABELS.en) },
    exports: Object.keys(M).sort(),
    all: table(Object.fromEntries(Object.entries(M).filter(([, v]) => typeof v !== 'function'))),
  },
}));
