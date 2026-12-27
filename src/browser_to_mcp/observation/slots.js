// Capture document identity, row positions and embedding references. Return only
// measurements to Python. The reviewed URLs always come from the immutable plan.
(config, embeddings) => {
  const {area, rows, rules, limit, parent} = config;
  const selectors = rules.map(rule => rule.selector);
  const root = area ? document.querySelector(area) : document.body;
  const rowNodes = () => rows && root ? [...root.querySelectorAll(rows)] : [];
  const original = rowNodes();
  const documentRoot = document.documentElement;
  const frames = [...document.querySelectorAll('iframe,frame')];
  // Even removal followed by reinsertion of the very same node invalidates
  // the earlier evidence. Track only the lifetime of this snapshot.
  let replaced = false;
  const observer = new MutationObserver(changes => {
    for (const change of changes) {
      if (change.type === 'attributes' && frames.includes(change.target)) replaced = true;
      for (const node of change.removedNodes) {
        if (frames.some(frame => node.contains(frame))) replaced = true;
      }
    }
  });
  observer.observe(document, {
    subtree: true, childList: true, attributes: true, attributeFilter: ['src', 'srcdoc', 'sandbox', 'csp']
  });
  const describe = () => {
    if (replaced) return {error: 'identity'};
    if (document.documentElement !== documentRoot || location.href !== parent || !root?.isConnected ||
        (area && document.querySelectorAll(area).length !== 1)) return {error: 'identity'};
    const current = rowNodes();
    const elements = document.querySelectorAll('iframe,frame');
    if (original.length !== current.length || current.some((row, i) => original[i] !== row) ||
        frames.length !== elements.length || frames.some((el, i) => el !== elements[i]))
      return {error: 'identity'};
    let previousRow;
    for (const row of current) {
      const rect = row.getBoundingClientRect();
      if (!rect.height || !rect.width || (previousRow && (rect.top < previousRow.top ||
          (rect.top === previousRow.top && rect.left <= previousRow.left))))
        return {error: 'order'};
      previousRow = rect;
    }
    const evidence = embeddings(area, limit, rows, selectors);
    const slots = [];
    let previous = null;
    for (const [i, item] of evidence.entries()) {
      if (item.relationship !== 'approved') continue;
      const el = frames[i];
      const rule = rules[item.index];
      if (el.src !== rule.url || el.hasAttribute('srcdoc') || !root.contains(el) ||
          document.querySelectorAll(rule.selector).length !== 1) return {error: 'changed'};
      const rect = el.getBoundingClientRect();
      if (previous && previous.bottom > rect.top) return {error: 'order'};
      previous = rect;
      let before = 0;
      for (const row of original) {
        const r = row.getBoundingClientRect();
        const earlier = !!(row.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING);
        if (row.contains(el) || !r.height || (earlier ? r.bottom > rect.top : r.top < rect.bottom))
          return {error: 'order'};
        if (earlier) before++;
      }
      slots.push({index: item.index, before});
    }
    return {evidence, slots, length: original.length};
  };
  describe.stop = () => observer.disconnect();
  return describe;
}
