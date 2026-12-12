/*
 * Landing page interactivity: the Deck+phone connection demo loop,
 * scroll-reveal animations, hero stat count-ups and nav scroll state.
 * Vite-bundled TypeScript module; honors prefers-reduced-motion and pauses
 * timers while off-screen or while the browser tab is hidden.
 */

interface DemoStrings {
  deckStatus?: string;
  phonePill?: string;
  phoneStatus?: string;
  phoneSub?: string;
  connectingStatus?: string;
  connectingPill?: string;
  connectingSub?: string;
  connectedStatus?: string;
  connectedPill?: string;
  connectedSub?: string;
}

const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

// ----- nav scroll state -----
const nav = document.getElementById('site-nav');
function onScroll(): void {
  if (nav) nav.classList.toggle('is-scrolled', window.scrollY > 8);
}
window.addEventListener('scroll', onScroll, { passive: true });
onScroll();

// ----- scroll reveal -----
const revealEls = Array.from(document.querySelectorAll<HTMLElement>('.reveal'));
if ('IntersectionObserver' in window && !reducedMotion) {
  const io = new IntersectionObserver(
    (entries) => {
      entries.forEach((entry) => {
        if (entry.isIntersecting) {
          entry.target.classList.add('is-in');
          io.unobserve(entry.target);
        }
      });
    },
    { threshold: 0.12 }
  );
  revealEls.forEach((el) => io.observe(el));
} else {
  revealEls.forEach((el) => el.classList.add('is-in'));
}

// ----- hero stat count-up -----
function countUp(el: HTMLElement): void {
  const target = parseInt(el.getAttribute('data-countup') ?? '', 10) || 0;
  if (reducedMotion) {
    el.textContent = String(target);
    return;
  }
  let start: number | null = null;
  const duration = 1200;
  function tick(ts: number): void {
    if (start === null) start = ts;
    const progress = Math.min((ts - start) / duration, 1);
    const eased = 1 - Math.pow(1 - progress, 3);
    el.textContent = String(Math.round(target * eased));
    if (progress < 1) window.requestAnimationFrame(tick);
  }
  window.requestAnimationFrame(tick);
}
document.querySelectorAll<HTMLElement>('[data-countup]').forEach(countUp);

// ----- demo scene -----
const demo = document.getElementById('demo');
if (demo) {
  const demoRoot = demo;
  let strings: DemoStrings = {};
  const rawStrings = demoRoot.getAttribute('data-demo-i18n');
  if (rawStrings) {
    try {
      strings = JSON.parse(rawStrings) as DemoStrings;
    } catch {
      strings = {};
    }
  }

  const idleDeckStatus = strings.deckStatus || 'Disconnected';
  const idlePhoneStatus = strings.phoneStatus || idleDeckStatus;
  const idlePhoneSub = strings.phoneSub || 'Proxy is idle';
  const idlePhonePill = strings.phonePill || 'OFFLINE';
  const connectingStatus = strings.connectingStatus || 'Connecting…';
  const connectingSub = strings.connectingSub || 'Starting xray-core';
  const connectingPill = strings.connectingPill || 'CONNECTING';
  const connectedStatus = strings.connectedStatus || 'Connected';
  const connectedSub = strings.connectedSub || 'Traffic is routed through the proxy';
  const connectedPill = strings.connectedPill || 'CONNECTED';

  function q(name: string): Element | null {
    return demoRoot.querySelector(`[data-demo="${name}"]`);
  }

  const refs = {
    deckStatus: q('deck-status'),
    deckDown: q('deck-down'),
    deckUp: q('deck-up'),
    deckLat: q('deck-lat'),
    phonePill: q('phone-pill'),
    phoneStatus: q('phone-status'),
    phoneSub: q('phone-sub'),
    phoneDown: q('phone-down'),
    phoneUp: q('phone-up'),
    lineDown: q('line-down'),
    lineUp: q('line-up'),
    lat1: q('lat-1'),
    lat2: q('lat-2'),
    lat3: q('lat-3'),
  };

  const GRAPH_POINTS = 34;
  let downHistory: number[] = [];
  let upHistory: number[] = [];
  let timers: number[] = [];
  let speedTimer: number | null = null;

  function setText(node: Element | null, text: string): void {
    if (node) node.textContent = text;
  }

  function fmtSpeed(kb: number): string {
    if (kb >= 1024) return `${(kb / 1024).toFixed(1)} MB/s`;
    return `${Math.round(kb)} KB/s`;
  }

  function polyline(history: number[], max: number): string {
    const points: string[] = [];
    for (let i = 0; i < history.length; i++) {
      const x = (i / (GRAPH_POINTS - 1)) * 100;
      const y = 25 - (history[i] / max) * 22;
      points.push(`${x.toFixed(1)},${y.toFixed(1)}`);
    }
    return points.join(' ');
  }

  function renderGraph(): void {
    let max = 1;
    for (const v of downHistory) max = Math.max(max, v);
    for (const v of upHistory) max = Math.max(max, v);
    refs.lineDown?.setAttribute('points', polyline(downHistory, max));
    refs.lineUp?.setAttribute('points', polyline(upHistory, max));
  }

  function setSpeeds(down: number, up: number): void {
    const d = fmtSpeed(down);
    const u = fmtSpeed(up);
    setText(refs.deckDown, d);
    setText(refs.deckUp, u);
    setText(refs.phoneDown, d);
    setText(refs.phoneUp, u);
  }

  function setState(state: string): void {
    demoRoot.setAttribute('data-state', state);
  }

  function toIdle(): void {
    setState('idle');
    setText(refs.deckStatus, idleDeckStatus);
    setText(refs.phoneStatus, idlePhoneStatus);
    setText(refs.phoneSub, idlePhoneSub);
    setText(refs.phonePill, idlePhonePill);
    setText(refs.deckLat, '— ms');
    setText(refs.lat1, '—');
    setText(refs.lat2, '—');
    setText(refs.lat3, '—');
    setSpeeds(0, 0);
    downHistory = [];
    upHistory = [];
    renderGraph();
  }

  function toConnecting(): void {
    setState('connecting');
    setText(refs.deckStatus, connectingStatus);
    setText(refs.phoneStatus, connectingStatus);
    setText(refs.phoneSub, connectingSub);
    setText(refs.phonePill, connectingPill);
  }

  function stopSpeeds(): void {
    if (speedTimer !== null) {
      window.clearInterval(speedTimer);
      speedTimer = null;
    }
  }

  function toConnected(): void {
    setState('connected');
    setText(refs.deckStatus, connectedStatus);
    setText(refs.phoneStatus, connectedStatus);
    setText(refs.phoneSub, connectedSub);
    setText(refs.phonePill, connectedPill);
    setText(refs.deckLat, '38 ms');
    setText(refs.lat1, '38 ms');
    setText(refs.lat2, '72 ms');
    setText(refs.lat3, '95 ms');

    let down = 340;
    let up = 60;
    speedTimer = window.setInterval(() => {
      down = Math.max(120, Math.min(2400, down + (Math.random() - 0.45) * 320));
      up = Math.max(20, Math.min(320, up + (Math.random() - 0.45) * 60));
      setSpeeds(down, up);
      downHistory.push(down);
      upHistory.push(up);
      if (downHistory.length > GRAPH_POINTS) downHistory.shift();
      if (upHistory.length > GRAPH_POINTS) upHistory.shift();
      renderGraph();
    }, 380);
  }

  function schedule(fn: () => void, ms: number): void {
    timers.push(window.setTimeout(fn, ms));
  }

  function runLoop(): void {
    toIdle();
    schedule(toConnecting, 1600);
    schedule(toConnected, 3400);
    schedule(() => {
      stopSpeeds();
      runLoop();
    }, 13000);
  }

  if (reducedMotion) {
    toIdle();
    toConnected();
    stopSpeeds();
    setSpeeds(860, 120);
    downHistory = [300, 520, 480, 700, 640, 900, 820, 760, 880, 860];
    upHistory = [60, 90, 80, 120, 100, 140, 120, 110, 130, 120];
    renderGraph();
  } else {
    let running = false;
    let inView = !('IntersectionObserver' in window);

    const start = (): void => {
      if (running) return;
      running = true;
      runLoop();
    };

    const stop = (): void => {
      running = false;
      stopSpeeds();
      timers.forEach((id) => window.clearTimeout(id));
      timers = [];
    };

    const syncRunning = (): void => {
      if (inView && !document.hidden) start();
      else stop();
    };

    document.addEventListener('visibilitychange', syncRunning);

    if ('IntersectionObserver' in window) {
      const demoIo = new IntersectionObserver(
        (entries) => {
          entries.forEach((entry) => {
            inView = entry.isIntersecting;
            syncRunning();
          });
        },
        { threshold: 0.2 }
      );
      demoIo.observe(demoRoot);
    } else {
      syncRunning();
    }
  }
}
