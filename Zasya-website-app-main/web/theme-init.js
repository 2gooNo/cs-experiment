// Apply the saved theme (default: light) and language before first paint. Loaded synchronously in
// <head> by every page; it is a file rather than an inline script because the
// Content-Security-Policy allows no inline scripts. The language matters most on the privacy and
// terms pages: their text is in both languages, and CSS shows the one <html lang> names. The app
// links to those as privacy.html?lang=en (or mn), which wins over the saved language.
try { if (JSON.parse(localStorage.getItem('zasya_theme')) === 'dark') document.documentElement.dataset.theme = 'dark'; } catch (e) { /* private mode */ }
(function () {
  var asked = /[?&]lang=(mn|en)(?:&|$)/.exec(location.search);
  var lang = asked ? asked[1] : null;
  if (!lang) { try { lang = JSON.parse(localStorage.getItem('zasya_lang')); } catch (e) { /* private mode */ } }
  if (lang === 'en') document.documentElement.lang = 'en';
})();
