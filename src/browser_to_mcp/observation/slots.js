// Capture document identity, row positions and embedding references. Return only
// measurements to Python. The reviewed URLs always come from the immutable plan.
(config, embeddings) => {
  const {area, rows, rules, limit, parent} = config;
  const selectors = rules.map(rule => rule.selector);
  const root = area ? composed.query(document, area)[0] : document.body;
  const rowNodes = () => rows && root ? [...composed.query(root, rows)] : [];
  const original = rowNodes();
  const documentRoot = document.documentElement;
  const frames = composed.frames();
  // Even removal followed by reinsertion of the very same node invalidates
  // the earlier evidence. Track only the lifetime of this snapshot.
  let replaced = false;
  const observer = new MutationObserver(changes => {
    for (const change of changes) {
      if (change.type === 'attributes' && frames.includes(change.target)) replaced = true;
      for (const node of change.removedNodes) {
        if (frames.some(frame => node.contains(frame) || composed.contains(node, frame))) replaced = true;
      }
    }
  });
  const watched = new Set([document]);
  for (const frame of frames) {
    for (let el = frame; el; el = composed.parent(el)) watched.add(el.getRootNode());
  }
  for (const target of watched) observer.observe(target, {
    subtree: true, childList: true, attributes: true, attributeFilter: ['src', 'srcdoc', 'sandbox', 'csp']
  });
  const describe = () => {
    composed.reset();
    if (replaced) return {error: 'identity'};
    const areas = area ? composed.query(document, area) : [document.body];
    if (document.documentElement !== documentRoot || location.href !== parent || !root?.isConnected ||
        areas.length !== 1 || areas[0] !== root) return {error: 'identity'};
    const current = rowNodes();
    const elements = composed.frames();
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
    const evidence = embeddings(area, limit, rows, selectors, false, elements);
    const slots = [];
    let previous = null;
    for (const [i, item] of evidence.entries()) {
      if (item.relationship !== 'approved') continue;
      const el = frames[i];
      const rule = rules[item.index];
      if (el.src !== rule.url || el.hasAttribute('srcdoc') || !composed.contains(root, el) ||
          elements.filter(node => node.matches(rule.selector)).length !== 1) return {error: 'changed'};
      const rect = el.getBoundingClientRect();
      if (previous && previous.bottom > rect.top) return {error: 'order'};
      previous = rect;
      let before = 0;
      for (const row of original) {
        const r = row.getBoundingClientRect();
        const earlier = composed.precedes(row, el);
        if (composed.contains(row, el) || !r.height || (earlier ? r.bottom > rect.top : r.top < rect.bottom))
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
