// Fires the built Worker once for every hour of every cron in wrangler.jsonc,
// with fetch mocked, and fails unless each firing dispatches exactly one
// workflow. A ladder is one cron for several hours, so "the cron has a SCHEDULE
// key" no longer proves every rung exists: this does.
//
//   node scripts/check-routes.mjs /tmp/scheduler-build/index.js
import { readFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';

const bundle = process.argv[2];
if (!bundle) throw new Error('usage: check-routes.mjs <built index.js>');

// wrangler.jsonc carries only whole-line // comments.
const config = JSON.parse(
  readFileSync(new URL('../wrangler.jsonc', import.meta.url), 'utf8').replace(/^\s*\/\/.*$/gm, ''),
);
const crons = config.triggers?.crons ?? [];

/** UTC hours a cron's hour field fires at: *, n, a,b, a-b, and a /n step on either. */
function hours(field) {
  const out = new Set();
  for (const part of field.split(',')) {
    const [range, step = '1'] = part.split('/');
    const [lo, hi] =
      range === '*' ? [0, 23] : range.includes('-') ? range.split('-').map(Number) : [Number(range), Number(range)];
    for (let h = lo; h <= (part.includes('/') && !range.includes('-') && range !== '*' ? 23 : hi); h += Number(step)) {
      out.add(h);
    }
  }
  return [...out].sort((a, b) => a - b);
}

const worker = (await import(pathToFileURL(bundle).href)).default;
const dispatched = [];
globalThis.fetch = async (url, init) => {
  if (String(url).endsWith('/dispatches')) dispatched.push(String(url).split('/workflows/')[1]);
  return new Response(null, { status: 204 });
};
console.error = () => {}; // the Worker's own drift log; counted below instead
console.log = () => {};

let failed = 0;
const day = Date.UTC(2026, 0, 1);
for (const cron of crons) {
  const [minute, hourField] = cron.split(/\s+/);
  for (const hour of hours(hourField)) {
    dispatched.length = 0;
    const scheduledTime = day + (hour * 60 + (Number(minute) || 0)) * 60_000;
    try {
      await worker.scheduled({ cron, scheduledTime }, { GITHUB_TOKEN: 'check' });
    } catch (error) {
      dispatched.push(`threw: ${error}`);
    }
    const ok = dispatched.length === 1 && !dispatched[0].startsWith('threw');
    if (!ok) failed++;
    process.stdout.write(
      `${ok ? 'ok  ' : 'FAIL'}  ${cron.padEnd(16)} ${String(hour).padStart(2, '0')}:xx UTC → ` +
        `${dispatched.join(', ') || 'nothing dispatched'}\n`,
    );
  }
}
// `"crons": []` is the documented rollback (README, "Rolling back"): nothing to
// route, and blocking it here would leave the old triggers firing.
if (crons.length === 0) process.stdout.write('no crons configured — rollback deploy, nothing to route\n');
process.exit(failed ? 1 : 0);
