'use strict';

// Strona logowania sekretem instancji (D-19, AGP-104): POST /api/session (JSON), po 200 powrót pod `next`.
(function () {
  const LOGIN_URL = '/api/session';
  const DEFAULT_TARGET = '/';

  // `next` wyłącznie jako ścieżka względna od jednego `/`: odrzucone `//host`, `/\host`, schematy i znaki
  // sterujące (przeglądarka usuwa tabulator i nową linię z adresu, więc `/\t/host` dałoby `//host`).
  function safeNextTarget(raw) {
    if (typeof raw !== 'string' || raw.length === 0 || raw.charAt(0) !== '/') return DEFAULT_TARGET;
    if (raw.charAt(1) === '/' || raw.indexOf('\\') !== -1) return DEFAULT_TARGET;
    for (let i = 0; i < raw.length; i += 1) {
      const code = raw.charCodeAt(i);
      if (code < 0x20 || code === 0x7f) return DEFAULT_TARGET;
    }
    return raw;
  }

  function showMessage(text) {
    const box = document.getElementById('login-message');
    box.textContent = text;
    box.hidden = false;
  }

  async function submitLogin(event) {
    event.preventDefault();
    const input = document.getElementById('login-token');
    const button = document.getElementById('login-submit');
    const token = input.value.trim();
    if (!token) {
      showMessage('Podaj sekret instancji.');
      return;
    }
    button.disabled = true;
    try {
      const res = await fetch(LOGIN_URL, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ token }),
        credentials: 'same-origin',
      });
      if (res.status === 200) {
        const params = new URLSearchParams(window.location.search);
        window.location.assign(safeNextTarget(params.get('next')));
        return;
      }
      input.value = '';
      showMessage(res.status === 401
        ? 'Niepoprawny sekret instancji — sprawdź plik .apcfg/instance_token.'
        : `Logowanie nie powiodło się (HTTP ${res.status}).`);
    } catch (err) {
      showMessage(`Brak połączenia z serwerem AgentPulse: ${err.message}`);
    } finally {
      button.disabled = false;
    }
  }

  document.getElementById('login-form').addEventListener('submit', submitLogin);
}());
