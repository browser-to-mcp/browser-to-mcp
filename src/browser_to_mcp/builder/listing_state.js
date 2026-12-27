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
  return inventory => {
    // A same-context navigation or document rewrite can leave this handle alive.
    if (root !== document.documentElement || url !== location.href) return {stale: true};
    const refs = [];
    const view = snapshot(inventory, (element, index, owners) => {
      const id = identity(element);
      refs[index] = owners ? [...owners.map(identity), id].join('/') : id;
    });
    const {nodes, ...metadata} = view;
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
