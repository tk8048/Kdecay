# Kdecay

Batch-fit Clampex `.abf` current traces and export fitted parameters, trace/fit tables, and summary plots — directly in your browser at **[https://tk8048.github.io/Kdecay/](https://tk8048.github.io/Kdecay/)**.

---

## Quick Start

1. Open **[https://tk8048.github.io/Kdecay/](https://tk8048.github.io/Kdecay/)** and wait for the top-right status indicator to show **Ready**. *(Runs via WebAssembly Python; your `.abf` files stay on your computer.)*
2. Drag and drop `.abf` files or folders onto the dropzone, or click **Upload Files or Folder**.
3. Adjust any options below if needed, then click **Run Kdecay Fitting**.
4. Preview plots (click to zoom) and parameter tables in-page, copy tables straight into Excel/Prism, or download **All Parameters CSV**, **Download All Results (.zip)**, or individual per-recording files.

---

## Options

### Fitting Parameters *(expandable panel)*

| Option | Default | Description |
| :--- | :--- | :--- |
| **Current Channel** | `IN 0C` | ADC current channel name (matched case- and whitespace-insensitively) |
| **Voltage Channel** | `IN 1` | ADC voltage channel used to identify step voltages; automatically negates inverted inside-out patch potentials so sweeps run low → high |
| **Currents Only** | Off | Disables voltage fields, fits every sweep labeled `Sweep 1`, `Sweep 2`, …, and falls back to channel `0` on single-channel files |
| **Stimulus Onset t₀** | `12.0 ms` | Raw onset time mapped to `t = 0 ms`; fitting ends `1.0 ms` before the auto-detected step-off capacitive transient |
| **Sustained Window** | `20 ms` | Duration at the end of the fitting window averaged for `Sustained` current (increasing it extends further backwards into the recording) |
| **Min / Max Voltage** | `-20` to `+100 mV` | Voltage step range to fit (disabled when **Currents Only** is checked) |

### Run Bar Toggles

| Toggle | Default | Description |
| :--- | :--- | :--- |
| **I am fitting conventional currents** | Off | Uses the adaptive multi-exponential decay model instead of the default 9-parameter sigmoidal-shoulder model |
| **Invert Currents** | Off | Multiplies current traces by `-1` before fitting |

---

## Outputs

Every run exports the following files (bundled inside `results/` in the `.zip` archive):

- **`all_parameters.csv`** — Combined parameters for the entire run with a leading `file name` column, grouped sequentially by ascending voltage (or `Sweep 1`, `Sweep 2`, …) with no blank separator rows.
- **`<name>_parameters.csv`** — Per-recording fitted parameters, per-trace $R^2$, and raw trace `Peak` (5-point mean centered on the peak sample), `Sustained` (mean over the configured sustained window at the end of the fitting window, default `20 ms`), and `Peak/Sustained`.
- **`<name>_traces_and_fits.csv`** — Time-aligned `Time (ms)`, `Actual Data`, and `Fitted Curve` triplets for each fitted sweep.
- **`<name>_fits.png`** — Multi-panel summary figure showing actual (grey) and fitted (red) trace overlays alongside each fitted parameter and `Peak/Sustained` vs. voltage (or sweep).

---

## Fitting Models

Both models use Variable Projection (NNLS) for initialization followed by bounded Trust-Region Reflective nonlinear least squares (`scipy.optimize.least_squares`, `method="trf"`, `x_scale="jac"`) with an exact analytical Jacobian, warm-started across sweeps.

### Default Model (Shared Activation Gate + Sigmoidal Shoulder)

$$y(t) = \bigl(1 - e^{-t/\tau_r}\bigr)\left[\, y_\infty + K e^{-t/\tau_d} + A e^{-t/\tau_e} + \frac{B}{1 + \exp\left(\frac{t - t_s}{w}\right)} \,\right]$$

- **Parameters reported:** `K` (fast inactivation amplitude), `Tr` (activation rise $\tau_r$), `Td` (fast decay $\tau_d$), `A` (slow inactivation amplitude), `Te` (slow decay $\tau_e$), `B`, `ts`, `w` (sigmoidal shoulder amplitude, midpoint, width), `yinf` (steady-state current), normalized amplitude fractions (`k/tot`, `A/tot`, `B/tot`, `yinf/tot`), and `R2`.
- **Constraints:** Non-negative amplitudes ($K, A, B, y_\infty \ge 0$) and strict kinetic ordering $\tau_r < \tau_d < \tau_e$.

### Conventional Currents Model *(when "I am fitting conventional currents" is checked)*

$$y(t) = \bigl(1 - e^{-t/\tau_r}\bigr)\left(\sum_{i=1}^{n} A_i e^{-t/\tau_{d,i}}\right) + y_\infty$$

- **Adaptive order selection:** Starts at $n = 1$ decay exponential per trace and increments $n$ only while an extra component provides a meaningful improvement (BIC gain, substantive SSE reduction, $\ge 2\%$ relative amplitude, and distinct timescales $\tau_{d,i+1}/\tau_{d,i} \ge 1.5$).
- **Parameters reported:** `Tr`, fitted decay amplitudes `A1..An` (in current units, ordered largest to smallest: $A_1 \ge A_2 \ge \dots \ge A_n$) and their paired decay time constants `Td1..Tdn` (ms), the amplitude-weighted average `Td_weighted` $= \frac{\sum A_i \tau_{d,i}}{\sum A_i}$, `yinf`, normalized amplitude fractions `A1/tot..An/tot` (where $\text{tot} = \sum A_i$), and `R2`. Traces using fewer exponentials than the recording/batch maximum leave higher `Ak`/`Tdk`/`Ak/tot` cells blank.

---

## Command-Line Usage (Optional)

Requires **Python 3.9+** and:

```bash
python3 -m pip install numpy scipy matplotlib pandas pyabf
```

Run directly on files or folders (outputs default to `<folder>/results/`):

```bash
python3 Kdecay.py path/to/abf_folder [-r] [--outdir results]
```

**Flags:** `--channel` (`IN 0C`), `--voltage-channel` (`IN 1`), `--t-start` (`12.0`), `--sustained-window` (`20.0`), `--v-min` (`-20`), `--v-max` (`100`), `--invert-currents`, `--currents-only`, `--conventional-currents`, `-r`/`--recursive`, `--outdir`.

### Note for developers editing `Kdecay.py`

The web app loads `Kdecay.py` via `kdecay_source.js`. After modifying `Kdecay.py`, regenerate `kdecay_source.js`:

```bash
python3 -c 'import json, pathlib; pathlib.Path("kdecay_source.js").write_text("self.KDECAY_SOURCE = " + json.dumps(pathlib.Path("Kdecay.py").read_text()) + ";\n")'
```
