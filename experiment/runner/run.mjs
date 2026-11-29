#!/usr/bin/env node
/**
 * Automated experiment runner.
 *
 * For each run: open a new tab, clear and disable the browser cache, apply the
 * network throttling preset (the same CDP command the DevTools throttling menu
 * uses), open the experiment page, click the start button, wait for
 * window.__exp.done and save window.__exp to
 *   experiment/results/<session>/<app>/<config>/run_<NN>.json
 *
 * All runs use one tab. Between runs the phone cools down: the tab leaves the
 * experiment page for about:blank (Chrome itself stays open), then the
 * runner waits --cooldown seconds; on Android it waits longer only while the
 * battery is more than --temp-margin degrees above its temperature at the start
 * of the session and still cooling (see coolDown).
 *
 * Runs are scheduled in rounds: every round runs each selected page once, in a
 * shuffled order (seeded by the session name), so device drift is spread evenly
 * over all configurations. Existing result files are skipped, so an interrupted
 * session can be resumed with the same command.
 *
 * Targets:
 *   --target android   Chrome on an Android phone over USB (adb forward/reverse)
 *   --target desktop   local desktop Chrome (smoke tests of the harness)
 *
 * Pages are served by the built-in server; by default the phone reaches it over
 * USB (adb reverse, http://localhost:<port>). With --host <Mac LAN IP> the phone
 * loads the pages over the local Wi-Fi instead (the "Local Wifi" condition, used
 * with --network none); USB is then only used to drive Chrome.
 *
 * Example:
 *   node run.mjs --session pixel6-main-fast4g --set main --target android --network fast4g --runs 10
 *   node run.mjs --session pixel6-main-wifi --set main --network none --host 192.168.1.10 --runs 10
 *   node run.mjs --session smoke-x --set main --target desktop --network fast4g --runs 1 --apps hallo
 */
import fs from 'node:fs';
import path from 'node:path';
import {
  EXP_DIR, DEFAULT_CHROME, adb, bringChromeToFront, closeBrowser, loadPages, openBrowser, parseArgs, sleep, startServer, withTimeout
} from './lib.mjs';

// Chrome DevTools presets (devtools-frontend front_end/core/sdk/NetworkManager.ts).
// Throughput in bytes/s, latency in ms; passed to Network.emulateNetworkConditions
// exactly as DevTools does.
// 5g is the paper's custom profile (100 Mbps down, 50 Mbps up, 10 ms), which
// DevTools applies without the preset latency/throughput adjustment factors.
const NETWORKS = {
  none: null,
  '5g': { latency: 10, downloadThroughput: 100 * 1000 * 1000 / 8, uploadThroughput: 50 * 1000 * 1000 / 8 },
  fast4g: { latency: 60 * 2.75, downloadThroughput: 9 * 1000 * 1000 / 8 * 0.9, uploadThroughput: 1.5 * 1000 * 1000 / 8 * 0.9, connectionType: 'cellular4g' },
  slow4g: { latency: 150 * 3.75, downloadThroughput: 1.6 * 1000 * 1000 / 8 * 0.9, uploadThroughput: 750 * 1000 / 8 * 0.9, connectionType: 'cellular3g' },
  '3g': { latency: 400 * 5, downloadThroughput: 500 * 1000 / 8 * 0.8, uploadThroughput: 500 * 1000 / 8 * 0.8, connectionType: 'cellular3g' }
};

const DEFAULTS = {
  session: null,
  set: 'main',
  target: 'android',
  network: 'fast4g',
  runs: 10,
  apps: null,
  configs: null,
  port: 8080,
  host: 'localhost',
  cooldown: 10,
  tempMargin: 2,
  plateau: 45,
  maxWait: 180,
  settle: 2,
  timeout: 300,
  maxTemp: 38,
  retries: 1,
  chrome: DEFAULT_CHROME,
  headful: false,
  trace: false,
  dryRun: false
};

// ---------------------------------------------------------------- utilities

function seededRandom (seedText) {
  let h = 2166136261;
  for (const ch of seedText) { h = Math.imul(h ^ ch.charCodeAt(0), 16777619); }
  return () => {
    h += 0x6D2B79F5;
    let t = h;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

function shuffle (items, rand) {
  const a = items.slice();
  for (let i = a.length - 1; i > 0; i--) {
    const j = Math.floor(rand() * (i + 1));
    [a[i], a[j]] = [a[j], a[i]];
  }
  return a;
}

function batteryTemp () {
  const m = adb('shell dumpsys battery').match(/temperature:\s*(\d+)/);
  return m ? Number(m[1]) / 10 : null;
}

// Current temperatures reported by the thermal HAL (CPU, GPU, skin, ...), if available.
function thermalTemps () {
  try {
    const out = adb('shell dumpsys thermalservice');
    const section = (out.split('Current temperatures from HAL:')[1] || '').split(/Current cooling devices|Temperature static thresholds/)[0];
    const temps = {};
    for (const m of section.matchAll(/Temperature\{mValue=([-\d.]+), mType=\d+, mName=([^,}]+)/g)) {
      temps[m[2]] = Number(m[1]);
    }
    return temps;
  } catch { return null; }
}

// Cool down between runs: fixed minimum wait; then (Android) only if the battery
// is more than --temp-margin above its temperature at the start of the session,
// keep waiting while it is still falling (stop after --plateau seconds without a
// drop) for at most --max-wait seconds. Above --max-temp, wait until it is below.
async function coolDown (opts, baseTemp) {
  const t0 = Date.now();
  await sleep(opts.cooldown * 1000);
  if (opts.target !== 'android' || baseTemp === null) { return (Date.now() - t0) / 1000; }
  const limit = Math.min(opts.maxTemp, baseTemp + opts.tempMargin);
  let temp = batteryTemp();
  let best = temp;
  let bestAt = Date.now();
  while (temp !== null && temp > limit) {
    const waited = (Date.now() - t0) / 1000 - opts.cooldown;
    const plateaued = (Date.now() - bestAt) / 1000 >= opts.plateau;
    if (temp <= opts.maxTemp && (plateaued || waited >= opts.maxWait)) { break; }
    console.log(`[cooldown] battery ${temp} C > ${limit.toFixed(1)} C, waiting`);
    await sleep(15000);
    temp = batteryTemp();
    if (temp !== null && temp < best - 0.05) { best = temp; bestAt = Date.now(); }
  }
  return (Date.now() - t0) / 1000;
}

// ------------------------------------------------------------------- one run

// All runs of a session use one tab (no tab switching on the phone): each run
// navigates it to the experiment page and, afterwards, back to about:blank.
// Tap the start button and check that the page registered it (exp.startTime is set
// by the button's capture listener). A tap that Chrome drops leaves the page idle
// (seen twice on the phone: no frames, no TTFF), so it is retried; the failure is
// recorded with the button position and a screenshot for diagnosis.
async function tapStart (tab, opts, diag) {
  for (let attempt = 1; attempt <= 3; attempt++) {
    diag.stage = `tap ${attempt}`;
    const before = await tab.evaluate(() => {
      const b = document.getElementById('ttff-start-button');
      const r = b && b.getBoundingClientRect();
      return {
        viewport: [window.innerWidth, window.innerHeight], scrollY: window.scrollY,
        visibility: document.visibilityState, focus: document.hasFocus(),
        button: r && { x: r.x, y: r.y, w: r.width, h: r.height, display: getComputedStyle(b).display },
        top: r && (() => { const el = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2); return el && (el.id || el.tagName); })()
      };
    });
    diag.taps.push(before);
    await tab.click('#ttff-start-button');
    try {
      await tab.waitForFunction(() => window.__exp.startTime !== null, { timeout: 5000, polling: 50 });
      return;
    } catch {
      console.log(`[runner] start tap ${attempt} not registered: ${JSON.stringify(before)}`);
      await tab.screenshot({ path: opts.traceFile.replace(/\.trace\.json$/, `.tap${attempt}.png`) }).catch(() => {});
    }
  }
  throw new Error('start tap not registered after 3 taps');
}

async function runOnce (tab, cdp, page, opts, url) {
  const diag = { stage: 'setup', taps: [] };
  const consoleErrors = [];
  const onPageError = (err) => consoleErrors.push(`pageerror: ${err.message}`);
  const onConsole = (msg) => { if (msg.type() === 'error') { consoleErrors.push(msg.text()); } };
  tab.on('pageerror', onPageError);
  tab.on('console', onConsole);
  try {
    await cdp.send('Network.clearBrowserCache');
    const net = NETWORKS[opts.network];
    await cdp.send('Network.emulateNetworkConditions', net
      ? { offline: false, ...net }
      : { offline: false, latency: 0, downloadThroughput: -1, uploadThroughput: -1 });

    const timeout = opts.timeout * 1000;
    diag.stage = 'load';
    await tab.goto(url, { waitUntil: 'load', timeout });
    // tale fetches its scene (html/Beach*.html) on page load; wait for it.
    const waitScene = page.app.startsWith('tale') && page.set !== 'stages';
    await tab.waitForFunction(
      (waitScene) => window.__exp && window.__exp.ready &&
        (!waitScene || (window.gameHTMLFile && window.gameHTMLFile.environment)),
      { timeout, polling: 200 }, waitScene);
    await sleep(opts.settle * 1000);

    const pageConfig = await tab.evaluate(() => window.__exp.page);
    if (!pageConfig || pageConfig.config !== page.config || pageConfig.app !== page.app) {
      throw new Error(`page reports ${JSON.stringify(pageConfig && { app: pageConfig.app, config: pageConfig.config })}, expected ${page.app}/${page.config}`);
    }

    await tapStart(tab, opts, diag);
    diag.stage = 'run';
    if (opts.trace) {
      // Trace the 2 s after the first complete frame (a full-run trace is too big for the phone).
      await tab.waitForFunction(() => window.__exp.ttffEndTime !== null, { timeout, polling: 20 });
      await tab.tracing.start({
        path: opts.traceFile,
        categories: ['devtools.timeline', 'disabled-by-default-devtools.timeline', 'v8.execute',
          'disabled-by-default-v8.cpu_profiler', 'gpu']
      });
      await sleep(2000);
      await tab.tracing.stop();
    }
    await tab.waitForFunction(() => window.__exp.done, { timeout, polling: 250 });
    const exp = await tab.evaluate(() => window.__exp);
    return { exp, consoleErrors, diag };
  } catch (err) {
    // Keep whatever the page measured so far for diagnosis.
    err.partial = await tab.evaluate(() => {
      const e = window.__exp;
      if (!e) { return null; }
      return { ...e, page: null, renderTimes: e.renderTimes.length, frames: null, resources: null, visibility: null };
    }).catch(() => null);
    err.consoleErrors = consoleErrors;
    err.diag = diag;
    throw err;
  } finally {
    tab.off('pageerror', onPageError);
    tab.off('console', onConsole);
    // Leave the experiment page so nothing is rendered during the cooldown.
    await tab.goto('about:blank', { timeout: 30000 }).catch(() => {});
  }
}

// --------------------------------------------------------------------- main

async function main () {
  const opts = parseArgs(process.argv.slice(2), DEFAULTS);
  if (!opts.session) { throw new Error('--session <name> is required'); }
  if (!(opts.network in NETWORKS)) { throw new Error(`unknown network ${opts.network}`); }

  let pages = loadPages().filter((p) => p.set === opts.set);
  if (opts.apps) { const s = new Set(opts.apps.split(',')); pages = pages.filter((p) => s.has(p.app)); }
  if (opts.configs) { const s = new Set(opts.configs.split(',')); pages = pages.filter((p) => s.has(p.config)); }
  if (!pages.length) { throw new Error('no pages selected'); }

  const outRoot = path.join(EXP_DIR, 'results', opts.session);
  const rand = seededRandom(opts.session);
  const schedule = [];
  for (let r = 1; r <= opts.runs; r++) {
    for (const p of shuffle(pages, rand)) {
      const file = path.join(outRoot, p.app, p.config, `run_${String(r).padStart(2, '0')}.json`);
      schedule.push({ round: r, page: p, file });
    }
  }
  const todo = schedule.filter((s) => !fs.existsSync(s.file));
  console.log(`[runner] session ${opts.session} (set ${opts.set}): ${pages.length} pages x ${opts.runs} rounds, ${todo.length} runs to do`);
  if (opts.dryRun) { todo.forEach((s) => console.log(`  round ${s.round} ${s.page.app}/${s.page.config}`)); return; }

  const server = await startServer(opts.port);
  let browser = await openBrowser(opts);
  const browserVersion = await browser.version();
  // One tab for the whole session; cache disabled for every request. If the tab
  // or the connection is lost (e.g. someone touches the phone and closes the
  // tab), reopen() reconnects and opens a fresh tab before the next attempt.
  let tab, cdp;
  const openTab = async () => {
    tab = await withTimeout(browser.newPage(), 30000, 'opening the experiment tab');
    await tab.goto('about:blank');
    cdp = await tab.createCDPSession();
    await cdp.send('Network.enable');
    await cdp.send('Network.setCacheDisabled', { cacheDisabled: true });
  };
  const reopen = async () => {
    await tab.close().catch(() => {});
    if (!browser.connected) {
      await closeBrowser(browser, opts.target).catch(() => {});
      browser = await openBrowser(opts);
    }
    await openTab();
    console.log('[runner] experiment tab reopened');
  };
  await openTab();
  const baseTemp = opts.target === 'android' ? batteryTemp() : null;
  if (baseTemp !== null) { console.log(`[runner] battery ${baseTemp} C at session start; runs start below ${Math.min(opts.maxTemp, baseTemp + opts.tempMargin).toFixed(1)} C`); }
  let waitedSec = null;
  fs.mkdirSync(outRoot, { recursive: true });
  const failLog = path.join(outRoot, 'failures.jsonl');
  const t0 = Date.now();

  try {
    for (let i = 0; i < todo.length; i++) {
      const { round, page, file } = todo[i];
      const url = `http://${opts.host}:${opts.port}${page.url}`;
      const meta = {
        session: opts.session, set: opts.set, round, app: page.app, config: page.config, bundle: page.bundle,
        chunkProfile: page.chunkProfile, network: opts.network, throttling: NETWORKS[opts.network], host: opts.host,
        target: opts.target, browserVersion, url, startedAt: new Date().toISOString(),
        batteryTemp: opts.target === 'android' ? batteryTemp() : null,
        sessionStartBatteryTemp: baseTemp,
        thermal: opts.target === 'android' ? thermalTemps() : null,
        cooldownBeforeSec: waitedSec
      };
      const label = `[${i + 1}/${todo.length}] round ${round} ${page.app}/${page.config}`;
      // A failed run is logged and repeated (after a cooldown) up to --retries times.
      for (let attempt = 1; attempt <= opts.retries + 1; attempt++) {
        try {
          opts.traceFile = file.replace(/\.json$/, '.trace.json');
          fs.mkdirSync(path.dirname(file), { recursive: true });
          meta.attempt = attempt;
          meta.startedAt = new Date().toISOString();
          const { exp, consoleErrors, diag } = await runOnce(tab, cdp, page, opts, url);
          fs.writeFileSync(file, JSON.stringify({ meta, consoleErrors, taps: diag.taps, exp }) + '\n');
          const eta = ((Date.now() - t0) / (i + 1)) * (todo.length - i - 1) / 60000;
          const ttff = exp.ttff === null ? 'n/a' : `${exp.ttff.toFixed(0)} ms`;
          console.log(`${label}: TTFF ${ttff}, frames ${exp.frames ? exp.frames.length : '-'}${exp.timedOut ? ' (timed out)' : ''}${attempt > 1 ? ` (attempt ${attempt})` : ''}, ETA ${eta.toFixed(0)} min`);
          break;
        } catch (err) {
          const stage = err.diag ? err.diag.stage : '?';
          console.log(`${label}: FAILED at ${stage}: ${err.message}`);
          fs.appendFileSync(failLog, JSON.stringify({
            ...meta, stage, taps: err.diag ? err.diag.taps : [], error: err.message,
            consoleErrors: err.consoleErrors || [], partial: err.partial || null
          }) + '\n');
          if (tab.isClosed() || !browser.connected || /closed|detached/i.test(err.message)) {
            await reopen().catch((e) => console.log(`[runner] reopening the tab failed: ${e.message}`));
          }
          if (attempt <= opts.retries) {
            if (opts.target === 'android') { bringChromeToFront(); }
            waitedSec = await coolDown(opts, baseTemp);
            meta.cooldownBeforeSec = waitedSec;
          }
        }
      }
      if (i < todo.length - 1) { waitedSec = await coolDown(opts, baseTemp); }
    }
  } finally {
    await tab.close().catch(() => {});
    await closeBrowser(browser, opts.target);
    server.close();
  }
}

main().catch((err) => { console.error(err); process.exit(1); });
