// Runs the benchmark scenarios against @clogd/core and @clogd/extended and writes the results as
// JSON.
//
//   node --expose-gc run.mjs [--scenarios=FILE] [--out=FILE] [--version=TEXT] [--quick]

import { readFileSync, writeFileSync } from 'node:fs';
import { cpus } from 'node:os';
import { Config, Extensions } from '@clogd/core';
import { Profiles } from '@clogd/extended';

/** A record of a scenario. */
class BenchRecord {
  constructor(channel, level, message, fields) {
    this.c = channel;
    this.l = level;
    this.m = message;
    this.f = fields;
  }

  channel() {
    return this.c;
  }

  level() {
    return this.l;
  }

  message() {
    return this.m;
  }

  template() {
    return undefined;
  }

  field(path) {
    return Object.hasOwn(this.f, path) ? this.f[path] : undefined;
  }
}

/**
 * Times batch, which runs an operation n times, and returns nanoseconds per operation.
 *
 * The batch size is calibrated so that one round takes about targetNs; the result is the median
 * and the fastest of rounds rounds, after one round to warm up.
 */
function measure(batch, targetNs, rounds) {
  let n = 1;
  let elapsed;
  for (;;) {
    const t = process.hrtime.bigint();
    batch(n);
    elapsed = Number(process.hrtime.bigint() - t);
    if (elapsed >= targetNs / 8 || n >= 2 ** 30) {
      break;
    }
    n *= 2;
  }
  n = Math.max(1, Math.ceil((n * targetNs) / Math.max(elapsed, 1)));
  batch(n);
  const times = [];
  for (let r = 0; r < rounds; r++) {
    const t = process.hrtime.bigint();
    batch(n);
    times.push(Number(process.hrtime.bigint() - t) / n);
  }
  times.sort((a, b) => a - b);
  const round2 = (v) => Math.round(v * 100) / 100;
  return {
    ns_median: round2(times[Math.floor(rounds / 2)]),
    ns_min: round2(times[0]),
    iterations: n,
    rounds,
  };
}

/**
 * Returns the heap a value holds: the average over 1000 kept values, because one is far below the
 * noise of the heap statistics. Needs --expose-gc to be meaningful.
 */
function heldBytes(make) {
  gc();
  gc();
  const before = process.memoryUsage().heapUsed;
  const kept = Array.from({ length: 1000 }, make);
  gc();
  const bytes = Math.round((process.memoryUsage().heapUsed - before) / kept.length);
  kept.length = 0; // released here, so the next measurement does not free them
  return Math.max(0, bytes);
}

/** Names the system and architecture as the other runners do: linux, macos, windows; x86_64, aarch64. */
function machine() {
  const os = { darwin: 'macos', win32: 'windows' }[process.platform] ?? process.platform;
  const arch = { x64: 'x86_64', arm64: 'aarch64' }[process.arch] ?? process.arch;
  const cpu = cpus()[0]?.model.trim() ?? '';
  return cpu === '' ? `${os} ${arch}` : `${os} ${arch}, ${cpu}`;
}

const options = Object.fromEntries(
  process.argv.slice(2).map((arg) => {
    const [name, ...value] = arg.replace(/^--/, '').split('=');
    if (!['scenarios', 'out', 'version', 'quick'].includes(name)) {
      console.error(`Unknown argument ${arg}`);
      process.exit(2);
    }
    return [name, value.length > 0 ? value.join('=') : true];
  }),
);
const scenariosFile =
  options.scenarios ?? new URL('../../scenarios/scenarios.json', import.meta.url);
const quick = options.quick === true;
const targetNs = quick ? 5e6 : 1e8;
const rounds = quick ? 3 : 7;
const gc = globalThis.gc ?? (() => {});

const { scenarios } = JSON.parse(readFileSync(scenariosFile, 'utf8'));
const results = [];
const failures = [];
let sink = 0; // keeps every result alive, so no loop is optimised away

for (const s of scenarios) {
  const name = s.name;
  const builder = Config.builder().extensions(
    s.profiles === 'core' ? Extensions.none() : Profiles.all(),
  );
  const env = s.env;
  const filter = builder.build(env).filter(s.sink);
  if (filter === undefined) {
    failures.push(`${name}: no filter for sink ${s.sink}`);
    continue;
  }
  const records = s.records.map(
    (r) => new BenchRecord(r.channel, r.level, r.message ?? '', r.fields ?? {}),
  );

  // The decisions must be right before the timing counts.
  records.forEach((r, i) => {
    const expected = s.records[i].allowed;
    const allows = filter.allows(r);
    const may = filter.mayAllow(r.level(), r.channel());
    if (allows !== expected || (allows && !may)) {
      failures.push(
        `${name}: record ${i} (${r.channel()}, ${r.level()}): allows ${allows}, mayAllow ${may}, expected ${expected}`,
      );
    }
  });
  const baseline = s.baseline;
  if (baseline !== undefined) {
    records.forEach((r, i) => {
      if (
        r.level() >= (baseline.channels[r.channel()] ?? baseline.default) !==
        s.records[i].allowed
      ) {
        failures.push(`${name}: the baseline decides record ${i} differently`);
      }
    });
  }

  // Measured before the timings, whose garbage would add to the noise of the heap statistics.
  const memory = {
    scenario: name,
    operation: 'memory',
    bytes: heldBytes(() => builder.build(env)),
  };

  // 64 records, repeated from the scenario's, so that i & 63 picks one.
  const recs = Array.from({ length: 64 }, (_, i) => records[i % records.length]);
  const lvls = recs.map((r) => r.level());
  const chans = recs.map((r) => r.channel());

  results.push({
    scenario: name,
    operation: 'load',
    ...measure(
      (n) => {
        for (let i = 0; i < n; i++) {
          sink += builder.build(env).sinks().length;
        }
      },
      targetNs,
      rounds,
    ),
  });
  results.push({
    scenario: name,
    operation: 'allows',
    ...measure(
      (n) => {
        for (let i = 0; i < n; i++) {
          if (filter.allows(recs[i & 63])) sink++;
        }
      },
      targetNs,
      rounds,
    ),
  });
  results.push({
    scenario: name,
    operation: 'may_allow',
    ...measure(
      (n) => {
        for (let i = 0; i < n; i++) {
          if (filter.mayAllow(lvls[i & 63], chans[i & 63])) sink++;
        }
      },
      targetNs,
      rounds,
    ),
  });
  if (baseline !== undefined) {
    const map = new Map(Object.entries(baseline.channels));
    const fallback = baseline.default;
    results.push({
      scenario: name,
      operation: 'baseline',
      ...measure(
        (n) => {
          for (let i = 0; i < n; i++) {
            if (lvls[i & 63] >= (map.get(chans[i & 63]) ?? fallback)) sink++;
          }
        },
        targetNs,
        rounds,
      ),
    });
  }
  results.push(memory);
}

if (failures.length > 0) {
  console.error(`Wrong decisions, so no timings:\n  ${failures.join('\n  ')}`);
  process.exit(1);
}

const document = {
  format: 1,
  implementation: 'clogd-js',
  language: 'JavaScript',
  version: options.version ?? 'unknown',
  runtime: `Node ${process.version.slice(1)}${globalThis.gc === undefined ? ', without --expose-gc' : ''}`,
  machine: machine(),
  date: new Date().toISOString().replace(/\.\d+Z$/, 'Z'),
  quick,
  results,
};
const text = `${JSON.stringify(document, null, 2)}\n`;
if (options.out === undefined) {
  process.stdout.write(text);
} else {
  writeFileSync(options.out, text);
}
if (sink < 0) {
  console.error(sink); // never: the use makes the results observable
}
