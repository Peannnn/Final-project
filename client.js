const $ = (id) => document.getElementById(id);
const feed = $('processedFrame');
let toastTimer;
let settingsTimer;
let lastShownError = '';

function showToast(message) {
  const box = $('toast');
  box.textContent = message;
  box.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => box.classList.remove('show'), 3000);
}

async function api(path, options = {}) {
  const response = await fetch(path, options);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || `Request failed (${response.status})`);
  return data;
}

function showFeed() {
  $('emptyState').style.display = 'none';
  feed.src = `/video_feed?started=${Date.now()}`;
}

function hideFeed() {
  feed.removeAttribute('src');
  $('emptyState').style.display = 'block';
}

function renderEvents(events) {
  const list = $('activity');
  if (!events?.length) {
    list.innerHTML = '<div class="empty-events">Vehicle crossings will appear here.</div>';
    return;
  }
  list.replaceChildren(...events.map((event) => {
    const row = document.createElement('div');
    row.className = 'event';
    const left = document.createElement('div');
    left.className = 'event-left';
    const icon = document.createElement('span');
    icon.className = `event-icon ${event.direction === 'out' ? 'out' : ''}`;
    icon.textContent = event.direction === 'in' ? '→' : '←';
    const label = document.createElement('span');
    label.textContent = `${event.label || 'Vehicle'} ${event.direction === 'in' ? 'entered' : 'exited'}`;
    const time = document.createElement('span');
    time.className = 'event-time';
    time.textContent = event.time || '';
    left.append(icon, label);
    row.append(left, time);
    return row;
  }));
}

function renderStatus(data) {
  $('available').textContent = data.available;
  $('occupied').textContent = data.occupied;
  $('capacityLabel').textContent = data.capacity;
  if (document.activeElement !== $('capacity')) $('capacity').value = data.capacity;
  if (document.activeElement !== $('initial')) $('initial').value = data.occupied;
  if (document.activeElement !== $('entryDirection')) $('entryDirection').value = data.entry_direction;
  if (document.activeElement !== $('exitDirection')) $('exitDirection').value = data.exit_direction;
  if (document.activeElement !== $('threshold')) $('threshold').value = data.threshold;
  $('progressBar').style.width = `${Math.min(100, (data.occupied / data.capacity) * 100)}%`;
  const fullness = data.occupied / data.capacity;
  const full = data.available === 0;
  const nearlyFull = fullness >= data.threshold / 100;
  $('progressBar').className = full ? 'full' : nearlyFull ? 'warn' : '';
  $('lotStatus').className = `status-pill${full ? ' full' : ''}`;
  $('lotStatus').innerHTML = `<span>●</span><span>${full ? 'Lot full' : nearlyFull ? 'Almost full' : 'Spaces available'}</span>`;
  $('availableNote').textContent = full ? 'No spaces available' : nearlyFull ? 'Only a few spaces remain' : 'Ready for arriving students';
  $('modelStatus').textContent = data.status;
  $('modelNote').textContent = data.error || (data.source === 'video' ? 'Video is processed locally' : data.source === 'camera' ? 'Camera is processed locally' : 'Waiting for a local camera or video');
  $('lastUpdated').textContent = data.updated_at ? new Date(data.updated_at).toLocaleTimeString([], {hour: 'numeric', minute: '2-digit', second: '2-digit'}) : '—';
  $('liveDot').classList.toggle('live', data.active);
  $('topState').textContent = data.active ? (data.source === 'video' ? 'Analyzing local video' : 'Local camera detecting') : data.status;
  $('cameraBadge').textContent = data.active ? (data.source === 'video' ? 'LOCAL VIDEO' : 'LOCAL CAMERA') : data.status.toUpperCase();
  $('cameraBadge').style.color = data.active ? 'var(--mint)' : '';
  $('cameraBadge').style.borderColor = data.active ? '#58e0b155' : '';
  $('stopBtn').disabled = !data.active;
  $('startBtn').disabled = data.active;
  if (data.active && $('emptyState').style.display !== 'none') showFeed();
  renderEvents(data.events);
}

async function refreshStatus() {
  try {
    const data = await api('/api/status');
    renderStatus(data);
    if (data.error && data.error !== lastShownError) showToast(data.error);
    lastShownError = data.error || '';
  } catch (error) {
    $('modelStatus').textContent = 'Server unavailable';
    $('modelNote').textContent = 'Start server.py, then reload this page';
  }
}

async function refreshCameras() {
  const button = $('refreshCameras');
  button.disabled = true;
  try {
    const data = await api('/api/cameras');
    const select = $('cameraSelect');
    const selected = select.value;
    select.innerHTML = '<option value="0">Camera 0 (default)</option>';
    for (const camera of data.cameras) {
      const option = document.createElement('option');
      option.value = camera.index;
      option.textContent = camera.label;
      select.appendChild(option);
    }
    if ([...select.options].some(option => option.value === selected)) select.value = selected;
    if (!data.cameras.length) showToast('No camera found. You can still upload a video for the demo.');
    else showToast(`${data.cameras.length} local camera input(s) found.`);
  } catch (error) {
    showToast(error.message);
  } finally {
    button.disabled = false;
  }
}

async function saveSettings() {
  clearTimeout(settingsTimer);
  settingsTimer = setTimeout(async () => {
    try {
      const data = await api('/api/settings', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({
          capacity: $('capacity').value,
          occupied: $('initial').value,
          entry_direction: $('entryDirection').value,
          exit_direction: $('exitDirection').value,
          threshold: $('threshold').value,
        }),
      });
      renderStatus(data);
    } catch (error) { showToast(error.message); }
  }, 200);
}

$('startBtn').addEventListener('click', async () => {
  $('startBtn').disabled = true;
  try {
    const cameraIndex = Number($('cameraSelect').value || 0);
    await api('/api/camera/start', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({camera_index: cameraIndex}),
    });
    showFeed();
    await refreshStatus();
  } catch (error) {
    $('startBtn').disabled = false;
    showToast(error.message);
  }
});

$('uploadBtn').addEventListener('click', () => $('videoUpload').click());
$('videoUpload').addEventListener('change', async (event) => {
  const file = event.target.files?.[0];
  if (!file) return;
  const form = new FormData();
  form.append('video', file);
  $('uploadBtn').disabled = true;
  $('modelStatus').textContent = 'Uploading to local machine…';
  try {
    const result = await api('/api/upload', {method: 'POST', body: form});
    showFeed();
    showToast(result.status);
    await refreshStatus();
  } catch (error) {
    showToast(error.message);
  } finally {
    $('uploadBtn').disabled = false;
    event.target.value = '';
  }
});

$('stopBtn').addEventListener('click', async () => {
  try { await api('/api/stop', {method: 'POST'}); hideFeed(); await refreshStatus(); }
  catch (error) { showToast(error.message); }
});
$('refreshCameras').addEventListener('click', refreshCameras);
$('resetBtn').addEventListener('click', async () => {
  try { await api('/api/reset', {method: 'POST'}); await refreshStatus(); }
  catch (error) { showToast(error.message); }
});
$('manualIn').addEventListener('click', () => manualCount('in'));
$('manualOut').addEventListener('click', () => manualCount('out'));
async function manualCount(direction) {
  try {
    await api('/api/manual', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({direction}),
    });
    await refreshStatus();
  } catch (error) { showToast(error.message); }
}
$('clearLog').addEventListener('click', async () => {
  try { await api('/api/events/clear', {method: 'POST'}); await refreshStatus(); }
  catch (error) { showToast(error.message); }
});
['capacity', 'initial', 'entryDirection', 'exitDirection', 'threshold'].forEach(id => $(id).addEventListener('change', saveSettings));

refreshStatus();
setInterval(refreshStatus, 900);
