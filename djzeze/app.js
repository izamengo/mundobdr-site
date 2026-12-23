(() => {
  'use strict';

  const categories = ['PAGO', 'PENDENTE', 'PENDENTE_MONTADO'];
  const categoryLabels = {
    PAGO: 'PAGO',
    PENDENTE: 'PENDENTE',
    PENDENTE_MONTADO: 'PENDENTE_MONTADO'
  };

  const list = document.getElementById('file-list');
  const emptyState = document.getElementById('empty-state');
  const emptyTitle = document.getElementById('empty-title');
  const emptyMessage = document.getElementById('empty-message');
  const resultSummary = document.getElementById('result-summary');
  const updatedAt = document.getElementById('updated-at');
  const searchInput = document.getElementById('search-input');
  const totalCount = document.getElementById('total-count');
  const filterButtons = [...document.querySelectorAll('[data-filter]')];
  let allFiles = [];
  let activeFilter = 'TODOS';

  function normalize(value) {
    return String(value || '')
      .normalize('NFD')
      .replace(/[\u0300-\u036f]/g, '')
      .toLocaleLowerCase('pt-BR')
      .replace(/[._\s-]+/g, ' ').trim();
  }

  function formatUpdatedAt(value) {
    if (!value) return '';
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return '';
    return `Lista modificada em ${new Intl.DateTimeFormat('pt-BR', {
      dateStyle: 'short',
      timeStyle: 'short',
      timeZone: 'America/Sao_Paulo'
    }).format(date)}`;
  }

  function makeCell(className) {
    const cell = document.createElement('td');
    if (className) cell.className = className;
    return cell;
  }

  function createDownloadIcon() {
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('fill', 'none');
    svg.setAttribute('aria-hidden', 'true');
    const path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
    path.setAttribute('d', 'M12 3.75v10.5m0 0 4-4m-4 4-4-4M5 16.75v2A1.5 1.5 0 0 0 6.5 20.25h11a1.5 1.5 0 0 0 1.5-1.5v-2');
    path.setAttribute('stroke', 'currentColor');
    path.setAttribute('stroke-width', '1.8');
    path.setAttribute('stroke-linecap', 'round');
    path.setAttribute('stroke-linejoin', 'round');
    svg.append(path);
    return svg;
  }

  function renderRow(file) {
    const row = document.createElement('tr');

    const nameCell = makeCell('file-name-cell');
    const name = document.createElement('span');
    name.className = 'file-name';
    name.textContent = file.name || 'Arquivo sem nome';
    name.title = file.name || '';
    nameCell.append(name);
    const categoryCell = makeCell();
    const pill = document.createElement('span');
    pill.className = `category-pill category-${file.category}`;
    pill.textContent = categoryLabels[file.category] || file.category;
    categoryCell.append(pill);

    const actionCell = makeCell('action-cell');
    const link = document.createElement('a');
    link.className = 'download-link';
    link.href = file.url;
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    link.title = `Abrir ou baixar ${file.name || 'arquivo'} no Google Drive`;
    link.setAttribute('aria-label', `Abrir ou baixar ${file.name || 'arquivo'} no Google Drive`);
    link.append(createDownloadIcon());
    actionCell.append(link);

    row.append(nameCell, categoryCell, actionCell);
    return row;
  }

  function updateCounts() {
    totalCount.textContent = String(allFiles.length);
    document.querySelector('[data-count="TODOS"]').textContent = String(allFiles.length);
    for (const category of categories) {
      const count = allFiles.filter(file => file.category === category).length;
      document.querySelector(`[data-count="${category}"]`).textContent = String(count);
    }
  }

  function filteredFiles() {
    const term = normalize(searchInput.value.trim());
    return allFiles.filter(file => {
      const inCategory = activeFilter === 'TODOS' || file.category === activeFilter;
      const matchesTerm = !term || file.searchText.includes(term);
      return inCategory && matchesTerm;
    });
  }

  function render() {
    const shown = filteredFiles();
    const fragment = document.createDocumentFragment();
    shown.forEach(file => fragment.append(renderRow(file)));
    list.replaceChildren(fragment);
    emptyState.hidden = shown.length > 0;
    resultSummary.textContent = `${shown.length} ${shown.length === 1 ? 'arquivo encontrado' : 'arquivos encontrados'}`;
    if (shown.length === 0) {
      const hasFiles = allFiles.length > 0;
      emptyTitle.textContent = hasFiles ? 'Nenhum arquivo encontrado' : 'A lista ainda está vazia';
      emptyMessage.textContent = hasFiles
        ? 'Tente outro termo ou escolha uma pasta diferente.'
        : 'A lista será atualizada automaticamente quando houver arquivos em alguma das pastas.';
    }
  }

  function selectFilter(button) {
    activeFilter = button.dataset.filter;
    for (const candidate of filterButtons) {
      const isActive = candidate === button;
      candidate.classList.toggle('is-active', isActive);
      candidate.setAttribute('aria-pressed', String(isActive));
    }
    render();
  }

  filterButtons.forEach(button => button.addEventListener('click', () => selectFilter(button)));
  searchInput.addEventListener('input', render);
  document.addEventListener('keydown', event => {
    if (!session) return;
    if (event.key === '/' && !['INPUT', 'TEXTAREA'].includes(document.activeElement.tagName)) {
      event.preventDefault();
      searchInput.focus();
    }
    if (event.key === 'Escape' && document.activeElement === searchInput) {
      searchInput.value = '';
      render();
      searchInput.blur();
    }
  });

  const form = document.getElementById('access');
  const login = document.getElementById('login');
  const catalog = document.getElementById('catalog');
  const password = document.getElementById('password');
  const toggle = document.getElementById('toggle');
  const status = document.getElementById('login-status');
  const unlockButton = document.getElementById('unlock');
  const buttonLabel = document.getElementById('unlock-label');
  const refreshMessage = document.getElementById('refresh-message');
  const encoder = new TextEncoder();
  const aad = encoder.encode('mundobdr.com/djzeze/v2');
  const ready = window.isSecureContext && !!window.crypto?.subtle;
  const compare = new Intl.Collator('pt-BR', { sensitivity: 'base' });
  let session = null;
  let generation = 0;
  let lastCheck = 0;
  const interval = 30000;
  let pollTimer = null;
  let refreshing = false;

  function showPassword(show) {
    password.type = show ? 'text' : 'password';
    const label = show ? 'Ocultar senha' : 'Mostrar senha';
    toggle.title = label;
    toggle.setAttribute('aria-label', label);
    document.getElementById('eye-slash').setAttribute('opacity', show ? '1' : '0');
  }

  function setBusy(busy) {
    unlockButton.disabled = !ready || busy;
    password.disabled = !ready || busy;
    toggle.disabled = !ready || busy;
    buttonLabel.textContent = busy ? 'Abrindo catálogo…' : 'Abrir catálogo';
  }

  function lock(message = '') {
    generation++;
    clearTimeout(pollTimer);
    session = null;
    catalog.hidden = true;
    login.hidden = false;
    password.value = '';
    showPassword(false);
    setBusy(false);
    status.textContent = message;
    searchInput.value = '';
    refreshMessage.hidden = true;
    updatedAt.textContent = '';
    allFiles = [];
    updateCounts();
    list.replaceChildren();
    resultSummary.textContent = '';
  }

  function bytes(base64) {
    const str = atob(base64);
    const arr = new Uint8Array(str.length);
    for (let i = 0; i < str.length; i++) arr[i] = str.charCodeAt(i);
    return arr;
  }

  async function fetchEnvelope(etag = null) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 30000);
    try {
      // A matching ETag lets the server respond with 304 and no catalog body.
      const headers = etag ? { 'If-None-Match': etag } : {};
      const response = await fetch(`./arquivos.json?v=${Date.now()}`, {
        headers, cache: 'no-store', credentials: 'omit', redirect: 'error', signal: controller.signal
      });
      if (response.status === 304 && etag) return null;
      if (!response.ok) throw new Error('unavailable');
      const env = await response.json();
      if (env?.schemaVersion !== 2 || !env.salt || !env.iv || !env.ciphertext ||
          bytes(env.salt).length !== 16 || bytes(env.iv).length !== 12 ||
          typeof env.ciphertext !== 'string') {
        throw new Error('not-ready');
      }
      return { ...env, etag: response.headers.get('ETag') };
    } finally {
      clearTimeout(timer);
    }
  }

  async function deriveKey(value, salt) {
    const material = await crypto.subtle.importKey(
      'raw', encoder.encode(value.normalize('NFC')), 'PBKDF2', false, ['deriveKey']
    );
    return crypto.subtle.deriveKey(
      { name: 'PBKDF2', salt: bytes(salt), iterations: 1000000, hash: 'SHA-256' },
      material, { name: 'AES-GCM', length: 256 }, false, ['decrypt']
    );
  }

  async function decrypt(env, key) {
    const plain = await crypto.subtle.decrypt({
      name: 'AES-GCM', iv: bytes(env.iv), additionalData: aad, tagLength: 128
    }, key, bytes(env.ciphertext));
    const data = JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(plain));
    if (data?.schemaVersion !== 1 || !Array.isArray(data.files)) throw new Error('invalid');
    for (const file of data.files) {
      if (!categories.includes(file?.category) || typeof file.name !== 'string' ||
          typeof file.url !== 'string' || !/^https:\/\/(drive|docs)\.google\.com\//.test(file.url)) {
        throw new Error('invalid');
      }
      file.searchText = normalize(file.name + ' ' + file.category);
    }
    return data;
  }

  function showFiles(data, first) {
    allFiles = data.files.sort((a, b) => compare.compare(a.name, b.name));
    updatedAt.textContent = formatUpdatedAt(data.generatedAt);
    updateCounts();
    if (first) selectFilter(filterButtons[0]);
    else render();
    login.hidden = true;
    catalog.hidden = false;
    lastCheck = Date.now();
    schedule();
    refreshMessage.hidden = true;
  }

  toggle.addEventListener('click', () => {
    showPassword(password.type === 'password');
    password.focus();
  });
  document.getElementById('lock').addEventListener('click', () => {
    lock();
    password.focus();
  });
  window.addEventListener('pagehide', () => lock());

  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    if (unlockButton.disabled || !password.value || session) return;
    const request = ++generation;
    const value = password.value;
    password.value = '';
    showPassword(false);
    setBusy(true);
    status.textContent = '';
    try {
      const env = await fetchEnvelope();
      if (request !== generation) return;
      const key = await deriveKey(value, env.salt);
      const data = await decrypt(env, key);
      if (request !== generation) return;
      session = { key, salt: env.salt, iv: env.iv, etag: env.etag };
      showFiles(data, true);
    } catch (error) {
      if (request !== generation) return;
      const message = error.name === 'OperationError'
        ? 'Não foi possível abrir o catálogo. Confira a senha e tente novamente.'
        : error.message === 'not-ready'
          ? 'O catálogo protegido ainda não foi publicado. Tente mais tarde.'
          : 'Não foi possível carregar o catálogo. Confira a conexão e tente novamente.';
      lock(message);
      password.focus();
    } finally {
      if (request === generation) setBusy(false);
    }
  });

  // Check for updates only in an unlocked, visible tab. Never persist a secret.
  function schedule() {
    clearTimeout(pollTimer);
    if (!session || document.hidden || refreshing) return;
    const elapsed = Math.max(0, Date.now() - lastCheck);
    pollTimer = setTimeout(refresh, Math.max(0, interval - elapsed));
  }

  async function refresh() {
    if (!session || document.hidden || refreshing) return;
    const current = session;
    refreshing = true;
    lastCheck = Date.now();
    try {
      const env = await fetchEnvelope(current.etag);
      if (session !== current) return;
      if (!env) {
        refreshMessage.hidden = true;
        return;
      }
      if (env.salt !== current.salt) {
        lock('O acesso ao catálogo mudou. Digite a senha atual.');
        return;
      }
      if (env.iv !== current.iv) {
        const data = await decrypt(env, current.key);
        if (session !== current) return;
        current.iv = env.iv;
        showFiles(data, false);
      }
      current.etag = env.etag;
      refreshMessage.hidden = true;
    } catch {
      if (current === session) {
        refreshMessage.textContent = 'Atualização indisponível. Exibindo a última lista carregada.';
        refreshMessage.hidden = false;
      }
    } finally {
      refreshing = false;
      if (session === current) lastCheck = Date.now();
      schedule();
    }
  }
  setBusy(false);
  if (!ready) status.textContent = 'Abra a página por HTTPS em um navegador atualizado.';
  document.addEventListener('visibilitychange', schedule);
})();
