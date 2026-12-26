// One synchronous action, never a polling predicate. Workflows supply only fixed CSS.
({area, rows, paging, previousCount, listingEdge}) => {
  const visible = el => el.getClientRects().length &&
    el.checkVisibility({opacityProperty: true, visibilityProperty: true});
  try {
    const roots = document.querySelectorAll(area);
    if (roots.length !== 1 || !visible(roots[0])) return 'invalid_results_area';

    // An update may already have arrived during the pacing delay.
    if (roots[0].querySelectorAll(rows).length !== previousCount) return null;
    if (paging.end_selector) {
      for (const marker of document.querySelectorAll(paging.end_selector)) {
        if (visible(marker)) return null;
      }
    }
    if (paging.mode === 'scroll') {
      if (listingEdge) {
        // A long footer can put the listing sentinel far above the document end.
        roots[0].scrollIntoView({block: 'end', behavior: 'instant'});
        return null;
      }
      window.scrollTo({top: document.scrollingElement.scrollHeight, behavior: 'instant'});
      return null;
    }

    const controls = document.querySelectorAll(paging.next_selector);
    const button = controls[0];
    if (paging.mode !== 'load_more' || controls.length !== 1 ||
        !(button instanceof HTMLButtonElement) || button.type !== 'button' || button.form ||
        button.closest('form,a,[inert],[contenteditable],[aria-hidden=true],[aria-disabled=true]') ||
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
