// Inspect the parent document only. This runs in the same turn as the row snapshot.
(area, limit) => {
  const elements = document.querySelectorAll('iframe,frame');
  if (elements.length > limit) return [{relationship: 'limit'}];
  if (!elements.length) return [];
  const root = area && document.querySelector(area);
  return Array.from(elements, el => {
    if (el.localName !== 'iframe' || el.hasAttribute('srcdoc') || !el.getAttribute('src')?.trim())
      return {relationship: 'unsupported'};
    let url;
    try { url = new URL(el.src); } catch { return {relationship: 'unsupported'}; }
    if (!['http:', 'https:'].includes(url.protocol)) return {relationship: 'unsupported'};
    const host = url.username || url.password ? null : url.hostname;
    const purpose = [url.hostname, url.pathname, el.title, el.id, el.getAttribute('aria-label')];
    if (purpose.some(value => /captcha|challenge|verify you are human|sign[-_ ]?in|login/i.test(value)))
      return {relationship: 'access_check', host};
    // Keep these peripheral landmarks aligned with the listing observation walk.
    // An enclosing landmark never excuses a frame within the selected results.
    if (root?.contains(el) || el.closest('[role="list"],[role="feed"],[role="grid"],article,li,tr,[role="row"]'))
      return {relationship: 'listing', host};
    if (!el.checkVisibility({opacityProperty: true, visibilityProperty: true}))
      return {relationship: 'hidden', host};
    const landmark = el.closest('aside,footer,nav,header');
    if (landmark && (!root || !landmark.contains(root)))
      return {relationship: 'peripheral', host};
    return {relationship: 'uncertain', host};
  });
}
