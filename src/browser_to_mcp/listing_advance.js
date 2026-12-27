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
    if (paging.end_selector) {
      for (const marker of query(document, paging.end_selector)) {
        if (visible(marker)) return null;
      }
    }
    if (paging.mode === 'scroll') {
      if (components && items.length) {
        // Scroll only a shared container inside the reviewed results area.
        for (let el = composed.parent(items[0]); el && composed.contains(roots[0], el);
             el = composed.parent(el)) {
          if (/^(auto|scroll|overlay)$/.test(getComputedStyle(el).overflowY) &&
              el.scrollHeight > el.clientHeight && items.every(item => composed.contains(el, item))) {
            el.scrollTo({top: el.scrollHeight, behavior: 'instant'});
            return null;
          }
        }
      }
      if (listingEdge) {
        // A long footer can put the listing sentinel far above the document end.
        roots[0].scrollIntoView({block: 'end', behavior: 'instant'});
        return null;
      }
      window.scrollTo({top: document.scrollingElement.scrollHeight, behavior: 'instant'});
      return null;
    }

    const controls = query(document, paging.next_selector);
    const button = controls[0];
    if (paging.mode !== 'load_more' || controls.length !== 1 ||
        !(button instanceof HTMLButtonElement) || button.type !== 'button' || button.form ||
        closest(button, 'form,a,[inert],[contenteditable],[aria-hidden=true],[aria-disabled=true]') ||
        button.matches(':disabled,[formaction],[form],[popovertarget],[commandfor]') ||
        !visible(button)) return 'invalid_load_more_button';

    const label = button.innerText.trim().replace(/\s+/g, ' ');
    if (!/^(load|show|view) more( (results|jobs|items|products))?$/i.test(label))
      return 'invalid_load_more_label';
    button.click();
    return null;
  } catch (_) {
    return 'invalid_listing_control';
  }
}
