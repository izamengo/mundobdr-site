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
      .toLocaleLowerCase('pt-BR');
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
      const matchesTerm = !term || normalize(`${file.name} ${file.category}`).includes(term);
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
        : 'Os arquivos aparecerão aqui depois que a rotina de atualização for instalada.';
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

  async function loadFiles() {
    try {
      const response = await fetch(`./arquivos.json?v=${Date.now()}`, { cache: 'no-store' });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const data = await response.json();
      allFiles = Array.isArray(data.files)
        ? data.files.filter(file => file && file.name && file.category && file.url && categories.includes(file.category))
        : [];
      allFiles.sort((a, b) => a.name.localeCompare(b.name, 'pt-BR', { sensitivity: 'base' }));
      updateCounts();
      updatedAt.textContent = formatUpdatedAt(data.generatedAt);
      render();
    } catch (error) {
      console.error('Falha ao carregar a lista de arquivos.', error);
      resultSummary.textContent = 'Não foi possível carregar a lista.';
      emptyTitle.textContent = 'Não foi possível carregar os arquivos';
      emptyMessage.textContent = 'Tente novamente mais tarde. Se o problema continuar, avise o administrador da página.';
      emptyState.hidden = false;
      list.replaceChildren();
    }
  }

  loadFiles();
})();
