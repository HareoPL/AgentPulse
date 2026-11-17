'use strict';

// Powrót do logowania po 401 (D-19, AGP-104): pierwszy skrypt stron, owija `window.fetch` przed resztą kodu.
(function () {
  if (typeof window.fetch !== 'function') return;
  const LOGIN_PAGE = '/login.html';
  const originalFetch = window.fetch.bind(window);
  let isRedirecting = false;

  window.fetch = function guardedFetch(...args) {
    return originalFetch(...args).then((response) => {
      if (response.status === 401 && !isRedirecting) {
        isRedirecting = true;
        const back = window.location.pathname + window.location.search;
        window.location.assign(`${LOGIN_PAGE}?next=${encodeURIComponent(back)}`);
      }
      return response;
    });
  };
}());
