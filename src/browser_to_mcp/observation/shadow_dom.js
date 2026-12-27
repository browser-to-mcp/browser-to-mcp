// One short-lived traversal. Never invoke page-provided extractors or retain DOM handles.
() => {
  const maxNodes = 25000;
  const roots = new Set();
  let started = performance.now();
  let visited = 0;
  let order;
  let descendants = new WeakMap();
  function reset() {
    started = performance.now();
    visited = 0;
    roots.clear();
    order = undefined;
    descendants = new WeakMap();
  }
  function fail(code) { throw new Error(code); }
  function charge() {
    if (++visited > maxNodes || (visited % 128 === 0 && performance.now() - started > 500))
      fail('component_limit');
  }
  function open(host, depth) {
    const root = host.shadowRoot;
    if (!root || root.mode !== 'open') fail('component_unavailable');
    roots.add(root);
    if (roots.size > 512 || depth > 8) fail('component_limit');
    return root;
  }
  const slot = el => el instanceof HTMLSlotElement && el.getRootNode() instanceof ShadowRoot;
  function children(el, depth) {
    if (el.shadowRoot) return open(el, depth).childNodes;
    if (slot(el)) {
      const assigned = el.assignedNodes();
      if (assigned.length) return assigned;
    }
    return el.childNodes;
  }
  // Only a real shadow root links to a host. Documents may have unrelated named elements.
  const parent = el => el.assignedSlot || el.parentElement ||
    (el.parentNode instanceof ShadowRoot ? el.parentNode.host : null);
  function closest(node, selector) {
    for (let item = node; item; item = parent(item))
      if (item.matches(selector)) return item;
    return null;
  }
  function contains(root, node) {
    for (let item = node; item; item = parent(item)) if (item === root) return true;
    return false;
  }
  function visible(el) {
    if (closest(el, '[hidden]')) return false;
    // Slots normally have no box. Their nearest boxed ancestor must be visible.
    while (el && getComputedStyle(el).display === 'contents') {
      const style = getComputedStyle(el);
      if (style.visibility !== 'visible' || style.opacity === '0') return false;
      el = parent(el);
    }
    return !!el && el.checkVisibility({opacityProperty: true, visibilityProperty: true});
  }
  // Walk slot assignments in their rendered position. Never enter another host
  // implicitly when resolving a selector. Crossing a root needs an explicit hop.
  function *walk(scope, cross = false) {
    const stack = [{nodes: scope instanceof ShadowRoot ? scope.childNodes :
      children(scope, 1), i: 0, depth: 0}];
    while (stack.length) {
      const top = stack[stack.length - 1];
      if (top.i === top.nodes.length) { stack.pop(); continue; }
      const node = top.nodes[top.i++];
      charge();
      if (node.nodeType !== Node.ELEMENT_NODE) continue;
      yield node;
      if (node.shadowRoot && !cross) continue;
      const depth = top.depth + Number(!!node.shadowRoot);
      stack.push({nodes: children(node, depth), i: 0, depth});
    }
  }
  function select(scope, css) {
    if (css === ':scope' && scope instanceof Element) return [scope];
    if (scope instanceof ShadowRoot || scope.getRootNode() instanceof ShadowRoot) {
      if (scope.shadowRoot) return [];
      // Fields in a row share this one synchronous walk. Rebuild after every sample.
      if (!descendants.has(scope)) descendants.set(scope, [...walk(scope)]);
      const nodes = descendants.get(scope);
      if (css.includes(':scope')) {
        const native = new Set(scope.querySelectorAll(css));
        return nodes.filter(el => native.has(el));
      }
      return nodes.filter(el => el.matches(css));
    }
    const nodes = scope.querySelectorAll(css);
    if (nodes.length > maxNodes) fail('component_limit');
    return [...nodes];
  }
  function query(scope, selector) {
    if (!selector.includes('>>>') || CSS.supports('selector(' + selector + ')'))
      return select(scope, selector);
    const hops = selector.split('>>>').map(part => part.trim());
    for (const hop of hops.slice(0, -1)) {
      const hosts = select(scope, hop);
      if (hosts.length > 1) fail('component_ambiguous');
      if (!hosts.length || !visible(hosts[0])) fail('component_unavailable');
      // Relative row/field paths inherit the depth of their results area.
      let depth = 1;
      for (let el = parent(hosts[0]); el; el = parent(el))
        if (el.shadowRoot) depth++;
      scope = open(hosts[0], depth);
    }
    return select(scope, hops.at(-1));
  }
  function text(element) {
    // A host is not itself a field inside its root. Require the next explicit hop.
    if (element.shadowRoot) fail('component_unavailable');
    if (!slot(element) && !element.querySelector('slot')) return element.innerText;
    const pieces = [];
    const stack = [element];
    // Collapse adjoining block boundaries, but keep every explicit line break.
    // Delay the separator so a surrounding block adds no leading or trailing newline.
    const endBlock = Symbol();
    let pendingBreak = false;
    function append(value) {
      if (!value) return;
      if (pendingBreak && pieces.length) pieces.push('\n');
      pendingBreak = false;
      pieces.push(value);
    }
    while (stack.length) {
      const node = stack.pop();
      if (node === endBlock) { pendingBreak = true; continue; }
      charge();
      if (node.nodeType === Node.TEXT_NODE) { append(node.data); continue; }
      if (node.nodeType !== Node.ELEMENT_NODE || !visible(node) ||
          node.matches('script,style,template,input,textarea,select,[contenteditable],iframe')) continue;
      if (node.shadowRoot) fail('component_unavailable');
      if (node.localName === 'br') { append('\n'); continue; }
      const display = getComputedStyle(node).display;
      if (/^(block|flow-root|list-item|flex|grid|table|table-row|table-cell)$/.test(display)) {
        pendingBreak = true;
        stack.push(endBlock);
      }
      const nodes = children(node, 0);
      if (nodes.length + stack.length > maxNodes) fail('component_limit');
      for (let i = nodes.length - 1; i >= 0; --i) stack.push(nodes[i]);
    }
    return pieces.join('');
  }
  // A frame remains an opaque embedding element. Never read through contentDocument.
  function frames() {
    const found = new Set();
    order = new Map();
    for (const el of walk(document, true)) {
      order.set(el, order.size);
      if (el.matches('iframe,frame')) found.add(el);
    }
    // Retain even unassigned light-DOM frames for the permission checks.
    for (const el of document.querySelectorAll('iframe,frame')) found.add(el);
    return [...found];
  }
  function precedes(a, b) {
    if (order) {
      if (!order.has(a) || !order.has(b)) fail('component_unavailable');
      return order.get(a) < order.get(b);
    }
    if (a.getRootNode() !== b.getRootNode()) fail('component_unavailable');
    return !!(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING);
  }
  return {children, parent, closest, contains, slot, visible, query, text, frames, precedes, charge, reset};
}
