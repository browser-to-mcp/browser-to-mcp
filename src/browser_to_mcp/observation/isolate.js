// Inline documents can inherit the parent's script policy without making a request.
// Stop their parser and refuse javascript: navigations queued on a blank frame.
limit => {
  if (window !== window.top) {
    window.stop();
    return;
  }
  const report = window.__btmPolicy;
  const lists = ['iframe', 'frame'].map(tag => document.getElementsByTagName(tag));
  const guard = new MutationObserver(() => {
    for (const frames of lists) {
      if (frames.length > limit) {
        guard.disconnect();
        void report('frame').catch(() => {});
        return;
      }
      for (let i = frames.length - 1; i >= 0; i--) {
        const el = frames[i];
        if (/^javascript:/i.test(el.src)) {
          void report('frame').catch(() => {});
          el.remove();
        }
      }
    }
  });
  guard.observe(document, {subtree: true, childList: true, attributes: true, attributeFilter: ['src']});
  addEventListener('pagehide', () => guard.disconnect(), {once: true});
}
