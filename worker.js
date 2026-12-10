/* global importScripts, loadPyodide */

const PYODIDE_INDEX_URL = "https://cdn.jsdelivr.net/pyodide/v0.27.8/full/";

let pyodide = null;
let pyRunner = null;

function postStatus(state, message) {
  self.postMessage({ type: "status", state, message });
}

async function initEngine() {
  try {
    postStatus("loading", "Loading Python WebAssembly runtime…");
    importScripts(`${PYODIDE_INDEX_URL}pyodide.js`);

    pyodide = await loadPyodide({ indexURL: PYODIDE_INDEX_URL });

    postStatus("loading", "Loading NumPy, SciPy, Matplotlib & Pandas…");
    await pyodide.loadPackage(["numpy", "scipy", "matplotlib", "pandas", "micropip"]);

    postStatus("loading", "Installing pyABF…");
    const micropip = pyodide.pyimport("micropip");
    await micropip.install("pyabf");
    micropip.destroy();

    postStatus("loading", "Loading Kdecay.py…");
    importScripts("./kdecay_source.js");
    if (typeof self.KDECAY_SOURCE !== "string" || !self.KDECAY_SOURCE) {
      throw new Error("Could not load bundled Kdecay.py source");
    }
    pyodide.FS.writeFile("/home/pyodide/Kdecay.py", self.KDECAY_SOURCE);

    await pyodide.runPythonAsync(`
import gc
import io
import json
import shutil
import sys
import traceback
import zipfile
from pathlib import Path
import numpy as np

if "/home/pyodide" not in sys.path:
    sys.path.insert(0, "/home/pyodide")

import Kdecay

IN_DIR = Path("/tmp/kdecay_in")
OUT_DIR = Path("/tmp/kdecay_out")

def reset_workspace():
    for d in (IN_DIR, OUT_DIR):
        if d.exists():
            shutil.rmtree(d)
        d.mkdir(parents=True, exist_ok=True)
    gc.collect()

def process_single_file(safe_filename, display_name, channel, voltage_channel, t_start, v_min, v_max, progress_cb):
    in_path = IN_DIR / safe_filename
    try:
        def _on_trace(done_count, total_count, voltage_mv):
            progress_cb(int(done_count), int(total_count), int(voltage_mv))

        res = Kdecay.analyze_recording(
            in_path,
            channel_name=str(channel),
            voltage_channel=str(voltage_channel),
            t_start_ms=float(t_start),
            v_min=int(v_min),
            v_max=int(v_max),
            on_trace_done=_on_trace,
        )

        # Ensure output filename stem matches safe_filename stem
        res.stem = in_path.stem
        res.name = str(display_name)

        params_csv, traces_csv, plot_png = Kdecay.save_recording_outputs(res, OUT_DIR)

        df = res.parameters_dataframe()
        columns = list(df.columns)
        rows = []
        for _, row in df.iterrows():
            rows.append([int(row[c]) if c == "voltage" else float(row[c]) for c in columns])

        mean_r2 = float(np.mean([tr.r_squared for tr in res.traces])) if res.traces else 0.0
        meta = {
            "displayName": str(display_name),
            "stem": res.stem,
            "channelName": res.channel_name,
            "units": res.units,
            "tStartMs": float(res.t_start_ms),
            "tEndMs": float(res.t_end_ms),
            "sweepCount": len(res.traces),
            "vLo": int(res.traces[0].voltage_mv),
            "vHi": int(res.traces[-1].voltage_mv),
            "meanR2": mean_r2,
            "columns": columns,
            "rows": rows,
            "paramsFilename": params_csv.name,
            "tracesFilename": traces_csv.name,
            "plotFilename": plot_png.name,
        }

        return (
            json.dumps(meta),
            params_csv.read_bytes(),
            traces_csv.read_bytes(),
            plot_png.read_bytes(),
        )
    finally:
        if in_path.exists():
            in_path.unlink()
        gc.collect()

def build_results_zip():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for f in sorted(OUT_DIR.iterdir()):
            if f.is_file():
                zf.write(f, arcname=f"results/{f.name}")
    data = buf.getvalue()
    reset_workspace()
    return data

def generate_demo_abf():
    import pyabf.abfWriter
    sample_rate = 10000
    n_pts = 3500
    t_ms = np.arange(n_pts) / (sample_rate / 1000.0)
    rng = np.random.default_rng(42)
    sweeps = []
    for s in range(19):
        v = -80 + 10 * s
        y = np.zeros(n_pts, dtype=float)
        on_mask = (t_ms >= 12.0) & (t_ms <= 300.0)
        t_rel = t_ms[on_mask] - 12.0
        if v >= -20:
            scale = max((v + 30) / 130.0, 0.08) * 1200.0
            y[on_mask] = Kdecay.eval_model(
                t_rel,
                K=0.45 * scale,
                Tr=0.6 + 0.01 * max(0, 60 - v),
                Td=8.0,
                A=0.25 * scale,
                Te=120.0,
                B=0.15 * scale,
                ts=90.0,
                w=18.0,
                yinf=0.15 * scale,
            )
        y[t_ms > 300.0] = -40.0 * np.exp(-(t_ms[t_ms > 300.0] - 300.0) / 2.0)
        y += rng.normal(0.0, 3.0, size=n_pts)
        sweeps.append(y)
    demo_path = Path("/tmp/demo_recording.abf")
    pyabf.abfWriter.writeABF1(np.vstack(sweeps), str(demo_path), sampleRateHz=sample_rate, units="pA")
    raw = bytearray(demo_path.read_bytes())
    raw[442:452] = b"IN 0C     "
    demo_path.unlink(missing_ok=True)
    return bytes(raw)
`);

    pyRunner = {
      resetWorkspace: pyodide.globals.get("reset_workspace"),
      processSingleFile: pyodide.globals.get("process_single_file"),
      buildResultsZip: pyodide.globals.get("build_results_zip"),
      generateDemoAbf: pyodide.globals.get("generate_demo_abf"),
    };

    postStatus("ready", "Python ready · Runs locally in browser");
  } catch (err) {
    postStatus("error", "Failed to load Python runtime");
    self.postMessage({
      type: "init_error",
      message: err && err.message ? err.message : String(err),
    });
  }
}

function makeSafeFilename(rawName, usedStems) {
  const base = rawName.split(/[\\/]/).pop() || "recording.abf";
  const extMatch = base.match(/(\.[^.]+)$/);
  const ext = extMatch ? extMatch[1] : ".abf";
  const rawStem = extMatch ? base.slice(0, -ext.length) : base;
  const cleanStem = rawStem.replace(/[^a-zA-Z0-9._-]+/g, "_") || "recording";

  let stem = cleanStem;
  let n = 2;
  while (usedStems.has(stem.toLowerCase())) {
    stem = `${cleanStem}_${n}`;
    n += 1;
  }
  usedStems.add(stem.toLowerCase());
  return `${stem}${ext}`;
}

async function runBatch(files, options) {
  if (!pyodide || !pyRunner) {
    self.postMessage({
      type: "batch_error",
      message: "Python runtime is not ready yet.",
    });
    return;
  }

  const totalFiles = files.length;
  const usedStems = new Set();
  let successCount = 0;
  let errorCount = 0;
  let r2Sum = 0;

  try {
    pyRunner.resetWorkspace();

    for (let i = 0; i < totalFiles; i += 1) {
      const file = files[i];
      const safeName = makeSafeFilename(file.name, usedStems);

      self.postMessage({
        type: "progress",
        fileIndex: i,
        totalFiles,
        completedUnits: i,
        detail: `${file.name} (loading ABF…)`,
      });

      const uint8 = new Uint8Array(file.buffer);
      pyodide.FS.writeFile(`/tmp/kdecay_in/${safeName}`, uint8);

      const progressCb = (doneCount, totalCount, voltageMv) => {
        const vStr = voltageMv > 0 ? `+${voltageMv} mV` : `${voltageMv} mV`;
        const frac = 0.94 * (doneCount / Math.max(totalCount, 1));
        self.postMessage({
          type: "progress",
          fileIndex: i,
          totalFiles,
          completedUnits: i + frac,
          detail: `${file.name} · ${vStr} (${doneCount}/${totalCount} sweeps)`,
        });
      };

      let pyResult = null;
      try {
        pyResult = pyRunner.processSingleFile(
          safeName,
          file.name,
          options.channel,
          options.voltageChannel,
          options.tStart,
          options.vMin,
          options.vMax,
          progressCb
        );

        const metaJson = pyResult.get(0);
        const pyParamsBytes = pyResult.get(1);
        const pyTracesBytes = pyResult.get(2);
        const pyPlotBytes = pyResult.get(3);

        const paramsBytes = pyParamsBytes.toJs({ create_proxies: false });
        const tracesBytes = pyTracesBytes.toJs({ create_proxies: false });
        const plotBytes = pyPlotBytes.toJs({ create_proxies: false });

        pyParamsBytes.destroy();
        pyTracesBytes.destroy();
        pyPlotBytes.destroy();
        pyResult.destroy();
        pyResult = null;

        const meta = JSON.parse(metaJson);
        successCount += 1;
        r2Sum += meta.meanR2;

        self.postMessage({
          type: "progress",
          fileIndex: i,
          totalFiles,
          completedUnits: i + 1,
          detail: `${file.name} · Done (R² = ${meta.meanR2.toFixed(4)})`,
        });

        self.postMessage(
          {
            type: "file_done",
            fileIndex: i,
            meta,
            paramsBuffer: paramsBytes.buffer,
            tracesBuffer: tracesBytes.buffer,
            plotBuffer: plotBytes.buffer,
          },
          [paramsBytes.buffer, tracesBytes.buffer, plotBytes.buffer]
        );
      } catch (err) {
        if (pyResult) {
          pyResult.destroy();
        }
        errorCount += 1;
        const msg = formatPythonError(err);
        self.postMessage({
          type: "file_error",
          fileIndex: i,
          displayName: file.name,
          message: msg,
        });
        self.postMessage({
          type: "progress",
          fileIndex: i,
          totalFiles,
          completedUnits: i + 1,
          detail: `${file.name} · Error`,
        });
      }
    }

    let zipBuffer = null;
    if (successCount > 0) {
      const pyZipBytes = pyRunner.buildResultsZip();
      const zipUint8 = pyZipBytes.toJs({ create_proxies: false });
      pyZipBytes.destroy();
      zipBuffer = zipUint8.buffer;
    } else {
      pyRunner.resetWorkspace();
    }

    const transfer = zipBuffer ? [zipBuffer] : [];
    self.postMessage(
      {
        type: "batch_done",
        successCount,
        errorCount,
        meanR2: successCount > 0 ? r2Sum / successCount : null,
        zipBuffer,
      },
      transfer
    );
  } catch (err) {
    self.postMessage({
      type: "batch_error",
      message: formatPythonError(err),
    });
  }
}

function formatPythonError(err) {
  const raw = err && err.message ? String(err.message) : String(err);
  const lines = raw.trim().split("\n");
  for (let i = lines.length - 1; i >= 0; i -= 1) {
    const line = lines[i].trim();
    if (line) {
      return line;
    }
  }
  return raw || "Unknown error while processing ABF file.";
}

self.onmessage = (event) => {
  const data = event.data || {};
  if (data.type === "run") {
    runBatch(data.files, data.options);
  } else if (data.type === "make_demo") {
    if (!pyRunner) return;
    try {
      const pyBytes = pyRunner.generateDemoAbf();
      const uint8 = pyBytes.toJs({ create_proxies: false });
      pyBytes.destroy();
      self.postMessage({ type: "demo_ready", name: "synthetic_demo_cell.abf", buffer: uint8.buffer }, [uint8.buffer]);
    } catch (err) {
      self.postMessage({ type: "batch_error", message: formatPythonError(err) });
    }
  }
};

initEngine();
