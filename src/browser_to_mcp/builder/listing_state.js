// A handle local to this inspection. No page globals, MutationObservers or persistent timers.
// Numeric IDs in a snapshot describe order. WeakMap keys describe identity across samples.
(snapshot, epoch) => {
  const root = document.documentElement;
  const url = location.href;
  const identities = new WeakMap();
  let next = 0, revision = 0, previous = [];
  const identity = element => {
    if (!identities.has(element)) identities.set(element, ++next);
    return identities.get(element);
  };
  // Metadata can corroborate visible headings. No script text or hidden values leave the page.
  function structuredTitles(nodes) {
    const scripts = document.querySelectorAll('script[type="application/ld+json"]');
    if (scripts.length !== 1 || scripts[0].textContent.length > 32768) return;
    let data;
    try { data = JSON.parse(scripts[0].textContent); } catch { return; }
    const list = data?.itemListElement;
    if (data?.['@type'] !== 'ItemList' || !Array.isArray(list) || !list.length ||
        list.length > 500) return;
    const rows = nodes.filter(n => n.tag === 'article' || n.tag === 'li');
    if (rows.length !== list.length ||
        rows.some(row => row.parent !== rows[0].parent || row.tag !== rows[0].tag))
      return 'conflict';
    const headings = nodes.filter(n => /^h[1-6]$/.test(n.tag) && nodes[n.parent] &&
      nodes[n.parent].tag === rows[0].tag);
    if (headings.length !== rows.length) return 'conflict';
    return headings.every((node, i) => {
      const entry = list[i];
      const item = entry?.item || entry;
      const title = item?.title || item?.name;
      return node.parent === rows[i].id && node.tag === headings[0].tag &&
        node.text && node.text.length < 512 &&
        !nodes.some(child => child.parent === node.id) &&
        (entry?.position === undefined || entry.position === i + 1) &&
        typeof title === 'string' && title.trim().replace(/\s+/g, ' ') === node.text;
    }) ? 'matched' : 'conflict';
  }
  return inventory => {
    // A same-context navigation or document rewrite can leave this handle alive.
    if (root !== document.documentElement || url !== location.href) return {stale: true};
    const refs = [];
    const view = snapshot(inventory, (element, index, owners) => {
      const id = identity(element);
      refs[index] = owners ? [...owners.map(identity), id].join('/') : id;
    });
    const {nodes, ...metadata} = view;
    if (!inventory && !metadata.clipped && !metadata.sampled_groups) {
      const structured = structuredTitles(nodes);
      if (structured) metadata.structured = structured;
    }
    const changed = [];
    const current = nodes.map((node, index) => {
      const encoded = JSON.stringify(node);
      const prior = previous[index];
      if (!prior || prior.ref !== refs[index] || prior.encoded !== encoded)
        changed.push([refs[index], node]);
      return {ref: refs[index], encoded};
    });
    previous = current;
    return {epoch, base: revision++, length: nodes.length, changed, metadata};
  };
}
