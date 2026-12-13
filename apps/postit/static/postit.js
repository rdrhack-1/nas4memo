let currentTab = 'all';
let pendingImageData = '';
let modalTargetId = null;
let appendingId = null;
let appConfig = {
  profile: 'general',
  ai_provider: 'gemini',
  ai_name: 'Gemini',
  map_provider: 'naver',
  categories: {
    patient: { label: '업무', icon: '💼', folder: '업무' },
    todo: { label: '일정', icon: '📅', folder: '일정' },
    idea: { label: '아이디어', icon: '💡', folder: '아이디어' },
    life: { label: '생활', icon: '📝', folder: '생활' }
  }
};

async function loadAppConfig() {
  try {
    const res = await fetch('/api/config');
    const data = await res.json();
    if (data && data.ok) {
      appConfig = { ...appConfig, ...data };
      const pTab = document.querySelector('.tab[data-tab="patient"]');
      if (pTab && appConfig.categories && appConfig.categories.patient) {
        pTab.textContent = `${appConfig.categories.patient.icon} ${appConfig.categories.patient.label}`;
      }
    }
  } catch (_) {}
}

function toast(msg) {
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.style.display = 'block';
  clearTimeout(window._tt);
  window._tt = setTimeout(() => { el.style.display = 'none'; }, 2800);
}

function esc(s) {
  return String(s || '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function clearImage() {
  pendingImageData = '';
  document.getElementById('photo-input').value = '';
  document.getElementById('preview-wrap').style.display = 'none';
  document.getElementById('preview-img').src = '';
}

function resizeAndAttachFile(file) {
  if (!file || !file.type.startsWith('image/')) return;
  const reader = new FileReader();
  reader.onload = () => {
    const img = new Image();
    img.onload = () => {
      const maxSide = 1600;
      let w = img.width, h = img.height;
      if (w > maxSide || h > maxSide) {
        if (w >= h) { h = Math.round(h * maxSide / w); w = maxSide; }
        else { w = Math.round(w * maxSide / h); h = maxSide; }
      }
      const canvas = document.createElement('canvas');
      canvas.width = w;
      canvas.height = h;
      canvas.getContext('2d').drawImage(img, 0, 0, w, h);
      pendingImageData = canvas.toDataURL('image/jpeg', 0.82);
      document.getElementById('preview-img').src = pendingImageData;
      document.getElementById('preview-wrap').style.display = 'block';
    };
    img.src = reader.result;
  };
  reader.readAsDataURL(file);
}

document.getElementById('photo-btn').addEventListener('click', () => {
  document.getElementById('photo-input').click();
});
document.getElementById('photo-input').addEventListener('change', e => {
  if (e.target.files && e.target.files[0]) resizeAndAttachFile(e.target.files[0]);
});
document.getElementById('remove-img-btn').addEventListener('click', clearImage);

// PC에서 스크린샷/이미지 Ctrl+V 바로 붙여넣기 지원
document.addEventListener('paste', e => {
  const items = (e.clipboardData || {}).items || [];
  for (const it of items) {
    if (it.type && it.type.startsWith('image/')) {
      resizeAndAttachFile(it.getAsFile());
      toast('사진이 첨부되었습니다!');
      break;
    }
  }
});

document.querySelectorAll('.tab').forEach(btn => {
  btn.addEventListener('click', () => {
    document.querySelectorAll('.tab').forEach(b => b.classList.remove('active'));
    btn.classList.add('active');
    currentTab = btn.dataset.tab;
    loadAppConfig().then(loadPostits);
  });
});

document.getElementById('search').addEventListener('input', () => {
  clearTimeout(window._st);
  window._st = setTimeout(loadPostits, 180);
});

function formatNoteText(text) {
  const escaped = esc(text);
  return escaped.replace(/https?:\/\/[^\s<>"']+/g, url => {
    if (/^https?:\/\/(map\.naver\.com|m\.place\.naver\.com|naver\.me)\b/i.test(url)) {
      return `<a class="inline-map-link" href="${url}" target="_blank" rel="noopener noreferrer">🗺️ 네이버 지도 ↗</a>`;
    }
    return `<a class="inline-link" href="${url}" target="_blank" rel="noopener noreferrer">${url}</a>`;
  });
}

function renderNoteWithComments(rawText) {
  const parts = String(rawText || '').split(/\n\n(?=\[\d{2}\/\d{2} \d{2}:\d{2}\] )/);
  const mainHtml = `<div class="note-text">${formatNoteText(parts[0])}</div>`;
  if (parts.length <= 1) return mainHtml;
  const commentsHtml = parts.slice(1).map(block => {
    const m = block.match(/^\[(\d{2}\/\d{2} \d{2}:\d{2})\] ([\s\S]*)$/);
    if (!m) return `<div class="comment-item">${formatNoteText(block)}</div>`;
    const aiMatch = m[2].match(/^\[AI(?::([^\]]+))?\]\s*([\s\S]*)$/);
    if (aiMatch) {
      const aiName = aiMatch[1] || 'Gemini';
      return `<div class="comment-item ai-reply"><span class="comment-ts ai-ts">✨ ${esc(aiName)} · ${esc(m[1])}</span>${formatNoteText(aiMatch[2])}</div>`;
    }
    return `<div class="comment-item"><span class="comment-ts">💬 ${esc(m[1])}</span>${formatNoteText(m[2])}</div>`;
  }).join('');
  return `${mainHtml}<div class="comments-wrap">${commentsHtml}</div>`;
}

async function loadPostits() {
  const q = document.getElementById('search').value.trim();
  const done = currentTab === 'done' ? '1' : '0';
  const cat = (currentTab === 'all' || currentTab === 'done') ? 'all' : currentTab;
  const res = await fetch(`/api/postits?category=${cat}&done=${done}&q=${encodeURIComponent(q)}`);
  const data = await res.json();
  const grid = document.getElementById('grid');

  if (!data.items || data.items.length === 0) {
    grid.innerHTML = '<div class="empty">저장된 메모가 없습니다.</div>';
    return;
  }

  grid.innerHTML = data.items.map(item => {
    const isAppending = appendingId === item.id;
    const timeDisp = item.due_time ? ` ${esc(item.due_time)}` : '';
    const dueHtml = item.due_date
      ? `<span class="due-pill">${esc(item.due_date)}${timeDisp}${item.calendar_synced ? ' 📆' : ''}</span>`
      : '';
    const targetHtml = item.target ? `<div class="target-line">${esc(item.target)}</div>` : '';
    const embedUrl = (item.location && appConfig.map_provider !== 'none')
      ? `https://maps.google.com/maps?q=${encodeURIComponent(item.location)}&hl=ko&z=16&output=embed`
      : '';
    const mapBtnLabel = appConfig.map_provider === 'google' ? 'Google 지도 ↗' : '네이버 지도 ↗';
    const mapHtml = (item.location && item.map_url && appConfig.map_provider !== 'none')
      ? `
        <div class="map-card">
          <div class="map-head">
            <span class="map-name">📍 ${esc(item.location)}</span>
            <a class="map-open-link" href="${esc(item.map_url)}" target="_blank" rel="noopener noreferrer">${mapBtnLabel}</a>
          </div>
          <iframe class="map-frame" src="${embedUrl}" loading="lazy" referrerpolicy="no-referrer-when-downgrade" allowfullscreen title="${esc(item.location)} 지도"></iframe>
        </div>
      `
      : '';
    const imgHtml = item.image_path
      ? `<img class="note-img" src="/api/postits/image/${encodeURIComponent(item.image_path)}" onclick="window.open(this.src,'_blank')" alt="첨부사진">`
      : '';
    const folderHtml = item.file_path ? `<div class="folder-line">📁 notes/${esc(item.file_path)}</div>` : '';
    const tagsHtml = (item.tags && item.tags.length)
      ? `<div class="tags">${item.tags.map(t => `<span class="tag">#${esc(t)}</span>`).join('')}</div>`
      : '';
    const bodyHtml = renderNoteWithComments(item.raw_text);
    const hasAiThread = String(item.raw_text || '').includes('[AI:');
    const appendHtml = isAppending
      ? `
        <div class="append-box">
          <textarea class="append-text" id="append-text-${item.id}" placeholder="${hasAiThread ? 'AI에게 이어서 질문하거나 댓글을 적으세요... (Ctrl+Enter)' : "댓글 입력... (@ai 또는 '제미나이'로 질문 가능, Ctrl+Enter)"}"></textarea>
          <div class="edit-row">
            <label class="ai-check-label">
              <input type="checkbox" id="append-ai-${item.id}" data-had-ai="${hasAiThread ? '1' : '0'}" ${hasAiThread ? 'checked' : ''}>
              <span>✨ AI 답장 받기</span>
            </label>
            <div class="edit-btns">
              <button type="button" class="btn-save-edit" id="save-append-${item.id}" onclick="saveAppend(${item.id})">댓글 달기</button>
              <button type="button" class="btn-cancel-edit" onclick="cancelAppend()">취소</button>
            </div>
          </div>
        </div>
      `
      : '';
    return `
      <div class="note ${esc(item.category)} ${item.is_done ? 'done' : ''}">
        <div class="note-top">
          <div class="note-left">
            <input type="checkbox" ${item.is_done ? 'checked' : ''} onchange="toggleDone(${item.id}, this.checked)">
            <select class="cat-select" onchange="changeCat(${item.id}, this.value)">
              <option value="patient" ${item.category === 'patient' ? 'selected' : ''}>${appConfig.categories.patient.icon} ${esc(appConfig.categories.patient.label)}</option>
              <option value="todo" ${item.category === 'todo' ? 'selected' : ''}>📅 일정</option>
              <option value="idea" ${item.category === 'idea' ? 'selected' : ''}>💡 아이디어</option>
              <option value="life" ${item.category === 'life' ? 'selected' : ''}>📝 생활</option>
            </select>
            ${dueHtml}
          </div>
          <div class="note-actions">
            <button class="add-btn" title="댓글 추가" onclick="startAppend(${item.id})">💬</button>
            <button class="del-btn" title="삭제/보관" onclick="openDeleteModal(${item.id}, ${item.is_done ? 1 : 0})">✕</button>
          </div>
        </div>
        ${targetHtml}
        ${mapHtml}
        ${imgHtml}
        ${bodyHtml}
        ${appendHtml}
        ${folderHtml}
        ${tagsHtml}
        <div class="note-foot">
          <span>${esc(item.created_at)}</span>
          <span>${item.analyzed_by && item.analyzed_by !== 'rule' ? `✨ AI 분류 (${esc(item.analyzed_by)})` : '자동 분류'}</span>
        </div>
      </div>
    `;
  }).join('');

  if (appendingId !== null) {
    const ta = document.getElementById(`append-text-${appendingId}`);
    if (ta) {
      ta.focus();
      ta.addEventListener('keydown', e => {
        if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') {
          e.preventDefault();
          saveAppend(appendingId);
        } else if (e.key === 'Escape') {
          cancelAppend();
        }
      });
    }
  }
}

function startAppend(id) {
  appendingId = (appendingId === id) ? null : id;
  loadAppConfig().then(loadPostits);
}

function cancelAppend() {
  appendingId = null;
  loadAppConfig().then(loadPostits);
}

async function saveAppend(id) {
  const ta = document.getElementById(`append-text-${id}`);
  const aiCb = document.getElementById(`append-ai-${id}`);
  const btn = document.getElementById(`save-append-${id}`);
  const text = ta ? ta.value.trim() : '';
  if (!text) {
    toast('댓글 내용을 입력해 주세요.');
    return;
  }
  const askAi = aiCb ? (aiCb.checked ? true : (aiCb.dataset.hadAi === '1' ? false : undefined)) : undefined;
  if (btn) { btn.disabled = true; btn.textContent = askAi ? 'AI 생각중...' : '분석중...'; }
  try {
    const res = await fetch('/api/postits/append', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id, text, ask_ai: askAi })
    });
    const data = await res.json();
    if (data.ok) {
      appendingId = null;
      const aiMsg = data.item.ai_replied ? ` + ✨ ${data.item.ai_replied} 답변 완료!` : '';
      const calMsg = data.item.calendar_synced ? ' + 📆 캘린더 반영' : '';
      toast(`댓글 추가 완료${calMsg}${aiMsg}`);
      loadAppConfig().then(loadPostits);
    } else {
      toast('추가 실패: ' + (data.error || '오류'));
    }
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = '댓글 달기'; }
  }
}

document.getElementById('reminder-select').addEventListener('change', e => {
  const box = document.getElementById('rem-custom');
  box.style.display = e.target.value === 'custom' ? 'inline-flex' : 'none';
  if (e.target.value === 'custom') document.getElementById('rem-num').focus();
});

function getReminderMinutes() {
  const sel = document.getElementById('reminder-select').value;
  if (sel !== 'custom') return parseInt(sel, 10) || 0;
  const num = Math.max(1, parseInt(document.getElementById('rem-num').value, 10) || 1);
  const unit = parseInt(document.getElementById('rem-unit').value, 10) || 1440;
  return Math.min(num * unit, 40320);
}

async function stickPostit() {
  const el = document.getElementById('raw-text');
  const text = el.value.trim();
  if (!text && !pendingImageData) return;

  const btn = document.getElementById('stick-btn');
  btn.disabled = true;
  btn.textContent = pendingImageData ? '사진 인식중...' : '분석중...';
  try {
    const res = await fetch('/api/postits', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        text,
        image: pendingImageData,
        reminder_minutes: getReminderMinutes(),
        due_time: document.getElementById('due-time').value
      })
    });
    const data = await res.json();
    if (data.ok) {
      el.value = '';
      document.getElementById('due-time').value = '';
      clearImage();
      el.focus();
      const pathInfo = data.item.file_path ? ` → 📁 ${data.item.file_path}` : '';
      const calInfo = data.item.calendar_synced
        ? ` + 📆 ${data.item.calendar_title || '캘린더 등록!'}`
        : '';
      const mapInfo = data.item.location ? ` + 📍 ${data.item.location}` : '';
      const aiInfo = data.item.ai_replied ? ` + ✨ ${data.item.ai_replied} 답변!` : '';
      toast(`저장 완료${pathInfo}${calInfo}${mapInfo}${aiInfo}`);
      loadAppConfig().then(loadPostits);
    } else {
      toast('저장 실패: ' + (data.error || '오류'));
    }
  } finally {
    btn.disabled = false;
    btn.textContent = '붙이기';
  }
}

async function changeCat(id, category) {
  await fetch('/api/postits/update', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ id, category })
  });
  toast('분류 변경됨');
  loadAppConfig().then(loadPostits);
}

async function toggleDone(id, checked) {
  await fetch('/api/postits/update', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ id, is_done: checked ? 1 : 0 })
  });
  loadAppConfig().then(loadPostits);
}

function openDeleteModal(id, isDone) {
  modalTargetId = id;
  document.getElementById('modal-done-btn').style.display = isDone ? 'none' : 'block';
  document.getElementById('delete-modal').style.display = 'flex';
}

function closeDeleteModal() {
  modalTargetId = null;
  document.getElementById('delete-modal').style.display = 'none';
}

document.getElementById('modal-done-btn').addEventListener('click', async () => {
  if (modalTargetId === null) return;
  const id = modalTargetId;
  closeDeleteModal();
  await toggleDone(id, true);
  toast('✅ 완료 탭으로 이동했습니다.');
});

document.getElementById('modal-del-btn').addEventListener('click', async () => {
  if (modalTargetId === null) return;
  const id = modalTargetId;
  closeDeleteModal();
  const res = await fetch('/api/postits/delete', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ id })
  });
  const data = await res.json();
  toast(data.calendar_deleted ? '메모 + 📆 캘린더 일정 삭제 완료!' : '메모가 삭제되었습니다.');
  loadAppConfig().then(loadPostits);
});

document.getElementById('modal-cancel-btn').addEventListener('click', closeDeleteModal);
document.getElementById('delete-modal').addEventListener('click', e => {
  if (e.target.id === 'delete-modal') closeDeleteModal();
});

document.getElementById('stick-btn').addEventListener('click', stickPostit);
document.getElementById('raw-text').addEventListener('keydown', e => {
  if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') {
    e.preventDefault();
    stickPostit();
  }
});

document.getElementById('push-btn').addEventListener('click', async () => {
  const res = await fetch('/api/postits/push-summary', { method: 'POST' });
  const data = await res.json();
  if (data.count === 0) toast('보낼 미완료 메모가 없습니다.');
  else if (data.ok) toast(`폰으로 ${data.count}건 요약 푸시 전송!`);
  else toast('푸시 전송 실패');
});

// 보드(Masonry) / 리스트 보기 전환 (브라우저에 마지막 선택 기억)
const layoutBtn = document.getElementById('layout-btn');
const gridEl = document.getElementById('grid');

function applyLayout(mode) {
  const isList = mode === 'list';
  gridEl.classList.toggle('list-mode', isList);
  if (layoutBtn) layoutBtn.textContent = isList ? '▦ 보드' : '☰ 리스트';
  try { localStorage.setItem('postit_layout', mode); } catch (_) {}
}

if (layoutBtn) {
  let savedMode = 'board';
  try { savedMode = localStorage.getItem('postit_layout') || 'board'; } catch (_) {}
  applyLayout(savedMode);
  layoutBtn.addEventListener('click', () => {
    const next = gridEl.classList.contains('list-mode') ? 'board' : 'list';
    applyLayout(next);
  });
}

loadAppConfig().then(loadPostits);
