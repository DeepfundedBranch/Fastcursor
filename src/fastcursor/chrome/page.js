// Runs in an isolated world of every document: the page cannot see or change it.
// Coordinates are CSS pixels of the top document of this world. Same-origin iframes and open shadow roots
// are read as part of the page. A node is known outside by a number that stays the same for its lifetime.
(() => {
  if (globalThis.fc) return;

  const ROLES = ['button', 'link', 'checkbox', 'radio', 'switch', 'tab', 'menuitem', 'menuitemcheckbox',
    'menuitemradio', 'option', 'treeitem', 'textbox', 'searchbox', 'combobox', 'slider', 'spinbutton'];
  const CONTROL = 'a[href],area[href],button,input:not([type=hidden]),select,textarea,summary,'
    + '[contenteditable]:not([contenteditable=false]),' + ROLES.map(role => `[role=${role}]`).join();
  const CLICKABLE = CONTROL + ',[onclick],[tabindex]:not([tabindex^="-"])';
  const TAG_ROLES = {a: 'link', area: 'link', select: 'combobox', textarea: 'edit'};
  const INPUT_ROLES = {checkbox: 'checkbox', radio: 'radio', range: 'slider', button: 'button', submit: 'button',
    reset: 'button', image: 'button', file: 'button', color: 'button'};
  const ARIA_ROLES = {textbox: 'edit', searchbox: 'edit', spinbutton: 'edit', menuitemcheckbox: 'menuitem',
    menuitemradio: 'menuitem', none: '', presentation: '', generic: ''};
  const SET_DIRECTLY = /^(date|time|month|week|datetime-local|color|range)$/;
  const SECRET = /current-password|new-password|one-time-code/i;
  const DIALOG = '[role=dialog],[role=alertdialog],dialog[open],[aria-modal=true]';
  const BLOCKS_ENTER = /^(text|search|tel|url|email|password|date|month|week|time|datetime-local|number)$/;
  const LEAVES = new Set(['button', 'link', 'option', 'menuitem', 'tab', 'checkbox', 'radio', 'switch']);

  // ---- nodes

  let next = 1;
  const numbers = new WeakMap(), nodes = new Map();
  const secrets = new WeakSet();  // fields that were password fields, also after "show password"
  let roots = [document];  // documents and shadow roots of the last scan, to watch for changes

  function numberOf(el) {
    if (!numbers.has(el)) {
      numbers.set(el, next);
      nodes.set(next++, new WeakRef(el));
    }
    return numbers.get(el);
  }

  function nodeOf(number) {
    const el = nodes.get(number)?.deref();
    return el?.isConnected && el.ownerDocument.defaultView ? el : null;
  }

  const isFrame = el => el.localName === 'iframe' || el.localName === 'frame';
  const frameDocument = el => isFrame(el) ? el.contentDocument : null;  // null for another origin
  const up = n => n.assignedSlot || n.parentElement || n.getRootNode().host || n.ownerDocument.defaultView?.frameElement;
  const inside = (outer, n) => {
    while (n && n !== outer) n = up(n);
    return !!n;
  };

  function active() {
    let el = document.activeElement;
    for (let inner = el; inner; inner = el.shadowRoot?.activeElement || frameDocument(el)?.activeElement) el = inner;
    return el;
  }

  // The deepest element at a point.
  function pick(x, y) {
    let root = document, el = null;
    for (;;) {
      const hit = root.elementFromPoint(x, y);
      if (!hit || hit === el) return el;
      el = hit;
      root = el.shadowRoot || frameDocument(el);
      if (!root) return el;
      if (!el.shadowRoot) {
        const [left, top] = origin(el);
        x -= left, y -= top;
      }
    }
  }

  // ---- geometry and visibility

  function origin(frame) {
    const box = frame.getBoundingClientRect();
    return [box.left + frame.clientLeft, box.top + frame.clientTop];
  }

  function offset(el) {
    let x = 0, y = 0;
    for (let f = el.ownerDocument.defaultView.frameElement; f; f = f.ownerDocument.defaultView.frameElement) {
      const [left, top] = origin(f);
      x += left, y += top;
    }
    return [x, y];
  }

  const size = b => b ? b.width * b.height : 0;

  function box(el) {
    let best = null;  // a link over two lines has two boxes, and the middle of both can be outside of it
    for (const one of el.getClientRects()) if (size(one) > size(best)) best = one;
    if (size(best) > 4) return best;
    const range = el.ownerDocument.createRange();  // "display: contents", or a link around floating content
    range.selectNodeContents(el);
    best = range.getBoundingClientRect();
    return size(best) > 4 ? best : null;
  }

  function visible(el) {
    // A styled checkbox or upload button is often a transparent input on top of its picture.
    return el.checkVisibility({visibilityProperty: true, opacityProperty: el.localName !== 'input'}) && !!box(el);
  }

  // What the user sees and clicks: the label when the input itself is hidden.
  function face(el) {
    const label = el.localName === 'input' && el.labels?.[0];
    return label && (!visible(el) || size(el.getBoundingClientRect()) <= 4) ? label : el;
  }

  const styleOf = el => el.ownerDocument.defaultView.getComputedStyle(el);
  const unclickable = el => styleOf(el).pointerEvents === 'none';

  // A point where a click reaches the element, or null. `clip` is the visible part of this world.
  function aim(el, [dx, dy], clip, b = box(face(el))) {
    if (!b) return null;
    const left = Math.max(b.left + dx, clip[0]), right = Math.min(b.right + dx, clip[2]);
    const top = Math.max(b.top + dy, clip[1]), bottom = Math.min(b.bottom + dy, clip[3]);
    if (right - left < 1 || bottom - top < 1) return null;
    for (const [fx, fy] of [[.5, .5], [.5, .2], [.5, .8], [.15, .5], [.85, .5]]) {
      const x = left + (right - left) * fx, y = top + (bottom - top) * fy;
      const hit = pick(x, y);
      for (let n = hit; n; n = up(n)) if (n === el || n.localName === 'label' && n.control === el) return [x, y];
      if (hit && inside(hit, el) && unclickable(el)) return [x, y];
    }
    return null;
  }

  const view = clip => clip || [0, 0, innerWidth, innerHeight];

  // ---- what an element is

  const clean = (text, max) => {
    const line = (text || '').replace(/\s+/g, ' ').trim();
    return line.length > max ? line.slice(0, max).toWellFormed() : line;
  };
  const textOf = node => node.innerText ?? node.textContent ?? '';

  function roleOf(el) {
    const aria = (el.getAttribute('role') || '').trim().split(/\s+/)[0].toLowerCase();
    const role = ARIA_ROLES[aria] ?? aria;
    if (role) return role;
    if (el.localName === 'input') return INPUT_ROLES[el.type] || 'edit';
    if (TAG_ROLES[el.localName]) return TAG_ROLES[el.localName];
    if (el.isContentEditable) return 'edit';
    return el.matches('button,summary,[onclick]') || cursor(el) ? 'button' : 'group';
  }

  const cursor = el => styleOf(el).cursor === 'pointer';
  // Many pages have clickable elements that only the mouse pointer shows. Children inherit the pointer.
  const clickable = el => el.matches(CLICKABLE)
    || cursor(el) && el.localName !== 'label' && !(el.parentElement && cursor(el.parentElement));
  const isText = el => el.localName === 'textarea' || el.isContentEditable
    || el.localName === 'input' && !INPUT_ROLES[el.type] && el.type !== 'hidden';

  function contentName(el) {
    let text = textOf(el).trim();
    if (!text) text = [...el.querySelectorAll('slot')].flatMap(s => s.assignedNodes({flatten: true})).map(textOf).join(' ');
    if (text.trim()) return text;
    const picture = el.querySelector('[aria-label],img[alt]:not([alt=""]),svg title');
    return picture && (picture.getAttribute('aria-label') || picture.getAttribute('alt') || picture.textContent);
  }

  function ariaName(el) {
    const root = el.getRootNode();
    const by = (el.getAttribute('aria-labelledby') || '').split(/\s+/).filter(Boolean)
      .map(id => root.getElementById(id)).filter(Boolean)
      .map(n => n.getAttribute('aria-label') || textOf(n)).join(' ');
    return by.trim() || el.getAttribute('aria-label');
  }

  function nameOf(el) {
    const field = isText(el) || el.localName === 'select' || el.localName === 'input';
    const label = () => [...el.labels || []].map(l => l.innerText.replace(el.innerText || '\0', '')).join(' ');
    const button = () => el.localName === 'input' && INPUT_ROLES[el.type] === 'button' && el.type !== 'color'
      && (el.value && el.type !== 'file' ? el.value : {submit: 'Submit', reset: 'Reset', file: 'Choose file'}[el.type]);
    const sources = [
      () => ariaName(el),
      () => field && label(),
      () => el.getAttribute('alt'),
      button,
      () => !field && contentName(el),
      () => el.title,
      () => el.getAttribute('placeholder') || el.getAttribute('aria-placeholder') || el.getAttribute('data-placeholder'),
      () => field && el.getAttribute('name'),
    ];
    for (const source of sources) {
      const name = clean(source(), 120);
      if (name) return name;
    }
    return '';
  }

  function secret(el) {
    if (el.localName !== 'input') return false;
    if (el.type === 'password') secrets.add(el);
    return secrets.has(el) || SECRET.test(el.autocomplete || el.getAttribute('autocomplete') || '');
  }

  function valueOf(el) {
    if (secret(el)) return '';
    if (el.localName === 'select') {
      const options = [...el.options].slice(0, 50).map(o => clean(o.label, 60)).join(', ');
      return `${clean(el.selectedOptions[0]?.label, 60)} [options: ${options}]`;
    }
    if (el.checked === true || el.getAttribute('aria-checked') === 'true') return 'checked';
    if (el.localName === 'textarea' || el.localName === 'input' && !['checkbox', 'radio'].includes(el.type)) {
      return el.value.slice(0, 500).toWellFormed();
    }
    return el.isContentEditable ? clean(textOf(el), 500) : '';
  }

  // The button that Enter presses in this field, by the rules for implicit submission.
  function submitOf(el, cache) {
    const form = ['input', 'select'].includes(el.localName) && INPUT_ROLES[el.type] !== 'button' && el.form;
    if (!form) return '';
    if (!cache.has(form)) {
      const parts = [...form.getRootNode().querySelectorAll('button,input')].filter(part => part.form === form);
      const button = parts.find(part => part.type === 'submit' || part.type === 'image');
      const alone = parts.filter(part => BLOCKS_ENTER.test(part.type)).length <= 1;
      cache.set(form, button ? nameOf(button) : alone ? clean(ariaName(form), 120) : '');
    }
    return cache.get(form);
  }

  // Text as it is shown, also when it comes from shadow roots and slots, which innerText leaves out.
  function shownText(node) {
    if (node.nodeType === Node.TEXT_NODE) return node.data;
    if (node.nodeType !== Node.ELEMENT_NODE || node.matches('style,script,template,select,textarea')) return '';
    if (node.localName !== 'slot' && !node.checkVisibility({visibilityProperty: true})) return '';
    const slotted = node.localName === 'slot' ? node.assignedNodes({flatten: true}) : [];
    return [...slotted.length ? slotted : (node.shadowRoot || node).childNodes].map(shownText).join(' ');
  }

  function dialogOf(el, cache) {
    let dialog = el;
    while (dialog && !dialog.matches(DIALOG)) dialog = up(dialog);
    if (!dialog) return '';
    if (!cache.has(dialog)) {
      const plain = ![dialog, ...dialog.querySelectorAll('*')].some(n => n.shadowRoot || n.localName === 'slot');
      cache.set(dialog, clean(plain ? textOf(dialog) : shownText(dialog), 300));
    }
    return cache.get(dialog);
  }

  const isEnabled = el => !(el.matches(':disabled') || el.getAttribute('aria-disabled') === 'true' || unclickable(el));

  function describe(el, [dx, dy], focus = active(), b = box(face(el)), cache = new Map()) {
    const rect = [b.left + dx, b.top + dy, b.right + dx, b.bottom + dy].map(Math.round);
    return [numberOf(el), roleOf(el), nameOf(el), el.id, rect, isEnabled(el), el === focus, secret(el), valueOf(el),
      submitOf(el, cache), dialogOf(el, cache)];
  }

  // ---- reading the page

  function walk(root, at, found) {
    roots.push(root);
    for (const el of root.querySelectorAll('*')) {
      if (isFrame(el)) {
        const doc = el.contentDocument, [left, top] = origin(el);
        if (doc) walk(doc, [at[0] + left, at[1] + top], found);
        else found.push([el, at]);
        continue;
      }
      if (clickable(el)) found.push([el, at]);
      if (el.shadowRoot) walk(el.shadowRoot, at, found);
    }
  }

  // Elements in document order. `everything` includes what is outside of the viewport or covered.
  function scan(everything, clip) {
    roots = [];
    const found = [], rows = new Map(), frames = [], focus = active(), seen = view(clip), cache = new Map();
    walk(document, [0, 0], found);
    for (const [el, at] of found) {
      const shown = face(el), b = box(shown);
      if (!b || !everything && !aim(el, at, seen, b) || !visible(shown)) continue;
      if (isFrame(el)) {
        frames.push([numberOf(el), rows.size]);
        continue;
      }
      const row = describe(el, at, focus, b, cache), strong = el.matches(CONTROL);
      if (!strong && !row[2]) continue;
      let outer = up(el);
      while (outer && !rows.has(outer)) outer = up(outer);
      if (outer) {
        // One thing on the screen is often several nested elements. Keep one of them.
        const above = rows.get(outer), same = !row[2] || row[2] === above.row[2];
        if (same && strong && !above.strong) rows.delete(outer);
        else if (same || !strong && LEAVES.has(above.row[1])) continue;
      }
      rows.set(el, {row, strong});
    }
    return {title: document.title, rows: [...rows.values()].map(r => r.row), frames};
  }

  // Offset and visible part of an iframe from another site, and the dialog around it, for its own world.
  function frame(number, clip) {
    const el = nodeOf(number);
    if (!el) return null;
    const [dx, dy] = offset(el), [left, top] = origin(el), [l, t, r, b] = view(clip);
    const x = left + dx, y = top + dy;
    return [x, y, [Math.max(l - x, 0), Math.max(t - y, 0), Math.min(r - x, el.clientWidth), Math.min(b - y, el.clientHeight)],
      dialogOf(el, new Map())];
  }

  function refresh(number) {
    const el = nodeOf(number);
    return el && visible(face(el)) ? describe(el, offset(el)) : null;
  }

  function bring(el) {
    face(el).scrollIntoView({block: 'center', inline: 'nearest', behavior: 'instant'});
  }

  function reveal(number) {
    const el = nodeOf(number);
    if (el) bring(el);
  }

  function reachable(number, clip) {
    const el = nodeOf(number);
    return el && visible(face(el)) && aim(el, offset(el), view(clip)) ? describe(el, offset(el)) : null;
  }

  function focused() {
    const el = active();
    if (!el || el.matches('body,html') && !el.isContentEditable) return null;
    return isFrame(el) ? {frame: numberOf(el)} : {title: document.title, row: describe(el, offset(el))};
  }

  function at(screenX, screenY) {
    // Chrome gives window sizes in unscaled pixels. The page zoom is what is left of devicePixelRatio
    // after the scaling of the monitor, and Windows scales monitors in steps of 25%.
    const scale = Math.max(1, Math.round(devicePixelRatio * innerWidth / outerWidth * 4) / 4);
    const zoom = devicePixelRatio / scale;
    const border = Math.max(0, (outerWidth - innerWidth * zoom) / 2);
    const bar = outerHeight - innerHeight * zoom - border;
    let el = pick((screenX / scale - window.screenX - border) / zoom, (screenY / scale - window.screenY - bar) / zoom);
    while (el && el.localName !== 'label' && !clickable(el)) el = up(el);
    if (el?.localName === 'label') el = el.control;
    return el ? {title: document.title, row: describe(el, offset(el))} : null;
  }

  // ---- acting

  function target(number, clip) {
    const el = nodeOf(number);
    if (!el) return {error: 'The element is no longer on the page.'};
    if (!isEnabled(el)) return {error: `"${nameOf(el)}" is disabled.`};
    const point = aim(el, offset(el), view(clip));
    if (point) return {point};
    const b = box(face(el));
    if (!b) return {error: `"${nameOf(el)}" is not visible.`};
    const [dx, dy] = offset(el), hit = pick(b.left + b.width / 2 + dx, b.top + b.height / 2 + dy);
    return {hidden: true, around: !!hit && inside(hit, el), by: hit ? nameOf(hit) || `<${hit.localName}>` : ''};
  }

  // The middle of a slider's knob, now or at another level (0 to 1).
  function knob(number, level) {
    const el = nodeOf(number);
    if (!el) return {error: 'The element is no longer on the page.'};
    if (!isEnabled(el)) return {error: `"${nameOf(el)}" is disabled.`};
    const own = el.localName === 'input', [dx, dy] = offset(el), b = el.getBoundingClientRect();
    // The element can be the knob itself. Then the track is the first much longer element around it.
    const long = r => Math.max(r.width, r.height), wide = Math.min(b.width, b.height);
    let track = el;
    if (!own && long(b) < 3 * wide) {
      while (track && long(track.getBoundingClientRect()) < 3 * wide) track = track.parentElement;
      if (!track) return {error: `"${nameOf(el)}" does not tell its length.`};
      if (level === null) return {point: [b.left + b.width / 2 + dx, b.top + b.height / 2 + dy]};
    }
    const num = (text, other) => text === null || text === '' || isNaN(text) ? other : +text;
    const aria = name => el.getAttribute('aria-value' + name);
    const low = num(own ? el.min : aria('min'), 0), high = num(own ? el.max : aria('max'), 100);
    const now = num(own ? el.value : aria('now'), NaN);
    const part = level ?? (now - low) / (high - low);
    if (!isFinite(part)) return {error: `"${nameOf(el)}" does not tell its level.`};
    const t = track.getBoundingClientRect(), flat = t.width >= t.height;
    const size = own ? Math.min(16, t.width, t.height) : track === el ? 0 : flat ? b.width : b.height;
    const from = flat && styleOf(el).direction !== 'rtl' ? part : 1 - part;  // vertical ones begin at the bottom
    const along = (start, length) => start + size / 2 + from * (length - size);
    return {point: flat ? [along(t.left, t.width) + dx, t.top + t.height / 2 + dy]
      : [t.left + t.width / 2 + dx, along(t.top, t.height) + dy]};
  }

  const press = number => nodeOf(number)?.click();

  // Make a text field ready for Input.insertText. {done: true} when the value is set here already.
  function prepare(number, text) {
    let fresh = false;
    if (number) {
      let el = nodeOf(number);
      if (!el) return {error: 'The element is no longer on the page.'};
      el = el.localName === 'label' && el.control || el;
      if (el.localName !== 'select' && !isText(el) && !SET_DIRECTLY.test(el.type)) {
        const inner = [...el.querySelectorAll('input,textarea,[contenteditable]')].find(isText);
        if (!inner) return {error: `"${nameOf(el)}" is not a text field.`};
        el = inner;
      }
      if (secret(el)) return {blocked: 'This is a password field.'};
      const before = active();
      if (el !== before) {
        fresh = true;
        el.focus();
        if (active() === before) return {error: `"${nameOf(el)}" does not take the focus.`};
      }
    }
    const el = active();
    if (el && isFrame(el)) return {frame: numberOf(el)};
    if (el && secret(el)) return {blocked: 'This is a password field.'};
    if (el?.localName === 'select') return choose(el, text);
    if (el && SET_DIRECTLY.test(el.type)) return assign(el, text);
    if (!el || !isText(el)) return {error: 'No text field has the focus.'};
    if (el.readOnly) return {error: `"${nameOf(el)}" is read-only.`};
    if (el.localName === 'input' && /[\r\n]/.test(text)) return {error: 'This field takes only one line.'};
    return {fresh, filled: !!(el.value ?? textOf(el).trim())};
  }

  function announce(el) {
    el.dispatchEvent(new Event('input', {bubbles: true, composed: true}));
    el.dispatchEvent(new Event('change', {bubbles: true}));
    return {done: true};
  }

  function choose(el, text) {
    const plain = s => clean(s, 200).toLowerCase(), wanted = plain(text);
    const options = [...el.options].filter(o => !o.disabled);
    const starts = options.filter(o => plain(o.label).startsWith(wanted));
    const option = options.find(o => plain(o.label) === wanted) || options.find(o => plain(o.value) === wanted)
      || (starts.length === 1 && wanted ? starts[0] : null);
    if (!option) return {error: `"${nameOf(el)}" has no option "${clean(text, 60)}". ${valueOf(el)}`};
    el.selectedIndex = option.index;
    return announce(el);
  }

  function assign(el, text) {
    const before = el.value;
    el.value = text;
    if (el.value.toLowerCase() === text.toLowerCase()) return announce(el);
    el.value = before;
    return {error: `"${clean(text, 40)}" does not fit into this ${el.type} field.`};
  }

  function scroll(number, dx, dy) {
    const starts = number ? [nodeOf(number)] : [active(), pick(innerWidth / 2, innerHeight / 2)];
    const move = el => {
      const {scrollTop, scrollLeft} = el;
      el.scrollBy({left: dx, top: dy, behavior: 'instant'});
      return el.scrollTop !== scrollTop || el.scrollLeft !== scrollLeft;
    };
    for (const start of starts) {
      for (let el = start; el && !el.matches('html,body'); el = up(el)) {
        const style = styleOf(el);
        if (/auto|scroll/.test(dy ? style.overflowY : style.overflowX) && move(el)) return true;
      }
    }
    for (let doc = starts.at(-1)?.ownerDocument; doc; doc = doc.defaultView.frameElement?.ownerDocument) {
      if (doc.scrollingElement && move(doc.scrollingElement)) return true;
    }
    return document.scrollingElement ? move(document.scrollingElement) : false;
  }

  // ---- changes

  let changed = 0, watching = false, repeats = new WeakMap();
  const observer = new MutationObserver(records => {
    for (const {type, target} of records) {
      // A script that animates sets the same attributes in every frame. That is not the page still working.
      const count = type === 'attributes' ? (repeats.get(target) || 0) + 1 : 0;
      if (count) repeats.set(target, count);
      if (count <= 10) changed = performance.now();
    }
  });

  // The input can arrive long after mark() when the computer is busy. The page starts its work only then.
  for (const type of ['click', 'auxclick', 'contextmenu', 'keydown', 'input']) {
    addEventListener(type, () => { changed = performance.now(); }, {capture: true, passive: true});
  }

  function mark() {
    changed = performance.now();
    repeats = new WeakMap();
    watching = true;
    for (const root of roots) observer.observe(root, {subtree: true, childList: true, characterData: true, attributes: true});
  }

  function quiet(ms, limit) {
    if (!watching) mark();
    const end = performance.now() + limit;
    return new Promise(resolve => {
      const check = () => {
        const now = performance.now(), left = changed + ms - now;
        if (left > 0 && now < end) return setTimeout(check, Math.min(left, end - now));
        observer.disconnect();
        watching = false;
        resolve(left <= 0);
      };
      check();
    });
  }

  // ---- which tab the user looks at

  const state = () => ({
    focus: document.visibilityState === 'visible' ? document.hasFocus() : null,
    url: location.href,
    ready: document.readyState !== 'loading',
  });
  let waiting = [];  // one per connection
  let came = document.hasFocus();  // to the front, and nobody was told yet
  const arrive = () => {
    if (document.visibilityState !== 'visible') return;
    came = !waiting.length;
    for (const tell of waiting) tell(state());
    waiting = [];
  };
  document.addEventListener('visibilitychange', arrive);
  addEventListener('focus', arrive);

  // The state now, or as soon as the tab comes to the front.
  function front(now) {
    if (now) return state();
    return new Promise(resolve => {
      waiting.push(resolve);
      if (came) arrive();
    });
  }

  new MutationObserver(records => {
    for (const {target, oldValue} of records) if (oldValue?.toLowerCase() === 'password') secrets.add(target);
  }).observe(document, {subtree: true, attributes: true, attributeFilter: ['type'], attributeOldValue: true});

  globalThis.fc = {scan, frame, refresh, reveal, reachable, focused, at, target, knob, press, prepare, scroll, mark, quiet, front, nodeOf};
})();
