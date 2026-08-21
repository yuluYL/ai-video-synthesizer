/* AI 视频合成 - 前端逻辑（四步向导） */
const $ = (s) => document.querySelector(s);
const $$ = (s) => document.querySelectorAll(s);

let session = "";
let uploadedImages = [];   // 已上传图片的文件名列表（用于后端引用）
let shots = [];

const SHOT_NAMES = { title: "标题卡", kenburns: "动态缩放", infocard: "信息卡", closeup: "特写圈注" };

/* ---------- 全局 loading 遮罩 ---------- */
function showLoading(msg) {
  $("#loadingText").textContent = msg || "处理中…";
  $("#loadingMask").classList.remove("hidden");
}
function hideLoading() {
  $("#loadingMask").classList.add("hidden");
}

/* ---------- 顶栏/初始化 ---------- */
async function init() {
  try {
    const c = await (await fetch("/api/config-state")).json();
    const chip = $("#ffmpegState");
    let cls = "warn", txt = "";
    if (!c.ffmpeg) { txt = "⚠ 未检测到 ffmpeg"; }
    else { cls = "ok"; txt = "✓ ffmpeg 就绪"; }
    chip.className = "state-chip " + cls + "";
    chip.textContent = txt;
    chip.classList.remove("hidden");
  } catch (e) { /* ignore */ }
}

/* ---------- 步骤切换 ---------- */
function stopAudio() {
  if (_sharedAudio && !_sharedAudio.paused) _sharedAudio.pause();
  if (_sharedAudio) _sharedAudio.onended = null;
}

function showStep(n) {
  stopAudio();
  $$(".panel").forEach(p => p.classList.add("hidden"));
  $("#step" + n).classList.remove("hidden");
  $$(".step").forEach(s => s.classList.remove("active"));
  document.querySelector(`.step[data-step="${n}"]`).classList.add("active");
}

/* ---------- 第 1 步：上传 & 润色 ---------- */
function bindUpload() {
  $("#dropzone").onclick = () => $("#fileInput").click();
  $("#fileInput").onchange = (e) => handleFiles(e.target.files);
  $("#dropzone").ondragover = (e) => { e.preventDefault(); };
  $("#dropzone").ondrop = (e) => { e.preventDefault(); handleFiles(e.dataTransfer.files); };
}

function handleFiles(files) {
  const list = [];
  for (const f of files) if (f.type.startsWith("image/")) list.push(f);
  if (!list.length) return;
  uploadedImages = list;
  renderThumbs();
}

function renderThumbs() {
  const box = $("#thumbs");
  box.innerHTML = "";
  uploadedImages.forEach((f, i) => {
    const t = document.createElement("div");
    t.className = "thumb";
    const img = document.createElement("img");
    img.src = URL.createObjectURL(f);
    const n = document.createElement("span");
    n.className = "tnum";
    n.textContent = "IMG" + (i + 1);
    t.append(img, n);
    box.appendChild(t);
  });
}

function FakeImage(name) { return { name, kind: "ref" }; }

function escapeHtml(s) {
  return String(s ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}

/* AI 润色：只优化原文为一段抖音口播文案，带 loading 遮罩 */
async function doPolish() {
  const text = $("#txtInput").value.trim();
  if (!text) { alert("请先输入项目介绍文本"); return; }
  const realFiles = uploadedImages.filter(f => f instanceof File);
  if (!realFiles.length && !session) { alert("请至少上传 1 张截图"); return; }

  const fd = new FormData();
  fd.append("text", text);
  fd.append("session", session || "");
  realFiles.forEach(f => fd.append("files", f));

  $("#btnPolish").disabled = true;
  showLoading("AI 润色中，请稍候…");
  try {
    const r = await fetch("/api/polish", { method: "POST", body: fd });
    const data = await r.json();
    if (!r.ok) throw new Error(data.detail || "润色失败");
    session = data.session;
    uploadedImages = data.images.map(n => new FakeImage(n));
    $("#polishResult").value = data.polished || "";
    $("#polishCard").classList.remove("hidden");
    $("#polishCard").scrollIntoView({ behavior: "smooth", block: "center" });
  } catch (err) {
    alert(err.message);
  } finally {
    hideLoading();
    $("#btnPolish").disabled = false;
  }
}

/* 替换：把润色结果写回输入框并收起结果卡 */
function applyPolish() {
  const val = $("#polishResult").value;
  if (!val.trim()) { alert("润色结果为空"); return; }
  $("#txtInput").value = val;
  $("#polishCard").classList.add("hidden");
  $("#wordCount").textContent = val.length + " / 2000";
}
function discardPolish() {
  $("#polishCard").classList.add("hidden");
}

function splitSentences(text) {
  return text.split(/[。！？；\n]+/).map(s => s.trim()).filter(s => s.length > 0);
}

/* ---------- 第 2 步：分镜脚本 ---------- */
async function ensureSession() {
  // 若尚无 session，先建立会话（把已上传图片传到服务器）。
  if (session) return true;
  const realFiles = uploadedImages.filter(f => f instanceof File);
  if (realFiles.length) {
    const fd = new FormData();
    realFiles.forEach(f => fd.append("files", f));
    const r = await fetch("/api/upload-images", { method: "POST", body: fd });
    const data = await r.json();
    if (!r.ok) throw new Error(data.detail || "上传图片失败");
    session = data.session;
    uploadedImages = data.images.map(n => new FakeImage(n));
    return true;
  }
  return false;
}

/* 依据输入框文案生成分镜 */
async function genShots() {
  const raw = $("#txtInput").value.trim();
  if (!raw) { alert("请先输入项目介绍文本"); return false; }
  const sentList = splitSentences(raw).map(t => ({ text: t }));
  try {
    const ok = await ensureSession();
    if (!ok) { throw new Error("请至少上传 1 张截图"); }
  } catch (err) { alert(err.message); return false; }

  const fd = new FormData();
  fd.append("session", session);
  fd.append("text", raw);
  fd.append("sentences", JSON.stringify(sentList));
  try {
    const r = await fetch("/api/shotscript", { method: "POST", body: fd });
    const data = await r.json();
    if (!r.ok) throw new Error(data.detail || "生成分镜失败");
    shots = data.shots;
    renderShots();
    $("#shotSummary").textContent = `共 ${shots.length} 个分镜`;
    return shots.length > 0;
  } catch (err) { alert(err.message); return false; }
}

/* 进入分镜步骤时自动生成（带 loading，防误操作） */
async function autoGenShots() {
  showLoading("正在生成分镜…");
  await genShots();
  hideLoading();
}

function renderShots() {
  const box = $("#shotList");
  box.innerHTML = "";
  shots.forEach((s) => {
    const row = document.createElement("div");
    row.className = "shot-row";
    const colors = { title: "#ffb867", kenburns: "#6f7", infocard: "#bdc2ff", closeup: "#ff8a80", thanks: "#b0bec5" };
    const c = colors[s.shot_type] || "#bdc2ff";
    row.innerHTML = `
      <span class="shot-idx">${String(s.id).padStart(2, "0")}</span>
      <div class="shot-body">
        <textarea data-field="text">${escapeHtml(s.text)}</textarea>
        <div class="shot-meta">
          <span class="type-chip" style="color:${c};border:1px solid ${c}">${SHOT_NAMES[s.shot_type] || s.shot_type}</span>
          <select data-field="shot_type">
            ${Object.entries(SHOT_NAMES).map(([k, v]) => `<option value="${k}" ${k === s.shot_type ? "selected" : ""}>${v}</option>`).join("")}
          </select>
          <select data-field="image_index" data-imgs="${uploadedImages.length}">
            ${Array.from({ length: uploadedImages.length }, (_, i) =>
              `<option value="${i}" ${i === s.image_index ? "selected" : ""}>IMG${i + 1}</option>`).join("")}
            <option value="-1" ${s.image_index < 0 ? "selected" : ""}>模板(无图)</option>
          </select>
          <span>语音待生成</span>
        </div>
      </div>`;
    box.appendChild(row);
  });
}

function collectShots() {
  const prev = {};
  shots.forEach(s => { if (s.id != null) prev[s.id] = s; });
  const out = [];
  $$("#shotList .shot-row").forEach(row => {
    const id = out.length + 1;
    const text = row.querySelector('[data-field="text"]').value;
    const st = row.querySelector('[data-field="shot_type"]').value;
    const ii = parseInt(row.querySelector('[data-field="image_index"]').value);
    const old = prev[id] || {};
    out.push(Object.assign({}, old, {
      id, text, shot_type: st, image_index: ii,
      caption_title: old.caption_title || ""
    }));
  });
  shots = out;
  return shots;
}

/* ---------- 第 3 步：配音 ---------- */
function bindVoices() {
  $$(".voice-card").forEach(c => c.onclick = () => {
    $$(".voice-card").forEach(x => x.classList.remove("selected"));
    c.classList.add("selected");
  });
  $("#rate").oninput = () => $("#rateVal").textContent = (+$("#rate").value > 0 ? "+" : "") + $("#rate").value + "%";
  $("#vol").oninput = () => $("#volVal").textContent = (+$("#vol").value > 0 ? "+" : "") + $("#vol").value + "%";
}

/* 试听音色：用固定示例文本听当前选中的音色，不真正生成配音 */
async function doPreviewVoice() {
  const voice = document.querySelector(".voice-card.selected").dataset.voice;
  const fd = new FormData();
  fd.append("voice", voice || "");
  fd.append("rate", $("#rate").value + "%");
  fd.append("volume", $("#vol").value + "%");
  $("#btnPreviewVoice").disabled = true;
  showLoading("生成音色示例…");
  try {
    const r = await fetch("/api/tts-preview", { method: "POST", body: fd });
    const data = await r.json();
    if (!r.ok) throw new Error(data.detail || "试听音色失败");
    const a = getSharedAudio();
    a.src = data.url;
    a.play();
  } catch (err) { alert(err.message); }
  finally { hideLoading(); $("#btnPreviewVoice").disabled = false; }
}

/* 生成配音：真正依据各分镜生成语音 */
async function doTTS() {
  const shotList = collectShots();
  const voice = document.querySelector(".voice-card.selected").dataset.voice;
  const fd = new FormData();
  fd.append("session", session);
  fd.append("shots", JSON.stringify(shotList));
  fd.append("voice", voice || "");
  fd.append("rate", $("#rate").value + "%");
  fd.append("volume", $("#vol").value + "%");
  $("#btnTTS").disabled = true;
  showLoading("正在生成配音…");
  try {
    const r = await fetch("/api/tts", { method: "POST", body: fd });
    const data = await r.json();
    if (!r.ok) throw new Error(data.detail || "生成配音失败");
    shots = data.shots;
    const total = shots.reduce((a, s) => a + (s.duration || 2), 0);
    $("#ttsNote").textContent = `✅ 已为 ${shots.length} 个分镜生成配音 · 总时长约 ${Math.round(total)}s`;
    renderTtsPlaylist(data.audio_urls || {});
  } catch (err) { alert(err.message); }
  finally { hideLoading(); $("#btnTTS").disabled = false; }
}

/* 渲染分镜试听列表：每个分镜一个"▶ 试听"；下方顺序播放全部 */
function renderTtsPlaylist(audioUrls) {
  let wrap = $("#ttsPlaylist");
  if (!wrap) {
    wrap = document.createElement("div");
    wrap.id = "ttsPlaylist";
    wrap.className = "tts-playlist";
    $("#ttsNote").insertAdjacentElement("afterend", wrap);
  }
  wrap.innerHTML = "";
  const label = document.createElement("div");
  label.className = "pl-head";
  label.innerHTML = `<span class="mono">分镜配音试听</span>
    <button class="btn ghost small" id="btnPlayAll">▶ 顺序播放全部</button>`;
  wrap.appendChild(label);

  const rowWrap = document.createElement("div");
  rowWrap.className = "pl-rows";
  audioUrls && Object.keys(audioUrls).forEach(id => {
    const shot = shots.find(s => s.id == id) || {};
    const row = document.createElement("div");
    row.className = "pl-row";
    row.innerHTML = `<span class="mono pl-idx">${String(id).padStart(2, "0")}</span>
      <span class="pl-text">${escapeHtml(shot.text || "分镜 " + id)}</span>
      <span class="mono pl-dur">${shot.duration ? shot.duration + "s" : ""}</span>
      <button class="btn ghost small pl-play" data-url="${audioUrls[id]}">▶ 试听</button>`;
    rowWrap.appendChild(row);
  });
  wrap.appendChild(rowWrap);

  const urls = Object.keys(audioUrls).sort((a, b) => a - b).map(k => audioUrls[k]);
  $("#btnPlayAll").onclick = () => playQueue(urls);

  wrap.querySelectorAll(".pl-play").forEach(btn => {
    btn.onclick = () => {
      const a = getSharedAudio();
      a.src = btn.dataset.url;
      a.play();
    };
  });
}

function playQueue(urls) {
  let i = 0;
  const a = getSharedAudio();
  const next = () => {
    if (i >= urls.length) return;
    a.src = urls[i++];
    a.onended = next;
    a.play();
  };
  next();
}

let _sharedAudio = null;
function getSharedAudio() {
  if (_sharedAudio) return _sharedAudio;
  _sharedAudio = new Audio();
  _sharedAudio.controls = true;
  const holder = document.createElement("div");
  holder.className = "audioplayer";
  holder.appendChild(_sharedAudio);
  const inject = () => {
    // 试听列表容器可能尚未创建（如只点了"试听音色"还没生成配音），先建一个
    let wrap = $("#ttsPlaylist");
    if (!wrap) {
      wrap = document.createElement("div");
      wrap.id = "ttsPlaylist";
      wrap.className = "tts-playlist";
      const note = $("#ttsNote");
      (note || document.body).insertAdjacentElement("afterend", wrap);
    }
    if (!wrap.contains(holder)) wrap.appendChild(holder);
  };
  inject();
  return _sharedAudio;
}

/* ---------- 图片适配校验 ---------- */
async function validateImages() {
  if (!session) return;
  const ratio = $("#ratio").value;
  const fd = new FormData();
  fd.append("session", session);
  fd.append("ratio", ratio);
  try {
    const r = await fetch("/api/validate-images", { method: "POST", body: fd });
    if (!r.ok) return;
    const data = await r.json();
    const box = $("#validateResult");
    box.classList.remove("hidden");

    let html = "";
    if (data.ok) {
      html = `<div class="val-ok">✅ ${data.summary}</div>`;
    } else {
      html = `<div class="val-warn">⚠️ ${data.summary}</div>`;
    }
    // 每张图的详情
    html += '<div class="val-details">';
    for (const img of data.images) {
      const icon = img.fit === "good" ? "✅" : img.fit === "crop" ? "⚠️" : "❌";
      html += `<div class="val-item">${icon} ${img.size || "未知"} — ${img.reason}</div>`;
    }
    html += "</div>";
    // 推荐方向
    const recLabel = data.recommended === "portrait" ? "竖屏 9:16" : "横屏 16:9";
    html += `<div class="val-rec">💡 推荐方向：${recLabel}（横屏均损${data.landscape_avg_loss}%，竖屏均损${data.portrait_avg_loss}%）</div>`;
    box.innerHTML = html;
  } catch (e) {
    console.warn("validate-images failed:", e);
  }
}

/* ---------- 第 4 步：合成 ---------- */
async function doRender() {
  const shotList = shots.length ? shots : collectShots();
  if (!shotList.length) { alert("请先生成分镜"); return; }
  // 先校验图片适配
  await validateImages();
  const valBox = $("#validateResult");
  if (valBox && valBox.querySelector(".val-warn")) {
    if (!confirm("部分图片与当前画幅不匹配，系统将自动裁剪适配。\n是否继续合成？")) return;
  }
  $("#progressWrap").classList.remove("hidden");
  $("#resultRow").classList.add("hidden");
  $("#btnRender").disabled = true;
  addLog("开始合成…");
  const fd = new FormData();
  fd.append("session", session);
  fd.append("shots", JSON.stringify(shotList));
  fd.append("ratio", $("#ratio").value);   // 16:9 / 9:16
  try {
    const r = await fetch("/api/render", { method: "POST", body: fd });
    const data = await r.json();
    if (!r.ok) throw new Error(data.detail || "合成失败");
    addLog("✅ 合成完成");
    $("#progBar").style.width = "100%";
    $("#progText").textContent = "合成完成";
    const dl = $("#dlLink");
    dl.href = data.url;
    dl.classList.remove("hidden");
    $("#videoPlayer").src = data.url;
    $("#resultRow").classList.remove("hidden");
    $("#previewBlock").classList.add("hidden");
    $("#videoPlayer").classList.remove("hidden");
  } catch (err) {
    addLog("❌ " + err.message);
    alert(err.message);
  } finally {
    $("#btnRender").disabled = false;
  }
}

let logN = 0;
function addLog(msg) {
  const box = $("#logBox");
  logN++;
  box.innerHTML += `<div>[${new Date().toLocaleTimeString()}] ${escapeHtml(msg)}</div>`;
  box.scrollTop = box.scrollHeight;
}

/* ---------- 事件绑定 ---------- */
function bindEvents() {
  $("#btnPolish").onclick = doPolish;
  $("#btnReplace").onclick = applyPolish;
  $("#btnDiscard").onclick = discardPolish;
  $("#btnRepolish").onclick = doPolish;

  // 第 1 步"下一步"：只切页面，不调接口；进入第 2 步后自动生成分镜
  $("#go2").onclick = () => { showStep(2); autoGenShots(); };

  $("#go3").onclick = () => { collectShots(); showStep(3); };
  $("#go4").onclick = () => {
    collectShots();
    if (!shots.some(s => s && s.audio_path)) {
      alert("请先在当前页点击「生成配音」生成配音后再继续。");
      return;
    }
    showStep(4);
  };

  $("#back1").onclick = () => showStep(1);
  $("#back2").onclick = () => showStep(2);
  $("#back3").onclick = () => showStep(3);

  $("#btnPreviewVoice").onclick = doPreviewVoice;
  $("#btnTTS").onclick = doTTS;
  $("#btnRender").onclick = doRender;
  $("#btnReplay").onclick = () => { $("#videoPlayer").play(); };
  $("#btnRestart").onclick = () => location.reload();
  // 画幅切换时自动校验
  $("#ratio").onchange = () => validateImages();
}

/* ---------- 启动 ---------- */
document.addEventListener("DOMContentLoaded", () => {
  init();
  bindEvents();
  bindUpload();
  bindVoices();
  const updateCount = () => {
    $("#wordCount").textContent = $("#txtInput").value.length + " / 2000";
  };
  $("#txtInput").addEventListener("input", updateCount);
  updateCount();
});
