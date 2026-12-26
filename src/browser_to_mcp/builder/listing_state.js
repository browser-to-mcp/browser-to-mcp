// Fixed readiness hints for script-rendered lists. No site-specific selectors.
() => {
  const groups = document.querySelectorAll(
    '[role="list"], [role="grid"], [role="feed"], [aria-busy="true"], ' +
    '[class*="list" i], [id*="list" i], [class*="results" i], [id*="results" i]'
  );
  let empty = false;
  let populated = false;
  for (const group of groups) {
    if (group.closest('[hidden],nav,header,footer,aside,template')) continue;
    if (!group.checkVisibility({opacityProperty: true, visibilityProperty: true}) &&
        getComputedStyle(group).display !== 'contents') continue;
    if (group.getAttribute('aria-busy') === 'true') return 'busy';
    if (!group.matches('[role="list"],[role="grid"],[role="feed"]') &&
        !/(^|[\s_-])(list|listings|results)([\s_-]|$)/i.test(group.id + ' ' + group.className))
      continue;
    if (!group.childElementCount && !group.textContent.trim()) empty = true;
    if (group.childElementCount >= 2) populated = true;
  }
  return empty && !populated ? 'empty' : 'ready';
}
