"""Parametric multi-component fitting of voltage-clamp current traces from Clampex ABF files.

Loads Clampex ``.abf`` recordings (channel ``IN 0C`` for current, ``IN 1`` for voltage),
selects the voltage steps from -20 mV to +100 mV, aligns t = 0 ms to the 12.0 ms
stimulus onset, and fits each trace using bounded multi-start nonlinear least squares
with an exact analytical Jacobian to the shared activation-gate model:

    y(t) = (1 - exp(-t/Tr)) * [yinf + K * exp(-t/Td)
           + A * exp(-t/Te) + B / (1 + exp((t - ts) / w))]

with kinetic ordering Tr < Td < Te.

For each recording, writes three outputs into ``<data_folder>/results/``:
  1. ``<stem>_parameters.csv``      — fitted parameters and amplitude fractions per voltage
  2. ``<stem>_traces_and_fits.csv`` — Time (ms), Actual Data, Fitted Curve triplets (-20 to +100 mV)
  3. ``<stem>_fits.png``            — 5x3 grid: traces/fits overlay (grey/red) + 14 parameter-vs-voltage plots
"""

from __future__ import annotations

import argparse
import math
import re
import shutil
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.ticker import MaxNLocator
import numpy as np
import pandas as pd
import pyabf
from scipy.optimize import least_squares, nnls


def compute_peak_sustained(
    t_ms: np.ndarray,
    y_actual: np.ndarray,
    sustained_window_ms: float = 20.0,
) -> tuple[float, float, float]:
    """Compute Peak, Sustained, and Peak/Sustained from raw (post-inversion) trace data.

    - Peak: mean of the 5 samples centered on the peak sample (2 before, peak, 2 after),
      clamped to trace bounds near the edges.
    - Sustained: mean of all samples in the final ``sustained_window_ms`` (default 20 ms)
      of the fitting window (ending ``end_margin_ms`` before step-off).
    - Peak/Sustained: ``Peak / Sustained``, or ``NaN`` when ``Sustained`` is zero/non-finite.
    """
    n = len(y_actual)
    if n == 0 or len(t_ms) == 0:
        return float("nan"), float("nan"), float("nan")

    i_peak = int(np.argmax(y_actual))
    lo = max(0, i_peak - 2)
    hi = min(n, i_peak + 3)
    peak = float(np.mean(y_actual[lo:hi]))

    t_cutoff = float(t_ms[-1]) - sustained_window_ms
    sustained_mask = t_ms >= (t_cutoff - 1e-9)
    sustained = float(np.mean(y_actual[sustained_mask])) if np.any(sustained_mask) else float("nan")

    if np.isfinite(sustained) and sustained != 0.0:
        ratio = peak / sustained
    else:
        ratio = float("nan")
    return peak, sustained, ratio


@dataclass
class TraceFitResult:
    voltage_mv: int
    sweep_index: int
    K: float
    Tr: float
    Td: float
    A: float
    Te: float
    B: float
    ts: float
    w: float
    yinf: float
    r_squared: float
    t_ms: np.ndarray
    y_actual: np.ndarray
    y_fit: np.ndarray

    @property
    def tot(self) -> float:
        return self.K + self.A + self.B + self.yinf

    def parameter_row(
        self, currents_only: bool = False, sustained_window_ms: float = 20.0
    ) -> dict[str, float | int | str]:
        tot = self.tot
        if tot > 0.0:
            k_frac = self.K / tot
            a_frac = self.A / tot
            b_frac = self.B / tot
            y_frac = self.yinf / tot
        else:
            k_frac = a_frac = b_frac = y_frac = 0.0
        peak, sustained, peak_sustained = compute_peak_sustained(
            self.t_ms, self.y_actual, sustained_window_ms=sustained_window_ms
        )
        first_col = ("sweep", f"Sweep {self.sweep_index + 1}") if currents_only else ("voltage", self.voltage_mv)
        return {
            first_col[0]: first_col[1],
            "K": self.K,
            "Tr": self.Tr,
            "Td": self.Td,
            "A": self.A,
            "Te": self.Te,
            "B": self.B,
            "ts": self.ts,
            "w": self.w,
            "yinf": self.yinf,
            "k/tot": k_frac,
            "A/tot": a_frac,
            "B/tot": b_frac,
            "yinf/tot": y_frac,
            "R2": self.r_squared,
            "Peak": peak,
            "Sustained": sustained,
            "Peak/Sustained": peak_sustained,
        }


@dataclass
class ConventionalTraceFitResult:
    voltage_mv: int
    sweep_index: int
    Tr: float
    A: list[float]
    Td: list[float]
    Td_weighted: float
    yinf: float
    r_squared: float
    t_ms: np.ndarray
    y_actual: np.ndarray
    y_fit: np.ndarray

    @property
    def tot(self) -> float:
        return float(sum(self.A))

    def parameter_row(
        self,
        max_exp: int,
        currents_only: bool = False,
        sustained_window_ms: float = 20.0,
    ) -> dict[str, float | int | str]:
        first_col = ("sweep", f"Sweep {self.sweep_index + 1}") if currents_only else ("voltage", self.voltage_mv)
        tot = self.tot
        peak, sustained, peak_sustained = compute_peak_sustained(
            self.t_ms, self.y_actual, sustained_window_ms=sustained_window_ms
        )
        row: dict[str, float | int | str] = {
            first_col[0]: first_col[1],
            "Tr": self.Tr,
        }
        for i in range(max_exp):
            row[f"A{i + 1}"] = self.A[i] if i < len(self.A) else np.nan
        for i in range(max_exp):
            row[f"Td{i + 1}"] = self.Td[i] if i < len(self.Td) else np.nan
        row["Td_weighted"] = self.Td_weighted
        row["yinf"] = self.yinf
        for i in range(max_exp):
            if i < len(self.A):
                row[f"A{i + 1}/tot"] = (self.A[i] / tot) if tot > 0.0 else 0.0
            else:
                row[f"A{i + 1}/tot"] = np.nan
        row["R2"] = self.r_squared
        row["Peak"] = peak
        row["Sustained"] = sustained
        row["Peak/Sustained"] = peak_sustained
        return row


PARAMETER_COLUMNS = [
    "voltage",
    "K",
    "Tr",
    "Td",
    "A",
    "Te",
    "B",
    "ts",
    "w",
    "yinf",
    "k/tot",
    "A/tot",
    "B/tot",
    "yinf/tot",
    "R2",
    "Peak",
    "Sustained",
    "Peak/Sustained",
]

SWEEP_PARAMETER_COLUMNS = ["sweep", *PARAMETER_COLUMNS[1:]]


def conventional_parameter_columns(max_exp: int, currents_only: bool = False) -> list[str]:
    """Column ordering for conventional multi-exponential decay parameter tables."""
    first = "sweep" if currents_only else "voltage"
    a_cols = [f"A{i}" for i in range(1, max_exp + 1)]
    td_cols = [f"Td{i}" for i in range(1, max_exp + 1)]
    a_frac_cols = [f"A{i}/tot" for i in range(1, max_exp + 1)]
    return [
        first,
        "Tr",
        *a_cols,
        *td_cols,
        "Td_weighted",
        "yinf",
        *a_frac_cols,
        "R2",
        "Peak",
        "Sustained",
        "Peak/Sustained",
    ]


@dataclass
class RecordingFitResult:
    name: str
    stem: str
    channel_name: str
    units: str
    t_start_ms: float
    t_end_ms: float
    traces: list[TraceFitResult] | list[ConventionalTraceFitResult]
    currents_only: bool = False
    conventional_currents: bool = False
    sustained_window_ms: float = 20.0

    @property
    def max_exponentials(self) -> int:
        if not self.conventional_currents:
            return 0
        return max((len(tr.Td) for tr in self.traces if isinstance(tr, ConventionalTraceFitResult)), default=1)

    def parameters_dataframe(self) -> pd.DataFrame:
        if self.conventional_currents:
            m = self.max_exponentials
            cols = conventional_parameter_columns(m, currents_only=self.currents_only)
            return pd.DataFrame(
                [
                    tr.parameter_row(
                        max_exp=m,
                        currents_only=self.currents_only,
                        sustained_window_ms=self.sustained_window_ms,
                    )
                    for tr in self.traces
                    if isinstance(tr, ConventionalTraceFitResult)
                ],
                columns=cols,
            )
        cols = SWEEP_PARAMETER_COLUMNS if self.currents_only else PARAMETER_COLUMNS
        return pd.DataFrame(
            [
                tr.parameter_row(
                    currents_only=self.currents_only,
                    sustained_window_ms=self.sustained_window_ms,
                )
                for tr in self.traces
            ],
            columns=cols,
        )

    def traces_dataframe(self) -> pd.DataFrame:
        max_len = max((len(tr.t_ms) for tr in self.traces), default=0)
        data: dict[str, np.ndarray] = {}
        for tr in self.traces:
            if self.currents_only:
                tag = f"Sweep {tr.sweep_index + 1}"
            else:
                tag = f"{tr.voltage_mv:+d} mV" if tr.voltage_mv > 0 else f"{tr.voltage_mv:d} mV"
            pad = max_len - len(tr.t_ms)
            if pad > 0:
                nan_pad = np.full(pad, np.nan, dtype=float)
                t_col = np.concatenate([tr.t_ms, nan_pad])
                y_col = np.concatenate([tr.y_actual, nan_pad])
                f_col = np.concatenate([tr.y_fit, nan_pad])
            else:
                t_col, y_col, f_col = tr.t_ms, tr.y_actual, tr.y_fit
            data[f"Time (ms) [{tag}]"] = t_col
            data[f"Actual Data [{tag}]"] = y_col
            data[f"Fitted Curve [{tag}]"] = f_col
        return pd.DataFrame(data)


def find_abf_channel(abf: pyabf.ABF, channel_name: str) -> int:
    """Find the ADC channel index matching channel_name (case/whitespace insensitive)."""
    target = " ".join(channel_name.strip().lower().split())
    target_compact = target.replace(" ", "")
    for idx, name in enumerate(abf.adcNames):
        norm = " ".join(str(name).strip().lower().split())
        if norm == target or norm.replace(" ", "") == target_compact:
            return idx
    available = ", ".join(repr(str(n).strip()) for n in abf.adcNames)
    raise ValueError(
        f"Channel {channel_name!r} not found in {abf.abfFilePath}. Available channels: [{available}]"
    )


def _extract_sweep_voltages(
    abf: pyabf.ABF,
    t_ms: np.ndarray,
    voltage_channel: str = "IN 1",
    default_v_start: int = -80,
    default_v_step: int = 10,
) -> list[int]:
    """Read rounded step voltages (mV) for each sweep, oriented so Sweep 1 < last sweep."""
    try:
        v_idx = find_abf_channel(abf, voltage_channel)
    except ValueError:
        return [default_v_start + default_v_step * s for s in range(abf.sweepCount)]

    t_mid_lo = max(float(t_ms[0]), float(t_ms[-1]) * 0.15)
    t_mid_hi = min(float(t_ms[-1]), float(t_ms[-1]) * 0.85)
    pulse_mask = (t_ms >= t_mid_lo) & (t_ms <= t_mid_hi)

    raw_vs: list[int] = []
    for s in range(abf.sweepCount):
        abf.setSweep(sweepNumber=s, channel=v_idx)
        med_v = float(np.median(abf.sweepY[pulse_mask]))
        raw_vs.append(round(med_v / 10.0) * 10)

    # Inside-out patch recordings store inverted pipette potential (e.g., +80 down to -100 mV);
    # orient transmembrane voltage so Sweep 1 is always lower than the final sweep.
    if len(raw_vs) >= 2 and raw_vs[0] > raw_vs[-1]:
        return [-v for v in raw_vs]
    return raw_vs


def load_abf_recording(
    abf_path: str | Path,
    channel_name: str = "IN 0C",
    voltage_channel: str = "IN 1",
    currents_only: bool = False,
) -> tuple[np.ndarray, np.ndarray, list[int], str, str]:
    """Load time (ms), all sweeps on channel_name, and per-sweep voltages (mV)."""
    path = Path(abf_path)
    abf = pyabf.ABF(str(path))
    try:
        ch_idx = find_abf_channel(abf, channel_name)
    except ValueError:
        if currents_only and abf.channelCount == 1:
            ch_idx = 0
        else:
            raise
    matched_channel = str(abf.adcNames[ch_idx]).strip()
    units = str(abf.adcUnits[ch_idx]).strip() if ch_idx < len(abf.adcUnits) else "pA"
    if not units:
        units = "pA"

    sweeps = []
    t_ms: np.ndarray | None = None
    for s in range(abf.sweepCount):
        abf.setSweep(sweepNumber=s, channel=ch_idx)
        if t_ms is None:
            t_ms = abf.sweepX.astype(float) * 1000.0
        sweeps.append(abf.sweepY.astype(float))

    if t_ms is None or not sweeps:
        raise ValueError(f"No sweeps found in ABF file {path}")

    Y = np.column_stack(sweeps)
    if currents_only:
        voltages = [s + 1 for s in range(abf.sweepCount)]
    else:
        voltages = _extract_sweep_voltages(abf, t_ms, voltage_channel=voltage_channel)
    return t_ms, Y, voltages, matched_channel, units


def detect_pulse_offset(t_ms: np.ndarray, Y: np.ndarray) -> float:
    """Detect step-off transient time (ms) from the largest mean |dI| jump in the last 25%."""
    dY = np.mean(np.abs(np.diff(Y, axis=0)), axis=1)
    n = len(t_ms)
    start_q = 3 * n // 4
    i_off = start_q + int(np.argmax(dY[start_q:]))
    return float(t_ms[i_off])


def eval_model_and_jacobian(params: np.ndarray, t: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Evaluate the 9-parameter shared activation-gate model and its analytical Jacobian.

    Model:
        y(t) = (1 - exp(-t/Tr)) * [yinf + K*exp(-t/Td) + A*exp(-t/Te) + B/(1 + exp((t-ts)/w))]

    Parameter vector ``params = [K, Tr, dT1, A, dT2, B, ts, w, yinf]`` where
    ``Td = Tr + dT1`` and ``Te = Td + dT2`` so that ``Tr < Td < Te`` is enforced smoothly.
    """
    K, tr, dt1, A, dt2, B, ts, w, yinf = params
    td = tr + dt1
    te = td + dt2

    er = np.exp(-t / tr)
    act = 1.0 - er
    ed = np.exp(-t / td)
    ea = np.exp(-t / te)
    z = np.clip((t - ts) / w, -500.0, 500.0)
    fb = 1.0 / (1.0 + np.exp(z))

    h = yinf + K * ed + A * ea + B * fb
    y = act * h

    # Exact partial derivatives wrt [K, Tr, dT1, A, dT2, B, ts, w, yinf]
    dact_dtr = -(t / (tr * tr)) * er
    ded_dtd = (t / (td * td)) * ed
    dea_dte = (t / (te * te)) * ea
    fb_deriv = fb * (1.0 - fb)
    dh_dtd = K * ded_dtd + A * dea_dte

    J = np.empty((len(t), 9), dtype=float)
    J[:, 0] = act * ed
    J[:, 1] = dact_dtr * h + act * dh_dtd
    J[:, 2] = act * dh_dtd
    J[:, 3] = act * ea
    J[:, 4] = act * A * dea_dte
    J[:, 5] = act * fb
    J[:, 6] = act * B * fb_deriv / w
    J[:, 7] = act * B * fb_deriv * (t - ts) / (w * w)
    J[:, 8] = act
    return y, J


def eval_model(
    t: np.ndarray,
    K: float,
    Tr: float,
    Td: float,
    A: float,
    Te: float,
    B: float,
    ts: float,
    w: float,
    yinf: float,
) -> np.ndarray:
    """Evaluate y(t) directly from the 9 physical parameters."""
    params = np.array([K, Tr, Td - Tr, A, Te - Td, B, ts, w, yinf], dtype=float)
    y, _ = eval_model_and_jacobian(params, t)
    return y


def fit_trace(
    t: np.ndarray,
    y: np.ndarray,
    voltage_mv: int = 0,
    sweep_index: int = 0,
    warm_start: np.ndarray | None = None,
) -> tuple[TraceFitResult, np.ndarray]:
    """Fit the 9-parameter shared-gate model to a single trace via VarPro + TRF least squares."""
    t_max = float(t[-1])
    if t_max <= 0.0:
        raise ValueError("Fitting time window must span a positive duration.")

    y_max = max(float(np.max(y)), 1.0)
    y_span = max(float(np.max(y) - np.min(y)), 1.0)

    # Bounds on [K, Tr, dT1 (=Td - Tr), A, dT2 (=Te - Td), B, ts, w, yinf]
    # Enforcing Tr < Td < Te keeps fast (K/Td) and slow (A/Te) roles consistent across sweeps,
    # and capping dT1, dT2 <= t_max prevents an ultra-slow exponential from mimicking yinf.
    lb = np.array([0.0, 0.05, 0.2, 0.0, 1.0, 0.0, 1.0, 0.5, 0.0], dtype=float)
    ub = np.array(
        [
            15.0 * y_span,
            20.0,
            t_max,
            15.0 * y_span,
            t_max,
            15.0 * y_span,
            0.95 * t_max,
            t_max,
            2.0 * y_max,
        ],
        dtype=float,
    )

    # Variable Projection (VarPro) grid screening: solve exact NNLS for linear amplitudes
    # (K, A, B, yinf) at candidate ordered kinetic tuples (Tr < Td < Te) and sigmoid midpoints.
    step = max(1, len(t) // 400)
    t_sub = t[::step]
    y_sub = y[::step]

    grid = [
        # Fast activation + fast K peak + slow A tail + shoulder B
        (0.3, 2.0, 150.0, 50.0, 15.0),
        (0.4, 3.5, 250.0, 80.0, 20.0),
        (0.6, 5.0, 300.0, 140.0, 25.0),
        (0.8, 6.0, 300.0, 220.0, 30.0),
        (0.3, 2.5, 80.0, 40.0, 12.0),
        # Medium K + slow A + shoulder B
        (0.4, 15.0, 120.0, 55.0, 15.0),
        (0.5, 25.0, 200.0, 100.0, 20.0),
        (1.0, 40.0, 250.0, 180.0, 30.0),
        # Conventional / slower low-voltage activation
        (0.4, 12.0, 60.0, 80.0, 15.0),
        (1.5, 20.0, 100.0, 120.0, 25.0),
        (3.0, 30.0, 180.0, 150.0, 30.0),
        (5.0, 50.0, 250.0, 180.0, 35.0),
    ]

    scored: list[tuple[float, np.ndarray]] = []
    for tr0, td0, te0, ts0, w0 in grid:
        dt1_0 = max(td0 - tr0, 0.3)
        td_eff = tr0 + dt1_0
        dt2_0 = max(min(te0, t_max) - td_eff, 1.5)
        te_eff = td_eff + dt2_0

        act = 1.0 - np.exp(-t_sub / tr0)
        fk = act * np.exp(-t_sub / td_eff)
        fa = act * np.exp(-t_sub / te_eff)
        fb = act / (1.0 + np.exp(np.clip((t_sub - min(ts0, 0.9 * t_max)) / w0, -500.0, 500.0)))
        design = np.column_stack([fk, fa, fb, act])
        amps, _ = nnls(design, y_sub)
        sse = float(np.sum((y_sub - design @ amps) ** 2))
        p0 = np.array([amps[0], tr0, dt1_0, amps[1], dt2_0, amps[2], ts0, w0, amps[3]], dtype=float)
        p0 = np.clip(p0, lb + 1e-6, ub - 1e-6)
        scored.append((sse, p0))

    scored.sort(key=lambda item: item[0])
    starts = [p0 for _, p0 in scored[:4]]
    if warm_start is not None:
        starts.insert(0, np.clip(warm_start, lb + 1e-6, ub - 1e-6))

    best_opt = None
    for p0 in starts:
        opt = least_squares(
            lambda p: eval_model_and_jacobian(p, t)[0] - y,
            p0,
            jac=lambda p: eval_model_and_jacobian(p, t)[1],
            bounds=(lb, ub),
            method="trf",
            x_scale="jac",
            max_nfev=1000,
        )
        if best_opt is None or opt.cost < best_opt.cost:
            best_opt = opt

    assert best_opt is not None
    x_best = best_opt.x
    K, tr, dt1, A, dt2, B, ts, w, yinf = (float(v) for v in x_best)
    td = tr + dt1
    te = td + dt2
    y_fit, _ = eval_model_and_jacobian(x_best, t)

    ss_res = float(np.sum((y - y_fit) ** 2))
    ss_tot = float(np.sum((y - np.mean(y)) ** 2))
    r2 = 1.0 - ss_res / ss_tot if ss_tot > 0.0 else 1.0

    result = TraceFitResult(
        voltage_mv=voltage_mv,
        sweep_index=sweep_index,
        K=K,
        Tr=tr,
        Td=td,
        A=A,
        Te=te,
        B=B,
        ts=ts,
        w=w,
        yinf=yinf,
        r_squared=r2,
        t_ms=t.copy(),
        y_actual=y.copy(),
        y_fit=y_fit,
    )
    return result, x_best


def eval_conventional_model_and_jacobian(
    params: np.ndarray, t: np.ndarray, n_exp: int
) -> tuple[np.ndarray, np.ndarray]:
    """Evaluate the conventional multi-exponential model and its exact analytical Jacobian.

    Model:
        y(t) = (1 - exp(-t/Tr)) * sum_{i=1..n} (A_i * exp(-t/Td_i)) + yinf

    Internally optimizes ``params = [Tr, A_1..A_n, td_1, dT_2..dT_n, yinf]`` where
    ``A_i >= 0`` and ``Td_k = td_1 + sum_{m=2..k} dT_m`` so that
    ``Td_1 < Td_2 < ... < Td_n``.
    """
    tr = float(params[0])
    a = params[1 : 1 + n_exp]
    td = np.cumsum(params[1 + n_exp : 1 + 2 * n_exp])
    yinf = float(params[1 + 2 * n_exp])

    er = np.exp(-t / tr)
    act = 1.0 - er
    E = np.exp(-t[:, None] / td[None, :])
    S = E @ a
    y = act * S + yinf

    J = np.empty((len(t), 2 * n_exp + 2), dtype=float)
    J[:, 0] = -(t / (tr * tr)) * er * S
    J[:, 1 : 1 + n_exp] = act[:, None] * E
    G = (act * t)[:, None] * (a / (td * td))[None, :] * E
    J[:, 1 + n_exp : 1 + 2 * n_exp] = np.cumsum(G[:, ::-1], axis=1)[:, ::-1]
    J[:, 1 + 2 * n_exp] = 1.0
    return y, J


def eval_conventional_model(
    t: np.ndarray,
    Tr: float,
    A: list[float] | np.ndarray,
    Td: list[float] | np.ndarray,
    yinf: float,
) -> np.ndarray:
    """Evaluate y(t) = (1 - exp(-t/Tr)) * sum(A_i * exp(-t/Td_i)) + yinf."""
    a_arr = np.asarray(A, dtype=float)
    td_arr = np.asarray(Td, dtype=float)
    act = 1.0 - np.exp(-t / Tr)
    E = np.exp(-t[:, None] / td_arr[None, :])
    return act * (E @ a_arr) + yinf


def _solve_conventional_varpro(
    t_sub: np.ndarray,
    y_sub: np.ndarray,
    tr0: float,
    td_vec: np.ndarray,
) -> tuple[float, np.ndarray, float]:
    """Solve exact NNLS for C_1..C_n >= 0 and free yinf given nonlinear (Tr, Td_1..Td_n)."""
    act = 1.0 - np.exp(-t_sub / tr0)
    X = act[:, None] * np.exp(-t_sub[:, None] / td_vec[None, :])
    x_mean = np.mean(X, axis=0)
    y_mean = float(np.mean(y_sub))
    c, _ = nnls(X - x_mean, y_sub - y_mean)
    yinf = float(y_mean - float(x_mean @ c))
    resid = y_sub - (X @ c + yinf)
    return float(np.sum(resid * resid)), c, yinf


def _pack_conventional_params(tr: float, c: np.ndarray, td: np.ndarray, yinf: float) -> np.ndarray:
    td_raw = np.empty_like(td, dtype=float)
    td_raw[0] = td[0]
    if len(td) > 1:
        td_raw[1:] = np.diff(td)
    return np.concatenate([[tr], c, td_raw, [yinf]]).astype(float)


def _fit_conventional_fixed_n(
    t: np.ndarray,
    y: np.ndarray,
    t_sub: np.ndarray,
    y_sub: np.ndarray,
    n_exp: int,
    t_max: float,
    y_min: float,
    y_max: float,
    y_span: float,
    prev_opt_x: np.ndarray | None = None,
    warm_start: np.ndarray | None = None,
) -> tuple[np.ndarray, float]:
    """Fit the conventional model with a fixed number ``n_exp`` of decay exponentials."""
    c_ub = 20.0 * y_span
    td_ub = 2.0 * t_max
    yinf_lb = min(0.0, y_min) - y_span
    yinf_ub = max(0.0, y_max) + y_span

    lb = np.concatenate([[0.05], np.zeros(n_exp), [0.2], np.full(n_exp - 1, 0.5), [yinf_lb]])
    ub = np.concatenate([[50.0], np.full(n_exp, c_ub), np.full(n_exp, td_ub), [yinf_ub]])

    candidates: list[tuple[float, np.ndarray]] = []
    if n_exp == 1:
        for tr0 in (0.3, 1.0, 3.5):
            for td1 in (2.5, 10.0, 35.0, 120.0, min(300.0, 1.2 * t_max)):
                candidates.append((tr0, np.array([td1], dtype=float)))
    else:
        # Canonical log-spaced seeds
        lo_grid = (1.5, 4.0) if n_exp <= 3 else (1.2,)
        hi_grid = (min(120.0, 0.6 * t_max), min(300.0, 1.1 * t_max))
        for tr0 in (0.4, 1.5):
            for lo in lo_grid:
                for hi in hi_grid:
                    if hi > lo * (1.6 ** (n_exp - 1)):
                        candidates.append((tr0, np.geomspace(lo, hi, n_exp)))

        # Expand the converged (n_exp - 1) fit by inserting one new decay timescale
        if prev_opt_x is not None:
            prev_n = n_exp - 1
            prev_tr = float(prev_opt_x[0])
            prev_td = np.cumsum(prev_opt_x[1 + prev_n : 1 + 2 * prev_n])
            insert_points: list[float] = [max(0.3, prev_td[0] * 0.28)]
            for idx in range(prev_n - 1):
                insert_points.append(float(np.sqrt(prev_td[idx] * prev_td[idx + 1])))
            insert_points.append(min(prev_td[-1] * 3.2, 1.5 * t_max))
            for new_td in insert_points:
                td_cand = np.sort(np.append(prev_td, new_td))
                for k in range(1, n_exp):
                    if td_cand[k] <= td_cand[k - 1] + 0.55:
                        td_cand[k] = td_cand[k - 1] + 0.55
                candidates.append((prev_tr, td_cand))

    scored: list[tuple[float, np.ndarray]] = []
    for tr0, td_vec in candidates:
        td_clamped = td_vec.copy()
        td_clamped[0] = np.clip(td_clamped[0], 0.25, td_ub - 1.0)
        for k in range(1, n_exp):
            td_clamped[k] = max(td_clamped[k], td_clamped[k - 1] + 0.55)
        sse_sub, c0, yinf0 = _solve_conventional_varpro(t_sub, y_sub, tr0, td_clamped)
        p0 = _pack_conventional_params(tr0, c0, td_clamped, yinf0)
        p0 = np.clip(p0, lb + 1e-6, ub - 1e-6)
        scored.append((sse_sub, p0))

    scored.sort(key=lambda item: item[0])
    starts = [p0 for _, p0 in scored[:3]]
    if warm_start is not None and len(warm_start) == len(lb):
        starts.insert(0, np.clip(warm_start, lb + 1e-6, ub - 1e-6))

    best_opt = None
    for p0 in starts:
        opt = least_squares(
            lambda p: eval_conventional_model_and_jacobian(p, t, n_exp)[0] - y,
            p0,
            jac=lambda p: eval_conventional_model_and_jacobian(p, t, n_exp)[1],
            bounds=(lb, ub),
            method="trf",
            x_scale="jac",
            max_nfev=600,
        )
        if best_opt is None or opt.cost < best_opt.cost:
            best_opt = opt

    assert best_opt is not None
    x_best = best_opt.x
    sse_full = float(2.0 * best_opt.cost)
    return x_best, sse_full


def fit_conventional_trace(
    t: np.ndarray,
    y: np.ndarray,
    voltage_mv: int = 0,
    sweep_index: int = 0,
    warm_starts: dict[int, np.ndarray] | None = None,
    max_exp: int = 6,
) -> tuple[ConventionalTraceFitResult, dict[int, np.ndarray]]:
    """Adaptively fit y(t) = A*(1 - exp(-t/Tr))*sum(B_i*exp(-t/Td_i)) + yinf.

    Starts at n = 1 decay exponential and increments n while adding another
    component yields a statistically and physically meaningful improvement
    (strong BIC gain, substantive SSE reduction, non-negligible amplitude weight
    >= 2%, and distinct timescales Td_{i+1} / Td_i >= 1.5).
    """
    t_max = float(t[-1])
    if t_max <= 0.0:
        raise ValueError("Fitting time window must span a positive duration.")

    n_pts = len(t)
    y_min = float(np.min(y))
    y_max = float(np.max(y))
    y_span = max(y_max - y_min, 1.0)
    ss_tot = float(np.sum((y - np.mean(y)) ** 2))

    step = max(1, n_pts // 400)
    t_sub = t[::step]
    y_sub = y[::step]

    fitted_warm: dict[int, np.ndarray] = dict(warm_starts) if warm_starts else {}

    best_n = 1
    best_x, best_sse = _fit_conventional_fixed_n(
        t, y, t_sub, y_sub, 1, t_max, y_min, y_max, y_span,
        warm_start=fitted_warm.get(1),
    )
    fitted_warm[1] = best_x
    best_r2 = 1.0 - best_sse / ss_tot if ss_tot > 0.0 else 1.0

    for n_exp in range(2, max_exp + 1):
        # Already essentially noiseless/exact; no additional exponential needed
        if best_r2 >= 0.9999999 or best_sse <= 1e-12:
            break

        cand_x, cand_sse = _fit_conventional_fixed_n(
            t, y, t_sub, y_sub, n_exp, t_max, y_min, y_max, y_span,
            prev_opt_x=best_x,
            warm_start=fitted_warm.get(n_exp),
        )
        fitted_warm[n_exp] = cand_x

        if cand_sse >= best_sse or cand_sse <= 0.0:
            break

        c_cand = cand_x[1 : 1 + n_exp]
        td_cand = np.cumsum(cand_x[1 + n_exp : 1 + 2 * n_exp])
        a_cand = float(np.sum(c_cand))
        if a_cand <= 0.0:
            break

        weights = c_cand / a_cand
        min_weight = float(np.min(weights))
        min_ratio = float(np.min(td_cand[1:] / td_cand[:-1]))

        rel_sse_drop = (best_sse - cand_sse) / best_sse
        delta_bic = n_pts * math.log(cand_sse / best_sse) + 2.0 * math.log(max(n_pts, 2))

        meaningful_drop = rel_sse_drop >= 0.05 or (best_r2 < 0.998 and rel_sse_drop >= 0.02)
        if delta_bic < -10.0 and meaningful_drop and min_weight >= 0.02 and min_ratio >= 1.5:
            best_n = n_exp
            best_x = cand_x
            best_sse = cand_sse
            best_r2 = 1.0 - best_sse / ss_tot if ss_tot > 0.0 else 1.0
        else:
            break

    tr = float(best_x[0])
    a_best = best_x[1 : 1 + best_n]
    td_best = np.cumsum(best_x[1 + best_n : 1 + 2 * best_n])
    yinf = float(best_x[1 + 2 * best_n])

    # Report components ordered by descending amplitude (A1 >= A2 >= ... >= An);
    # td_best is already ascending, so mergesort preserves faster-before-slower on ties.
    order = np.argsort(-a_best, kind="mergesort")
    a_sorted = a_best[order]
    td_sorted = td_best[order]

    a_tot = float(np.sum(a_sorted))
    td_weighted = float(np.sum(a_sorted * td_sorted) / a_tot) if a_tot > 0.0 else float("nan")

    y_fit, _ = eval_conventional_model_and_jacobian(best_x, t, best_n)
    ss_res = float(np.sum((y - y_fit) ** 2))
    r2 = 1.0 - ss_res / ss_tot if ss_tot > 0.0 else 1.0

    result = ConventionalTraceFitResult(
        voltage_mv=voltage_mv,
        sweep_index=sweep_index,
        Tr=tr,
        A=[float(v) for v in a_sorted],
        Td=[float(v) for v in td_sorted],
        Td_weighted=td_weighted,
        yinf=yinf,
        r_squared=r2,
        t_ms=t.copy(),
        y_actual=y.copy(),
        y_fit=y_fit,
    )
    return result, fitted_warm


def analyze_recording(
    abf_path: str | Path,
    channel_name: str = "IN 0C",
    voltage_channel: str = "IN 1",
    t_start_ms: float = 12.0,
    end_margin_ms: float = 1.0,
    sustained_window_ms: float = 20.0,
    v_min: int = -20,
    v_max: int = 100,
    invert_currents: bool = False,
    currents_only: bool = False,
    conventional_currents: bool = False,
    on_trace_done: Callable[[int, int, int], None] | None = None,
) -> RecordingFitResult:
    """Load an ABF recording, select sweeps, and fit from t_start_ms."""
    if not math.isfinite(sustained_window_ms) or sustained_window_ms <= 0.0:
        raise ValueError(f"sustained_window_ms must be a positive finite number, got {sustained_window_ms!r}.")

    path = Path(abf_path)
    t_raw, Y, voltages, matched_channel, units = load_abf_recording(
        path,
        channel_name=channel_name,
        voltage_channel=voltage_channel,
        currents_only=currents_only,
    )
    if invert_currents:
        Y = -Y

    t_off = detect_pulse_offset(t_raw, Y)
    t_end = t_off - end_margin_ms
    mask = (t_raw >= t_start_ms) & (t_raw <= t_end)
    if not np.any(mask):
        raise ValueError(
            f"Empty fitting window [{t_start_ms}, {t_end}] ms for {path.name} "
            f"(recording spans [{t_raw[0]:.2f}, {t_raw[-1]:.2f}] ms)."
        )
    t_fit = t_raw[mask] - t_start_ms

    if currents_only:
        total_traces = Y.shape[1]
        ordered_traces: list = []
        warm_std: np.ndarray | None = None
        warm_conv: dict[int, np.ndarray] | None = None
        for s in range(total_traces):
            sweep_num = s + 1
            if conventional_currents:
                tr_res, warm_conv = fit_conventional_trace(
                    t_fit, Y[mask, s], voltage_mv=sweep_num, sweep_index=s, warm_starts=warm_conv
                )
            else:
                tr_res, warm_std = fit_trace(
                    t_fit, Y[mask, s], voltage_mv=sweep_num, sweep_index=s, warm_start=warm_std
                )
            ordered_traces.append(tr_res)
            if on_trace_done is not None:
                on_trace_done(sweep_num, total_traces, sweep_num)
    else:
        selected = sorted(
            [(s, v) for s, v in enumerate(voltages) if v_min <= v <= v_max],
            key=lambda sv: sv[1],
        )
        if not selected:
            raise ValueError(
                f"No sweeps found in voltage range [{v_min}, {v_max}] mV for {path.name}. "
                f"Detected voltages: {voltages}"
            )

        # Fit from highest voltage (+100 mV, highest SNR) down to -20 mV so warm-starts
        # propagate cleanly from high-SNR traces to smaller low-voltage traces.
        fitted_by_v: dict[int, TraceFitResult | ConventionalTraceFitResult] = {}
        warm_std = None
        warm_conv = None
        total_traces = len(selected)
        for done_idx, (s, v) in enumerate(reversed(selected), start=1):
            if conventional_currents:
                tr_res, warm_conv = fit_conventional_trace(
                    t_fit, Y[mask, s], voltage_mv=v, sweep_index=s, warm_starts=warm_conv
                )
            else:
                tr_res, warm_std = fit_trace(t_fit, Y[mask, s], voltage_mv=v, sweep_index=s, warm_start=warm_std)
            fitted_by_v[v] = tr_res
            if on_trace_done is not None:
                on_trace_done(done_idx, total_traces, v)

        ordered_traces = [fitted_by_v[v] for _, v in selected]

    return RecordingFitResult(
        name=path.name,
        stem=path.stem,
        channel_name=matched_channel,
        units=units,
        t_start_ms=t_start_ms,
        t_end_ms=t_end,
        traces=ordered_traces,
        currents_only=currents_only,
        conventional_currents=conventional_currents,
        sustained_window_ms=sustained_window_ms,
    )


def plot_recording_fits(result: RecordingFitResult, save_path: str | Path) -> Path:
    """Render a grid: actual/fitted traces (grey/red) plus fitted parameters vs. voltage/sweep."""
    df = result.parameters_dataframe()
    if result.currents_only:
        x_vals = np.array([tr.sweep_index + 1 for tr in result.traces], dtype=float)
        x_label = "Sweep"
    else:
        x_vals = df["voltage"].to_numpy(dtype=float)
        x_label = "Voltage (mV)"

    if result.conventional_currents:
        m = result.max_exponentials
        param_specs: list[tuple[str, str, str, str, bool]] = [
            ("Tr", "Tr", "Tr (ms)", "#1d4ed8", False),
        ]
        for i in range(1, m + 1):
            param_specs.append((f"A{i}", f"A{i}", f"A{i} ({result.units})", "#1d4ed8", False))
        for i in range(1, m + 1):
            param_specs.append((f"Td{i}", f"Td{i}", f"Td{i} (ms)", "#1d4ed8", False))
        param_specs.extend([
            ("Td_weighted", "Td_weighted", "Td_weighted (ms)", "#0369a1", False),
            ("yinf", "yinf", f"yinf ({result.units})", "#1d4ed8", False),
        ])
        for i in range(1, m + 1):
            param_specs.append((f"A{i}/tot", f"A{i}/tot", f"A{i} / tot", "#0f766e", True))
        param_specs.extend([
            ("R2", "R2", "R²", "#7c3aed", False),
            ("Peak/Sustained", "Peak/Sustained", "Peak / Sustained", "#b45309", False),
        ])
    else:
        param_specs = [
            ("K", "K", f"K ({result.units})", "#1d4ed8", False),
            ("Tr", "Tr", "Tr (ms)", "#1d4ed8", False),
            ("Td", "Td", "Td (ms)", "#1d4ed8", False),
            ("A", "A", f"A ({result.units})", "#1d4ed8", False),
            ("Te", "Te", "Te (ms)", "#1d4ed8", False),
            ("B", "B", f"B ({result.units})", "#1d4ed8", False),
            ("ts", "ts", "ts (ms)", "#1d4ed8", False),
            ("w", "w", "w (ms)", "#1d4ed8", False),
            ("yinf", "yinf", f"yinf ({result.units})", "#1d4ed8", False),
            ("k/tot", "k/tot", "k / tot", "#0f766e", True),
            ("A/tot", "A/tot", "A / tot", "#0f766e", True),
            ("B/tot", "B/tot", "B / tot", "#0f766e", True),
            ("yinf/tot", "yinf/tot", "yinf / tot", "#0f766e", True),
            ("R2", "R2", "R²", "#7c3aed", False),
            ("Peak/Sustained", "Peak/Sustained", "Peak / Sustained", "#b45309", False),
        ]

    ncols = 3
    nrows = math.ceil((1 + len(param_specs)) / ncols)
    fig, axes = plt.subplots(nrows, ncols, figsize=(16.0, 3.8 * nrows))

    flat_axes = np.atleast_1d(axes).ravel()

    # Panel 1 (row 0, col 0): Actual traces in grey with fitted curves overlaid in red
    ax0 = flat_axes[0]
    for idx, tr in enumerate(result.traces):
        ax0.plot(
            tr.t_ms,
            tr.y_actual,
            color="0.65",
            lw=0.85,
            label="Actual Data" if idx == 0 else None,
            zorder=2,
        )
        ax0.plot(
            tr.t_ms,
            tr.y_fit,
            color="#dc2626",
            lw=1.1,
            alpha=0.92,
            label="Fitted Curve" if idx == 0 else None,
            zorder=3,
        )
    ax0.set_title("Traces & Fits", fontsize=11, fontweight="bold")
    ax0.set_xlabel("Time (ms)")
    ax0.set_ylabel(f"Current ({result.units})")
    ax0.grid(alpha=0.25)
    ax0.legend(frameon=True, fontsize=8.5)

    for ax, (col, title, ylabel, color, is_fraction) in zip(flat_axes[1:], param_specs):
        vals = df[col].to_numpy(dtype=float)
        ax.plot(x_vals, vals, marker="o", ms=4.5, lw=1.4, color=color)
        ax.set_title(title, fontsize=11, fontweight="bold")
        ax.set_xlabel(x_label)
        ax.set_ylabel(ylabel)
        ax.grid(alpha=0.25)
        if result.currents_only:
            ax.xaxis.set_major_locator(MaxNLocator(integer=True))
        if is_fraction:
            ax.set_ylim(-0.04, 1.04)
        elif col == "R2":
            finite_vals = vals[np.isfinite(vals)]
            if len(finite_vals) > 0:
                y_min = min(float(np.min(finite_vals)), 0.99)
                pad = max(0.005, (1.0 - y_min) * 0.12)
                ax.set_ylim(max(0.0, y_min - pad), 1.0 + min(pad * 0.4, 0.005))

    for unused_ax in flat_axes[1 + len(param_specs) :]:
        unused_ax.set_visible(False)

    if result.currents_only:
        n_sweeps = len(result.traces)
        range_label = "Sweep 1" if n_sweeps == 1 else f"Sweep 1 to Sweep {n_sweeps}"
    else:
        v_lo = result.traces[0].voltage_mv
        v_hi = result.traces[-1].voltage_mv
        range_label = f"{v_lo:+d} mV to {v_hi:+d} mV"
    fig.suptitle(
        f"{result.name} ({range_label}, t = 0 at {result.t_start_ms:g} ms)",
        fontsize=14,
        fontweight="bold",
        y=0.995,
    )
    fig.tight_layout(rect=[0.0, 0.0, 1.0, 0.985])

    out = Path(save_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out, dpi=150)
    plt.close(fig)
    return out


def save_recording_outputs(result: RecordingFitResult, outdir: str | Path) -> tuple[Path, Path, Path]:
    """Write the parameter CSV, trace/fit CSV, and overlay PNG for one recording."""
    out_path = Path(outdir)
    out_path.mkdir(parents=True, exist_ok=True)

    params_csv = out_path / f"{result.stem}_parameters.csv"
    traces_csv = out_path / f"{result.stem}_traces_and_fits.csv"
    plot_png = out_path / f"{result.stem}_fits.png"

    result.parameters_dataframe().to_csv(params_csv, index=False)
    result.traces_dataframe().to_csv(traces_csv, index=False)
    plot_recording_fits(result, plot_png)
    return params_csv, traces_csv, plot_png


def _sweep_sort_key(val: object) -> int:
    text = str(val).strip()
    if text.lower().startswith("sweep"):
        text = text[5:].strip()
    try:
        return int(text)
    except ValueError:
        return 0


def combine_parameter_dataframes(
    named_dfs: list[tuple[str, pd.DataFrame]],
) -> pd.DataFrame:
    """Combine per-recording parameter tables grouped by ascending voltage or sweep.

    Columns match ``_parameters.csv`` with an extra leading ``file name`` column.
    Rows list all cells at the lowest voltage (or Sweep 1), immediately followed
    by all cells at the next voltage (or Sweep 2), and so on with no blank rows.
    """
    is_sweep_mode = any("sweep" in df.columns for _, df in named_dfs if not df.empty)
    is_conventional = any("Td_weighted" in df.columns for _, df in named_dfs if not df.empty)

    if is_conventional:
        max_exp = 1
        for _, df in named_dfs:
            for col in df.columns:
                m = re.fullmatch(r"Td(\d+)", str(col))
                if m:
                    max_exp = max(max_exp, int(m.group(1)))
        base_cols = conventional_parameter_columns(max_exp, currents_only=is_sweep_mode)
    else:
        base_cols = SWEEP_PARAMETER_COLUMNS if is_sweep_mode else PARAMETER_COLUMNS

    cols = ["file name", *base_cols]
    if not named_dfs:
        return pd.DataFrame(columns=cols)

    frames: list[pd.DataFrame] = []
    for file_idx, (file_name, df) in enumerate(named_dfs):
        if df.empty:
            continue
        tagged = df.reindex(columns=base_cols)
        tagged.insert(0, "file name", file_name)
        tagged["_file_order"] = file_idx
        if is_sweep_mode:
            tagged["_group_order"] = tagged["sweep"].map(_sweep_sort_key)
        else:
            tagged["_group_order"] = tagged["voltage"]
        frames.append(tagged)

    if not frames:
        return pd.DataFrame(columns=cols)

    combined = pd.concat(frames, ignore_index=True)
    combined = combined.sort_values(by=["_group_order", "_file_order"], kind="mergesort")
    return combined[cols].reset_index(drop=True)


def combined_parameters_dataframe(results: list[RecordingFitResult]) -> pd.DataFrame:
    """Combine parameter tables across a list of RecordingFitResult objects."""
    return combine_parameter_dataframes([(res.name, res.parameters_dataframe()) for res in results])


def save_combined_parameters(
    named_dfs: list[tuple[str, pd.DataFrame]],
    outdir: str | Path,
    filename: str = "all_parameters.csv",
) -> Path:
    """Write the combined voltage-grouped parameters CSV for an entire run."""
    out_path = Path(outdir)
    out_path.mkdir(parents=True, exist_ok=True)
    combined_csv = out_path / filename
    combine_parameter_dataframes(named_dfs).to_csv(combined_csv, index=False)
    return combined_csv


def _resolve_abf_files(inputs: list[str], recursive: bool = False) -> list[Path]:
    """Expand any directory arguments into sorted lists of .abf files."""
    resolved: list[Path] = []
    for raw in inputs:
        p = Path(raw)
        if p.is_dir():
            pattern = "**/*.abf" if recursive else "*.abf"
            found = sorted(f for f in p.glob(pattern) if f.is_file() and not f.name.startswith("._"))
            found_upper = sorted(
                f for f in p.glob(pattern.replace(".abf", ".ABF")) if f.is_file() and not f.name.startswith("._")
            )
            resolved.extend(sorted(set(found + found_upper)))
        else:
            resolved.append(p)
    if not resolved:
        raise FileNotFoundError(f"No .abf files found in: {inputs}")
    return resolved


def _default_outdir(inputs: list[str], abf_files: list[Path]) -> Path:
    """Default to a 'results' subfolder inside the selected data folder (or first file's parent)."""
    first = Path(inputs[0]).expanduser().resolve()
    base_dir = first if first.is_dir() else abf_files[0].expanduser().resolve().parent
    return base_dir / "results"


def _format_duration(seconds: float) -> str:
    """Format a non-negative duration in seconds as MM:SS or H:MM:SS."""
    secs = max(0, round(seconds))
    hrs, rem = divmod(secs, 3600)
    mins, s = divmod(rem, 60)
    if hrs > 0:
        return f"{hrs:d}:{mins:02d}:{s:02d}"
    return f"{mins:02d}:{s:02d}"


class _TerminalProgressBar:
    """Zero-dependency terminal progress bar with smooth per-trace updates and ETA."""

    def __init__(self, total_files: int, bar_width: int = 28, stream=None) -> None:
        self.total_files = max(total_files, 1)
        self.bar_width = bar_width
        self.stream = stream if stream is not None else sys.stdout
        self.is_tty = bool(getattr(self.stream, "isatty", lambda: False)())
        self.start_time = time.monotonic()
        self._last_len = 0

        encoding = (getattr(self.stream, "encoding", None) or "").lower()
        if "utf" in encoding:
            self._fill_char, self._empty_char = "█", "░"
        else:
            self._fill_char, self._empty_char = "#", "-"

    def _render_line(self, completed_units: float, files_done: int, detail: str) -> str:
        frac = min(max(completed_units / self.total_files, 0.0), 1.0)
        filled = round(frac * self.bar_width)
        bar = self._fill_char * filled + self._empty_char * (self.bar_width - filled)

        elapsed = time.monotonic() - self.start_time
        if frac > 0.005 and frac < 1.0:
            eta_str = _format_duration(elapsed * (1.0 - frac) / frac)
        elif frac >= 1.0:
            eta_str = "00:00"
        else:
            eta_str = "--:--"

        pct = frac * 100.0
        line = (
            f"[{bar}] {pct:5.1f}% | {files_done}/{self.total_files} files "
            f"| {_format_duration(elapsed)} < ETA {eta_str}"
        )
        if detail:
            line = f"{line} | {detail}"

        if self.is_tty:
            cols = shutil.get_terminal_size(fallback=(100, 24)).columns
            max_len = max(cols - 1, 20)
            if len(line) > max_len:
                line = line[: max_len - 3] + "..."
        return line

    def update(self, completed_units: float, files_done: int, detail: str = "") -> None:
        """Redraw the progress bar in-place on interactive terminals."""
        if not self.is_tty:
            return
        line = self._render_line(completed_units, files_done, detail)
        pad = " " * max(0, self._last_len - len(line))
        self.stream.write(f"\r{line}{pad}")
        self.stream.flush()
        self._last_len = len(line)

    def complete_file(self, files_done: int, filename: str, mean_r2: float) -> None:
        """Record completion of one file (prints a clean bar line when not on a TTY)."""
        detail = f"{filename} (R^2={mean_r2:.4f})"
        if self.is_tty:
            self.update(float(files_done), files_done, detail)
        else:
            line = self._render_line(float(files_done), files_done, detail)
            self.stream.write(f"{line}\n")
            self.stream.flush()

    def finish(self, summary: str = "") -> None:
        """Finalize the bar at 100% and move to a fresh line."""
        if self.is_tty:
            self.update(float(self.total_files), self.total_files, summary or "Done")
            self.stream.write("\n")
            self.stream.flush()
            self._last_len = 0


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Fit voltage-clamp current traces (-20 mV to +100 mV) from Clampex ABF files."
    )
    parser.add_argument(
        "files",
        nargs="+",
        help="One or more Clampex .abf files or folders containing .abf files",
    )
    parser.add_argument(
        "-r",
        "--recursive",
        action="store_true",
        help="When passing a folder, also search subfolders for .abf files",
    )
    parser.add_argument(
        "--channel",
        default="IN 0C",
        help="ABF current channel name to extract (default: 'IN 0C')",
    )
    parser.add_argument(
        "--voltage-channel",
        default="IN 1",
        help="ABF voltage channel name used to identify voltage steps (default: 'IN 1')",
    )
    parser.add_argument(
        "--outdir",
        default=None,
        help="Optional custom output directory (default: <data_folder>/results)",
    )
    parser.add_argument(
        "--t-start",
        type=float,
        default=12.0,
        help="Stimulus onset time in raw recording (ms), mapped to t = 0 ms (default: 12.0)",
    )
    parser.add_argument(
        "--sustained-window",
        type=float,
        default=20.0,
        help="Duration (ms) at the end of the fitting window averaged for Sustained current (default: 20.0)",
    )
    parser.add_argument(
        "--v-min",
        type=int,
        default=-20,
        help="Minimum voltage step to include in mV (default: -20)",
    )
    parser.add_argument(
        "--v-max",
        type=int,
        default=100,
        help="Maximum voltage step to include in mV (default: 100)",
    )
    parser.add_argument(
        "--invert-currents",
        action="store_true",
        help="Negate current traces (multiply by -1) before fitting",
    )
    parser.add_argument(
        "--currents-only",
        action="store_true",
        help="Fit all sweeps without a voltage channel, labeled as Sweep 1, Sweep 2, etc.",
    )
    parser.add_argument(
        "--conventional-currents",
        action="store_true",
        help="Use adaptive conventional multi-exponential decay model (1 - exp(-t/Tr))*sum(A_i*exp(-t/Td_i)) + yinf",
    )
    args = parser.parse_args()

    abf_files = _resolve_abf_files(args.files, recursive=args.recursive)
    outdir = Path(args.outdir) if args.outdir else _default_outdir(args.files, abf_files)
    outdir.mkdir(parents=True, exist_ok=True)

    progress = _TerminalProgressBar(total_files=len(abf_files))
    file_r2s: list[float] = []
    named_param_dfs: list[tuple[str, pd.DataFrame]] = []

    for idx, f in enumerate(abf_files, start=1):
        completed_before = idx - 1
        progress.update(float(completed_before), completed_before, f"{f.name} (loading)")

        def _on_trace(done_count: int, total_count: int, label_val: int, _base=completed_before, _name=f.name) -> None:
            if args.currents_only:
                label_str = f"Sweep {label_val}"
            else:
                label_str = f"{label_val:+d} mV" if label_val > 0 else f"{label_val:d} mV"
            # Reserve final 5% of each file's progress slot for saving CSVs and PNG
            frac_file = 0.95 * (done_count / max(total_count, 1))
            progress.update(_base + frac_file, _base, f"{_name} ({label_str})")

        res = analyze_recording(
            f,
            channel_name=args.channel,
            voltage_channel=args.voltage_channel,
            t_start_ms=args.t_start,
            sustained_window_ms=args.sustained_window,
            v_min=args.v_min,
            v_max=args.v_max,
            invert_currents=args.invert_currents,
            currents_only=args.currents_only,
            conventional_currents=args.conventional_currents,
            on_trace_done=_on_trace,
        )
        progress.update(completed_before + 0.96, completed_before, f"{f.name} (saving)")
        save_recording_outputs(res, outdir)
        named_param_dfs.append((res.name, res.parameters_dataframe()))
        mean_r2 = float(np.mean([tr.r_squared for tr in res.traces]))
        file_r2s.append(mean_r2)
        progress.complete_file(idx, f.name, mean_r2)

    if named_param_dfs:
        save_combined_parameters(named_param_dfs, outdir)

    elapsed = _format_duration(time.monotonic() - progress.start_time)
    overall_r2 = float(np.mean(file_r2s)) if file_r2s else 0.0
    progress.finish(f"Done (mean R^2={overall_r2:.4f})")
    print(f"Processed {len(abf_files)} file(s) in {elapsed} (mean R^2 = {overall_r2:.4f}). Outputs saved to: {outdir}")


if __name__ == "__main__":
    main()
