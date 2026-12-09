/**
 * Viddl — the colour scheme, applied before the first paint.
 *
 * This file is loaded in the head, ahead of the stylesheet, for one reason: a
 * page that waits until its main script runs would show the system's colours
 * for a moment and then jump to the chosen ones. It only reads one stored word
 * and writes one attribute; everything else about the scheme is in app.css.
 *
 * A browser with storage turned off simply keeps following the system, which is
 * the default when nothing has been chosen.
 */
'use strict';

(function () {
  try {
    var saved = window.localStorage.getItem('viddl-theme');
    if (saved === 'light' || saved === 'dark') {
      document.documentElement.setAttribute('data-theme', saved);
    }
  } catch (error) {
    /* No storage: the system's answer is already the default. */
  }
})();
