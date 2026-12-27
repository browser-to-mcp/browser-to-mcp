// Verify and use the same element synchronously. Never submit a form or press Enter.
({selector, action, url, label, value}) => {
  const targets = document.querySelectorAll(selector);
  const el = targets[0];
  if (location.href !== url || targets.length !== 1 || el.form ||
      el.closest('form,a,[inert],[contenteditable],[aria-hidden=true],[aria-disabled=true]') ||
      el.matches(':disabled,[formaction],[form],[popovertarget],[commandfor],[readonly]') ||
      !el.getClientRects().length ||
      !el.checkVisibility({opacityProperty: true, visibilityProperty: true})) return false;
  if (action === 'click') {
    if (!(el instanceof HTMLButtonElement) || el.type !== 'button' ||
        el.innerText.trim() !== label ||
        (el.hasAttribute('aria-label') && el.getAttribute('aria-label') !== label)) return false;
    el.click();
    return true;
  }
  if (action === 'select') {
    if (!(el instanceof HTMLSelectElement) || el.multiple) return false;
    const choices = [...el.options].filter(option => option.value === value);
    if (choices.length !== 1 || choices[0].matches(':disabled,[hidden]')) return false;
  } else if (action !== 'fill' || !(el instanceof HTMLInputElement) ||
             (el.type !== 'search' && !(el.type === 'text' && el.role === 'searchbox'))) {
    return false;
  }
  el.value = value;
  if (el.value !== value) return false;
  el.dispatchEvent(new Event('input', {bubbles: true}));
  if (!el.isConnected || el.form || location.href !== url) return false;
  el.dispatchEvent(new Event('change', {bubbles: true}));
  return true;
}
