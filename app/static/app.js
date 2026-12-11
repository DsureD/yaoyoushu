"use strict";

const searchForm = document.querySelector('.inventory .search');
if (searchForm) {
  const inventory = searchForm.closest('.inventory');
  const input = searchForm.elements.q;
  const clear = searchForm.querySelector('.search-clear');
  const rows = Array.from(inventory.querySelectorAll('[data-search-text]'), row => ({
    row, text: row.dataset.searchText.toLowerCase()
  }));
  const table = inventory.querySelector('.stock-table');
  const noMatch = inventory.querySelector('.search-empty');
  const emptyGroup = inventory.querySelector('.group-empty');
  const status = inventory.querySelector('.search-status');
  const tabs = inventory.querySelectorAll('.tabs a');

  function updateQuery(url, value) {
    if (value) url.searchParams.set('q', value);
    else url.searchParams.delete('q');
    return url;
  }

  function filterRows() {
    const value = input.value.trim();
    const query = value.toLowerCase();
    let count = 0;
    for (const {row, text} of rows) {
      row.hidden = !text.includes(query);
      if (!row.hidden) count++;
    }
    table.hidden = count === 0;
    clear.hidden = !input.value;
    noMatch.hidden = count > 0 || !query;
    if (emptyGroup) emptyGroup.hidden = Boolean(query);
    status.textContent = query ? '匹配 ' + count + ' 种药物' : '显示本分类全部 ' + count + ' 种药物';
    for (const tab of tabs) tab.href = updateQuery(new URL(tab.href), value).href;
    const url = updateQuery(new URL(location.href), value);
    if (url.href !== location.href) history.replaceState(history.state, '', url);
  }

  function clearSearch(event) {
    event.preventDefault();
    input.value = '';
    filterRows();
    input.focus();
  }
  clear.addEventListener('click', clearSearch);
  inventory.querySelector('.search-reset').addEventListener('click', clearSearch);
  input.addEventListener('input', event => { if (!event.isComposing) filterRows(); });
  input.addEventListener('compositionend', filterRows);
  searchForm.addEventListener('submit', event => { event.preventDefault(); filterRows(); });
  window.addEventListener('pageshow', filterRows);
}

const photoViewer = document.querySelector('#photo-viewer');
if (photoViewer) {
  const fullImage = photoViewer.querySelector('.viewer-image');
  const title = photoViewer.querySelector('h2');
  for (const button of document.querySelectorAll('[data-view-photo]')) {
    button.addEventListener('click', () => {
      const thumbnail = button.querySelector('img');
      if (thumbnail.hidden || !thumbnail.getAttribute('src')) return;
      fullImage.src = thumbnail.src;
      fullImage.alt = thumbnail.alt;
      title.textContent = thumbnail.alt;
      photoViewer.showModal();
    });
  }
  photoViewer.addEventListener('click', event => {
    if (event.target !== photoViewer) return;
    const {left, right, top, bottom} = photoViewer.getBoundingClientRect();
    if (event.clientX < left || event.clientX > right || event.clientY < top || event.clientY > bottom) {
      photoViewer.close();
    }
  });
  photoViewer.addEventListener('close', () => {
    if (!photoViewer.open) fullImage.removeAttribute('src');
  });
}

const photoInput = document.querySelector('#drug-photo');
if (photoInput) {
  const field = photoInput.closest('.photo-field');
  const preview = field.querySelector('img');
  const original = preview.getAttribute('src');
  const status = field.querySelector('.photo-status');
  const pasteButton = field.querySelector('#paste-photo');
  const remove = field.querySelector('[name="remove_photo"]');
  const formats = ['image/png', 'image/jpeg', 'image/webp'];
  let objectURL = '';

  function showPreview(src) {
    if (objectURL) URL.revokeObjectURL(objectURL);
    objectURL = '';
    if (src) preview.src = src;
    else preview.removeAttribute('src');
    preview.hidden = !src;
    preview.closest('[data-view-photo]').disabled = !src;
  }

  function allowed(file) {
    if (file.size > 6 * 1024 * 1024 || (file.type && !formats.includes(file.type))) {
      status.textContent = '请选择 6 MB 以内的 JPG、PNG 或 WebP 图片。';
      return false;
    }
    return true;
  }

  function showFile(file) {
    if (remove) remove.checked = false;
    const url = URL.createObjectURL(file);
    showPreview(url);
    objectURL = url;
    status.textContent = '照片已选，保存药物后上传。';
  }

  function usePaste(file) {
    if (!allowed(file)) return;
    try {
      const transfer = new DataTransfer();
      transfer.items.add(file);
      photoInput.files = transfer.files;
    } catch {
      status.textContent = '此浏览器无法附加剪贴板图片，请使用选择文件。';
      return;
    }
    showFile(file);
  }

  photoInput.addEventListener('change', () => {
    const file = photoInput.files[0];
    if (file && allowed(file)) {
      showFile(file);
    } else {
      photoInput.value = '';
      showPreview(remove?.checked ? null : original);
      if (!file) status.textContent = '';
    }
  });
  remove?.addEventListener('change', () => {
    photoInput.value = '';
    showPreview(remove.checked ? null : original);
    status.textContent = '';
  });
  document.addEventListener('paste', event => {
    if (photoViewer.open) return;
    const data = event.clipboardData;
    if (!data) return;
    const file = Array.from(data.files).find(f => f.type.startsWith('image/'))
      || Array.from(data.items).find(i => i.kind === 'file' && i.type.startsWith('image/'))?.getAsFile();
    if (!file) return;
    event.preventDefault();
    usePaste(file);
  });
  if (navigator.clipboard?.read) {
    pasteButton.hidden = false;
    pasteButton.addEventListener('click', async () => {
      try {
        for (const item of await navigator.clipboard.read()) {
          const type = formats.find(t => item.types.includes(t));
          if (type) {
            const blob = await item.getType(type);
            usePaste(new File([blob], 'clipboard.' + type.split('/')[1], {type}));
            return;
          }
        }
        status.textContent = '剪贴板里没有可用图片，请先复制照片或截图。';
      } catch {
        status.textContent = '未能读取剪贴板，可在本页直接粘贴或选择文件。';
      }
    });
  }
}

function initSlot(row, serverTime) {
  const quantity = row.querySelector('[name="slot_qty"]');
  // Native number inputs step from min. Keep manually entered fractional doses on that grid.
  quantity.addEventListener('input', () => {
    const hundredths = Math.round(quantity.valueAsNumber * 100) % 100;
    quantity.min = hundredths > 0 ? String(hundredths / 100) : '1';
  });
  const regular = row.querySelector('[name="slot_time"]');
  const first = row.querySelector('[name="first_time"]');
  if (!first) return;
  const taken = row.querySelector('.taken');
  function syncTaken() {
    first.hidden = taken.checked;
    row.querySelector('.first-label').hidden = taken.checked;
    first.required = !taken.checked;
    first.value = taken.checked ? '' : regular.value;
  }
  taken.checked = regular.value <= serverTime;
  syncTaken();
  taken.addEventListener('change', syncTaken);
  regular.addEventListener('change', () => {
    taken.checked = regular.value <= serverTime;
    syncTaken();
  });
}

for (const group of document.querySelectorAll('.regular-slots')) {
  const form = group.closest('form');
  const list = group.querySelector('.slot-list');
  const mode = form.querySelector('.mode');
  function refresh() {
    const daily = mode.value === 'daily';
    group.hidden = !daily;
    group.querySelectorAll('input,button').forEach(el => { el.disabled = !daily; });
    list.querySelectorAll('.remove-slot').forEach(el => { el.disabled = list.children.length < 2; });
    const rule = form.querySelector('#rule');
    if (rule) {
      rule.options[0].disabled = !daily;
      if (!daily && rule.value === 'days') {
        rule.value = 'quantity';
        rule.dispatchEvent(new Event('change'));
      }
    }
  }
  list.querySelectorAll('.slot-row').forEach(row => initSlot(row, group.dataset.clock));
  group.querySelector('.add-slot').addEventListener('click', () => {
    if (list.children.length >= 12) return;
    list.append(group.querySelector('template').content.cloneNode(true));
    initSlot(list.lastElementChild, group.dataset.clock);
    refresh();
  });
  list.addEventListener('click', event => {
    const button = event.target.closest('.remove-slot');
    if (button && list.children.length > 1) {
      button.closest('.slot-row').remove();
      refresh();
    }
  });
  mode.addEventListener('change', refresh);
  refresh();
}

const rule = document.querySelector('#rule');
if (rule) {
  const renderHint = () => {
    const byDays = rule.value === 'days';
    document.querySelector('#rule-hint').textContent = byDays
      ? '按预计缺药日期倒推提醒天数，紧急提醒可留空。'
      : '按库存单位计数，预计余量降到阈值时提醒。';
    for (const el of document.querySelectorAll('#warning,#urgent')) {
      el.step = byDays ? '1' : '0.01';
      el.max = byDays ? '999' : '99999999';
    }
  };
  rule.addEventListener('change', renderHint);
  renderHint();
}

document.addEventListener('click', event => {
  const opener = event.target.closest('[data-dialog]');
  if (opener) document.getElementById(opener.dataset.dialog)?.showModal();
  if (event.target.closest('.close-dialog')) event.target.closest('dialog').close();
  if (event.target.closest('[data-back]')) {
    if (document.referrer.startsWith(location.origin + '/')) history.back();
    else location.assign('/');
  }
});
const refill = document.querySelector('#refill');
if (refill) {
  const amount = refill.querySelector('[name="amount"]');
  const packs = refill.querySelector('[name="packs"]');
  refill.addEventListener('input', () => {
    const value = Math.round(Number(amount.value) * 100) * Number(packs.value) / 100;
    refill.querySelector('.refill-total').textContent = value > 0 ? '本次入库合计 ' + value : '';
  });
  if (new URLSearchParams(location.search).get('open') === 'refill') refill.showModal();
}

for (const form of document.querySelectorAll('form')) {
  if (form.method !== 'post') continue;
  form.addEventListener('submit', event => {
    if (form.dataset.confirm && !window.confirm(form.dataset.confirm)) {
      event.preventDefault();
      return;
    }
    form.querySelectorAll('button[type="submit"]:enabled,button:not([type]):enabled').forEach(b => {
      b.dataset.submitting = '';
      b.disabled = true;
    });
  });
}
window.addEventListener('pageshow', event => {
  if (event.persisted) document.querySelectorAll('button[data-submitting]').forEach(b => {
    delete b.dataset.submitting;
    b.disabled = false;
  });
});

const calendarPanel = document.querySelector('.calendar-panel');
if (calendarPanel) {
  function choose(view) {
    calendarPanel.dataset.view = view;
    calendarPanel.querySelectorAll('[data-cal]').forEach(b => b.setAttribute('aria-pressed', String(b.dataset.cal === view)));
  }
  choose(matchMedia('(max-width: 700px)').matches ? 'agenda' : 'month');
  calendarPanel.querySelectorAll('[data-cal]').forEach(b => b.addEventListener('click', () => choose(b.dataset.cal)));
}
