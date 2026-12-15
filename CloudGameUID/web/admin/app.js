(function () {
  'use strict';

  const API_BASE = '/api/cloudgameuid/admin';
  const $ = (id) => document.getElementById(id);

  let overview = null;
  let activeJobTimer = null;
  let toastTimer = null;
  let activeSchedGameId = '';
  let schedDirty = false;
  let schedSaving = false;

  function t(key, vars) {
    if (window.GsHubPlugin && typeof window.GsHubPlugin.t === 'function') {
      return window.GsHubPlugin.t(key, vars);
    }
    return key;
  }

  function applyI18n() {
    document.title = t('title');
    document.querySelectorAll('[data-i18n]').forEach((el) => {
      const k = el.getAttribute('data-i18n');
      const translated = t(k);
      if (translated && translated !== k) {
        el.textContent = translated;
      }
    });
  }

  function showToast(msg, isError) {
    const el = $('toast');
    el.textContent = msg;
    el.className = 'toast ' + (isError ? 'err' : 'ok');
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.add('hidden'), 4500);
  }

  async function api(path, opts) {
    return window.GsHubPlugin.api(API_BASE + path, opts);
  }

  function stopJobPolling() {
    if (activeJobTimer) {
      clearInterval(activeJobTimer);
      activeJobTimer = null;
    }
  }

  function getCatalogItem(gameId) {
    return ((overview && overview.catalog) || []).find((c) => c.spec && c.spec.id === gameId) || null;
  }

  function getScheduleItem(gameId) {
    return ((overview && overview.schedules) || []).find((s) => s.game_id === gameId) || null;
  }

  function statusLabelForGame(cat) {
    if (!cat) return { text: t('status.unknown'), cls: 'muted-pill' };
    if (cat.active_job && ['pending', 'running'].includes(cat.active_job.status)) {
      return { text: `${cat.active_job.action} (${cat.active_job.progress || 0}%)`, cls: 'warn' };
    }
    if (!cat.installed) return { text: t('status.notInstalled'), cls: 'muted-pill' };
    if (cat.process && cat.process.running) return { text: t('status.running'), cls: 'ok' };
    return { text: t('status.stopped'), cls: 'warn' };
  }

  function renderConnection() {
    const conn = (overview && overview.connection) || {};
    $('serverUrlInput').value = conn.server_url || '';
    $('publicUrlInput').value = conn.public_url || '';
    $('accessTokenInput').value = '';
    $('accessTokenInput').placeholder = conn.has_access_token
      ? t('conn.tokenSetPlaceholder')
      : t('conn.tokenEmptyPlaceholder');

    const badge = $('connBadge');
    if (overview && overview.connected) {
      badge.className = 'pill ok';
      badge.textContent = `CloudGameManager v${overview.manager_version || ''}`;
      $('connMsg').textContent = '';
    } else if (conn.server_url) {
      badge.className = 'pill err';
      badge.textContent = t('conn.disconnected');
      $('connMsg').textContent = (overview && overview.error) || '';
    } else {
      badge.className = 'pill muted-pill';
      badge.textContent = t('conn.unconfigured');
      $('connMsg').textContent = '';
    }

    $('migrateLegacyBtn').classList.toggle('hidden', !(overview && overview.has_legacy_okww_bindings));
  }

  function renderStoreDropdown() {
    const sel = $('storeGameSelect');
    const prev = sel.value;
    sel.innerHTML = '';
    const catalog = (overview && overview.catalog) || [];

    if (!catalog.length) {
      const opt = document.createElement('option');
      opt.value = '';
      opt.textContent = overview && overview.connected ? t('store.empty') : t('store.needConnect');
      sel.appendChild(opt);
      $('storeStatusBadge').className = 'pill muted-pill';
      $('storeStatusBadge').textContent = '-';
      $('storeGameMeta').classList.add('hidden');
      updateStoreButtons(null);
      return;
    }

    catalog.forEach((item) => {
      const spec = item.spec || {};
      const st = statusLabelForGame(item);
      const opt = document.createElement('option');
      opt.value = spec.id;
      opt.textContent = `${spec.game_name || spec.name} (${spec.id}) — [${st.text}]`;
      sel.appendChild(opt);
    });

    if (prev && catalog.some((c) => c.spec && c.spec.id === prev)) {
      sel.value = prev;
    }
    onStoreGameSelected();
  }

  function updateStoreButtons(cat) {
    const hasCat = Boolean(cat && overview && overview.connected);
    const installed = Boolean(hasCat && cat.installed);
    const running = Boolean(installed && cat.process && cat.process.running);
    const busy = Boolean(hasCat && cat.active_job && ['pending', 'running'].includes(cat.active_job.status));

    $('installGameBtn').disabled = !hasCat || installed || busy;
    $('updateGameBtn').disabled = !installed || busy;
    $('startGameBtn').disabled = !installed || running || busy;
    $('stopGameBtn').disabled = !installed || !running || busy;
    $('restartGameBtn').disabled = !installed || busy;
    $('uninstallGameBtn').disabled = !installed || busy;
  }

  function onStoreGameSelected() {
    const gid = $('storeGameSelect').value;
    const cat = getCatalogItem(gid);
    updateStoreButtons(cat);

    if (!cat || !cat.spec) {
      $('storeGameMeta').classList.add('hidden');
      $('storeStatusBadge').className = 'pill muted-pill';
      $('storeStatusBadge').textContent = '-';
      return;
    }
    const spec = cat.spec;
    const st = statusLabelForGame(cat);
    $('storeStatusBadge').className = 'pill ' + st.cls;
    $('storeStatusBadge').textContent = st.text;

    $('storeGameMeta').classList.remove('hidden');
    $('storeGameName').textContent = `${spec.name} · ${spec.game_name}`;
    $('storeGameStatePill').className = 'pill ' + st.cls;
    $('storeGameStatePill').textContent = st.text;
    $('storeGameDesc').textContent = spec.description || '';
    $('storeBranchInput').placeholder = spec.default_branch || 'main';

    const tagsEl = $('storeGameTags');
    tagsEl.innerHTML = '';
    (spec.tags || []).forEach((tag) => {
      const span = document.createElement('span');
      span.className = 'tag';
      span.textContent = tag;
      tagsEl.appendChild(span);
    });

    if (cat.active_job && ['pending', 'running'].includes(cat.active_job.status)) {
      startJobPolling(cat.active_job.job_id);
    }
  }

  function setSchedDirty(dirty) {
    schedDirty = Boolean(dirty);
    const badge = $('schedDirtyBadge');
    if (badge) badge.classList.toggle('hidden', !schedDirty);
    [$('saveSchedBtn'), $('saveSchedBtnTop')].forEach((btn) => {
      if (btn) btn.classList.toggle('is-dirty', schedDirty);
    });
  }

  function setSchedMsg(msg, kind) {
    const el = $('schedMsg');
    if (!el) return;
    el.textContent = msg || '';
    el.className = 'muted inline-msg' + (kind ? ' ' + kind : '');
  }

  function setSchedSaving(saving) {
    schedSaving = Boolean(saving);
    const label = saving ? t('sched.saving') : t('sched.save');
    [$('saveSchedBtn'), $('saveSchedBtnTop')].forEach((btn) => {
      if (!btn) return;
      btn.disabled = schedSaving;
      btn.textContent = label;
    });
  }

  function renderScheduleDropdown() {
    const sel = $('schedGameSelect');
    const prev = activeSchedGameId || sel.value;
    sel.innerHTML = '';
    const schedules = (overview && overview.schedules) || [];
    schedules.forEach((s) => {
      const cat = getCatalogItem(s.game_id);
      const instTag = cat ? (cat.installed ? '✓' : '○') : '';
      const opt = document.createElement('option');
      opt.value = s.game_id;
      opt.textContent = `${instTag ? instTag + ' ' : ''}${s.display_name} (${s.game_id})`;
      sel.appendChild(opt);
    });
    if (prev && schedules.some((s) => s.game_id === prev)) {
      sel.value = prev;
    }
    onSchedGameSelected(true);
  }

  function onSchedGameSelected(forceReload) {
    const sel = $('schedGameSelect');
    const nextGid = sel.value;
    if (!forceReload && schedDirty && activeSchedGameId && nextGid !== activeSchedGameId) {
      if (!confirm(t('sched.confirmDiscard'))) {
        sel.value = activeSchedGameId;
        return;
      }
    }
    activeSchedGameId = nextGid;
    const sched = getScheduleItem(nextGid);
    if (!sched) return;
    $('schedEnabledCheck').checked = Boolean(sched.auto_daily_enabled);
    $('schedTimeInput').value = sched.auto_daily_time || '05:00';
    $('schedTimeoutInput').value = String(sched.task_timeout_minutes || 30);
    $('schedTriggerInput').value = sched.trigger || nextGid;
    $('schedDefaultTasksInput').value = Array.isArray(sched.default_tasks) ? sched.default_tasks.join(', ') : '';
    setSchedDirty(false);
    setSchedMsg('', '');
    renderOverviewTable();
  }

  function renderOverviewTable() {
    const tbody = $('overviewTableBody');
    tbody.innerHTML = '';
    const schedules = (overview && overview.schedules) || [];
    const stats = (overview && overview.binding_stats) || {};
    schedules.forEach((s) => {
      const cat = getCatalogItem(s.game_id);
      const st = statusLabelForGame(cat);
      const b = stats[s.game_id] || { users: 0, accounts: 0, auto_daily: 0 };
      const tr = document.createElement('tr');
      tr.className = 'clickable-row' + (s.game_id === activeSchedGameId ? ' active-row' : '');
      tr.onclick = () => {
        if ($('schedGameSelect').value !== s.game_id) {
          $('schedGameSelect').value = s.game_id;
          onSchedGameSelected(false);
        }
      };

      const tdGame = document.createElement('td');
      tdGame.textContent = `${s.display_name} (${s.game_id})`;
      const tdSt = document.createElement('td');
      const pill = document.createElement('span');
      pill.className = 'pill ' + st.cls;
      pill.textContent = st.text;
      tdSt.appendChild(pill);
      const tdTime = document.createElement('td');
      tdTime.textContent = s.auto_daily_enabled ? s.auto_daily_time : `${s.auto_daily_time} (${t('sched.disabledShort')})`;
      const tdTimeout = document.createElement('td');
      tdTimeout.textContent = `${s.task_timeout_minutes} min`;
      const tdTrig = document.createElement('td');
      tdTrig.textContent = s.trigger;
      const tdAcc = document.createElement('td');
      tdAcc.textContent = `${b.accounts} / ${b.auto_daily}`;

      tr.append(tdGame, tdSt, tdTime, tdTimeout, tdTrig, tdAcc);
      tbody.appendChild(tr);
    });
  }

  async function refreshOverview() {
    try {
      overview = await api('/overview');
      renderConnection();
      renderStoreDropdown();
      renderScheduleDropdown();
      renderOverviewTable();
    } catch (err) {
      showToast(err.message || 'Load failed', true);
    }
  }

  async function pollJobOnce(jobId) {
    try {
      const data = await api(`/jobs/${encodeURIComponent(jobId)}`);
      const job = data.job || {};
      const logs = data.logs || [];
      $('jobPanel').classList.remove('hidden');
      $('jobTitle').textContent = `[${job.game_id}] ${job.action} · ${job.stage || job.status}`;
      const pct = Math.max(0, Math.min(100, Number(job.progress || 0)));
      $('jobProgressText').textContent = `${pct}% (${job.status})`;
      $('jobProgressBar').style.width = `${pct}%`;
      const logEl = $('jobLogs');
      logEl.textContent = logs.map((e) => `[${e.level || 'INFO'}] ${e.message || ''}`).join('\n');
      logEl.scrollTop = logEl.scrollHeight;

      if (!['pending', 'running'].includes(job.status)) {
        stopJobPolling();
        showToast(
          job.status === 'succeeded'
            ? `${job.game_id} ${job.action} ${t('job.succeeded')}`
            : `${job.game_id} ${job.action} ${t('job.failed')}: ${job.error || ''}`,
          job.status !== 'succeeded'
        );
        await refreshOverview();
      }
    } catch (err) {
      stopJobPolling();
    }
  }

  function startJobPolling(jobId) {
    stopJobPolling();
    pollJobOnce(jobId);
    activeJobTimer = setInterval(() => pollJobOnce(jobId), 2000);
  }

  async function runGameAction(action) {
    const gid = $('storeGameSelect').value;
    if (!gid) return;
    if (action === 'uninstall' && !confirm(t('store.confirmUninstall', { game: gid }))) return;
    try {
      let data;
      if (action === 'uninstall') {
        data = await api(`/games/${encodeURIComponent(gid)}?keep_data=true`, { method: 'DELETE' });
      } else {
        const body = {};
        if (action === 'install') {
          const branch = $('storeBranchInput').value.trim();
          if (branch) body.branch = branch;
        }
        data = await api(`/games/${encodeURIComponent(gid)}/${action}`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
        });
      }
      if (data && data.job_id) {
        showToast(`${gid}: ${action} (${data.job_id})`, false);
        startJobPolling(data.job_id);
      } else {
        showToast(`${gid}: ${action} OK`, false);
        await refreshOverview();
      }
    } catch (err) {
      showToast(err.message || 'Action failed', true);
    }
  }

  function bindEvents() {
    $('reloadAllBtn').onclick = refreshOverview;
    $('storeGameSelect').onchange = onStoreGameSelected;
    $('schedGameSelect').onchange = () => onSchedGameSelected(false);

    ['schedEnabledCheck', 'schedTimeInput', 'schedTimeoutInput', 'schedTriggerInput', 'schedDefaultTasksInput'].forEach(
      (id) => {
        const el = $(id);
        if (!el) return;
        const markDirty = () => {
          setSchedDirty(true);
          setSchedMsg('', '');
        };
        el.addEventListener('input', markDirty);
        el.addEventListener('change', markDirty);
      }
    );

    $('saveConnBtn').onclick = async () => {
      try {
        const body = {
          server_url: $('serverUrlInput').value.trim(),
          public_url: $('publicUrlInput').value.trim(),
        };
        const tok = $('accessTokenInput').value.trim();
        if (tok) body.access_token = tok;
        await api('/connection', {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
        });
        showToast(t('conn.saved'), false);
        await refreshOverview();
      } catch (err) {
        showToast(err.message || 'Save failed', true);
      }
    };

    $('testConnBtn').onclick = async () => {
      try {
        const res = await api('/connection/test', { method: 'POST' });
        showToast(`${t('conn.testOk')} (v${(res.health && res.health.version) || ''})`, false);
        await refreshOverview();
      } catch (err) {
        showToast(err.message || t('conn.testFail'), true);
      }
    };

    $('migrateLegacyBtn').onclick = async () => {
      try {
        const res = await api('/migrate-legacy-okww', { method: 'POST' });
        showToast(t('conn.migrated', { imported: res.imported || 0, skipped: res.skipped || 0 }), false);
        await refreshOverview();
      } catch (err) {
        showToast(err.message || 'Migrate failed', true);
      }
    };

    $('installGameBtn').onclick = () => runGameAction('install');
    $('updateGameBtn').onclick = () => runGameAction('update');
    $('startGameBtn').onclick = () => runGameAction('start');
    $('stopGameBtn').onclick = () => runGameAction('stop');
    $('restartGameBtn').onclick = () => runGameAction('restart');
    $('uninstallGameBtn').onclick = () => runGameAction('uninstall');

    async function saveSchedule() {
      if (schedSaving) return;
      const gid = $('schedGameSelect').value;
      if (!gid) return;

      const rawTime = $('schedTimeInput').value.trim();
      const rawTimeout = $('schedTimeoutInput').value.trim();
      const timeoutVal = Number(rawTimeout);
      const triggerVal = $('schedTriggerInput').value.trim();
      const tasks = $('schedDefaultTasksInput').value
        .split(/[,，]/)
        .map((s) => s.trim())
        .filter(Boolean);

      if (!/^\d{1,2}:\d{2}$/.test(rawTime)) {
        const errText = t('sched.invalidTime');
        setSchedMsg(errText, 'err');
        showToast(errText, true);
        return;
      }
      if (!rawTimeout || !Number.isInteger(timeoutVal) || timeoutVal < 1 || timeoutVal > 180) {
        const errText = t('sched.invalidTimeout');
        setSchedMsg(errText, 'err');
        showToast(errText, true);
        return;
      }
      if (!triggerVal) {
        const errText = t('sched.invalidTrigger');
        setSchedMsg(errText, 'err');
        showToast(errText, true);
        return;
      }
      if (!tasks.length) {
        const errText = t('sched.invalidTasks');
        setSchedMsg(errText, 'err');
        showToast(errText, true);
        return;
      }

      setSchedSaving(true);
      setSchedMsg(t('sched.saving'), '');
      try {
        await api(`/schedules/${encodeURIComponent(gid)}`, {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            auto_daily_enabled: $('schedEnabledCheck').checked,
            auto_daily_time: rawTime,
            task_timeout_minutes: timeoutVal,
            trigger: triggerVal,
            default_tasks: tasks,
          }),
        });
        setSchedDirty(false);
        const okText = t('sched.saved', { game: gid });
        showToast(okText, false);
        await refreshOverview();
        setSchedMsg(okText, 'ok');
      } catch (err) {
        const errText = err.message || 'Save schedule failed';
        setSchedMsg(errText, 'err');
        showToast(errText, true);
      } finally {
        setSchedSaving(false);
      }
    }

    $('saveSchedBtn').onclick = saveSchedule;
    if ($('saveSchedBtnTop')) $('saveSchedBtnTop').onclick = saveSchedule;
  }

  window.GsHubPlugin.ready.then(() => {
    applyI18n();
    bindEvents();
    refreshOverview();
  });
})();
