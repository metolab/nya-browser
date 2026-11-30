// Automation-trace probe driven by scripts/e2e-automation.mjs. Runs in the
// page's main world; the runner reads #result through Playwright's utility
// world so reading it leaves no main-world trace.
(() => {
  const statusEl = document.getElementById('status');
  const checks = [];
  const add = (id, pass, detail) => checks.push({ id, pass, detail: detail === undefined ? null : detail });
  let phase = 'load';

  // --- CDP Runtime.enable: console.* serializes errors only while a client
  // has the Runtime domain enabled. Chrome formats the first console argument
  // with Error.prototype.toString even without a client, so one name/message
  // read per call is the baseline.
  const runtimeHits = { calls: 0, ownStack: 0, protoName: 0, protoMessage: 0, prepareStackTrace: 0, uncaught: 0, previewGetter: 0 };
  function runtimeProbe() {
    runtimeHits.calls += 1;
    const own = new Error('own');
    Object.defineProperty(own, 'stack', {
      configurable: true,
      get() {
        runtimeHits.ownStack += 1;
        return '';
      },
    });
    console.debug(own);

    class NamedError extends Error {}
    Object.defineProperty(NamedError.prototype, 'name', {
      configurable: true,
      get() {
        runtimeHits.protoName += 1;
        return 'NamedError';
      },
    });
    console.debug(new NamedError());

    class MessageError extends Error {}
    Object.defineProperty(MessageError.prototype, 'message', {
      configurable: true,
      get() {
        runtimeHits.protoMessage += 1;
        return '';
      },
    });
    console.debug(new MessageError());

    const prepare = Error.prepareStackTrace;
    Error.prepareStackTrace = (err, frames) => {
      runtimeHits.prepareStackTrace += 1;
      return prepare ? prepare(err, frames) : '';
    };
    console.debug(new Error('prepare'));
    Error.prepareStackTrace = prepare;

    const plain = {};
    Object.defineProperty(plain, 'x', {
      enumerable: true,
      get() {
        runtimeHits.previewGetter += 1;
        return 1;
      },
    });
    console.debug(plain);
  }
  runtimeProbe();
  setTimeout(() => {
    const prepare = Error.prepareStackTrace;
    Error.prepareStackTrace = (err, frames) => {
      runtimeHits.uncaught += 1;
      return prepare ? prepare(err, frames) : '';
    };
    setTimeout(() => {
      Error.prepareStackTrace = prepare;
    }, 0);
    throw new Error('nya-uncaught');
  }, 0);

  // Throwing and console calls cost the same at any stack depth unless the
  // inspector records deeper stacks while Runtime is enabled (the
  // deviceandbrowserinfo timing check fits cost against depth).
  const atDepth = (n, fn) => (n > 0 ? atDepth(n - 1, fn) : fn());
  const timeAt = (depth, body, reps) =>
    atDepth(depth, () => {
      const t0 = performance.now();
      for (let i = 0; i < reps; i += 1) body();
      return performance.now() - t0;
    });
  const depthBodies = {
    error: [500, () => {
      try {
        throw new Error('probe');
      } catch (err) {
        return err.stack.length;
      }
    }],
    string: [1000, () => {
      try {
        throw 'probe';
      } catch (err) {
        return err;
      }
    }],
    console: [50, () => console.debug('probe')],
  };
  function depthChecks() {
    for (const [key, [reps, body]] of Object.entries(depthBodies)) {
      let shallow = Infinity;
      let deep = Infinity;
      for (let round = 0; round < 6; round += 1) {
        shallow = Math.min(shallow, timeAt(10, body, reps));
        deep = Math.min(deep, timeAt(200, body, reps));
      }
      const ratio = deep / Math.max(shallow, 0.1);
      add(`cdp.runtimeEnable.depthCost.${key}`, ratio < 2, { shallowMs: +shallow.toFixed(2), deepMs: +deep.toFixed(2), ratio: +ratio.toFixed(2) });
    }
  }

  // --- Main-world hooks: automation that calls DOM APIs from the page's world
  // shows up in the stack (sourceURL markers, foreign frames).
  const SCRIPT = /automation\.(js|html)/;
  const MARKER = /__playwright|__pw|pptr:|puppeteer|UtilityScript|evaluation_script|injectedScript/i;
  const stacks = [];
  const hook = (proto, key) => {
    const desc = Object.getOwnPropertyDescriptor(proto, key);
    if (!desc || typeof desc.value !== 'function') return;
    const orig = desc.value;
    const wrapped = {
      [key](...args) {
        const stack = String(new Error().stack || '');
        const frames = stack.split('\n').slice(2).filter((line) => line.trim().startsWith('at '));
        // Builtin frames end in "(<anonymous>)"; CDP-evaluated code has "<anonymous>:line".
        const foreign = frames.some((line) => !SCRIPT.test(line) && !/\(<anonymous>\)\s*$/.test(line));
        if (foreign || MARKER.test(stack)) stacks.push({ phase, key, marker: MARKER.test(stack), stack: stack.slice(0, 600) });
        return Reflect.apply(orig, this, args);
      },
    }[key];
    Object.defineProperty(proto, key, { ...desc, value: wrapped });
  };
  for (const key of ['querySelector', 'querySelectorAll', 'getElementById', 'evaluate']) hook(Document.prototype, key);
  for (const key of ['querySelector', 'querySelectorAll', 'getBoundingClientRect', 'getClientRects', 'scrollIntoView', 'getAttribute']) {
    hook(Element.prototype, key);
  }
  for (const key of ['focus', 'click', 'blur']) hook(HTMLElement.prototype, key);

  // --- Input events.
  const events = { moves: 0, movesBeforeClick: null, clicks: [], pointers: [], wheels: [], keys: 0 };
  document.addEventListener('mousemove', () => {
    events.moves += 1;
  }, true);
  document.addEventListener('pointerdown', (e) => {
    events.pointers.push({ phase, type: e.pointerType, pressure: e.pressure, width: e.width, height: e.height, trusted: e.isTrusted });
  }, true);
  document.getElementById('btn').addEventListener('click', (e) => {
    if (events.movesBeforeClick === null) events.movesBeforeClick = events.moves;
    events.clicks.push({
      phase,
      trusted: e.isTrusted,
      detail: e.detail,
      dx: e.screenX - e.clientX,
      dy: e.screenY - e.clientY,
      // Side and bottom frame borders are equal; the rest of the height is on top.
      chromeX: window.screenX + (window.outerWidth - window.innerWidth) / 2,
      chromeY: window.screenY + (window.outerHeight - window.innerHeight) - (window.outerWidth - window.innerWidth) / 2,
    });
  });
  document.getElementById('inp').addEventListener('keydown', (e) => {
    if (e.isTrusted) events.keys += 1;
  });
  window.addEventListener('wheel', (e) => {
    events.wheels.push({ phase, trusted: e.isTrusted, deltaY: e.deltaY, deltaMode: e.deltaMode, wheelDeltaY: e.wheelDeltaY });
  }, { passive: true });
  document.getElementById('phase-x11').addEventListener('click', () => {
    phase = 'x11';
  });
  document.getElementById('phase-eval').addEventListener('click', () => {
    phase = 'evaluate';
  });

  // --- Canvas 2D readback.
  const TEXT = 'Cwm fjordbank glyphs vext quiz, 😃';
  const canvas = (w, h, opts) => {
    const c = document.createElement('canvas');
    c.width = w;
    c.height = h;
    return [c, c.getContext('2d', opts)];
  };
  const drawText = (g, { bg = null, fg = '#000', x = 4, y = 10, text = TEXT, font = '16px Arial' } = {}) => {
    if (bg) {
      g.fillStyle = bg;
      g.fillRect(0, 0, g.canvas.width, g.canvas.height);
    }
    g.fillStyle = fg;
    g.font = font;
    g.textBaseline = 'top';
    g.fillText(text, x, y);
  };
  const read = (g, x = 0, y = 0, w = g.canvas.width, h = g.canvas.height) => g.getImageData(x, y, w, h).data;
  const fnv = (data) => {
    let h = 0x811c9dc5;
    for (let i = 0; i < data.length; i += 1) {
      h ^= data[i];
      h = Math.imul(h, 0x01000193);
    }
    return (h >>> 0).toString(16).padStart(8, '0');
  };
  const diffCount = (a, b) => {
    if (a.length !== b.length) return Infinity;
    let n = 0;
    for (let i = 0; i < a.length; i += 4) {
      if (a[i] !== b[i] || a[i + 1] !== b[i + 1] || a[i + 2] !== b[i + 2] || a[i + 3] !== b[i + 3]) n += 1;
    }
    return n;
  };
  const loadImage = (src) =>
    new Promise((resolve, reject) => {
      const img = new Image();
      img.onload = () => resolve(img);
      img.onerror = () => reject(new Error('image load failed'));
      img.src = src;
    });
  const readImage = (img, w, h) => {
    const [, g] = canvas(w, h);
    g.drawImage(img, 0, 0);
    return read(g);
  };
  const rnd = (n) => Math.floor(Math.random() * n);

  async function canvasChecks() {
    {
      const [, g] = canvas(64, 64);
      g.fillStyle = 'rgb(58,123,213)';
      g.fillRect(0, 0, 64, 64);
      g.fillStyle = 'rgb(200,30,90)';
      g.beginPath();
      g.arc(32, 32, 20, 0, Math.PI * 2);
      g.fill();
      const d = read(g);
      let bad = 0;
      for (let y = 0; y < 64; y += 1) {
        for (let x = 0; x < 64; x += 1) {
          const r = Math.hypot(x + 0.5 - 32, y + 0.5 - 32);
          const i = (y * 64 + x) * 4;
          const want = r > 21.5 ? [58, 123, 213, 255] : r < 18.5 ? [200, 30, 90, 255] : null;
          if (want && (d[i] !== want[0] || d[i + 1] !== want[1] || d[i + 2] !== want[2] || d[i + 3] !== want[3])) bad += 1;
        }
      }
      add('canvas.solid', bad === 0, { badPixels: bad });
    }
    {
      const [c, g] = canvas(300, 40);
      drawText(g);
      const d = read(g);
      const last = (c.width * c.height - 1) * 4;
      const zero = (i) => d[i] === 0 && d[i + 1] === 0 && d[i + 2] === 0 && d[i + 3] === 0;
      add('canvas.corner', zero(0) && zero(last), { first: Array.from(d.slice(0, 4)), last: Array.from(d.slice(last, last + 4)) });
    }
    for (const mode of ['rect', 'path']) {
      const [, a] = canvas(8, 8);
      const [, b] = canvas(8, 8);
      const set = [];
      let bad = 0;
      for (let x = 0; x < 8; x += 1) {
        for (let y = 0; y < 8; y += 1) {
          const col = [rnd(256), rnd(256), rnd(256)];
          set.push(col);
          a.fillStyle = `rgb(${col.join(',')})`;
          if (mode === 'rect') a.fillRect(x, y, 1, 1);
          else {
            a.beginPath();
            a.rect(x, y, 1, 1);
            a.fill();
          }
        }
      }
      let k = 0;
      for (let x = 0; x < 8; x += 1) {
        for (let y = 0; y < 8; y += 1) {
          const [r, gg, bb, al] = a.getImageData(x, y, 1, 1).data;
          b.fillStyle = `rgba(${r},${gg},${bb},${al / 255})`;
          b.fillRect(x, y, 1, 1);
          const [r2, g2, b2] = b.getImageData(x, y, 1, 1).data;
          const want = set[k++];
          if (r !== want[0] || gg !== want[1] || bb !== want[2] || al !== 255 || r2 !== r || g2 !== gg || b2 !== bb) bad += 1;
        }
      }
      add(`canvas.pixelMods.${mode}`, bad === 0, { badPixels: bad });
    }
    {
      const [c, g] = canvas(300, 40);
      drawText(g, { bg: '#fff' });
      const a = read(g);
      const b = read(g);
      const u1 = c.toDataURL();
      const u2 = c.toDataURL();
      add('canvas.stable', diffCount(a, b) === 0 && u1 === u2, { readDiff: diffCount(a, b), dataUrlSame: u1 === u2 });
    }
    {
      const [, g] = canvas(700, 40);
      g.fillStyle = '#fff';
      g.fillRect(0, 0, 700, 40);
      drawText(g, { x: 4 });
      drawText(g, { x: 354 });
      const left = read(g, 0, 0, 350, 40);
      const right = read(g, 350, 0, 350, 40);
      add('canvas.translate', diffCount(left, right) === 0, { diff: diffCount(left, right) });
    }
    {
      const [c, g] = canvas(300, 40);
      drawText(g, { bg: '#fff' });
      const full = read(g);
      let bad = 0;
      for (let i = 0; i < 400; i += 1) {
        const x = 1 + rnd(c.width - 2);
        const y = 1 + rnd(c.height - 2);
        const one = g.getImageData(x, y, 1, 1).data;
        const j = (y * c.width + x) * 4;
        if (one[0] !== full[j] || one[1] !== full[j + 1] || one[2] !== full[j + 2] || one[3] !== full[j + 3]) bad += 1;
      }
      const sub = read(g, 10, 5, 120, 25);
      let subBad = 0;
      for (let y = 0; y < 25; y += 1) {
        for (let x = 0; x < 120; x += 1) {
          const s = (y * 120 + x) * 4;
          const f = ((y + 5) * c.width + x + 10) * 4;
          if (sub[s] !== full[f] || sub[s + 1] !== full[f + 1] || sub[s + 2] !== full[f + 2] || sub[s + 3] !== full[f + 3]) subBad += 1;
        }
      }
      add('canvas.subRead', bad === 0 && subBad === 0, { onePixelBad: bad, subRectBad: subBad });
    }
    {
      const [c, g] = canvas(300, 40);
      drawText(g, { bg: '#fff' });
      const a = g.getImageData(0, 0, c.width, c.height);
      g.putImageData(a, 0, 0);
      const same = diffCount(a.data, read(g));
      const [, fresh] = canvas(300, 40);
      fresh.putImageData(a, 0, 0);
      const copy = diffCount(a.data, read(fresh));
      add('canvas.putRoundtrip', same === 0 && copy === 0, { sameCanvas: same, freshCanvas: copy });
    }
    {
      const [c, g] = canvas(300, 40);
      drawText(g, { bg: '#fff' });
      const a = read(g);
      const fromUrl = readImage(await loadImage(c.toDataURL()), c.width, c.height);
      const blob = await new Promise((resolve) => c.toBlob(resolve));
      const blobUrl = URL.createObjectURL(blob);
      const fromBlob = readImage(await loadImage(blobUrl), c.width, c.height);
      URL.revokeObjectURL(blobUrl);
      const du = diffCount(a, fromUrl);
      const db = diffCount(a, fromBlob);
      add('canvas.encodeMatchesRead', du === 0 && db === 0, { toDataURL: du, toBlob: db });
    }
    {
      const [, g] = canvas(300, 40);
      drawText(g, { bg: '#fff', text: 'Cwm fjordbank glyphs vext quiz' });
      const d = read(g);
      let bad = 0;
      for (let i = 0; i < d.length; i += 4) if (d[i] !== d[i + 1] || d[i + 1] !== d[i + 2]) bad += 1;
      add('canvas.grayStaysGray', bad === 0, { coloredPixels: bad });
    }
    {
      const [, g] = canvas(300, 40);
      drawText(g, { fg: 'rgb(255,0,0)', text: 'Cwm fjordbank glyphs vext quiz' });
      const d = read(g);
      let bad = 0;
      for (let i = 0; i < d.length; i += 4) if (d[i + 3] && (d[i] !== 255 || d[i + 1] || d[i + 2])) bad += 1;
      add('canvas.colorOnTransparent', bad === 0, { offColorPixels: bad });
    }
    {
      const [c, g] = canvas(300, 40);
      drawText(g, { bg: '#fff' });
      const html = read(g);
      let offscreen = null;
      let blobDiff = null;
      if (typeof OffscreenCanvas === 'function') {
        const oc = new OffscreenCanvas(300, 40);
        const og = oc.getContext('2d');
        drawText(og, { bg: '#fff' });
        const od = og.getImageData(0, 0, 300, 40).data;
        offscreen = diffCount(html, od);
        const blob = await oc.convertToBlob();
        const url = URL.createObjectURL(blob);
        blobDiff = diffCount(od, readImage(await loadImage(url), 300, 40));
        URL.revokeObjectURL(url);
      }
      add('canvas.offscreen', offscreen === 0 && blobDiff === 0, { vsHtmlCanvas: offscreen, convertToBlobVsRead: blobDiff });
      add('canvas.hash', null, { hash: fnv(html) });
    }
    {
      // Every other API that copies a canvas sees the pixels getImageData
      // returns, and drawImage of a canvas does not noise them twice.
      const [c, g] = canvas(300, 40);
      drawText(g, { bg: '#fff' });
      const html = read(g);
      const gl = document.createElement('canvas').getContext('webgl');
      const viaWebGL = (source) => {
        const tex = gl.createTexture();
        gl.bindTexture(gl.TEXTURE_2D, tex);
        gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, source);
        const fb = gl.createFramebuffer();
        gl.bindFramebuffer(gl.FRAMEBUFFER, fb);
        gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, tex, 0);
        const px = new Uint8Array(300 * 40 * 4);
        gl.readPixels(0, 0, 300, 40, gl.RGBA, gl.UNSIGNED_BYTE, px);
        return px;
      };
      const copies = {};
      const attempt = async (key, fn) => {
        try {
          copies[key] = await fn();
        } catch (err) {
          copies[key] = String((err && err.message) || err);
        }
      };
      await attempt('drawImage', () => {
        const [, f] = canvas(300, 40);
        f.drawImage(c, 0, 0);
        return diffCount(html, read(f));
      });
      if (gl) {
        await attempt('webgl', () => diffCount(html, viaWebGL(c)));
        await attempt('createImageBitmap', async () => diffCount(html, viaWebGL(await createImageBitmap(c))));
        await attempt('transferToImageBitmap', () => {
          const oc = new OffscreenCanvas(300, 40);
          const og = oc.getContext('2d');
          drawText(og, { bg: '#fff' });
          const od = og.getImageData(0, 0, 300, 40).data;
          return diffCount(od, viaWebGL(oc.transferToImageBitmap()));
        });
      }
      await attempt('videoFrame', async () => {
        const frame = new VideoFrame(c, { timestamp: 0 });
        try {
          const px = new Uint8Array(frame.allocationSize({ format: 'RGBA' }));
          await frame.copyTo(px, { format: 'RGBA' });
          return diffCount(html, px);
        } finally {
          frame.close();
        }
      });
      add('canvas.copiesMatchRead', Object.values(copies).every((n) => n === 0), copies);
    }
  }

  function identity() {
    const ua = navigator.userAgentData;
    return {
      ua: navigator.userAgent,
      platform: navigator.platform,
      uaDataPlatform: ua ? ua.platform : null,
      language: navigator.language,
      languages: Array.from(navigator.languages || []),
      timeZone: Intl.DateTimeFormat().resolvedOptions().timeZone,
      tzOffset: new Date().getTimezoneOffset(),
      locale: Intl.DateTimeFormat().resolvedOptions().locale,
      hardwareConcurrency: navigator.hardwareConcurrency,
      maxTouchPoints: navigator.maxTouchPoints,
      ontouchstart: 'ontouchstart' in window,
      dpr: window.devicePixelRatio,
      inner: [window.innerWidth, window.innerHeight],
      outer: [window.outerWidth, window.outerHeight],
      screen: [screen.width, screen.height, screen.availWidth, screen.availHeight],
      screenXY: [window.screenX, window.screenY],
      mqInner: matchMedia(`(width: ${window.innerWidth}px)`).matches,
      mqDevice: matchMedia(`(device-width: ${screen.width}px)`).matches,
      hasFocus: document.hasFocus(),
      visibility: document.visibilityState,
    };
  }

  function automationChecks() {
    runtimeProbe();
    add('cdp.runtimeEnable.ownStack', runtimeHits.ownStack === 0, { hits: runtimeHits.ownStack });
    add('cdp.runtimeEnable.protoName', runtimeHits.protoName <= runtimeHits.calls, { hits: runtimeHits.protoName, calls: runtimeHits.calls });
    add('cdp.runtimeEnable.protoMessage', runtimeHits.protoMessage <= runtimeHits.calls, { hits: runtimeHits.protoMessage, calls: runtimeHits.calls });
    add('cdp.runtimeEnable.prepareStackTrace', runtimeHits.prepareStackTrace === 0 && runtimeHits.uncaught === 0, {
      console: runtimeHits.prepareStackTrace,
      uncaught: runtimeHits.uncaught,
    });
    add('cdp.runtimeEnable.previewGetter', runtimeHits.previewGetter === 0, { hits: runtimeHits.previewGetter });
    depthChecks();

    const wd = Object.getOwnPropertyDescriptor(Navigator.prototype, 'webdriver');
    const native = !!wd && typeof wd.get === 'function' && /\[native code\]/.test(Function.prototype.toString.call(wd.get));
    add('navigator.webdriver', navigator.webdriver === false && native, { value: navigator.webdriver, nativeGetter: native });

    const globals = Object.getOwnPropertyNames(window).filter((k) =>
      /^(__pw|__playwright|__puppeteer|puppeteer|cdc_|\$cdc_|__webdriver|__selenium|__driver|__nightmare|callPhantom|_phantom|domAutomation|__lastWatirAlert)/i.test(k),
    );
    add('globals.automation', globals.length === 0, { keys: globals });

    const during = (p) => stacks.filter((s) => s.phase === p);
    add('mainWorld.actions', during('load').length + during('actions').length === 0, {
      samples: [...during('load'), ...during('actions')].slice(0, 3),
    });
    add('mainWorld.evaluate', null, { calls: during('evaluate').length, marker: during('evaluate').some((s) => s.marker), samples: during('evaluate').slice(0, 2) });

    const click = events.clicks.find((c) => c.phase === 'actions');
    if (click) {
      const geometry = Math.abs(click.dx - click.chromeX) <= 1 && Math.abs(click.dy - click.chromeY) <= 1;
      add('input.click', click.trusted && geometry, { ...click, movesBeforeClick: events.movesBeforeClick });
    } else add('input.click', false, 'no click seen');
    add('input.pointer', null, events.pointers.slice(0, 3));
    add('input.keys', events.keys > 0, { trustedKeydowns: events.keys });
    add('input.wheel', null, events.wheels.slice(0, 6));
  }

  window.addEventListener('load', async () => {
    try {
      await new Promise((resolve) => setTimeout(resolve, 300));
      await canvasChecks();
    } catch (err) {
      add('canvas.error', false, String(err && err.stack || err));
    }
    phase = 'actions';
    statusEl.dataset.ready = '1';
    statusEl.textContent = 'ready';
  });
  document.getElementById('finish').addEventListener('click', () => {
    try {
      automationChecks();
    } catch (err) {
      add('automation.error', false, String(err && err.stack || err));
    }
    document.getElementById('result').textContent = JSON.stringify({ checks, identity: identity(), stacks: stacks.slice(0, 10) });
    statusEl.dataset.done = '1';
    statusEl.textContent = 'done';
  });
})();
