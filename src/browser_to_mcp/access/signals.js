// Only fixed boolean signals leave the main document. Never inspect a child frame.
() => {
  const visible = el => !!el && el.checkVisibility({opacityProperty: true, visibilityProperty: true});
  const prompt = document.querySelector('h1, [role="heading"], [role="alert"]');
  const heading = visible(prompt) ? prompt.innerText.slice(0, 256).trim() : '';
  const title = document.title.slice(0, 256).trim();
  const verification = /^(?:(?:please )?verify (?:that )?you(?:'re| are) (?:a )?human|human verification|security (?:check|verification)|robot check|checking your browser|complete (?:the )?(?:captcha|security check)|are you (?:a )?(?:human|robot))\b/i;
  const login = /^(?:sign[ -]?in|log[ -]?in|authentication required|please (?:sign|log) in)\b/i;
  const widget = document.querySelector(
    'iframe[title*="captcha" i], iframe[title*="challenge" i], [data-sitekey], ' +
    'input[name*="captcha" i], img[src*="captcha" i], [role="checkbox"][aria-label*="human" i]');
  const password = document.querySelector('input[type="password"]');
  return {
    verificationHeading: verification.test(heading),
    verificationTitle: verification.test(title),
    widget: visible(widget) && !widget.closest('aside, footer, nav'),
    loginPrompt: login.test(title) || login.test(heading),
    password: visible(password)
  };
}
