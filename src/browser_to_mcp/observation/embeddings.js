// Parent evidence only. No child document, contentWindow or network probes.
(area, limit, rows, selectors = [], prefix = false,
 elements = document.querySelectorAll('iframe,frame'), staticPrefix = false) => {
  if (elements.length > limit) return [{relationship: 'limit'}];
  if (!elements.length) return [];
  let root = area && composed.query(document, area)[0];
  const selected = root;
  // body is often chosen for convenience. Narrow it only with positive row evidence.
  if (!root || root === document.body || root === document.documentElement) {
    const scopes = document.querySelectorAll('main,[role="main"]');
    const candidates = rows && root ? [...composed.query(root, rows)] : [];
    root = scopes.length === 1 && candidates.every(row => composed.contains(scopes[0], row))
      ? scopes[0] : null;
    if (!root && candidates.length) {
      let group = composed.parent(candidates[0]);
      while (group && !candidates.every(row => composed.contains(group, row))) group = composed.parent(group);
      if (group && group !== document.body && group !== document.documentElement) root = group;
    }
  }
  const landmarks = 'aside,footer,nav,header';
  const listing = '[role="list"],[role="feed"],[role="grid"],article,li,tr,[role="row"]';
  return Array.from(elements, el => {
    const inline = el.hasAttribute('srcdoc');
    if (el.localName !== 'iframe' || (inline && !staticPrefix) || el.hasAttribute('csp') ||
        (el.hasAttribute('sandbox') && !el.sandbox.contains('allow-same-origin')))
      return {relationship: 'unsupported'};
    const blank = !el.getAttribute('src')?.trim() || el.src === 'about:blank';
    let url;
    try { url = new URL(blank ? 'about:blank' : el.src); }
    catch { return {relationship: 'unsupported'}; }
    if (!blank && (!['http:', 'https:'].includes(url.protocol) || url.username || url.password))
      return {relationship: 'unsupported'};
    const host = url.hostname || null;
    const purpose = [url.hostname, url.pathname, url.search, el.title, el.id, el.name, el.getAttribute('aria-label')];
    if (purpose.some(value => /captcha|challenge|verify you are human|sign[-_ ]?in|login|payment|checkout/i.test(value)))
      return {relationship: 'access_check', host};
    const trigger = blank ? 'blank' : undefined;
    const visible = el.checkVisibility({opacityProperty: true, visibilityProperty: true});
    const box = el.getBoundingClientRect();
    if (staticPrefix && !inline && (blank || visible))
      return {relationship: 'unsupported'};
    // Scripts and subrequests are disabled. Defer the decision at inspection
    // and prove order again against the original selection at extraction.
    if (inline) {
      if (elements.length !== 1 || el.hasAttribute('src') || el.hasAttribute('sandbox') ||
          !visible || !box.width || !box.height ||
          composed.closest(el, listing + ',[hidden],[aria-busy],[aria-controls]'))
        return {relationship: 'unsupported'};
      const found = selected && rows ? composed.query(selected, rows) : [];
      if ((!area && !rows) || (found.length && found.every(row => {
        const r = row.getBoundingClientRect();
        return composed.visible(row) && r.width && r.height && r.bottom <= box.top &&
          !composed.contains(row, el) && composed.precedes(row, el);
      }))) return {relationship: 'trailing'};
      return {relationship: 'uncertain', trigger: 'order'};
    }
    const matches = selectors.filter(selector => el.matches(selector));
    if (matches.length) {
      if (matches.length !== 1 || !visible || blank || !box.width || !box.height)
        return {relationship: 'uncertain', host, trigger};
      return {relationship: 'approved', host, index: selectors.indexOf(matches[0])};
    }
    // Defer a visible unapproved listing slot during disposable inspection.
    // Extraction checks that all rows precede the frame in the DOM and on screen.
    if (prefix && root && composed.contains(root, el) && !blank && visible && box.height && box.width &&
        !composed.closest(el, listing) && elements.length === 1) {
      const found = rows ? [...composed.query(root, rows)] : [];
      if (!area || (found.length && found.every(row => {
        const r = row.getBoundingClientRect();
        return r.height > 0 && r.bottom <= box.top &&
          composed.precedes(row, el);
      }))) return {relationship: 'trailing', host};
    }
    if ((root && composed.contains(root, el)) || composed.closest(el, listing))
      return {relationship: 'listing', host, trigger};
    const landmark = composed.closest(el, landmarks);
    if (visible && root) {
      // display:contents has no box. Use actual row rectangles in that case.
      const rects = root.getClientRects().length ? [root] : root.children;
      for (const item of rects) {
        const r = item.getBoundingClientRect();
        if (box.left < r.right && box.right > r.left && box.top < r.bottom && box.bottom > r.top)
          return {relationship: 'uncertain', host, trigger: 'overlap'};
      }
    }
    if (landmark && (!root || !composed.contains(landmark, root)) &&
        !composed.closest(el, '[aria-busy],[aria-controls]') &&
        !landmark.querySelector('[aria-controls],[aria-busy],[role="feed"],[role="list"]'))
      return {relationship: 'peripheral', host, trigger};
    if (!visible && !blank && root && !composed.closest(el, '[aria-busy],[aria-controls]'))
      return {relationship: 'hidden', host};
    return {relationship: 'uncertain', host, trigger};
  });
}
