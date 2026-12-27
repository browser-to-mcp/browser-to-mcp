// One synchronous action, never a polling predicate. Workflows supply only fixed CSS.
({area, rows, paging, previousCount, listingEdge, components}) => {
  const query = components ? composed.query : (root, css) => root.querySelectorAll(css);
  const closest = components ? composed.closest : (node, css) => node.closest(css);
  const visible = el => el.getClientRects().length &&
    el.checkVisibility({opacityProperty: true, visibilityProperty: true});
  try {
    const roots = query(document, area);
    if (roots.length !== 1 || !visible(roots[0])) return 'invalid_results_area';

    // An update may already have arrived during the pacing delay.
    const items = query(roots[0], rows);
    if (items.length !== previousCount) return null;
    const contains = components ? composed.contains : (root, el) => root.contains(el);
    const parent = components ? composed.parent : el => el.parentElement;
    const scopes = paging.control_scope ? query(document, paging.control_scope) : [document];
    if (scopes.length !== 1 || (paging.control_scope &&
        (!contains(scopes[0], roots[0]) || !visible(scopes[0])))) return 'ambiguous_paging';
    const scope = scopes[0];
    if (paging.end_selector) {
      for (const marker of query(scope, paging.end_selector)) {
        if (visible(marker)) return null;
      }
    }
    if (paging.mode === 'scroll') {
      const explicit = paging.container_selector && query(document, paging.container_selector);
      if (explicit && (explicit.length !== 1 || !visible(explicit[0]) ||
          explicit[0] === document.body || explicit[0] === document.documentElement))
        return 'ambiguous_paging';
      const positioned = paging.position_attribute || items[0]?.hasAttribute('aria-posinset');
      // Keep one boundary row visible when the list advertises virtual positions.
      const stride = height => Math.max(1, height - Math.min(height / 2,
        items[items.length - 1].getBoundingClientRect().height));
      if (items.length) {
        for (let el = parent(items[0]); el; el = parent(el)) {
          if (!explicit && !contains(roots[0], el)) break;
          if (explicit && el !== explicit[0]) continue;
          if (/^(auto|scroll|overlay)$/.test(getComputedStyle(el).overflowY) &&
              el.scrollHeight > el.clientHeight && Array.from(items).every(item => contains(el, item))) {
            el.scrollTo({top: positioned ? el.scrollTop + stride(el.clientHeight) : el.scrollHeight,
                         behavior: 'instant'});
            return null;
          }
        }
      }
      if (explicit) return 'invalid_scroll_container';
      if (positioned && items.length) {
        window.scrollBy({top: stride(innerHeight), behavior:'instant'});
        return null;
      }
      const footer = document.scrollingElement.scrollHeight - scrollY -
        roots[0].getBoundingClientRect().bottom;
      if (listingEdge || footer > innerHeight) {
        // A long footer can put the listing sentinel far above the document end.
        roots[0].scrollIntoView({block: 'end', behavior: 'instant'});
        return null;
      }
      window.scrollTo({top: document.scrollingElement.scrollHeight, behavior: 'instant'});
      return null;
    }

    const controls = query(scope, paging.next_selector);
    if (controls.length > 1) return 'ambiguous_paging';
    const button = controls[0];
    if (paging.mode !== 'load_more' || controls.length !== 1 ||
        !(button instanceof HTMLButtonElement) || button.type !== 'button' || button.form ||
        closest(button, 'form,a,[inert],[contenteditable],[aria-hidden=true],[aria-disabled=true]') ||
        button.matches(':disabled,[formaction],[form],[popovertarget],[commandfor]') ||
        !visible(button)) return 'invalid_load_more_button';

    const label = button.innerText.trim().replace(/\s+/g, ' ');
    const accessible = button.getAttribute('aria-label')?.trim().replace(/\s+/g, ' ');
    if ((accessible && accessible.toLowerCase() !== label.toLowerCase()) ||
        !/^(load|show|view) more( (results|jobs|items|products))?$/i.test(label))
      return 'invalid_load_more_label';
    button.click();
    return null;
  } catch (_) {
    return 'invalid_listing_control';
  }
}
