(() => {
  "use strict";

  const DEFAULTS = {
    channel: "IN 0C",
    voltageChannel: "IN 1",
    tStart: 12.0,
    sustainedWindow: 20,
    vMin: -20,
    vMax: 100,
  };

  const LIBARCHIVE_ESM_URL = "https://cdn.jsdelivr.net/npm/libarchive-wasm@1.2.0/+esm";
  const LIBARCHIVE_WASM_URL = "https://cdn.jsdelivr.net/npm/libarchive-wasm@1.2.0/dist/libarchive.wasm";
  const ARCHIVE_EXT_RE = /\.(zip|rar|7z)$/i;

  // DOM elements
  const engineStatusEl = document.getElementById("engine-status");
  const engineStatusTextEl = document.getElementById("engine-status-text");

  const dropzoneEl = document.getElementById("dropzone");
  const fileInputEl = document.getElementById("file-input");
  const folderInputEl = document.getElementById("folder-input");
  const uploadMenuWrapEl = document.getElementById("upload-menu-wrap");
  const uploadMenuBtn = document.getElementById("upload-menu-btn");
  const uploadMenuEl = document.getElementById("upload-menu");

  const fileQueueEl = document.getElementById("file-queue");
  const fileCountLabelEl = document.getElementById("file-count-label");
  const clearFilesBtn = document.getElementById("clear-files-btn");
  const fileListEl = document.getElementById("file-list");

  const optChannelEl = document.getElementById("opt-channel");
  const optVoltageChannelEl = document.getElementById("opt-voltage-channel");
  const optCurrentsOnlyEl = document.getElementById("opt-currents-only");
  const optTStartEl = document.getElementById("opt-t-start");
  const optSustainedWindowEl = document.getElementById("opt-sustained-window");
  const optVMinEl = document.getElementById("opt-v-min");
  const optVMaxEl = document.getElementById("opt-v-max");
  const fieldVoltageChannelEl = document.getElementById("field-voltage-channel");
  const fieldVMinEl = document.getElementById("field-v-min");
  const fieldVMaxEl = document.getElementById("field-v-max");
  const optConventionalCurrentsEl = document.getElementById("opt-conventional-currents");
  const optInvertCurrentsEl = document.getElementById("opt-invert-currents");
  const optionsSummaryHintEl = document.getElementById("options-summary-hint");
  const resetOptionsBtn = document.getElementById("reset-options-btn");
  const modelRefHintEl = document.getElementById("model-ref-hint");
  const modelRefDefaultEl = document.getElementById("model-ref-default");
  const modelRefConventionalEl = document.getElementById("model-ref-conventional");

  const runBtn = document.getElementById("run-btn");
  const cancelBtn = document.getElementById("cancel-btn");
  const runBarNoteEl = document.getElementById("run-bar-note");

  const progressPanelEl = document.getElementById("progress-panel");
  const progressLabelEl = document.getElementById("progress-label");
  const progressMetricsEl = document.getElementById("progress-metrics");
  const progressFillEl = document.getElementById("progress-fill");

  const globalErrorEl = document.getElementById("global-error");

  const resultsSectionEl = document.getElementById("results-section");
  const resultsSummaryEl = document.getElementById("results-summary");
  const downloadAllParamsBtn = document.getElementById("download-all-params-btn");
  const downloadZipBtn = document.getElementById("download-zip-btn");
  const recordingTabsEl = document.getElementById("recording-tabs");
  const recordingDetailEl = document.getElementById("recording-detail");

  const lightboxEl = document.getElementById("lightbox");
  const lightboxImgEl = document.getElementById("lightbox-img");
  const lightboxCloseBtn = document.getElementById("lightbox-close");

  // App state
  let worker = null;
  let engineReady = false;
  let isRunning = false;
  let selectedFiles = [];
  let runStartMs = 0;
  let results = [];
  let activeResultIndex = 0;
  let batchCombinedParamsUrl = null;
  let batchZipBlobUrl = null;
  let archiveLibPromise = null;
  let extractingArchivesCount = 0;

  function formatBytes(bytes) {
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
    return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
  }

  function formatDuration(seconds) {
    const secs = Math.max(0, Math.round(seconds));
    const hrs = Math.floor(secs / 3600);
    const mins = Math.floor((secs % 3600) / 60);
    const s = secs % 60;
    const pad = (n) => String(n).padStart(2, "0");
    return hrs > 0 ? `${hrs}:${pad(mins)}:${pad(s)}` : `${pad(mins)}:${pad(s)}`;
  }

  function setEngineStatus(state, message) {
    engineStatusEl.dataset.state = state;
    engineStatusTextEl.textContent = message;
  }

  function showGlobalError(title, detail) {
    globalErrorEl.innerHTML = "";
    const strong = document.createElement("strong");
    strong.textContent = title;
    const span = document.createElement("span");
    span.textContent = detail;
    globalErrorEl.appendChild(strong);
    globalErrorEl.appendChild(span);
    globalErrorEl.classList.remove("hidden");
  }

  function clearGlobalError() {
    globalErrorEl.classList.add("hidden");
    globalErrorEl.innerHTML = "";
  }

  function syncCurrentsOnlyState() {
    const currentsOnly = Boolean(optCurrentsOnlyEl.checked);
    const voltageDisabled = currentsOnly || isRunning;

    optVoltageChannelEl.disabled = voltageDisabled;
    optVMinEl.disabled = voltageDisabled;
    optVMaxEl.disabled = voltageDisabled;
    optCurrentsOnlyEl.disabled = isRunning;

    fieldVoltageChannelEl.classList.toggle("is-disabled", currentsOnly);
    fieldVMinEl.classList.toggle("is-disabled", currentsOnly);
    fieldVMaxEl.classList.toggle("is-disabled", currentsOnly);
  }

  function updateOptionsHint() {
    const ch = optChannelEl.value.trim() || DEFAULTS.channel;
    const t0 = optTStartEl.value || DEFAULTS.tStart;
    const sust = optSustainedWindowEl.value || DEFAULTS.sustainedWindow;
    if (optCurrentsOnlyEl.checked) {
      optionsSummaryHintEl.textContent = `${ch} · Currents Only · t₀ = ${t0} ms · sustained ${sust} ms`;
      return;
    }
    const vch = optVoltageChannelEl.value.trim() || DEFAULTS.voltageChannel;
    const vMin = Number(optVMinEl.value);
    const vMax = Number(optVMaxEl.value);
    const fmtV = (v) => (v > 0 ? `+${v}` : v < 0 ? `−${Math.abs(v)}` : "0");
    optionsSummaryHintEl.textContent = `${ch} / ${vch} · t₀ = ${t0} ms · ${fmtV(vMin)} to ${fmtV(vMax)} mV · sustained ${sust} ms`;
  }

  function syncModelReference() {
    const isConventional = Boolean(optConventionalCurrentsEl.checked);
    modelRefDefaultEl.classList.toggle("hidden", isConventional);
    modelRefConventionalEl.classList.toggle("hidden", !isConventional);
    modelRefHintEl.textContent = isConventional
      ? "Adaptive conventional multi-exponential decay model"
      : "9-parameter shared activation-gate model";
  }

  function updateRunControls() {
    const hasFiles = selectedFiles.length > 0;
    const isBusy = isRunning || extractingArchivesCount > 0;
    runBtn.disabled = !engineReady || !hasFiles || isBusy;
    cancelBtn.classList.toggle("hidden", !isRunning);
    clearFilesBtn.disabled = isRunning;
    optConventionalCurrentsEl.disabled = isRunning;
    optInvertCurrentsEl.disabled = isRunning;
    syncCurrentsOnlyState();

    if (isRunning) {
      runBarNoteEl.textContent = "Fitting recordings…";
    } else if (!engineReady) {
      runBarNoteEl.textContent = "Loading Python runtime…";
    } else if (!hasFiles) {
      runBarNoteEl.textContent = "Drop one or more .abf files above to begin.";
    } else {
      const n = selectedFiles.length;
      runBarNoteEl.textContent = `Ready to fit ${n} ${n === 1 ? "recording" : "recordings"}.`;
    }
  }

  function getFilePath(file) {
    return file._relativePath || file.webkitRelativePath || file.name || "";
  }

  function normalizeRelPath(path) {
    return String(path || "").replace(/\\/g, "/").replace(/^\/+/, "");
  }

  function isValidAbfPath(relPath) {
    const norm = normalizeRelPath(relPath);
    if (!norm) return false;
    const parts = norm.split("/");
    if (parts.includes("__MACOSX")) return false;
    const baseName = parts[parts.length - 1];
    if (!baseName || baseName.startsWith("._")) return false;
    return baseName.toLowerCase().endsWith(".abf");
  }

  function isValidAbfFile(file) {
    const name = file.name || "";
    const relPath = normalizeRelPath(getFilePath(file));
    if (!name.toLowerCase().endsWith(".abf")) return false;
    if (name.startsWith("._")) return false;
    if (relPath.split("/").includes("__MACOSX")) return false;
    return true;
  }

  function isArchiveFile(file) {
    const name = file.name || "";
    const relPath = normalizeRelPath(getFilePath(file));
    if (!ARCHIVE_EXT_RE.test(name)) return false;
    if (name.startsWith("._")) return false;
    if (relPath.split("/").includes("__MACOSX")) return false;
    return true;
  }

  function loadArchiveLibrary() {
    if (!archiveLibPromise) {
      archiveLibPromise = (async () => {
        const pkg = await import(LIBARCHIVE_ESM_URL);
        const ArchiveReader = pkg.ArchiveReader || (pkg.default && pkg.default.ArchiveReader);
        const libarchiveWasm = pkg.libarchiveWasm || (pkg.default && pkg.default.libarchiveWasm);
        if (typeof ArchiveReader !== "function" || typeof libarchiveWasm !== "function") {
          throw new Error("Archive reader module did not expose expected exports.");
        }
        const mod = await libarchiveWasm({
          locateFile: () => LIBARCHIVE_WASM_URL,
        });
        return { ArchiveReader, mod };
      })().catch((err) => {
        archiveLibPromise = null;
        throw err;
      });
    }
    return archiveLibPromise;
  }

  async function extractAbfFilesFromArchive(archiveFile) {
    const buffer = await archiveFile.arrayBuffer();
    if (buffer.byteLength === 0) return [];

    const { ArchiveReader, mod } = await loadArchiveLibrary();
    const archivePath = normalizeRelPath(getFilePath(archiveFile));
    const lastSlash = archivePath.lastIndexOf("/");
    const archiveDir = lastSlash >= 0 ? archivePath.slice(0, lastSlash) : "";
    const archiveStem = (archiveFile.name || "").replace(ARCHIVE_EXT_RE, "");

    const extracted = [];
    let reader = null;
    try {
      reader = new ArchiveReader(mod, new Int8Array(buffer));
      for (const entry of reader.entries()) {
        if (entry.getFiletype() !== "File") continue;

        const entryPath = normalizeRelPath(entry.getPathname());
        if (!isValidAbfPath(entryPath)) continue;

        if (entry.isEncrypted()) {
          throw new Error("Password-protected archives are not supported.");
        }

        const rawBytes = entry.readData();
        const bytes = rawBytes
          ? new Uint8Array(rawBytes.buffer, rawBytes.byteOffset, rawBytes.byteLength)
          : new Uint8Array(0);

        const baseName = entryPath.split("/").pop() || "recording.abf";
        let relPath;
        if (entryPath.includes("/")) {
          relPath = archiveDir ? `${archiveDir}/${entryPath}` : entryPath;
        } else {
          const prefix = archiveDir
            ? archiveStem
              ? `${archiveDir}/${archiveStem}`
              : archiveDir
            : archiveStem;
          relPath = prefix ? `${prefix}/${entryPath}` : entryPath;
        }

        const mtime = entry.getModificationTime();
        const lastModified =
          Number.isFinite(mtime) && mtime > 0 ? mtime : archiveFile.lastModified || Date.now();

        const extractedFile = new File([bytes], baseName, { lastModified });
        try {
          Object.defineProperty(extractedFile, "_relativePath", { value: relPath, configurable: true });
        } catch {
          extractedFile._relativePath = relPath;
        }
        extracted.push(extractedFile);
      }
    } finally {
      if (reader) {
        reader.free();
      }
    }

    return extracted;
  }

  function renderFileQueue() {
    if (selectedFiles.length === 0) {
      fileQueueEl.classList.add("hidden");
      fileListEl.innerHTML = "";
      updateRunControls();
      return;
    }

    fileQueueEl.classList.remove("hidden");
    const totalBytes = selectedFiles.reduce((acc, f) => acc + f.size, 0);
    fileCountLabelEl.textContent = `${selectedFiles.length} ${selectedFiles.length === 1 ? "file" : "files"} selected (${formatBytes(totalBytes)})`;

    fileListEl.innerHTML = "";
    selectedFiles.forEach((file, idx) => {
      const li = document.createElement("li");
      li.className = "file-item";

      const info = document.createElement("div");
      info.className = "file-item-info";

      const displayPath = getFilePath(file);
      const nameEl = document.createElement("span");
      nameEl.className = "file-item-name";
      nameEl.textContent = displayPath;
      nameEl.title = displayPath;

      const sizeEl = document.createElement("span");
      sizeEl.className = "file-item-size";
      sizeEl.textContent = formatBytes(file.size);

      info.appendChild(nameEl);
      info.appendChild(sizeEl);

      const removeBtn = document.createElement("button");
      removeBtn.type = "button";
      removeBtn.className = "file-remove-btn";
      removeBtn.setAttribute("aria-label", `Remove ${displayPath}`);
      removeBtn.textContent = "×";
      removeBtn.disabled = isRunning;
      removeBtn.addEventListener("click", () => {
        if (isRunning) return;
        selectedFiles.splice(idx, 1);
        renderFileQueue();
      });

      li.appendChild(info);
      li.appendChild(removeBtn);
      fileListEl.appendChild(li);
    });

    updateRunControls();
  }

  async function addFiles(fileList, { fromFolder = false } = {}) {
    clearGlobalError();
    const incoming = Array.from(fileList || []);
    const abfFiles = incoming.filter(isValidAbfFile);
    const archiveFiles = incoming.filter(isArchiveFile);
    const archiveErrors = [];

    if (archiveFiles.length > 0) {
      extractingArchivesCount += 1;
      updateRunControls();
      try {
        for (const archiveFile of archiveFiles) {
          try {
            const unpacked = await extractAbfFilesFromArchive(archiveFile);
            abfFiles.push(...unpacked);
          } catch (err) {
            const reason = err && err.message ? String(err.message).trim() : "";
            archiveErrors.push(
              reason
                ? `Could not extract ${archiveFile.name}: ${reason}`
                : `Could not read ${archiveFile.name}. Make sure it is a valid, unencrypted .zip, .rar, or .7z archive.`
            );
          }
        }
      } finally {
        extractingArchivesCount = Math.max(0, extractingArchivesCount - 1);
        updateRunControls();
      }
    }

    const treatAsFolder = fromFolder || archiveFiles.length > 0;

    if (abfFiles.length === 0) {
      if (archiveErrors.length > 0) {
        showGlobalError("Could not extract archive", archiveErrors.join(" "));
        return;
      }
      if (incoming.length > 0 || treatAsFolder) {
        showGlobalError(
          "No .abf files found",
          treatAsFolder
            ? "The selected folder did not contain any Clampex .abf files."
            : "Please select Clampex .abf recordings (files ending in .abf)."
        );
      }
      return;
    }

    // Avoid exact duplicates by relative path + size + lastModified
    const seen = new Set(selectedFiles.map((f) => `${getFilePath(f)}|${f.size}|${f.lastModified}`));
    for (const f of abfFiles) {
      const key = `${getFilePath(f)}|${f.size}|${f.lastModified}`;
      if (!seen.has(key)) {
        seen.add(key);
        selectedFiles.push(f);
      }
    }

    selectedFiles.sort((a, b) => getFilePath(a).localeCompare(getFilePath(b), undefined, { numeric: true }));
    renderFileQueue();

    if (archiveErrors.length > 0) {
      showGlobalError("Some archives could not be extracted", archiveErrors.join(" "));
    }
  }

  function revokeResultUrls() {
    for (const item of results) {
      if (item.paramsUrl) URL.revokeObjectURL(item.paramsUrl);
      if (item.tracesUrl) URL.revokeObjectURL(item.tracesUrl);
      if (item.plotUrl) URL.revokeObjectURL(item.plotUrl);
    }
    if (batchCombinedParamsUrl) {
      URL.revokeObjectURL(batchCombinedParamsUrl);
      batchCombinedParamsUrl = null;
    }
    if (batchZipBlobUrl) {
      URL.revokeObjectURL(batchZipBlobUrl);
      batchZipBlobUrl = null;
    }
  }

  function triggerDownload(url, filename) {
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
  }

  function formatParamValue(col, val) {
    if (val === null || val === undefined || (typeof val === "number" && !Number.isFinite(val))) {
      return "—";
    }
    if (col === "sweep") {
      return String(val);
    }
    if (col === "voltage") {
      return val > 0 ? `+${val} mV` : `${val} mV`;
    }
    if (col === "R2") {
      return Number(val).toFixed(5);
    }
    if (col.endsWith("/tot")) {
      return Number(val).toFixed(4);
    }
    const abs = Math.abs(val);
    if (abs === 0) return "0.000";
    if (abs >= 1000) return Number(val).toFixed(1);
    if (abs >= 10) return Number(val).toFixed(2);
    return Number(val).toFixed(3);
  }

  function renderResultsSummary(finalSummary = null) {
    const okItems = results.filter((r) => !r.error);
    const errItems = results.filter((r) => r.error);
    const meanR2 =
      finalSummary && finalSummary.meanR2 !== null
        ? finalSummary.meanR2
        : okItems.length > 0
          ? okItems.reduce((acc, r) => acc + r.meta.meanR2, 0) / okItems.length
          : null;

    const elapsed = (performance.now() - runStartMs) / 1000;
    const parts = [];
    parts.push(`<span class="summary-stat"><strong>${okItems.length}</strong> fitted</span>`);
    if (errItems.length > 0) {
      parts.push(`<span class="summary-stat"><strong>${errItems.length}</strong> failed</span>`);
    }
    if (meanR2 !== null) {
      parts.push(`<span class="summary-stat">Mean R² <strong>${meanR2.toFixed(4)}</strong></span>`);
    }
    if (finalSummary) {
      parts.push(`<span class="summary-stat">Time <strong>${formatDuration(elapsed)}</strong></span>`);
    }
    resultsSummaryEl.innerHTML = parts.join("");
  }

  function renderTabs() {
    if (results.length <= 1) {
      recordingTabsEl.classList.add("hidden");
      recordingTabsEl.innerHTML = "";
      return;
    }

    recordingTabsEl.classList.remove("hidden");
    recordingTabsEl.innerHTML = "";

    results.forEach((item, idx) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.role = "tab";
      btn.className = "recording-tab";
      if (idx === activeResultIndex) btn.classList.add("is-active");
      if (item.error) btn.classList.add("is-error");
      btn.setAttribute("aria-selected", idx === activeResultIndex ? "true" : "false");

      const nameSpan = document.createElement("span");
      nameSpan.textContent = item.error ? item.displayName : item.meta.displayName;
      btn.appendChild(nameSpan);

      const badgeSpan = document.createElement("span");
      badgeSpan.className = "tab-r2";
      badgeSpan.textContent = item.error ? "Error" : `R² ${item.meta.meanR2.toFixed(4)}`;
      btn.appendChild(badgeSpan);

      btn.addEventListener("click", () => {
        activeResultIndex = idx;
        renderTabs();
        renderActiveResult();
      });

      recordingTabsEl.appendChild(btn);
    });
  }

  function renderActiveResult() {
    const item = results[activeResultIndex];
    if (!item) {
      recordingDetailEl.innerHTML = "";
      return;
    }

    recordingDetailEl.innerHTML = "";

    if (item.error) {
      const errBox = document.createElement("div");
      errBox.className = "alert-error";
      errBox.style.marginTop = "0";
      const strong = document.createElement("strong");
      strong.textContent = `Could not fit ${item.displayName}`;
      const p = document.createElement("span");
      p.textContent = item.message;
      errBox.appendChild(strong);
      errBox.appendChild(p);
      recordingDetailEl.appendChild(errBox);
      return;
    }

    const { meta } = item;

    // Toolbar
    const toolbar = document.createElement("div");
    toolbar.className = "recording-toolbar";

    const metaBlock = document.createElement("div");
    metaBlock.className = "recording-meta";
    const h3 = document.createElement("h3");
    h3.textContent = meta.displayName;
    const sub = document.createElement("div");
    sub.className = "recording-meta-sub";
    const sweepUnit = meta.sweepCount === 1 ? "sweep" : "sweeps";
    let rangeSummary;
    if (meta.currentsOnly) {
      rangeSummary = meta.sweepCount === 1 ? "Sweep 1" : `Sweep 1 to Sweep ${meta.sweepCount}`;
    } else {
      const vLoStr = meta.vLo > 0 ? `+${meta.vLo}` : `${meta.vLo}`;
      const vHiStr = meta.vHi > 0 ? `+${meta.vHi}` : `${meta.vHi}`;
      rangeSummary = `${vLoStr} to ${vHiStr} mV`;
    }
    sub.textContent =
      `${meta.channelName} (${meta.units}) · ${meta.sweepCount} ${sweepUnit} (${rangeSummary}) · ` +
      `window ${meta.tStartMs.toFixed(1)}–${meta.tEndMs.toFixed(1)} ms · mean R² = ${meta.meanR2.toFixed(4)}`;
    metaBlock.appendChild(h3);
    metaBlock.appendChild(sub);

    const dlGroup = document.createElement("div");
    dlGroup.className = "recording-downloads";

    const dlParamsBtn = document.createElement("button");
    dlParamsBtn.type = "button";
    dlParamsBtn.className = "btn btn-secondary btn-sm";
    dlParamsBtn.textContent = "Parameters CSV";
    dlParamsBtn.addEventListener("click", () => triggerDownload(item.paramsUrl, meta.paramsFilename));

    const dlTracesBtn = document.createElement("button");
    dlTracesBtn.type = "button";
    dlTracesBtn.className = "btn btn-secondary btn-sm";
    dlTracesBtn.textContent = "Traces & Fits CSV";
    dlTracesBtn.addEventListener("click", () => triggerDownload(item.tracesUrl, meta.tracesFilename));

    const dlPlotBtn = document.createElement("button");
    dlPlotBtn.type = "button";
    dlPlotBtn.className = "btn btn-secondary btn-sm";
    dlPlotBtn.textContent = "Plot PNG";
    dlPlotBtn.addEventListener("click", () => triggerDownload(item.plotUrl, meta.plotFilename));

    dlGroup.appendChild(dlParamsBtn);
    dlGroup.appendChild(dlTracesBtn);
    dlGroup.appendChild(dlPlotBtn);

    toolbar.appendChild(metaBlock);
    toolbar.appendChild(dlGroup);
    recordingDetailEl.appendChild(toolbar);

    // Plot preview
    const plotContainer = document.createElement("div");
    plotContainer.className = "plot-container";

    const img = document.createElement("img");
    img.className = "plot-img";
    img.src = item.plotUrl;
    img.alt = `Traces and parameter fits for ${meta.displayName}`;
    img.addEventListener("click", () => openLightbox(item.plotUrl, img.alt));

    const caption = document.createElement("div");
    caption.className = "plot-caption";
    caption.innerHTML = `<span>${meta.plotFilename}</span><span>Click image to zoom full size</span>`;

    plotContainer.appendChild(img);
    plotContainer.appendChild(caption);
    recordingDetailEl.appendChild(plotContainer);

    // Parameters table
    const tableSection = document.createElement("div");
    tableSection.className = "table-section";

    const tableHeader = document.createElement("div");
    tableHeader.className = "table-header";

    const h4 = document.createElement("h4");
    h4.textContent = `Fitted Parameters (${meta.paramsFilename})`;

    const copyBtn = document.createElement("button");
    copyBtn.type = "button";
    copyBtn.className = "btn btn-secondary btn-sm";
    copyBtn.textContent = "Copy table (TSV for Excel / Prism)";
    copyBtn.addEventListener("click", async () => {
      const headerLine = meta.columns.join("\t");
      const dataLines = meta.rows.map((r) => r.map((v) => (v === null || v === undefined ? "" : v)).join("\t"));
      const tsv = [headerLine, ...dataLines].join("\n");
      try {
        await navigator.clipboard.writeText(tsv);
        copyBtn.textContent = "Copied!";
        setTimeout(() => {
          copyBtn.textContent = "Copy table (TSV for Excel / Prism)";
        }, 1800);
      } catch {
        copyBtn.textContent = "Copy failed — use CSV button";
      }
    });

    tableHeader.appendChild(h4);
    tableHeader.appendChild(copyBtn);
    tableSection.appendChild(tableHeader);

    const tableScroll = document.createElement("div");
    tableScroll.className = "table-scroll";

    const table = document.createElement("table");
    table.className = "params-table";

    const thead = document.createElement("thead");
    const trHead = document.createElement("tr");
    meta.columns.forEach((col) => {
      const th = document.createElement("th");
      th.textContent = col;
      trHead.appendChild(th);
    });
    thead.appendChild(trHead);
    table.appendChild(thead);

    const tbody = document.createElement("tbody");
    meta.rows.forEach((row) => {
      const tr = document.createElement("tr");
      row.forEach((val, cIdx) => {
        const td = document.createElement("td");
        const col = meta.columns[cIdx];
        td.textContent = formatParamValue(col, val);
        if (col === "R2") td.className = "r2-cell";
        tr.appendChild(td);
      });
      tbody.appendChild(tr);
    });
    table.appendChild(tbody);

    tableScroll.appendChild(table);
    tableSection.appendChild(tableScroll);
    recordingDetailEl.appendChild(tableSection);
  }

  function openLightbox(src, alt) {
    lightboxImgEl.src = src;
    lightboxImgEl.alt = alt;
    lightboxEl.classList.remove("hidden");
  }

  function closeLightbox() {
    lightboxEl.classList.add("hidden");
    lightboxImgEl.src = "";
  }

  function spawnWorker() {
    if (worker) {
      worker.terminate();
    }
    engineReady = false;
    setEngineStatus("loading", "Initializing Python runtime…");
    updateRunControls();

    worker = new Worker("./worker.js?v=12");
    worker.onmessage = handleWorkerMessage;
    worker.onerror = (err) => {
      isRunning = false;
      engineReady = false;
      setEngineStatus("error", "Worker error");
      showGlobalError("Background worker crashed", err.message || "Reload the page to try again.");
      updateRunControls();
    };
  }

  function handleWorkerMessage(event) {
    const msg = event.data || {};

    if (msg.type === "status") {
      setEngineStatus(msg.state, msg.message);
      if (msg.state === "ready") {
        engineReady = true;
        updateRunControls();
      }
      return;
    }

    if (msg.type === "init_error") {
      engineReady = false;
      showGlobalError(
        "Could not load the in-browser Python runtime",
        `${msg.message}. If your network blocks cdn.jsdelivr.net or pypi.org, ask IT to allow them or run Kdecay.py locally.`
      );
      updateRunControls();
      return;
    }

    if (msg.type === "progress") {
      const frac = Math.min(Math.max(msg.completedUnits / Math.max(msg.totalFiles, 1), 0), 1);
      const pct = (frac * 100).toFixed(1);
      const elapsed = (performance.now() - runStartMs) / 1000;
      let etaText = "--:--";
      if (frac > 0.01 && frac < 1) {
        etaText = formatDuration((elapsed * (1 - frac)) / frac);
      } else if (frac >= 1) {
        etaText = "00:00";
      }

      progressLabelEl.textContent = msg.detail;
      progressMetricsEl.textContent = `${pct}% · ${formatDuration(elapsed)} elapsed · ETA ${etaText}`;
      progressFillEl.style.width = `${pct}%`;
      return;
    }

    if (msg.type === "file_done") {
      const paramsUrl = URL.createObjectURL(new Blob([msg.paramsBuffer], { type: "text/csv;charset=utf-8" }));
      const tracesUrl = URL.createObjectURL(new Blob([msg.tracesBuffer], { type: "text/csv;charset=utf-8" }));
      const plotUrl = URL.createObjectURL(new Blob([msg.plotBuffer], { type: "image/png" }));

      results.push({
        error: false,
        meta: msg.meta,
        paramsUrl,
        tracesUrl,
        plotUrl,
      });

      resultsSectionEl.classList.remove("hidden");
      renderResultsSummary();
      renderTabs();
      if (results.length === 1) {
        activeResultIndex = 0;
        renderActiveResult();
      }
      return;
    }

    if (msg.type === "file_error") {
      results.push({
        error: true,
        displayName: msg.displayName,
        message: msg.message,
      });

      resultsSectionEl.classList.remove("hidden");
      renderResultsSummary();
      renderTabs();
      if (results.length === 1) {
        activeResultIndex = 0;
        renderActiveResult();
      }
      return;
    }

    if (msg.type === "batch_done") {
      isRunning = false;
      setEngineStatus("ready", "Ready");

      if (msg.combinedParamsBuffer) {
        batchCombinedParamsUrl = URL.createObjectURL(
          new Blob([msg.combinedParamsBuffer], { type: "text/csv;charset=utf-8" })
        );
        downloadAllParamsBtn.disabled = false;
      } else {
        downloadAllParamsBtn.disabled = true;
      }

      if (msg.zipBuffer) {
        batchZipBlobUrl = URL.createObjectURL(new Blob([msg.zipBuffer], { type: "application/zip" }));
        downloadZipBtn.disabled = false;
      } else {
        downloadZipBtn.disabled = true;
      }

      const elapsed = (performance.now() - runStartMs) / 1000;
      progressFillEl.style.width = "100%";
      progressLabelEl.textContent = `Completed ${msg.successCount} of ${msg.successCount + msg.errorCount} file(s)`;
      progressMetricsEl.textContent = `100% · ${formatDuration(elapsed)} total`;

      renderResultsSummary({ meanR2: msg.meanR2 });
      renderTabs();
      renderActiveResult();
      renderFileQueue();
      return;
    }

    if (msg.type === "batch_error") {
      isRunning = false;
      setEngineStatus("ready", "Ready");
      showGlobalError("Analysis stopped with an error", msg.message);
      renderFileQueue();
    }
  }

  async function startAnalysis() {
    if (!engineReady || isRunning || extractingArchivesCount > 0 || selectedFiles.length === 0) return;

    const tStart = Number(optTStartEl.value);
    const sustainedWindow = Number(optSustainedWindowEl.value);
    const vMin = parseInt(optVMinEl.value, 10);
    const vMax = parseInt(optVMaxEl.value, 10);
    const channel = optChannelEl.value.trim() || DEFAULTS.channel;
    const voltageChannel = optVoltageChannelEl.value.trim() || DEFAULTS.voltageChannel;
    const invertCurrents = Boolean(optInvertCurrentsEl.checked);
    const currentsOnly = Boolean(optCurrentsOnlyEl.checked);
    const conventionalCurrents = Boolean(optConventionalCurrentsEl.checked);

    if (!Number.isFinite(tStart)) {
      showGlobalError("Invalid fitting options", "Check that t₀ is a valid number.");
      return;
    }
    if (!Number.isFinite(sustainedWindow) || sustainedWindow <= 0) {
      showGlobalError("Invalid fitting options", "Check that Sustained Window is a positive number.");
      return;
    }
    if (!currentsOnly && (!Number.isFinite(vMin) || !Number.isFinite(vMax) || vMin > vMax)) {
      showGlobalError("Invalid fitting options", "Check that Min Voltage ≤ Max Voltage.");
      return;
    }

    clearGlobalError();
    revokeResultUrls();
    results = [];
    activeResultIndex = 0;
    downloadAllParamsBtn.disabled = true;
    downloadZipBtn.disabled = true;
    resultsSectionEl.classList.add("hidden");
    recordingDetailEl.innerHTML = "";
    recordingTabsEl.innerHTML = "";

    isRunning = true;
    runStartMs = performance.now();
    setEngineStatus("running", "Fitting traces…");
    progressPanelEl.classList.remove("hidden");
    progressFillEl.style.width = "0%";
    progressLabelEl.textContent = "Reading selected .abf files…";
    progressMetricsEl.textContent = "0%";
    renderFileQueue();

    try {
      const payloadFiles = [];
      const transfers = [];
      for (const file of selectedFiles) {
        const buffer = await file.arrayBuffer();
        payloadFiles.push({ name: getFilePath(file), buffer });
        transfers.push(buffer);
      }

      worker.postMessage(
        {
          type: "run",
          files: payloadFiles,
          options: {
            channel,
            voltageChannel,
            tStart,
            sustainedWindow,
            vMin: Number.isFinite(vMin) ? vMin : DEFAULTS.vMin,
            vMax: Number.isFinite(vMax) ? vMax : DEFAULTS.vMax,
            invertCurrents,
            currentsOnly,
            conventionalCurrents,
          },
        },
        transfers
      );
    } catch (err) {
      isRunning = false;
      setEngineStatus("ready", "Ready");
      showGlobalError("Failed to read local files", err.message || String(err));
      renderFileQueue();
    }
  }

  function cancelAnalysis() {
    if (!isRunning) return;
    isRunning = false;
    progressLabelEl.textContent = "Cancelled — restarting Python worker…";
    progressMetricsEl.textContent = "";
    spawnWorker();
    renderFileQueue();
  }

  function readAllDirectoryEntries(dirReader) {
    return new Promise((resolve, reject) => {
      const entries = [];
      function readBatch() {
        dirReader.readEntries(
          (batch) => {
            if (!batch || batch.length === 0) {
              resolve(entries);
              return;
            }
            entries.push(...batch);
            readBatch();
          },
          reject
        );
      }
      readBatch();
    });
  }

  async function collectFilesFromEntry(entry) {
    if (!entry) return [];
    if (entry.isFile) {
      return new Promise((resolve) => {
        entry.file(
          (file) => {
            const rel = (entry.fullPath || file.name || "").replace(/^\/+/, "");
            if (rel) {
              try {
                Object.defineProperty(file, "_relativePath", { value: rel, configurable: true });
              } catch {
                file._relativePath = rel;
              }
            }
            resolve([file]);
          },
          () => resolve([])
        );
      });
    }
    if (entry.isDirectory) {
      if (entry.name === "__MACOSX") return [];
      const children = await readAllDirectoryEntries(entry.createReader());
      const nested = await Promise.all(children.map((child) => collectFilesFromEntry(child)));
      return nested.flat();
    }
    return [];
  }

  async function collectFilesFromHandle(handle, prefix = "") {
    if (!handle) return [];
    if (handle.kind === "file") {
      const file = await handle.getFile();
      const rel = prefix ? `${prefix}/${file.name}` : file.name;
      try {
        Object.defineProperty(file, "_relativePath", { value: rel, configurable: true });
      } catch {
        file._relativePath = rel;
      }
      return [file];
    }
    if (handle.kind === "directory") {
      if (handle.name === "__MACOSX") return [];
      const nextPrefix = prefix ? `${prefix}/${handle.name}` : handle.name;
      const results = [];
      for await (const child of handle.values()) {
        results.push(...(await collectFilesFromHandle(child, nextPrefix)));
      }
      return results;
    }
    return [];
  }

  async function extractDroppedFiles(dataTransfer) {
    if (!dataTransfer) return { files: [], hasDirectory: false };

    // Must extract webkitGetAsEntry() / getAsFileSystemHandle() synchronously before any await,
    // because DataTransferItemList is cleared by the browser once the drop handler yields.
    const items = Array.from(dataTransfer.items || []).filter((item) => item.kind === "file");

    const entries = items
      .map((item) => (typeof item.webkitGetAsEntry === "function" ? item.webkitGetAsEntry() : null))
      .filter(Boolean);

    if (entries.length > 0) {
      const hasDirectory = entries.some((entry) => entry.isDirectory);
      const collected = (await Promise.all(entries.map((entry) => collectFilesFromEntry(entry)))).flat();
      return { files: collected, hasDirectory };
    }

    const handlePromises = items
      .map((item) => (typeof item.getAsFileSystemHandle === "function" ? item.getAsFileSystemHandle() : null))
      .filter(Boolean);

    if (handlePromises.length > 0) {
      const handles = (await Promise.all(handlePromises)).filter(Boolean);
      const hasDirectory = handles.some((h) => h.kind === "directory");
      const collected = (await Promise.all(handles.map((h) => collectFilesFromHandle(h)))).flat();
      return { files: collected, hasDirectory };
    }

    return { files: Array.from(dataTransfer.files || []), hasDirectory: false };
  }

  // Prevent browser from opening dropped files/folders if dropped slightly outside dropzone
  window.addEventListener("dragover", (e) => e.preventDefault());
  window.addEventListener("drop", (e) => e.preventDefault());

  function setUploadMenuOpen(open) {
    uploadMenuEl.classList.toggle("hidden", !open);
    uploadMenuBtn.setAttribute("aria-expanded", open ? "true" : "false");
  }

  function toggleUploadMenu() {
    const isOpen = !uploadMenuEl.classList.contains("hidden");
    setUploadMenuOpen(!isOpen);
  }

  // Event wiring
  uploadMenuBtn.addEventListener("click", (e) => {
    e.stopPropagation();
    toggleUploadMenu();
  });

  uploadMenuEl.addEventListener("click", (e) => {
    e.stopPropagation();
    if (e.target && e.target.closest(".upload-menu-item")) {
      setTimeout(() => setUploadMenuOpen(false), 120);
    }
  });

  uploadMenuEl.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      e.preventDefault();
      setUploadMenuOpen(false);
      uploadMenuBtn.focus();
      return;
    }
    if ((e.key === "Enter" || e.key === " ") && e.target && e.target.classList.contains("upload-menu-item")) {
      e.preventDefault();
      e.stopPropagation();
      const targetId = e.target.getAttribute("for");
      const input = targetId ? document.getElementById(targetId) : null;
      setUploadMenuOpen(false);
      if (input) input.click();
    }
  });

  document.addEventListener("click", (e) => {
    if (!uploadMenuWrapEl.contains(e.target)) {
      setUploadMenuOpen(false);
    }
  });

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !uploadMenuEl.classList.contains("hidden")) {
      setUploadMenuOpen(false);
    }
  });

  dropzoneEl.addEventListener("click", (e) => {
    if (e.target && e.target.closest("#upload-menu-wrap, button, label, input")) return;
    toggleUploadMenu();
  });

  dropzoneEl.addEventListener("keydown", (e) => {
    if (e.target && e.target.closest("#upload-menu-wrap, button, label, input")) return;
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      toggleUploadMenu();
    }
  });

  dropzoneEl.addEventListener("dragover", (e) => {
    e.preventDefault();
    setUploadMenuOpen(false);
    dropzoneEl.classList.add("is-dragover");
  });

  dropzoneEl.addEventListener("dragleave", (e) => {
    if (!dropzoneEl.contains(e.relatedTarget)) {
      dropzoneEl.classList.remove("is-dragover");
    }
  });

  dropzoneEl.addEventListener("drop", async (e) => {
    e.preventDefault();
    dropzoneEl.classList.remove("is-dragover");
    setUploadMenuOpen(false);
    try {
      const { files, hasDirectory } = await extractDroppedFiles(e.dataTransfer);
      await addFiles(files, { fromFolder: hasDirectory });
    } catch (err) {
      showGlobalError("Could not read dropped folder", err && err.message ? err.message : String(err));
    }
  });

  fileInputEl.addEventListener("change", () => {
    setUploadMenuOpen(false);
    const files = Array.from(fileInputEl.files || []);
    fileInputEl.value = "";
    void addFiles(files);
  });

  folderInputEl.addEventListener("change", () => {
    setUploadMenuOpen(false);
    const files = Array.from(folderInputEl.files || []);
    folderInputEl.value = "";
    void addFiles(files, { fromFolder: true });
  });

  clearFilesBtn.addEventListener("click", () => {
    if (isRunning) return;
    selectedFiles = [];
    renderFileQueue();
  });

  [optChannelEl, optVoltageChannelEl, optTStartEl, optSustainedWindowEl, optVMinEl, optVMaxEl].forEach((input) => {
    input.addEventListener("input", updateOptionsHint);
  });

  optCurrentsOnlyEl.addEventListener("change", () => {
    syncCurrentsOnlyState();
    updateOptionsHint();
  });

  optConventionalCurrentsEl.addEventListener("change", syncModelReference);

  resetOptionsBtn.addEventListener("click", () => {
    optChannelEl.value = DEFAULTS.channel;
    optVoltageChannelEl.value = DEFAULTS.voltageChannel;
    optCurrentsOnlyEl.checked = false;
    optTStartEl.value = DEFAULTS.tStart.toFixed(1);
    optSustainedWindowEl.value = DEFAULTS.sustainedWindow;
    optVMinEl.value = DEFAULTS.vMin;
    optVMaxEl.value = DEFAULTS.vMax;
    syncCurrentsOnlyState();
    updateOptionsHint();
  });

  runBtn.addEventListener("click", startAnalysis);
  cancelBtn.addEventListener("click", cancelAnalysis);

  downloadAllParamsBtn.addEventListener("click", () => {
    if (!batchCombinedParamsUrl) return;
    triggerDownload(batchCombinedParamsUrl, "all_parameters.csv");
  });

  downloadZipBtn.addEventListener("click", () => {
    if (!batchZipBlobUrl) return;
    const stamp = new Date().toISOString().slice(0, 10);
    triggerDownload(batchZipBlobUrl, `kdecay_results_${stamp}.zip`);
  });

  lightboxCloseBtn.addEventListener("click", closeLightbox);
  lightboxEl.addEventListener("click", (e) => {
    if (e.target === lightboxEl) closeLightbox();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !lightboxEl.classList.contains("hidden")) {
      closeLightbox();
    }
  });

  function renderMathEquations() {
    if (typeof window.katex === "undefined" || typeof window.katex.render !== "function") return;
    document.querySelectorAll(".equation-box[data-latex]").forEach((el) => {
      const tex = el.getAttribute("data-latex");
      if (!tex) return;
      try {
        window.katex.render(tex, el, { displayMode: true, throwOnError: false });
      } catch {
        // Keep plain-text fallback if KaTeX fails
      }
    });
  }

  // Boot
  renderMathEquations();
  syncCurrentsOnlyState();
  syncModelReference();
  updateOptionsHint();
  spawnWorker();
  loadArchiveLibrary().catch(() => {});
})();
