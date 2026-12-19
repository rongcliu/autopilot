// Loads Oracle JET's real oj-select-single (the list widget of Oracle Cloud's Candidate Experience pages) from the
// files copied here (Oracle JET 21.1.0, UPL licence, see LICENSE.txt), so mock Oracle pages behave like the real ones.
// Calls window.jetReady(ArrayDataProvider) when loaded.
(function () {
  const here = document.currentScript.src.replace(/boot\.js.*$/, "");
  requirejs.config({ baseUrl: here, paths: { ojs: "ojmin", ojL10n: "ojL10n", ojtranslations: "ojres", knockout: "kobuild/knockout-latest",
    jquery: "jq/jquery.min", "jqueryui-amd": "jqui", hammerjs: "hammer/hammer.min", css: "rcss/css.min", "@oracle/oraclejet-preact": "ojpreact",
    preact: "preact/dist/preact.umd", "preact/hooks": "preact/hooks/dist/hooks.umd", "preact/compat": "preact/compat/dist/compat.umd",
    "preact/jsx-runtime": "preact/jsx-runtime/dist/jsxRuntime.umd" } });
  require(["ojs/ojarraydataprovider", "ojs/ojselectsingle"], (ADP) => window.jetReady(ADP), (e) => { window.jetError = String(e); });
})();
