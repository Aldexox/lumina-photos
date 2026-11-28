const state = {
  token: localStorage.getItem("lumina_token") || "",
  user: null,
  authMode: "login",
  loginMethod: "password",
  view: "photos",
  albumId: null,
  albumTitle: "",
  searchQuery: "",
  items: [],
  albums: [],
  lightboxIndex: -1,
};

const $ = (id) => document.getElementById(id);

function formatBytes(bytes) {
  if (!bytes) return "0 MB";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let idx = 0;
  let val = bytes;
  while (val >= 1024 && idx < units.length - 1) {
    val /= 1024;
    idx++;
  }
  return `${val.toFixed(idx >= 3 ? 2 : 1)} ${units[idx]}`;
}

function formatDateHeading(iso) {
  const d = new Date(iso);
  const now = new Date();
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  const target = new Date(d.getFullYear(), d.getMonth(), d.getDate());
  const diffDays = Math.round((today - target) / 86400000);
  if (diffDays === 0) return "Today";
  if (diffDays === 1) return "Yesterday";
  return d.toLocaleDateString(undefined, { weekday: "short", month: "short", day: "numeric", year: "numeric" });
}

function mediaUrl(id, kind = "thumb") {
  return `/api/media/${id}/${kind}?token=${encodeURIComponent(state.token)}`;
}

async function api(path, options = {}) {
  const headers = { ...(options.headers || {}) };
  if (state.token) headers.Authorization = `Bearer ${state.token}`;
  if (options.body && !(options.body instanceof FormData) && !headers["Content-Type"]) {
    headers["Content-Type"] = "application/json";
  }
  const res = await fetch(path, { ...options, headers });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    if (res.status === 401 && state.token) {
      logout();
    }
    throw new Error(data.detail || "Request failed");
  }
  return data;
}

function setTheme(theme) {
  document.documentElement.setAttribute("data-theme", theme);
  localStorage.setItem("lumina_theme", theme);
}

function initTheme() {
  const saved = localStorage.getItem("lumina_theme") || "light";
  setTheme(saved);
}

function updateUserUI() {
  if (!state.user) return;
  const u = state.user;
  $("avatarBtn").textContent = (u.name || "U").charAt(0).toUpperCase();
  $("userNameDisplay").textContent = u.name;
  $("userIdentDisplay").textContent = u.email || u.phone || "";
  const pct = Math.min(100, (u.storage_used_bytes / u.quota_bytes) * 100);
  $("storageBar").style.width = `${pct.toFixed(2)}%`;
  $("storageText").textContent = `${formatBytes(u.storage_used_bytes)} of ${formatBytes(u.quota_bytes)} used`;
  $("storageBackendPill").textContent = u.storage_backend === "s3" ? u.storage_provider : "Local Sandbox";
}

function showAuth() {
  $("authView").classList.remove("hidden");
  $("appView").classList.add("hidden");
}

function showApp() {
  $("authView").classList.add("hidden");
  $("appView").classList.remove("hidden");
  updateUserUI();
  loadCurrentView();
}

function logout() {
  state.token = "";
  state.user = null;
  localStorage.removeItem("lumina_token");
  $("userDropdown").classList.add("hidden");
  showAuth();
}

async function bootstrap() {
  initTheme();
  if (!state.token) {
    showAuth();
    return;
  }
  try {
    const data = await api("/api/auth/me");
    state.user = data.user;
    showApp();
  } catch {
    logout();
  }
}

function setView(view, albumId = null, albumTitle = "") {
  state.view = view;
  state.albumId = albumId;
  state.albumTitle = albumTitle;
  document.querySelectorAll(".nav-item, .mobile-nav-item").forEach((el) => {
    el.classList.toggle("active", el.dataset.view === view);
  });
  $("sidebar").classList.remove("open");
  $("sidebarBackdrop").classList.add("hidden");
  loadCurrentView();
}

async function loadCurrentView() {
  const actions = $("viewActions");
  actions.innerHTML = "";

  if (state.view === "cloud") {
    $("viewTitle").textContent = "Cloud Storage";
    $("viewSubtitle").textContent = "Connect S3-compatible internet storage so zero files use local disk";
    await renderCloudSettings();
    return;
  }

  if (state.view === "albums" && !state.albumId) {
    $("viewTitle").textContent = "Albums";
    $("viewSubtitle").textContent = "Organize your private collections";
    const btn = document.createElement("button");
    btn.className = "btn-primary";
    btn.textContent = "+ New album";
    btn.onclick = promptNewAlbum;
    actions.appendChild(btn);
    await renderAlbums();
    return;
  }

  const titles = {
    photos: ["Photos", "Your private timeline"],
    videos: ["Videos", "Uploaded videos"],
    favorites: ["Favorites", "Starred photos & videos"],
    trash: ["Trash", "Delete forever to reclaim your 50 GB quota"],
    albums: [state.albumTitle || "Album", "Album items"],
  };
  const [title, sub] = titles[state.view] || ["Photos", ""];
  $("viewTitle").textContent = title;
  $("viewSubtitle").textContent = sub;

  if (state.view === "trash") {
    const emptyBtn = document.createElement("button");
    emptyBtn.className = "btn-danger";
    emptyBtn.textContent = "Empty trash";
    emptyBtn.onclick = emptyTrash;
    actions.appendChild(emptyBtn);
  } else if (state.albumId) {
    const backBtn = document.createElement("button");
    backBtn.className = "btn-secondary";
    backBtn.textContent = "← All albums";
    backBtn.onclick = () => setView("albums");
    actions.appendChild(backBtn);
  }

  const params = new URLSearchParams({ view: state.albumId ? "album" : state.view });
  if (state.albumId) params.set("album_id", state.albumId);
  if (state.searchQuery) params.set("q", state.searchQuery);

  const data = await api(`/api/media?${params.toString()}`);
  state.items = data.items || [];
  renderMediaTimeline(state.items);
}

function renderMediaTimeline(items) {
  const container = $("mainContent");
  if (!items.length) {
    container.innerHTML = `
      <div class="empty-state">
        <p><strong>No ${state.view === "trash" ? "trashed items" : "photos or videos"} yet</strong></p>
        <p>Tap <strong>Upload</strong> or drag and drop files from your phone or computer.</p>
      </div>`;
    return;
  }

  const groups = new Map();
  items.forEach((item, index) => {
    const label = formatDateHeading(item.taken_at);
    if (!groups.has(label)) groups.set(label, []);
    groups.get(label).push({ item, index });
  });

  container.innerHTML = "";
  for (const [label, entries] of groups.entries()) {
    const section = document.createElement("section");
    section.className = "date-group";
    const h3 = document.createElement("h3");
    h3.className = "date-label";
    h3.textContent = label;
    section.appendChild(h3);

    const grid = document.createElement("div");
    grid.className = "media-grid";
    for (const { item, index } of entries) {
      const tile = document.createElement("div");
      tile.className = "media-tile";
      tile.onclick = () => openLightbox(index);

      if (item.media_type === "video") {
        const vid = document.createElement("video");
        vid.src = mediaUrl(item.id, "file");
        vid.muted = true;
        vid.preload = "metadata";
        tile.appendChild(vid);
        const badge = document.createElement("span");
        badge.className = "tile-badge";
        badge.textContent = "▶ Video";
        tile.appendChild(badge);
      } else {
        const img = document.createElement("img");
        img.src = mediaUrl(item.id, "thumb");
        img.alt = item.filename;
        img.loading = "lazy";
        tile.appendChild(img);
      }

      if (state.view !== "trash") {
        const fav = document.createElement("button");
        fav.className = `tile-fav ${item.is_favorite ? "active" : ""}`;
        fav.textContent = "♥";
        fav.title = "Favorite";
        fav.onclick = async (e) => {
          e.stopPropagation();
          await toggleFavorite(item);
        };
        tile.appendChild(fav);
      }
      grid.appendChild(tile);
    }
    section.appendChild(grid);
    container.appendChild(section);
  }
}

async function renderAlbums() {
  const data = await api("/api/albums");
  state.albums = data.albums || [];
  const container = $("mainContent");
  if (!state.albums.length) {
    container.innerHTML = `
      <div class="empty-state">
        <p><strong>No albums yet</strong></p>
        <p>Create an album to group trips, family, or favorite moments.</p>
      </div>`;
    return;
  }

  const grid = document.createElement("div");
  grid.className = "albums-grid";
  for (const album of state.albums) {
    const card = document.createElement("div");
    card.className = "album-card";
    card.onclick = () => setView("albums", album.id, album.title);

    const cover = document.createElement("div");
    cover.className = "album-cover";
    if (album.cover_media_id) {
      const img = document.createElement("img");
      img.src = mediaUrl(album.cover_media_id, "thumb");
      cover.appendChild(img);
    } else {
      cover.textContent = "Empty album";
    }
    card.appendChild(cover);

    const info = document.createElement("div");
    info.className = "album-info";
    info.innerHTML = `<strong>${album.title}</strong><span class="muted">${album.item_count} items</span>`;
    card.appendChild(info);
    grid.appendChild(card);
  }
  container.innerHTML = "";
  container.appendChild(grid);
}

async function renderCloudSettings() {
  const cfg = await api("/api/cloud-config");
  const u = cfg.user_config || {};
  $("mainContent").innerHTML = `
    <div class="cloud-panel">
      <p><strong>Active Storage:</strong> ${cfg.active_provider} (${cfg.active_backend === "s3" ? "Internet Cloud S3" : "Local Sandbox Fallback"})</p>
      <p class="muted">Connect any S3-compatible free cloud bucket (Cloudflare R2, Backblaze B2, Storj, Wasabi, AWS S3) so your photos and videos stream directly from the internet and never use local disk.</p>
      <div class="preset-row">
        <button type="button" class="btn-secondary" data-preset="r2">Cloudflare R2 (10 GB free)</button>
        <button type="button" class="btn-secondary" data-preset="b2">Backblaze B2 (10 GB free)</button>
        <button type="button" class="btn-secondary" data-preset="storj">Storj (25 GB free)</button>
      </div>
      <form id="cloudForm">
        <div class="grid-2">
          <div class="field">
            <label>Provider Name</label>
            <input id="cProvider" value="${u.provider_name || ""}" placeholder="Cloudflare R2" required />
          </div>
          <div class="field">
            <label>Region</label>
            <input id="cRegion" value="${u.region || "auto"}" placeholder="auto" />
          </div>
        </div>
        <div class="field">
          <label>S3 Endpoint URL</label>
          <input id="cEndpoint" value="${u.endpoint_url || ""}" placeholder="https://<account_id>.r2.cloudflarestorage.com" />
        </div>
        <div class="field">
          <label>Bucket Name</label>
          <input id="cBucket" value="${u.bucket || ""}" placeholder="my-private-photos" required />
        </div>
        <div class="grid-2">
          <div class="field">
            <label>Access Key ID</label>
            <input id="cAccessKey" value="${u.access_key_id || ""}" required />
          </div>
          <div class="field">
            <label>Secret Access Key</label>
            <input id="cSecretKey" type="password" placeholder="Enter secret key" required />
          </div>
        </div>
        <div id="cloudError" class="form-error hidden"></div>
        <div style="display:flex; gap:10px; flex-wrap:wrap;">
          <button type="submit" class="btn-primary">Test &amp; Connect Cloud Storage</button>
          ${u.bucket ? `<button type="button" id="disconnectCloudBtn" class="btn-danger">Disconnect</button>` : ""}
        </div>
      </form>
    </div>
  `;

  document.querySelectorAll("[data-preset]").forEach((btn) => {
    btn.onclick = () => {
      const p = btn.dataset.preset;
      if (p === "r2") {
        $("cProvider").value = "Cloudflare R2";
        $("cEndpoint").value = "https://<ACCOUNT_ID>.r2.cloudflarestorage.com";
        $("cRegion").value = "auto";
      } else if (p === "b2") {
        $("cProvider").value = "Backblaze B2";
        $("cEndpoint").value = "https://s3.us-west-004.backblazeb2.com";
        $("cRegion").value = "us-west-004";
      } else if (p === "storj") {
        $("cProvider").value = "Storj DCS";
        $("cEndpoint").value = "https://gateway.storjshare.io";
        $("cRegion").value = "us1";
      }
    };
  });

  $("cloudForm").onsubmit = async (e) => {
    e.preventDefault();
    $("cloudError").classList.add("hidden");
    try {
      const res = await api("/api/cloud-config", {
        method: "PUT",
        body: JSON.stringify({
          provider_name: $("cProvider").value,
          endpoint_url: $("cEndpoint").value,
          bucket: $("cBucket").value,
          region: $("cRegion").value,
          access_key_id: $("cAccessKey").value,
          secret_access_key: $("cSecretKey").value,
        }),
      });
      state.user = res.user;
      updateUserUI();
      await renderCloudSettings();
    } catch (err) {
      $("cloudError").textContent = err.message;
      $("cloudError").classList.remove("hidden");
    }
  };

  const discBtn = $("disconnectCloudBtn");
  if (discBtn) {
    discBtn.onclick = async () => {
      const res = await api("/api/cloud-config", { method: "DELETE" });
      state.user = res.user;
      updateUserUI();
      await renderCloudSettings();
    };
  }
}

async function uploadFiles(fileList) {
  const files = Array.from(fileList || []);
  if (!files.length) return;
  const form = new FormData();
  files.forEach((f) => form.append("files", f));

  $("uploadToast").classList.remove("hidden");
  $("uploadToastText").textContent = `Uploading ${files.length} file(s)...`;
  $("uploadProgressBar").style.width = "10%";

  await new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/api/media/upload");
    xhr.setRequestHeader("Authorization", `Bearer ${state.token}`);
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable) {
        const pct = Math.round((e.loaded / e.total) * 100);
        $("uploadProgressBar").style.width = `${pct}%`;
        $("uploadToastText").textContent = `Uploading ${files.length} file(s) · ${pct}%`;
      }
    };
    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300) {
        const res = JSON.parse(xhr.responseText);
        state.user = res.user;
        updateUserUI();
        resolve();
      } else {
        const err = JSON.parse(xhr.responseText || "{}");
        alert(err.detail || "Upload failed");
        reject();
      }
    };
    xhr.onerror = () => {
      alert("Network error during upload");
      reject();
    };
    xhr.send(form);
  }).finally(() => {
    setTimeout(() => $("uploadToast").classList.add("hidden"), 700);
  });

  await loadCurrentView();
}

async function toggleFavorite(item) {
  const res = await api(`/api/media/${item.id}`, {
    method: "PATCH",
    body: JSON.stringify({ is_favorite: !item.is_favorite }),
  });
  Object.assign(item, res.item);
  await loadCurrentView();
}

async function emptyTrash() {
  if (!confirm("Permanently delete all items in Trash? This frees up your 50 GB quota.")) return;
  const res = await api("/api/media/empty-trash", { method: "POST" });
  state.user = res.user;
  updateUserUI();
  await loadCurrentView();
}

function promptNewAlbum() {
  $("modalTitle").textContent = "Create album";
  $("modalBody").innerHTML = `
    <form id="albumCreateForm">
      <div class="field">
        <label>Album title</label>
        <input id="newAlbumTitle" placeholder="Summer Trip 2026" required />
      </div>
      <button type="submit" class="btn-primary full-width">Create</button>
    </form>
  `;
  $("modalOverlay").classList.remove("hidden");
  $("albumCreateForm").onsubmit = async (e) => {
    e.preventDefault();
    await api("/api/albums", {
      method: "POST",
      body: JSON.stringify({ title: $("newAlbumTitle").value }),
    });
    $("modalOverlay").classList.add("hidden");
    await loadCurrentView();
  };
}

function openLightbox(index) {
  if (index < 0 || index >= state.items.length) return;
  state.lightboxIndex = index;
  const item = state.items[index];
  $("lightbox").classList.remove("hidden");
  $("lbFilename").textContent = item.filename;
  $("lbDate").textContent = `${new Date(item.taken_at).toLocaleString()} · ${formatBytes(item.size_bytes)}`;
  $("lbFav").style.color = item.is_favorite ? "#ff5b79" : "#fff";
  $("lbDownload").href = `${mediaUrl(item.id, "file")}&download=true`;
  $("lbTrash").title = state.view === "trash" ? "Delete forever" : "Move to trash";

  const stage = $("lbMediaContainer");
  stage.innerHTML = "";
  if (item.media_type === "video") {
    const v = document.createElement("video");
    v.src = mediaUrl(item.id, "file");
    v.controls = true;
    v.autoplay = true;
    v.playsInline = true;
    stage.appendChild(v);
  } else {
    const img = document.createElement("img");
    img.src = mediaUrl(item.id, "file");
    img.alt = item.filename;
    stage.appendChild(img);
  }
}

function closeLightbox() {
  $("lightbox").classList.add("hidden");
  $("lbMediaContainer").innerHTML = "";
  state.lightboxIndex = -1;
}

function syncAuthFields() {
  const isRegister = state.authMode === "register";
  const useOtp = isRegister || state.loginMethod === "otp";
  const usePassword = isRegister || state.loginMethod === "password";

  $("nameField").classList.toggle("hidden", !isRegister);
  $("loginMethodRow").classList.toggle("hidden", isRegister);
  $("passwordField").classList.toggle("hidden", !usePassword);
  $("otpField").classList.toggle("hidden", !useOtp);
  $("authPassword").required = usePassword;
  $("authOtp").required = useOtp;
  $("authSubmitBtn").textContent = isRegister ? "Verify OTP & Create 50 GB account" : "Sign in";
}

// Event Listeners
document.querySelectorAll("[data-auth-mode]").forEach((btn) => {
  btn.onclick = () => {
    state.authMode = btn.dataset.authMode;
    document.querySelectorAll("[data-auth-mode]").forEach((b) => b.classList.toggle("active", b === btn));
    $("authError").classList.add("hidden");
    $("otpStatusMsg").classList.add("hidden");
    syncAuthFields();
  };
});

document.querySelectorAll("[data-login-method]").forEach((btn) => {
  btn.onclick = () => {
    state.loginMethod = btn.dataset.loginMethod;
    document.querySelectorAll("[data-login-method]").forEach((b) => b.classList.toggle("active", b === btn));
    $("authError").classList.add("hidden");
    syncAuthFields();
  };
});

$("sendOtpBtn").onclick = async () => {
  $("authError").classList.add("hidden");
  $("otpStatusMsg").classList.add("hidden");
  try {
    const res = await api("/api/auth/request-otp", {
      method: "POST",
      body: JSON.stringify({
        identifier: $("authIdentifier").value,
        purpose: state.authMode === "register" ? "register" : "login",
      }),
    });
    $("otpStatusMsg").textContent = res.message;
    $("otpStatusMsg").classList.remove("hidden");
  } catch (err) {
    $("authError").textContent = err.message;
    $("authError").classList.remove("hidden");
  }
};

$("authForm").onsubmit = async (e) => {
  e.preventDefault();
  $("authError").classList.add("hidden");
  try {
    const isRegister = state.authMode === "register";
    const path = isRegister ? "/api/auth/register" : "/api/auth/login";
    const payload = { identifier: $("authIdentifier").value };
    if (isRegister) {
      payload.name = $("authName").value;
      payload.password = $("authPassword").value;
      payload.otp_code = $("authOtp").value;
    } else if (state.loginMethod === "otp") {
      payload.otp_code = $("authOtp").value;
    } else {
      payload.password = $("authPassword").value;
    }
    const data = await api(path, { method: "POST", body: JSON.stringify(payload) });
    state.token = data.token;
    state.user = data.user;
    localStorage.setItem("lumina_token", state.token);
    showApp();
  } catch (err) {
    $("authError").textContent = err.message;
    $("authError").classList.remove("hidden");
  }
};

syncAuthFields();

document.querySelectorAll(".nav-item, .mobile-nav-item").forEach((btn) => {
  btn.onclick = () => setView(btn.dataset.view);
});

$("fileInput").onchange = (e) => {
  uploadFiles(e.target.files);
  e.target.value = "";
};

let searchTimer = null;
$("searchInput").oninput = (e) => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => {
    state.searchQuery = e.target.value.trim();
    if (state.view !== "cloud" && (state.view !== "albums" || state.albumId)) {
      loadCurrentView();
    }
  }, 220);
};

$("themeBtn").onclick = () => {
  const cur = document.documentElement.getAttribute("data-theme") || "light";
  setTheme(cur === "light" ? "dark" : "light");
};

$("avatarBtn").onclick = () => $("userDropdown").classList.toggle("hidden");
$("logoutBtn").onclick = logout;
$("openCloudSettingsBtn").onclick = () => {
  $("userDropdown").classList.add("hidden");
  setView("cloud");
};

$("menuBtn").onclick = () => {
  $("sidebar").classList.toggle("open");
  $("sidebarBackdrop").classList.toggle("hidden");
};
$("sidebarBackdrop").onclick = () => {
  $("sidebar").classList.remove("open");
  $("sidebarBackdrop").classList.add("hidden");
};

$("modalClose").onclick = () => $("modalOverlay").classList.add("hidden");
$("lbClose").onclick = closeLightbox;
$("lbPrev").onclick = () => openLightbox(state.lightboxIndex - 1);
$("lbNext").onclick = () => openLightbox(state.lightboxIndex + 1);

$("lbFav").onclick = async () => {
  const item = state.items[state.lightboxIndex];
  if (!item) return;
  await toggleFavorite(item);
  $("lbFav").style.color = item.is_favorite ? "#ff5b79" : "#fff";
};

$("lbTrash").onclick = async () => {
  const item = state.items[state.lightboxIndex];
  if (!item) return;
  if (state.view === "trash") {
    const res = await api(`/api/media/${item.id}`, { method: "DELETE" });
    state.user = res.user;
    updateUserUI();
  } else {
    await api(`/api/media/${item.id}`, { method: "PATCH", body: JSON.stringify({ is_trashed: true }) });
  }
  closeLightbox();
  await loadCurrentView();
};

$("lbAlbum").onclick = async () => {
  const item = state.items[state.lightboxIndex];
  if (!item) return;
  const data = await api("/api/albums");
  const albums = data.albums || [];
  $("modalTitle").textContent = "Add to album";
  if (!albums.length) {
    $("modalBody").innerHTML = `<p class="muted">No albums yet. Create an album from the Albums tab first.</p>`;
  } else {
    $("modalBody").innerHTML = albums
      .map((a) => `<button type="button" class="dropdown-item" data-add-album="${a.id}">${a.title}</button>`)
      .join("");
    document.querySelectorAll("[data-add-album]").forEach((b) => {
      b.onclick = async () => {
        await api(`/api/albums/${b.dataset.addAlbum}/items`, {
          method: "POST",
          body: JSON.stringify({ media_id: item.id }),
        });
        $("modalOverlay").classList.add("hidden");
      };
    });
  }
  $("modalOverlay").classList.remove("hidden");
};

document.addEventListener("keydown", (e) => {
  if ($("lightbox").classList.contains("hidden")) return;
  if (e.key === "Escape") closeLightbox();
  if (e.key === "ArrowLeft") openLightbox(state.lightboxIndex - 1);
  if (e.key === "ArrowRight") openLightbox(state.lightboxIndex + 1);
});

window.addEventListener("dragover", (e) => {
  if (!state.user) return;
  e.preventDefault();
  $("dropOverlay").classList.remove("hidden");
});
window.addEventListener("dragleave", (e) => {
  if (e.target === $("dropOverlay")) $("dropOverlay").classList.add("hidden");
});
window.addEventListener("drop", (e) => {
  if (!state.user) return;
  e.preventDefault();
  $("dropOverlay").classList.add("hidden");
  if (e.dataTransfer?.files?.length) uploadFiles(e.dataTransfer.files);
});

bootstrap();
