// Connects js/engine.js to the desktop app instead of the Chrome extension.
// The app exposes three functions to the page (Playwright bindings); the engine calls them through the
// same hooks content.js provides in the extension. Learning listeners match content.js: only real
// (trusted) events count, so a page script cannot plant answers by faking clicks or typing.
(() => {
  if (window.__autopilotGlue) return;
  window.__autopilotGlue = true;
  const engine = window.__autopilotAutofill;
  if (!engine) return;
  window.__autopilotAskClaude = (batch) => window.__autopilotAskClaudeBridge(batch);
  window.__autopilotResumeProvider = () => window.__autopilotResumeBridge();
  window.__autopilotRememberAll = (entries) => { try { window.__autopilotRememberBridge(entries); } catch (_) {} };
  const learnFrom = (e) => {
    if (!e.isTrusted) return;
    try { engine.learn(e.composedPath ? e.composedPath()[0] : e.target); } catch (_) {}
  };
  document.addEventListener("focusout", learnFrom, true);
  document.addEventListener("change", learnFrom, true);
  const harvest = (e) => {
    if (!e.isTrusted) return;
    if (e.type === "click" && !engine.isNextButton(e.composedPath ? e.composedPath() : [e.target])) return;
    try { engine.harvest(); } catch (_) {}
  };
  document.addEventListener("click", harvest, true);
  document.addEventListener("submit", harvest, true);
})();
