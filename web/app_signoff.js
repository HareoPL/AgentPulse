const SIGNOFF_FIELDS = [
  ['signoff-zmieniono', '1. Co zmieniono'],
  ['signoff-zmierzono', '2. Co zmierzono'],
  ['signoff-nie-uruchomiono', '3. Czego nie uruchomiono'],
  ['signoff-co-by-to-obalilo', '4. Co by to obaliło'],
];

const SIGNOFF_STEPS = [
  { id: 'pre_check', label: 'Sprawdzenie stanu i tożsamości Gita' },
  { id: 'worktree_commit', label: 'Zapis sekcji Odbiór, backlogu i commit w worktree' },
  { id: 'git_merge', label: 'Scalenie gałęzi z gałęzią główną (main)' },
  { id: 'herdr_cleanup', label: 'Zamknięcie karty i procesu agenta w Herdr' },
  { id: 'worktree_remove', label: 'Usunięcie dedykowanego worktree i gałęzi' },
  { id: 'second_brain_sync', label: 'Synchronizacja notatki i commit w Second Brain' },
];

function renderSignoffStepper(progressData) {
  const container = document.getElementById('signoff-stepper');
  if (!container) return;

  const totalTimeEl = document.getElementById('signoff-total-time');
  if (totalTimeEl) {
    const totalMs = (progressData && typeof progressData.total_duration_ms === 'number')
      ? progressData.total_duration_ms
      : 0;
    totalTimeEl.textContent = `${(totalMs / 1000).toFixed(1)}s`;
  }

  const stepsMap = {};
  if (progressData && Array.isArray(progressData.steps)) {
    progressData.steps.forEach(s => { stepsMap[s.id] = s; });
  }

  let html = '';
  SIGNOFF_STEPS.forEach(def => {
    const stepData = stepsMap[def.id] || { status: 'pending', duration_ms: 0 };
    let statusClass = 'stepper-pending';
    let icon = '○';
    let timeText = '';

    if (stepData.status === 'done') {
      statusClass = 'stepper-done';
      icon = '✔';
      timeText = `${(stepData.duration_ms / 1000).toFixed(1)}s`;
    } else if (stepData.status === 'running') {
      statusClass = 'stepper-running';
      icon = '<span class="stepper-icon stepper-spin">⏳</span>';
      timeText = `${(stepData.duration_ms / 1000).toFixed(1)}s`;
    } else if (stepData.status === 'failed') {
      statusClass = 'stepper-failed';
      icon = '❌';
      timeText = `${(stepData.duration_ms / 1000).toFixed(1)}s`;
    } else if (stepData.status === 'skipped') {
      statusClass = 'stepper-skipped';
      icon = '○';
      timeText = 'pominięto';
    }

    const errTitle = stepData.error ? ` title="${escapeHtml(stepData.error)}"` : '';
    html += `<li class="stepper-item ${statusClass}"${errTitle}>` +
      `<span class="stepper-icon">${icon}</span>` +
      `<span class="stepper-label">${escapeHtml(def.label)}</span>` +
      `<span class="stepper-time">${timeText}</span>` +
      `</li>`;
  });

  container.innerHTML = html;
}

async function submitSignoff(event) {
  event.preventDefault();
  if (!currentTask) return;

  const feedback = document.getElementById('signoff-feedback');
  const submitBtn = document.getElementById('btn-submit-signoff');
  const cleanupBtn = document.getElementById('btn-cleanup-worktree');

  const zmieniono = getVal('signoff-zmieniono').trim();
  const zmierzono = getVal('signoff-zmierzono').trim();
  const nie_uruchomiono = getVal('signoff-nie-uruchomiono').trim();
  const co_by_to_obaliło = getVal('signoff-co-by-to-obalilo').trim();

  // AGP-056 (D1): formularz ma `novalidate` — natywna walidacja `required` blokowała zdarzenie submit bez
  // komunikatu i bez POST; brak pól i brak tożsamości zawsze dają widoczną informację tutaj.
  const emptyFields = SIGNOFF_FIELDS.filter(([id]) => !getVal(id).trim());
  if (emptyFields.length > 0) {
    showFeedback('signoff-feedback', 'error', `Uzupełnij pola odbioru: ${emptyFields.map(([, label]) => label).join(', ')}. Wszystkie 4 pola są wymagane.`);
    const first = document.getElementById(emptyFields[0][0]);
    if (first && first.focus) first.focus();
    return;
  }
  const identityBlock = applySignoffIdentityGuard(currentTask.status === 'READY_FOR_REVIEW');
  if (identityBlock) {
    showFeedback('signoff-feedback', 'error', identityBlock);
    return;
  }

  const progressBox = document.getElementById('signoff-progress-box');
  const sbWarning = document.getElementById('signoff-sb-warning');
  if (sbWarning) sbWarning.classList.add('hidden');
  if (progressBox) progressBox.classList.remove('hidden');
  renderSignoffStepper(null);

  if (submitBtn) {
    submitBtn.disabled = true;
    submitBtn.textContent = 'Zapisywanie odbioru...';
  }

  let isPolling = true;
  const pollSignoffProgress = async () => {
    while (isPolling) {
      try {
        if (!currentTask) break;
        const pUrl = `/api/tasks/${encodeURIComponent(currentTask.repoName)}/${encodeURIComponent(currentTask.ticket)}/signoff-progress`;
        const pRes = await fetch(pUrl);
        if (pRes.ok) {
          const pData = await pRes.json();
          renderSignoffStepper(pData);
        }
      } catch (_) {}
      await new Promise(r => setTimeout(r, 400));
    }
  };
  pollSignoffProgress();

  let serverReason = '';
  let serverMessage = '';
  try {
    const url = `/api/tasks/${encodeURIComponent(currentTask.repoName)}/${encodeURIComponent(currentTask.ticket)}/signoff`;
    const res = await fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: jsonStringify({
        zmieniono,
        zmierzono,
        nie_uruchomiono,
        co_by_to_obaliło,
      }),
    });

    const data = await res.json();
    isPolling = false;
    serverReason = data.reason || '';
    serverMessage = data.message || '';
    refreshMergeGateAfterSignoff(serverReason);

    try {
      const pUrl = `/api/tasks/${encodeURIComponent(currentTask.repoName)}/${encodeURIComponent(currentTask.ticket)}/signoff-progress`;
      const pRes = await fetch(pUrl);
      if (pRes.ok) {
        const pData = await pRes.json();
        renderSignoffStepper(pData);
      }
    } catch (_) {}

    const conflictBox = document.getElementById('signoff-conflict-box');
    const conflictMsg = document.getElementById('signoff-conflict-message');
    const conflictList = document.getElementById('signoff-conflict-list');
    if (conflictBox) conflictBox.classList.add('hidden');

    // AGP-036 / AGP-056: ramka konfliktu wyłącznie przy prawdziwym konflikcie rebase z niepustą listą plików.
    const conflictedFiles = Array.isArray(data.conflicted_files) ? data.conflicted_files : [];
    if (data.is_conflict === true && conflictedFiles.length > 0) {
      if (conflictBox) {
        if (conflictMsg) {
          conflictMsg.textContent = data.message || `Zadanie ${currentTask.ticket} ukończone, konflikt do zatwierdzenia przez człowieka.`;
        }
        if (conflictList) {
          conflictList.innerHTML = '';
          conflictedFiles.forEach(f => {
            const li = document.createElement('li');
            li.className = 'conflict-file-item';
            li.textContent = f;
            conflictList.appendChild(li);
          });
        }
        conflictBox.classList.remove('hidden');
      }
      if (feedback) {
        feedback.className = 'feedback-msg error';
        feedback.textContent = `⚠️ Konflikt Git podczas scalania: ${data.message || 'wymagana weryfikacja przez człowieka'}`;
      }
      if (submitBtn) {
        restoreSignoffButton(submitBtn, serverReason, serverMessage);
        submitBtn.textContent = '🔄 Ponów próbę po rozwiązaniu konfliktu';
      }
      return;
    }

    if (!res.ok || data.status !== 'ok') {
      // AGP-036: `signoff_error_response` — konkretna przyczyna zamiast „konfliktu Git”.
      throw new Error(describeSignoffError(data, res.status));
    }

    if (!data.commit_sha) {
      throw new Error('Brak potwierdzenia zatwierdzenia commita w Git (brak commit_sha).');
    }

    if (data.second_brain_committed === false && sbWarning) {
      sbWarning.classList.remove('hidden');
    }

    warnIfTerminalNotClosed(currentTask.ticket, data);
    if (data.worktree_cleanup_pending) {
      if (feedback) {
        feedback.className = 'feedback-msg alert-warning';
        feedback.textContent = `✅ Zadanie odebrane i scalone do main! ${data.cleanup_message || 'Zamknij okno terminala agenta i dokończ sprzątanie.'}`;
      }
      if (submitBtn) submitBtn.style.display = 'none';
      if (cleanupBtn) {
        cleanupBtn.classList.remove('hidden');
        cleanupBtn.style.display = 'inline-block';
      }
      fetchPulse();
      return;
    }

    // Sukces sign-off — wyświetlamy komunikat sukcesu i zamykamy modal po krótkim opóźnieniu (~1 s)
    showToast(`✓ ${data.message || 'Zadanie odebrane i zamknięte.'}`, 'success', TOAST_SUCCESS_MS);
    if (feedback) {
      feedback.className = 'feedback-msg success';
      feedback.textContent = `✅ ${data.message || 'Zadanie odebrane i zamknięte.'}`;
      feedback.classList.remove('hidden');
    }

    if (window.ServerReload && typeof window.ServerReload.refreshRestarts === 'function') {
      window.ServerReload.refreshRestarts();
    }
    setTimeout(() => {
      closeTaskModal();
      fetchPulse();
    }, 1000);
  } catch (err) {
    isPolling = false;
    console.error('Błąd signoff:', err);
    if (feedback) {
      feedback.className = 'feedback-msg error';
      feedback.textContent = `Błąd zapisu odbioru: ${err.message}`;
    }
    if (submitBtn) {
      restoreSignoffButton(submitBtn, serverReason, serverMessage);
      submitBtn.textContent = '🔄 Spróbuj ponownie zatwierdzić odbiór';
    }
  } finally {
    isPolling = false;
    if (submitBtn && submitBtn.textContent === 'Zapisywanie odbioru...') {
      restoreSignoffButton(submitBtn, serverReason, serverMessage);
      submitBtn.textContent = '✅ Zapisz odbiór i zamknij zadanie';
    }
  }
}
