/*
 * Classic (non-module) script loaded before runner.js. It reports problems to the test
 * harness: load/parse errors of the module graph (kind "load": no results will ever come) and
 * stray runtime errors or unhandled rejections (kind "runtime": recorded, the run goes on).
 */
(function reportProblems() {
  function post(kind, text) {
    try {
      fetch('/results', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ fatal: text, kind: kind }),
      });
    } catch (e) {
      // nothing else to do
    }
  }
  window.addEventListener('error', function onError(event) {
    var target = event.target;
    if (target && target !== window && target.tagName) {
      post('load', 'failed to load ' + target.tagName + ' ' + (target.src || target.href || ''));
      return;
    }
    var text = String(event.message) + ' at ' + event.filename + ':' + event.lineno + ':' + event.colno;
    post(/SyntaxError|import|export/.test(String(event.message)) ? 'load' : 'runtime', text);
  }, true);
  window.addEventListener('unhandledrejection', function onRejection(event) {
    post('runtime', 'unhandled rejection: ' + String((event.reason && event.reason.stack) || event.reason));
  });
}());
