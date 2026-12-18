# Voltage-Clamp Current Decay Fitter (`Kdecay.py`)

`Kdecay.py` batch-fits voltage-clamp current recordings from Clampfit `.abf` files (`-20 mV` to `+100 mV` sweeps from channel `IN 0C`) to a 9-parameter activation/inactivation/plateau model and exports fitted parameters, time-aligned trace/fit tables, and overlay plots.

## Web App (No Python Installation Required)

Run `Kdecay` directly in your browser at **[https://tk8048.github.io/Kdecay/](https://tk8048.github.io/Kdecay/)**.

- **100% client-side:** Powered by [Pyodide](https://pyodide.org) (WebAssembly Python) running [`Kdecay.py`](Kdecay.py) locally in a browser Web Worker — your `.abf` files never leave your computer.
- **Drag-and-drop batch processing:** Upload individual `.abf` files or a whole folder, adjust channel / `t_start` / voltage range if needed, inspect the 5×3 plots and parameter tables in-page, copy tables straight into Excel/Prism, or download everything as a `.zip` archive.

*(Note: The web app loads `Kdecay.py` via `kdecay_source.js` so strict corporate proxies don't block `.py` downloads. If you edit `Kdecay.py`, regenerate it with `python3 -c 'import json, pathlib; pathlib.Path("kdecay_source.js").write_text("self.KDECAY_SOURCE = " + json.dumps(pathlib.Path("Kdecay.py").read_text()) + ";\n")'`.)*

---

## 1. Usage & Syntax

### Requirements & Installation
Requires **Python 3.9+** and the following packages:

```bash
python3 -m pip install numpy scipy matplotlib pandas pyabf
```

*(On Windows, use `python -m pip install ...` or `py -3 -m pip install ...`. On macOS with Homebrew Python, append `--break-system-packages` if prompted.)*

### Quick Start
Pass a folder containing `.abf` files (or one or more individual `.abf` file paths):

```bash
# Analyze every .abf file in a folder (outputs saved to <folder>/results/)
python3 Kdecay.py path/to/abf_folder

# Include subfolders recursively
python3 Kdecay.py path/to/abf_folder -r

# Analyze specific files and write to a custom output folder
python3 Kdecay.py cell1.abf cell2.abf --outdir custom_results
```

### Command-Line Options

| Argument / Flag | Default | Description |
| :--- | :--- | :--- |
| `files` | *(required)* | One or more `.abf` files or folders containing `.abf` files |
| `-r`, `--recursive` | `False` | When passing a folder, also search subfolders for `.abf` files |
| `--channel` | `"IN 0C"` | ABF ADC current channel name (matched case/whitespace-insensitively) |
| `--voltage-channel` | `"IN 1"` | ABF ADC voltage channel used to identify voltage steps |
| `--outdir` | `<data_folder>/results` | Output directory (automatically created if needed) |
| `--t-start` | `12.0` | Stimulus onset time in raw recording (ms), mapped to `t = 0 ms` |
| `--v-min` | `-20` | Minimum voltage step to fit (mV) |
| `--v-max` | `100` | Maximum voltage step to fit (mV) |
| `--invert-currents` | `False` | Multiply current traces by `-1` before fitting |
| `--currents-only` | `False` | Fit all sweeps without a voltage channel, labeled as `Sweep 1`, `Sweep 2`, etc. |
| `--conventional-currents` | `False` | Fit adaptive multi-exponential decay model $A(1 - e^{-t/\tau_r})\sum B_i e^{-t/\tau_{d,i}} + y_\infty$ and report `B1..Bn`, `Td1..Tdn`, and `Td_weighted` |

### Outputs
For each `.abf` file processed (e.g., `recording.abf`), three files are written inside `<data_folder>/results/`:

1. **`<recording>_parameters.csv`**
   - One row per voltage step (`-20 mV` to `+100 mV`).
   - Columns: `voltage, K, Tr, Td, A, Te, B, ts, w, yinf, k/tot, A/tot, B/tot, yinf/tot, R2`, where `tot = K + A + B + yinf` and `R2` is the per-trace coefficient of determination ($R^2$).
2. **`<recording>_traces_and_fits.csv`**
   - Three columns per voltage trace in ascending voltage order (`-20 mV`, `-10 mV`, ..., `+100 mV`):
     `Time (ms) [V]`, `Actual Data [V]`, `Fitted Curve [V]`.
   - `Time (ms)` starts at `0.0 ms` (corresponding to `12.0 ms` in the raw ABF recording) and runs through the end of the fitted pulse window.
3. **`<recording>_fits.png`**
   - Single **5×3** summary image for the recording:
     - Top-left panel: all fitted `-20 mV` to `+100 mV` actual traces in **grey** with their fitted curves on top in **red**.
     - Remaining 14 panels: each fitted parameter and summary metric (`K`, `Tr`, `Td`, `A`, `Te`, `B`, `ts`, `w`, `yinf`, `k/tot`, `A/tot`, `B/tot`, `yinf/tot`, `R2`) plotted on the y-axis against voltage (mV) on the x-axis.

In addition, one combined summary CSV is written for the entire run inside `<data_folder>/results/`:

4. **`all_parameters.csv`**
   - Same columns as `<recording>_parameters.csv` with an extra leading `file name` column.
   - Grouped by ascending voltage with no blank rows: every recording's `-20 mV` row first, immediately followed by every recording's `-10 mV` row, and so on through `+100 mV`.

---

## 2. Methodology

### Sweep Extraction & Voltage Identification
- Reads all sweeps on the current channel (`IN 0C`, converted to milliseconds via `sweepX * 1000`) using `pyabf`.
- Reads the median pulse voltage per sweep on `IN 1` (rounded to the nearest `10 mV`). Because inside-out patch recordings store inverted pipette voltage (`+80 mV` on Sweep 1 down to `-100 mV` on Sweep 19), the voltage vector is automatically negated whenever Sweep 1 > final sweep so that transmembrane voltage increases monotonically (`-80 mV` to `+100 mV`).
- Selects all sweeps from `-20 mV` through `+100 mV` (13 traces in a standard 10 mV step protocol).

### Fitting Window & Time Alignment
- **Start of fit (`t = 0.0 ms`):** Begins at `t_raw = 12.0 ms` (configurable via `--t-start`) and shifts time to $t = t_{\text{raw}} - 12.0\text{ ms}$, capturing the full rising activation phase and referencing all kinetic time constants (`Tr`, `Td`, `Te`, `ts`) to stimulus onset.
- **End of fit:** Automatically locates the step-off capacitive transient `t_off` from the peak mean $|\Delta I|$ jump in the final 25% of the recording and stops at `t_off - 1.0 ms` to exclude the off-transient.

### Parametric Model
Each voltage trace is fitted to a 9-parameter Hodgkin–Huxley-style shared activation-gate model:

$$y(t) = \bigl(1 - e^{-t/\tau_r}\bigr)\left[\, y_\infty + K e^{-t/\tau_d} + A_2 e^{-t/\tau_2} + \frac{B}{1 + \exp\left(\frac{t - t_s}{w}\right)} \,\right]$$

Multiplying all four conductance components by the shared activation gate $(1 - e^{-t/\tau_r})$ ensures $y(0) = 0$ at stimulus onset, allowing accurate extraction of $\tau_r$ from the rising edge without the slower components ($A_2$, $B$, $y_\infty$) fighting the pre-peak data.

| Parameter | CSV Column | Physical Role |
| :--- | :--- | :--- |
| $K$ | `K` | Amplitude of the fast exponential inactivation component |
| $\tau_r$ | `Tr` | Shared activation rise time constant (ms) |
| $\tau_d$ | `Td` | Fast exponential inactivation time constant (ms), constrained $\tau_r < \tau_d < \tau_2$ |
| $A_2$ | `A` | Amplitude of the slower exponential inactivation component |
| $\tau_2$ | `Te` | Slow exponential inactivation time constant (ms), constrained $\tau_2 > \tau_d$ |
| $B$ | `B` | Amplitude of the logistic shoulder / delayed-drop component |
| $t_s$ | `ts` | Midpoint time of the logistic transition (ms, relative to `t = 0` at `12 ms`) |
| $w$ | `w` | Width / slope scale of the logistic transition (ms) |
| $y_\infty$ | `yinf` | Steady-state persistent current offset |

The relative amplitude fractions `k/tot`, `A/tot`, `B/tot`, and `yinf/tot` normalize each component by `tot = K + A + B + yinf` so component weights are directly comparable across voltages and cells.

### Numerical Optimization & Constraints
- **Kinetic Ordering Reparameterization:** Internally optimizes $\Delta_{\tau 1} = \tau_d - \tau_r \ge 0.2\text{ ms}$ and $\Delta_{\tau 2} = \tau_2 - \tau_d \ge 1.0\text{ ms}$ (recovering $\tau_d = \tau_r + \Delta_{\tau 1}$ and $\tau_2 = \tau_d + \Delta_{\tau 2}$). This enforces strict $\tau_r < \tau_d < \tau_2$ ordering so the fast (`K`/`Td`) and slow (`A`/`Te`) exponential components keep consistent identities across sweeps.
- **Physical Bounds:** Amplitudes are constrained non-negative ($K, A_2, B, y_\infty \ge 0$) so fractions sum cleanly to 1; $\tau_r \in [0.05, 20]\text{ ms}$, $\Delta_{\tau 1} \in [0.2, t_{\max}]\text{ ms}$, $\Delta_{\tau 2} \in [1.0, t_{\max}]\text{ ms}$ (preventing an ultra-slow exponential from becoming collinear with $y_\infty$), $t_s \in [1.0, 0.95\, t_{\max}]\text{ ms}$, and $w \in [0.5, t_{\max}]\text{ ms}$.
- **Multi-Start Variable Projection (VarPro) + Analytical Jacobian:**
  1. Screens a 12-point grid of candidate nonlinear kinetic tuples $(\tau_r, \tau_d, \tau_2, t_s, w)$, solving exact 4-variable Non-Negative Least Squares (`scipy.optimize.nnls`) at each candidate for the optimal linear amplitudes $(K, A_2, B, y_\infty)$.
  2. Fits traces from highest voltage (`+100 mV`, highest SNR) down to `-20 mV`, passing each converged fit as an additional warm-start candidate alongside the top 4 VarPro grid starts.
  3. Refines each start with bounded Trust-Region Reflective nonlinear least squares (`scipy.optimize.least_squares`, `method="trf"`, `x_scale="jac"`) using the exact analytical 9-column Jacobian, keeping the global lowest-SSE solution.
