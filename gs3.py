#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
BLOB DETECTION PIPELINE  v3 (with Canny → Dilation → Mask → Inpaint)

All UI widgets for steps 3‑6 now bind to the shared `self.pvars`
dictionary, so the parameters stay stable when you move between steps
and they are applied to the image immediately.
"""

import json
import math
import os
import queue
import re
import subprocess
import sys
import threading
import datetime
import tkinter as tk
from tkinter import filedialog, messagebox, ttk, scrolledtext
from viz import run_visualiser
import cv2
import numpy as np
from PIL import Image, ImageTk
from scipy import ndimage
from skimage.feature import blob_log
import pathlib
import concurrent.futures
from docx import Document
from docx.shared import Pt, Cm, Inches
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.oxml.ns import qn
from docx.oxml import OxmlElement

def _resource_path(rel_path: str) -> str:
    """
    Return an absolute path that works both when running from source
    and when the program is frozen by PyInstaller.
    """
    if getattr(sys, "frozen", False):
        # PyInstaller extracts data to a temporary folder
        base_path = sys._MEIPASS          # type: ignore[attr-defined]
    else:
        base_path = os.path.abspath(".")
    return os.path.join(base_path, rel_path)

def _user_config_path() -> pathlib.Path:
    """
    Writable location for the user‑specific config file.
    On Windows we use %APPDATA%\\BlobGUI\\config.json
    """
    appdata = pathlib.Path(os.getenv("APPDATA", pathlib.Path.home()))
    cfg_dir = appdata / "BlobGUI"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    return cfg_dir / "config.json"
# ── HELPERS ────────────────────────────────────────────────────────
def _ordered_step_name(step_id: int, tag: str) -> str:
    """Return a filename that forces alphabetical ordering according to the step number."""
    return f"{step_id:02d}_{tag}.png"


def _clamp_roi(points, shape):
    """Limit ROI points to the image dimensions (h, w)."""
    h, w = shape
    return [[min(max(x, 0), w - 1), min(max(y, 0), h - 1)] for x, y in points]


# ── DOCX REPORT HELPERS ────────────────────────────────────────────────
def _set_cell_shading(cell, hex_color: str) -> None:
    """Apply a solid background fill to a table cell (header shading)."""
    tcPr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), hex_color)
    tcPr.append(shd)


def _set_cell_border_box(cell, sz: int = 8, color: str = "808080") -> None:
    """Draw a full border around a table cell (used to fake an editable text box)."""
    tcPr = cell._tc.get_or_add_tcPr()
    borders = OxmlElement("w:tcBorders")
    for edge in ("top", "left", "bottom", "right"):
        el = OxmlElement(f"w:{edge}")
        el.set(qn("w:val"), "single")
        el.set(qn("w:sz"), str(sz))
        el.set(qn("w:space"), "0")
        el.set(qn("w:color"), color)
        borders.append(el)
    tcPr.append(borders)


def _add_labeled_value(doc, label: str, value: str) -> None:
    """Add a single 'Label : value' paragraph to the report."""
    p = doc.add_paragraph()
    run_label = p.add_run(f"{label} : ")
    run_label.bold = True
    run_label.font.size = Pt(12)
    run_value = p.add_run(value or "")
    run_value.font.size = Pt(12)


# ── COLOUR PALETTE ────────────────────────────────────────────────────
C = {
    "bg_deep":   "#1e2026",
    "bg_base":   "#282a36",
    "bg_raised": "#353b45",
    "bg_hover":  "#434758",
    "border":    "#ffffff",
    "border_hi": "#ffffff",
    "cyan":      "#00b4d8",
    "cyan_dim":  "#0077a8",
    "cyan_glow": "#48cae4",
    "amber":     "#f0a500",
    "amber_dim": "#7a5200",
    "green":     "#3fb950",
    "red":       "#f85149",
    "purple":    "#bc8cff",
    "text_hi":   "#f8f8f2",
    "text_mid":  "#d6deeb",
    "text_lo":   "#a3a7b4"
}


# ── DEFAULT PARAMETERS ────────────────────────────────────────────────
DEFAULTS = dict(
    PAD=100,
    S_MIN=51,
    S_MAX=100,
    THRESHOLD=0.35,
    OVERLAP=0.2,
    CLIP_LIMIT=10.0,
    TILE_SIZE=31,
    ALPHA=5.0,
    EPS=1e-06,
    NUM_SIGMA=10,
    CANNY_VAR=15,
    CANNY_MAXERR=0.01,
    CANNY_LO=5000,
    CANNY_HI=12000,
    CANNY_AP=7,
    CANNY_L2=True,
    DIL_SHAPE='Ellipse',
    DIL_K=5,
    DIL_I=1,
    MASK_CONN='Cross',
    MASK_ERODE=0,
    MASK_DILATE=0,
    MASK_OVERLAY=1,
    MASK_INVERT=0,
    INPAINT_METHOD='TELEA',
    INPAINT_R=50,
    ROWS=3,
    COLS=5,
    PIXEL_PER_MM=3.73,
)

MAX_STEP = 18   # steps are 0 … 18 (19 steps total)


# ── STEP DESCRIPTIONS ─────────────────────────────────────────────────
STEPS = [
    {"id": 0,  "tag": "ORIG",   "title": "Original Image",
     "desc": "Raw loaded grayscale image — no processing applied yet.",
     "params": []},
    {"id": 1,  "tag": "ROI",    "title": "ROI Selection",
     "desc": ("Draw a rectangle by click‑drag. "),
     "params": []},
    {"id": 2,  "tag": "ROT",    "title": "Rotate / Flip",
     "desc": ("Rotate the image in 90° steps or flip H / V. "
              "Changes propagate to all downstream steps."),
     "params": []},
    {"id": 3,  "tag": "INV",    "title": "Invert",
     "desc": "Pixel values inverted (255 − I).",
     "params": []},
    {"id": 4,  "tag": "CLAHE",  "title": "CLAHE",
     "desc": "Contrast‑Limited Adaptive Histogram Equalisation",
     "params": [
         dict(key="CLIP_LIMIT", label="Clip Limit", unit="",   mn=0.5, mx=50.0, res=0.1, fmt="{:.1f}"),
         dict(key="TILE_SIZE",  label="Tile Grid Size", unit="px", mn=2,   mx=60,   res=1,   fmt="{:.0f}"),
     ]},
    {"id": 5,  "tag": "CANNY",  "title": "Canny Edge",
     "desc": "Variance‑based smoothing + Canny edge detection.",
     "params": [
         dict(key="CANNY_VAR",    label="Variance (σ²)",          mn=0.01,  mx=80.0,  res=0.01, fmt="{:.2f}"),
         dict(key="CANNY_MAXERR",label="Max error (kernel cutoff)",mn=0.001, mx=0.5,   res=0.001,fmt="{:.3f}"),
         dict(key="CANNY_LO",    label="Lower threshold",       mn=0,     mx=10000,   res=1,    fmt="{:.0f}"),
         dict(key="CANNY_HI",    label="Upper threshold",       mn=0,     mx=15000,   res=1,    fmt="{:.0f}"),
         dict(key="CANNY_AP",    label="Aperture (3/5/7)",      mn=3,     mx=7,     res=2,    fmt="{:.0f}"),
         dict(key="CANNY_L2",    label="L2 gradient",          type="check"),
     ]},
    {"id": 6,  "tag": "DIL",    "title": "Dilation",
     "desc": "Thickens edges to close small gaps before hole‑filling.",
     "params": [
         dict(key="DIL_SHAPE", label="Kernel shape", type="radio",
              options=[("Rect", "Rect"), ("Ellipse", "Ellipse"), ("Cross", "Cross")]),
         dict(key="DIL_K",     label="Kernel size (odd)",    mn=1, mx=31,  res=2, fmt="{:.0f}"),
         dict(key="DIL_I",     label="Iterations",          mn=1, mx=20,  res=1, fmt="{:.0f}"),
     ]},
    {"id": 7,  "tag": "MASK",   "title": "Mask – Binary Fill Hole",
     "desc": ("Fills every enclosed region automatically. "),
     "params": [
         dict(key="MASK_CONN",   label="Connectivity", type="radio",
              options=[("Cross (4‑conn)", "Cross"), ("Square (8‑conn)", "Square")]),
         dict(key="MASK_ERODE",  label="Erode iterations",    mn=0, mx=20, res=1, fmt="{:.0f}"),
         dict(key="MASK_DILATE", label="Dilate iterations",   mn=0, mx=20, res=1, fmt="{:.0f}"),
         dict(key="MASK_OVERLAY",label="Show overlay (green)",type="check"),
         dict(key="MASK_INVERT", label="Invert mask",        type="check"),
     ]},
    {"id": 8,  "tag": "INPAINT","title": "Inpaint",
     "desc": "Fill the masked region (Fast‑Marching = TELEA or Navier‑Stokes).",
     "params": [
         dict(key="INPAINT_METHOD", label="Method", type="radio",
              options=[("Fast Marching (TELEA)", "TELEA"),
                       ("Navier‑Stokes (NS)", "NS")]),
         dict(key="INPAINT_R",      label="Inpaint radius (px)", mn=1, mx=500, res=1, fmt="{:.0f}"),
     ]},
    {"id": 9,  "tag": "PAD",    "title": "Padding",
     "desc": "Adds a white border to prevent edge.",
     "params": [dict(key="PAD", label="Pad Size", unit="px", mn=10, mx=200, res=1, fmt="{:.0f}")]},
    {"id":10,  "tag": "INV2",   "title": "Invert (again)",
     "desc": "Second inversion – restores original polarity after padding.",
     "params": []},
    {"id":11,  "tag": "CLAHE2", "title": "CLAHE (again)",
     "desc": "Second CLAHE pass on the padded image.",
     "params": [
         dict(key="CLIP_LIMIT", label="Clip Limit", unit="",   mn=0.5, mx=50.0, res=0.1, fmt="{:.1f}"),
         dict(key="TILE_SIZE",  label="Tile Grid Size", unit="px", mn=2,   mx=60,   res=1,   fmt="{:.0f}"),
     ]},
    {"id":12,  "tag": "INT",    "title": "Integral Image",
     "desc": "Summed‑area table enables O(1)",
     "params": []},
    {"id":13,  "tag": "BOX",    "title": "Box Filtering",
     "desc": "Mean‑intensity box filters at every scale",
     "params": [
         dict(key="S_MIN", label="S MIN", unit="px", mn=5,  mx=150, res=2, fmt="{:.0f}"),
         dict(key="S_MAX", label="S MAX", unit="px", mn=10, mx=300, res=2, fmt="{:.0f}"),
     ]},
    {"id":14,  "tag": "BLOB",   "title": "Blob Filter",
     "desc": "Directional gradient filter amplifying blob",
     "params": [dict(key="ALPHA", label="Alpha", unit="", mn=0.5, mx=50.0, res=0.5, fmt="{:.1f}")]},
    {"id":15,  "tag": "SEL",    "title": "Scale Selection",
     "desc": "Per‑pixel maximum response across all scales",
     "params": []},
    {"id":16,  "tag": "NORM",   "title": "Normalise",
     "desc": "Response map rescaled to [0, 1] ",
     "params": []},
    {"id":17,  "tag": "LOG",    "title": "LoG Detection",
     "desc": "scikit‑image blob_log locates blobs",
     "params": [
         dict(key="THRESHOLD", label="Threshold", unit="", mn=0.05, mx=1.0, res=0.05, fmt="{:.2f}"),
         dict(key="OVERLAP",   label="Overlap",   unit="", mn=0.0,  mx=1.0, res=0.05, fmt="{:.2f}"),
         dict(key="NUM_SIGMA", label="Num Sigma", unit="", mn=3,    mx=30,  res=1,    fmt="{:.0f}"),
     ]},
    {"id":18,  "tag": "OUT",    "title": "Final Detections",
     "desc": "Blobs overlaid on processed image. Red circle = boundary ",
     "params": []},
]

# ── STEP RUNNERS ──────────────────────────────────────────────────────
def run_step0(state, p):
    """Step 0 – Original image."""
    return state["img0"]


def run_step1(state, p):
    """Step 1 – ROI selection (rectangular)."""
    img = state["img0"]
    rect = state.get("roi_rect")          # [(x1,y1),(x2,y2)] or None

    vis = cv2.cvtColor(img.astype(np.uint8), cv2.COLOR_GRAY2BGR)

    if rect:
        (x1, y1), (x2, y2) = rect
        cv2.rectangle(vis, (x1, y1), (x2, y2), (0, 255, 0), 2)

        mask = np.zeros(img.shape[:2], dtype=np.uint8)
        cv2.rectangle(mask, (x1, y1), (x2, y2), 255, -1)
        masked = cv2.bitwise_and(img, img, mask=mask)
        roi_img = masked[y1:y2, x1:x2]
    else:
        roi_img = img.copy()

    state["roi_image"] = roi_img
    return vis


def run_step2(state, p):
    """Step 2 – Rotate / Flip."""
    img = state.get("roi_image", state["img0"]).copy()
    rot = state.get("rotation", 0) % 360
    fh  = state.get("flip_h",   False)
    fv  = state.get("flip_v",   False)

    if rot == 90:
        img = cv2.rotate(img, cv2.ROTATE_90_CLOCKWISE)
    elif rot == 180:
        img = cv2.rotate(img, cv2.ROTATE_180)
    elif rot == 270:
        img = cv2.rotate(img, cv2.ROTATE_90_COUNTERCLOCKWISE)
    if fh:
        img = cv2.flip(img, 1)
    if fv:
        img = cv2.flip(img, 0)

    state["processed"] = img
    return img


def run_step3_inv(state, p):
    """Step 3 – Invert (first stage)."""
    src = state.get("processed", state["img0"])
    inv = 255 - src
    state["inverted"] = inv
    return inv


def run_step4_clahe(state, p):
    """Step 4 – CLAHE (first stage)."""
    clahe = cv2.createCLAHE(
        clipLimit=float(p["CLIP_LIMIT"]),
        tileGridSize=(int(p["TILE_SIZE"]),) * 2,
    )
    img = state.get("inverted")
    out = clahe.apply(img).astype(np.uint8)
    state["clahe"] = out
    return out


def run_step5(state, p):
    """Canny edge detection (variance‑based smoothing)."""
    gray = state["clahe"] if "processed" in state else state["img0"]
    variance = max(1e-4, p["CANNY_VAR"])
    sigma = math.sqrt(variance)
    max_error = max(1e-6, p["CANNY_MAXERR"])
    half = sigma * math.sqrt(-2.0 * math.log(max_error))
    ksize = 2 * int(math.ceil(half)) + 1
    ksize = max(3, ksize if ksize % 2 == 1 else ksize + 1)
    ksize = min(ksize, 31)

    smoothed = cv2.GaussianBlur(gray, (ksize, ksize), sigma)

    lo = int(p["CANNY_LO"])
    hi = int(p["CANNY_HI"])
    ap = int(p["CANNY_AP"])
    ap = ap if ap % 2 == 1 else ap + 1
    ap = max(3, min(7, ap))
    l2 = bool(p["CANNY_L2"])

    edges = cv2.Canny(smoothed, lo, hi,
                     apertureSize=ap, L2gradient=l2)

    state["edges"] = edges
    return edges


def run_step6(state, p):
    """Thickens edges to close small gaps."""
    if state.get("edges") is None:
        return None
    shape_map = {"Rect": cv2.MORPH_RECT,
                 "Ellipse": cv2.MORPH_ELLIPSE,
                 "Cross": cv2.MORPH_CROSS}
    shape = shape_map.get(p["DIL_SHAPE"], cv2.MORPH_ELLIPSE)
    k = int(p["DIL_K"])
    k = k if k % 2 == 1 else k + 1
    k = max(1, k)
    iters = int(p["DIL_I"])
    kern = cv2.getStructuringElement(shape, (k, k))
    dilated = cv2.dilate(state["edges"], kern, iterations=iters)
    state["dilated"] = dilated
    return dilated


def run_step7(state, p):
    """Binary fill‑hole + optional post‑fill morphology."""
    if state.get("dilated") is None:
        return None
    binary = state["dilated"] > 0
    struct = (np.ones((3, 3), dtype=bool) if p["MASK_CONN"] == "Square"
              else ndimage.generate_binary_structure(2, 1))
    filled = (ndimage.binary_fill_holes(binary, structure=struct)
              .astype(np.uint8) * 255)

    en = int(p["MASK_ERODE"])
    dn = int(p["MASK_DILATE"])
    if en > 0:
        ke = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
        filled = cv2.erode(filled, ke, iterations=en)
    if dn > 0:
        kd = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
        filled = cv2.dilate(filled, kd, iterations=dn)

    if p["MASK_INVERT"]:
        filled = cv2.bitwise_not(filled)

    state["mask"] = filled
    if p["MASK_OVERLAY"]:
        disp = cv2.cvtColor(filled, cv2.COLOR_GRAY2RGB)
        disp[state["dilated"] > 0] = [80, 220, 130]
        return disp
    else:
        return filled


def run_step8(state, p):
    """Inpaint the masked region."""
    if state.get("mask") is None:
        return None
    img = state.get("processed", state["img0"])
    method = cv2.INPAINT_TELEA if p["INPAINT_METHOD"] == "TELEA" else cv2.INPAINT_NS
    radius = int(p["INPAINT_R"])
    inpainted = cv2.inpaint(img, state["mask"], radius, method)
    state["inpainted"] = inpainted
    return cv2.cvtColor(inpainted, cv2.COLOR_BGR2RGB)


def run_step9(state, p):
    src = state.get("inpainted", state["processed"])
    if src.ndim == 3:
        src = cv2.cvtColor(src, cv2.COLOR_BGR2GRAY)
    pad = int(p["PAD"])
    padded = cv2.copyMakeBorder(src, pad, pad, pad, pad,
                                cv2.BORDER_CONSTANT, value=255)
    state["padded"] = padded
    state["PAD"]    = pad
    return padded


def run_step10_inv(state, p):
    """Step 10 – Invert (second stage)."""
    src = state.get("padded")
    inv = 255 - src
    state["inverted2"] = inv
    return inv


def run_step11_clahe(state, p):
    """Step 11 – CLAHE (second stage)."""
    clahe = cv2.createCLAHE(
        clipLimit=float(p["CLIP_LIMIT"]),
        tileGridSize=(int(p["TILE_SIZE"]),) * 2,
    )
    img = state.get("inverted2")
    out = clahe.apply(img).astype(np.uint8)
    state["clahe2"] = out
    return out


def run_step12(state, p):
    integral = cv2.integral(state["clahe2"])
    state["integral"] = integral
    return cv2.normalize(integral, None, 0, 255, cv2.NORM_MINMAX).astype(np.uint8)


def run_step13(state, p):
    s_min = int(p["S_MIN"]); s_max = int(p["S_MAX"])
    if s_min >= s_max:
        s_min = max(3, s_max - 2)
    integral = state["integral"]
    H, W = state["padded"].shape
    scales = list(range(s_min, s_max + 1, 2)) or [s_min]
    box_images = {}
    valid_scales = []              # only scales that were actually computed
    for S in scales:
        half = S // 2
        if half + 1 > H - half or half + 1 > W - half:
            continue
        # Four corners of the S x S window whose top-left pixel is (i, j)
        A  = integral[S:,  S:]     # I[i+S, j+S]
        B  = integral[S:,  :-S]    # I[i+S, j  ]
        C2 = integral[:-S, S:]     # I[i,   j+S]
        D  = integral[:-S, :-S]    # I[i,   j  ]
        r, c = A.shape             # (H-S+1, W-S+1): every valid window
        m  = (A - B - C2 + D) / (S * S)
        pb = np.zeros((H, W), dtype=np.float32)
        pb[half:half+r, half:half+c] = m   # centre of the window (odd S)
        box_images[S] = pb
        valid_scales.append(S)
    state["box_images"] = box_images
    state["scales"]     = valid_scales
    if not box_images:
        return state["padded"]
    Sm = valid_scales[len(valid_scales) // 2]
    return cv2.normalize(box_images[Sm], None, 0, 255, cv2.NORM_MINMAX).astype(np.uint8)


def run_step14(state, p):
    alpha      = float(p["ALPHA"]); eps = 1e-6
    box_images = state.get("box_images", {})
    scales     = state.get("scales", [])
    if not box_images:
        return state["padded"]
    H, W = state["padded"].shape
    blob_maps = {}
    for S in scales:
        r0=box_images[S][S:-S,S:-S];  r4=box_images[S][S:-S,:-2*S];  r8=box_images[S][S:-S,2*S:]
        r2=box_images[S][:-2*S,S:-S]; r6=box_images[S][2*S:,S:-S]
        r1=box_images[S][:-2*S,:-2*S];r5=box_images[S][2*S:,2*S:]
        r3=box_images[S][:-2*S,2*S:]; r7=box_images[S][2*S:,:-2*S]
        mr=min(r0.shape[0],r4.shape[0],r8.shape[0],r2.shape[0],r6.shape[0])
        mc=min(r0.shape[1],r4.shape[1],r8.shape[1],r2.shape[1],r6.shape[1])
        r0,r4,r8,r2,r6 = (x[:mr,:mc] for x in (r0,r4,r8,r2,r6))
        r1,r5,r3,r7    = (x[:mr,:mc] for x in (r1,r5,r3,r7))
        gh  = r0-np.maximum(r4,r8); gv  = r0-np.maximum(r2,r6)
        gld = r0-np.maximum(r1,r5); grd = r0-np.maximum(r3,r7)
        L1=(np.minimum(np.abs(gh), np.abs(gv)) /
            (np.maximum(np.abs(gh), np.abs(gv))+eps))**alpha
        L2=(np.minimum(np.abs(gld), np.abs(grd))/
            (np.maximum(np.abs(gld), np.abs(grd))+eps))**alpha
        f=np.zeros((H,W),dtype=np.float32)
        f[S:S+mr,S:S+mc]=(gh+gv)*L1+(gld+grd)*L2
        blob_maps[S]=f
    state["blob_maps"]=blob_maps
    if not blob_maps:
        return state["padded"]
    Sm = scales[len(scales)//2]
    bm = blob_maps.get(Sm, list(blob_maps.values())[0])
    return cv2.normalize(bm, None, 0, 255, cv2.NORM_MINMAX).astype(np.uint8)


def run_step15(state, p):
    blob_maps = state.get("blob_maps", {}); scales = state.get("scales", [])
    if not blob_maps:
        return state["padded"]
    H, W = state["padded"].shape
    fr = np.zeros((H, W), dtype=np.float32)
    for S in scales:
        if S in blob_maps:
            mask = blob_maps[S] > fr
            fr[mask] = blob_maps[S][mask]
    state["final_response"] = fr
    return cv2.normalize(fr, None, 0, 255, cv2.NORM_MINMAX).astype(np.uint8)


def run_step16(state, p):
    fr = state.get("final_response", state["padded"].astype(np.float32))
    bn = fr / (fr.max() + 1e-6)
    state["blob_norm"] = bn
    return (bn * 255).astype(np.uint8)


def run_step17(state, p):
    bn = state.get("blob_norm")
    if bn is None:
        return state["padded"]
    blobs = blob_log(
        bn,
        min_sigma=(int(p["S_MIN"]) / 2) / np.sqrt(2),
        max_sigma=(int(p["S_MAX"]) / 2) / np.sqrt(2),
        num_sigma=int(p["NUM_SIGMA"]),
        threshold=float(p["THRESHOLD"]),
        overlap=float(p["OVERLAP"]),
    )
    state["blobs"] = blobs
    vis = cv2.cvtColor(state["padded"].astype(np.uint8), cv2.COLOR_GRAY2BGR)
    for y, x, sigma in blobs:
        r = int(sigma * np.sqrt(2))
        cv2.circle(vis, (int(x), int(y)), r, (0, 0, 255), 2)
        cv2.circle(vis, (int(x), int(y)), 2, (0, 255, 0), 3)
    return vis


def run_step18(state, p):
    blobs = state.get("blobs", np.empty((0, 3)))
    pad   = state.get("PAD", 0)
    base  = state.get("processed", state["img0"])
    if base.ndim == 3:
        vis = base.copy()
    else:
        vis = cv2.cvtColor(base.astype(np.uint8), cv2.COLOR_GRAY2BGR)
    for y, x, sigma in blobs:
        r  = int(sigma * np.sqrt(2))
        xi = int(x - pad); yi = int(y - pad)
        if 0 <= xi < vis.shape[1] and 0 <= yi < vis.shape[0]:
            cv2.circle(vis, (xi, yi), r, (0, 0, 255), 2)
            cv2.circle(vis, (xi, yi), 2, (0, 255, 0), 3)
    return vis


STEP_RUNNERS = [
    run_step0, run_step1, run_step2, run_step3_inv, run_step4_clahe,
    run_step5, run_step6, run_step7, run_step8, run_step9,
    run_step10_inv, run_step11_clahe, run_step12, run_step13,
    run_step14, run_step15, run_step16, run_step17, run_step18,
]

# ── PARAMETER ROW (simple numeric sliders) ─────────────────────────────
class ParamRow(tk.Frame):
    def __init__(self, master, meta, param_vars, on_change, **kw):
        super().__init__(master, bg=C["bg_base"], **kw)
        self.meta = meta; self.key = meta["key"]
        self.res  = meta["res"]; self.fmt = meta["fmt"]
        self.var  = param_vars[self.key]; self.on_change = on_change

        cb = tk.Frame(self, bg=C["border_hi"]); cb.pack(fill="x", padx=12, pady=6)
        card = tk.Frame(cb, bg=C["bg_raised"]); card.pack(fill="x", padx=1, pady=1)

        hdr = tk.Frame(card, bg=C["bg_raised"]); hdr.pack(fill="x", padx=10, pady=(9, 3))
        pill = tk.Frame(hdr, bg=C["cyan"]); pill.pack(side="left")
        tk.Label(pill, text=f"  {meta['label'].upper()}  ",
                 bg=C["cyan"], fg=C["bg_deep"], font=("Ubuntu", 8, "bold"), pady=2).pack()
        unit = meta.get("unit", "")
        if unit:
            tk.Label(hdr, text=f" {unit}", bg=C["bg_raised"], fg=C["text_lo"],
                     font=("Ubuntu", 8)).pack(side="left")
        hint = f"RANGE  {meta['mn']:{meta['fmt']}} – {meta['mx']:{meta['fmt']}}  |  STEP {meta['res']:{meta['fmt']}}"
        tk.Label(hdr, text=hint, bg=C["bg_raised"], fg=C["text_lo"],
                 font=("DejaVu Sans Mono", 8)).pack(side="right")

        srow = tk.Frame(card, bg=C["bg_raised"]); srow.pack(fill="x", padx=10, pady=(2, 2))
        tk.Button(srow, text="▼", width=3, bg=C["bg_hover"], fg=C["red"],
                  activebackground=C["border_hi"], activeforeground=C["red"],
                  relief="flat", bd=0, cursor="hand2",
                  font=("Ubuntu", 8, "bold"),
                  command=self._step_down).pack(side="left", padx=(0, 4))
        self.scale = tk.Scale(srow, from_=meta["mn"], to=meta["mx"], resolution=meta["res"],
                              orient="horizontal", showvalue=0, variable=self.var,
                              bg=C["bg_raised"], fg=C["cyan"], troughcolor=C["bg_hover"],
                              highlightthickness=1, highlightbackground=C["border_hi"],
                              highlightcolor=C["cyan"], sliderrelief="raised",
                              sliderlength=18, width=12, activebackground=C["cyan_glow"],
                              command=self._on_slider)
        self.scale.pack(side="left", fill="x", expand=True)
        tk.Button(srow, text="▲", width=3, bg=C["bg_hover"], fg=C["green"],
                  activebackground=C["border_hi"], activeforeground=C["green"],
                  relief="flat", bd=0, cursor="hand2",
                  font=("Ubuntu", 8, "bold"),
                  command=self._step_up).pack(side="left", padx=(4, 0))

        vrow = tk.Frame(card, bg=C["bg_raised"]); vrow.pack(fill="x", padx=10, pady=(0, 10))
        ew = tk.Frame(vrow, bg=C["amber_dim"]); ew.pack(side="left")
        self.entry_var = tk.StringVar(value=self._fmt(self.var.get()))
        self.entry = tk.Entry(ew, textvariable=self.entry_var, width=10, justify="center",
                              bg=C["bg_deep"], fg=C["amber"], insertbackground=C["amber"],
                              relief="flat", bd=4, font=("DejaVu Sans Mono", 11, "bold"))
        self.entry.pack()
        tk.Label(vrow, text="   PRESS  ENTER  TO APPLY", bg=C["bg_raised"],
                 fg=C["text_lo"], font=("Ubuntu", 8)).pack(side="left")
        self.entry.bind("<Return>",   self._on_entry)
        self.entry.bind("<FocusOut>", self._on_entry)
        self._trace_id = self.var.trace_add("write", self._sync_entry)

    def _fmt(self, v): return f"{v:{self.fmt}}"
    def _on_slider(self, _=None):
        self.entry_var.set(self._fmt(self.var.get())); self.on_change()
    def _on_entry(self, _=None):
        try:
            v = float(self.entry_var.get().strip())
            v = max(self.meta["mn"], min(self.meta["mx"], v))
            self.var.trace_remove("write", self._trace_id)
            self.var.set(round(v, 8))
            self._trace_id = self.var.trace_add("write", self._sync_entry)
            self.entry_var.set(self._fmt(self.var.get()))
            self.scale.set(self.var.get()); self.on_change()
        except ValueError:
            self.entry_var.set(self._fmt(self.var.get()))
    def _step_up(self):
        v = min(self.meta["mx"], self.var.get() + self.res)
        self.var.set(round(v, 8)); self.on_change()
    def _step_down(self):
        v = max(self.meta["mn"], self.var.get() - self.res)
        self.var.set(round(v, 8)); self.on_change()
    def _sync_entry(self, *_):
        self.entry_var.set(self._fmt(self.var.get()))


# ── PARAMETER CONTROL (slider / radio / check) ────────────────────────
class ParamControl(tk.Frame):
    """
    Generic UI element for a single pipeline parameter.
    Handles three kinds:
        * "scale"  – a slider + entry + ▲/▼ buttons (default)
        * "radio"  – a group of Radiobuttons
        * "check"  – a single Checkbutton
    All widgets bind to the shared tk.Variable stored in self.pvars[key].
    """
    def __init__(self, master, meta, pvars, on_change, **kw):
        super().__init__(master, bg=C["bg_raised"], **kw)
        self.meta = meta
        self.key  = meta["key"]
        self.pvars = pvars
        self.on_change = on_change

        if meta.get("type") == "check":
            var = pvars[self.key]
            tk.Checkbutton(
                self, text=meta["label"], variable=var,
                bg=C["bg_raised"], fg=C["text_mid"],
                selectcolor=C["bg_base"],
                command=self._trigger
            ).pack(anchor="w", padx=10, pady=4)
            return

        if meta.get("type") == "radio":
            var = pvars[self.key]
            tk.Label(self, text=meta["label"], bg=C["bg_raised"],
                     fg=C["text_mid"]).pack(anchor="w", padx=10, pady=(6, 2))
            for txt, val in meta["options"]:
                tk.Radiobutton(
                    self, text=txt, variable=var, value=val,
                    bg=C["bg_raised"], fg=C["text_mid"],
                    selectcolor=C["bg_base"],
                    command=self._trigger
                ).pack(anchor="w", padx=20, pady=1)
            if all(k in meta for k in ("mn", "mx", "res")):
                self._add_range_label()
            return

        var = pvars[self.key]
        mn, mx, step = meta["mn"], meta["mx"], meta["res"]
        fmt = meta.get("fmt", "{:.2f}")

        tk.Label(self, text=meta["label"], bg=C["bg_raised"],
                 fg=C["text_mid"]).pack(anchor="w", padx=10, pady=(6, 2))

        row = tk.Frame(self, bg=C["bg_raised"])
        row.pack(fill="x", padx=10, pady=2)

        tk.Button(row, text="▼", width=3, bg=C["bg_hover"], fg=C["red"],
                  activebackground=C["border_hi"], activeforeground=C["red"],
                  relief="flat", bd=0, cursor="hand2",
                  font=("Ubuntu", 8, "bold"),
                  command=self._step_down).pack(side="left", padx=(0, 4))

        self.scale = tk.Scale(row, from_=mn, to=mx, resolution=step,
                             orient="horizontal", showvalue=0, variable=var,
                             bg=C["bg_raised"], fg=C["cyan"],
                             troughcolor=C["bg_hover"],
                             highlightthickness=1, highlightbackground=C["border_hi"],
                             highlightcolor=C["cyan"], sliderrelief="raised",
                             sliderlength=18, width=12,
                             activebackground=C["cyan_glow"],
                             command=lambda _: self._trigger())
        self.scale.pack(side="left", fill="x", expand=True)

        tk.Button(row, text="▲", width=3, bg=C["bg_hover"], fg=C["green"],
                  activebackground=C["border_hi"], activeforeground=C["green"],
                  relief="flat", bd=0, cursor="hand2",
                  font=("Ubuntu", 8, "bold"),
                  command=self._step_up).pack(side="left", padx=(4, 0))

        entry_var = tk.StringVar(value=fmt.format(var.get()))
        entry = tk.Entry(
            row, textvariable=entry_var, width=8, justify="center",
            bg=C["bg_deep"], fg=C["amber"], insertbackground=C["amber"],
            relief="flat", bd=4, font=("DejaVu Sans Mono", 11, "bold")
        )
        entry.pack(side="right", padx=4)

        def sync_entry(*_):
            entry_var.set(fmt.format(var.get()))
            self._trigger()

        var.trace_add("write", sync_entry)

        def on_entry(event=None):
            try:
                v = float(entry_var.get())
                v = max(mn, min(mx, v))
                var.set(round(v, 8))
            except ValueError:
                entry_var.set(fmt.format(var.get()))

        entry.bind("<Return>", on_entry)
        entry.bind("<FocusOut>", on_entry)

        self._add_range_label()

    def _add_range_label(self):
        mn = self.meta.get("mn")
        mx = self.meta.get("mx")
        step = self.meta.get("res")
        if mn is None or mx is None or step is None:
            return
        fmt = self.meta.get("fmt", "{:.2f}")
        txt = f"range: {fmt.format(mn)} – {fmt.format(mx)}  (step {fmt.format(step)})"
        tk.Label(self, text=txt, bg=C["bg_raised"], fg=C["text_lo"],
                 font=("DejaVu Sans Mono", 8)).pack(anchor="w", padx=12, pady=(2, 4))

    def _trigger(self):
        self.on_change()

    def _step_up(self):
        v = min(self.meta["mx"], self.pvars[self.key].get() + self.meta["res"])
        self.pvars[self.key].set(round(v, 8))
        self._trigger()

    def _step_down(self):
        v = max(self.meta["mn"], self.pvars[self.key].get() - self.meta["res"])
        self.pvars[self.key].set(round(v, 8))
        self._trigger()


# ── MAIN GUI CLASS ─────────────────────────────────────────────────────
class BlobGUI(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("DEFECT DETECTION")
        self.configure(bg=C["bg_deep"])
        self.resizable(True, True)
        self.minsize(1020, 680)

        # core state
        self.img0        = None
        self.state       = {}
        self.step_cache  = {}
        self.current     = 0
        self._current_pil = None
        self.pvars = {k: self._make_tk_var(v) for k, v in DEFAULTS.items()}

#        self.project_var = tk.StringVar(value="Tangential Shots")   # default project 
        self.film_type_var = tk.StringVar(value="Tangential Shots")      
        self.project_name_var = tk.StringVar(value="")         
        self.logged_in   = False
        self.config_path: str | None = None

        # ROI state
        self.roi_rect    = None
        self._temp_rect_id = None

        # rotation / flip
        self.rotation    = 0
        self.flip_h      = False
        self.flip_v      = False

        # canvas scaling
        self._img_scale  = 1.0
        self._img_offset = (0, 0)

        # message queue
        self._msg_queue  = queue.Queue()
        self._poll_queue()

        # shortcut state
        self._ctrl_down   = False
        self._ab_pressed  = set()
        self.bind_all("<KeyPress>",  self._on_key_press)
        self.bind_all("<KeyRelease>",self._on_key_release)
        self._progress_current = 0            # highest step already shown
        # UI
#        self._build_global_topbar()
        # ---- hide the notebook tab bar ---------------------------------
        style = ttk.Style()
        style.layout("Hidden.TNotebook.Tab", [])          # no tabs at all
        style.configure("Hidden.TNotebook", tabposition='n')
        # ----------------------------------------------------------------
        self.nb = ttk.Notebook(self, style="Hidden.TNotebook")
        self.nb.pack(fill="both", expand=True)
        self.nb.bind("<<NotebookTabChanged>>", self._on_tab_changed)

        self.tab1 = tk.Frame(self.nb, bg=C["bg_deep"])
        self.tab2 = tk.Frame(self.nb, bg=C["bg_deep"])

        self.nb.add(self.tab2,text="DEFECT DETECTION")

        # folder path variables (must exist before building tab2)
        self.folder_path   = tk.StringVar()
        self.output_folder = tk.StringVar()
        self.report_path   = tk.StringVar()   # path of the last generated report

        self._build_tab1(self.tab1)
        self._build_tab2(self.tab2)
        self._init_progress_ui(self.tab2)
        self._init_log_ui(self.tab2) 
        # optional logo – load via helper so it works in a frozen exe
        logo_path = _resource_path("logo.png")
        if os.path.isfile(logo_path):
            logo_img = Image.open(logo_path).convert("RGBA")
            logo_img = logo_img.resize((35, 35), Image.LANCZOS)
            self._corner_photo = ImageTk.PhotoImage(logo_img)
            self._corner_lbl = tk.Label(
                self, image=self._corner_photo,
                bg=C["bg_deep"], borderwidth=0)
            self._corner_lbl.place(relx=1.0, rely=0.0, anchor="ne", x=-9, y=6)

        self._last_params = {}
        self._stop_event   = threading.Event()
        self._batch_thread = None

        # watermark
        self._watermark = tk.Label(
            self, text="Designed & Developed by DAIV,RCI",
            bg=C["bg_base"], fg=C["text_mid"],
            font=("Bold", 15), pady=6)
        self._watermark.pack(side="bottom", fill="x")

    def _build_layout_controls(self, parent):
        frm = tk.Frame(parent, bg=C["bg_base"])
        frm.pack(fill="x", padx=20, pady=(0, 8))


        # path to visualiser script (now a separate file)
#        self._viz_script = os.path.join(os.path.dirname(__file__), "viz.py")
    def _build_tab1_topbar(self, parent):
        """Create the top‑bar (login button, blob counter, etc.) inside Tab 1."""
        bar  = tk.Frame(parent, bg=C["bg_base"])
        bar.pack(fill="x")
        left = tk.Frame(bar, bg=C["bg_base"]);  left.pack(side="left", padx=16, pady=10)

        self.login_btn = tk.Button(
            left, text="Login",
            command=self._show_login_dialog,
            bg=C["amber"], fg=C["bg_deep"],
            activebackground=C["amber_dim"],
            relief="flat", cursor="hand2",
            font=("Ubuntu", 10, "bold"))
        # not packed yet – will be packed after a successful login

        right = tk.Frame(bar, bg=C["bg_base"]); right.pack(side="right", padx=16, pady=8)
        badge = tk.Frame(right, bg=C["bg_raised"],
                         highlightbackground=C["border_hi"], highlightthickness=1)
        badge.pack(side="left", padx=(0, 14))
        self._global_blob_lbl = tk.Label(badge, text="", bg=C["bg_raised"], fg=C["cyan"],
                                         font=("DejaVu Sans Mono", 12, "bold"), pady=3)
        self._global_blob_lbl.pack()


    # -----------------------------------------------------------------
    # MODIFY: build Tab 1 – insert the top‑bar at the very top of the tab.
    # -----------------------------------------------------------------
    def _build_tab1(self, parent):
        # *** NEW CALL ***
        self._build_tab1_topbar(parent)          # <-- add the top‑bar inside Tab 1

        self._build_titlebar(parent); self._hsep(parent)
        self._build_info_bar(parent); self._hsep(parent)
        self._build_content(parent);  self._hsep(parent)
        self._build_navbar(parent)
        self.after(50, self._draw_empty_canvas)
    # ── GLOBAL TOP BAR ───────────────────────────────────────────────────
    def _build_global_topbar(self):
        bar  = tk.Frame(self, bg=C["bg_base"]); bar.pack(fill="x")
        left = tk.Frame(bar, bg=C["bg_base"]);  left.pack(side="left", padx=16, pady=10)

        self.login_btn = tk.Button(
            left, text="Login",
            command=self._show_login_dialog,
            bg=C["amber"], fg=C["bg_deep"],
            activebackground=C["amber_dim"],
            relief="flat", cursor="hand2",
            font=("Ubuntu", 10, "bold"))
        # not packed yet

        right = tk.Frame(bar, bg=C["bg_base"]); right.pack(side="right", padx=16, pady=8)
        badge = tk.Frame(right, bg=C["bg_raised"],
                         highlightbackground=C["border_hi"], highlightthickness=1)
        badge.pack(side="left", padx=(0, 14))
        self._global_blob_lbl = tk.Label(badge, text="", bg=C["bg_raised"], fg=C["cyan"],
                                         font=("DejaVu Sans Mono", 12, "bold"), pady=3)
        self._global_blob_lbl.pack()
        
    # ── LOGIN DIALOG ─────────────────────────────────────────────────────
    def _show_login_dialog(self):
        dlg = tk.Toplevel(self); dlg.title("Login")
        dlg.transient(self); dlg.grab_set()
        dlg.configure(bg=C["bg_base"]); dlg.resizable(False, False)
        self._login_dialog = dlg
        pad = dict(padx=12, pady=8)
        tk.Label(dlg, text="Username:", bg=C["bg_base"], fg=C["text_hi"],
                 font=("Ubuntu", 10)).grid(row=0, column=0, sticky="e", **pad)
        user_e = tk.Entry(dlg, bg=C["bg_deep"], fg=C["text_hi"],
                          insertbackground=C["text_hi"])
        user_e.grid(row=0, column=1, **pad)
        tk.Label(dlg, text="Password:", bg=C["bg_base"], fg=C["text_hi"],
                 font=("Ubuntu", 10)).grid(row=1, column=0, sticky="e", **pad)
        pass_e = tk.Entry(dlg, show="*", bg=C["bg_deep"], fg=C["text_hi"],
                          insertbackground=C["text_hi"])
        pass_e.grid(row=1, column=1, **pad)

        def attempt():
            if user_e.get().strip() == "admin" and pass_e.get().strip() == "admin":
                self.logged_in = True; self._login_success(); dlg.destroy()
            else:
                messagebox.showerror("Login failed", "Invalid credentials.", parent=dlg)

        tk.Button(dlg, text="Login", command=attempt,
                  bg=C["cyan"], fg=C["bg_deep"], activebackground=C["cyan_glow"],
                  relief="flat", cursor="hand2",
                  font=("Ubuntu", 10, "bold")).grid(row=2, column=0, columnspan=2, pady=12)
        # Pressing **Enter** in either entry triggers the same login attempt
        user_e.bind("<Return>", lambda e: attempt())
        pass_e.bind("<Return>", lambda e: attempt())
        dlg.wait_window()

    def _login_success(self):
        if not any(self.nb.tab(i, "text") == "Single Image"
                   for i in range(self.nb.index("end"))):
            self.nb.insert(0, self.tab1, text="Single Image")
            self.nb.select(self.tab1)   # show it immediately
        self.login_btn.config(text="Logout", command=self._logout)
        self.login_btn.pack(side="left", padx=(0, 12))
        self._log("--Login successful--")

    def _logout(self):
        self.logged_in = False
        for i in range(self.nb.index("end")):
            if self.nb.tab(i, "text") == "Single Image":
                self.nb.forget(i); break
        self.login_btn.pack_forget()
        self.login_btn.config(text="Login", command=self._show_login_dialog)
        self._log("Logged out – only batch and 3D tabs visible.")

    # ── LOGGING ───────────────────────────────────────────────────────────
    def _log(self, msg):
        """
        Insert *msg* into the GUI log widget.
        This method is called from the message‑queue thread, so it runs in the
        main Tkinter thread and is safe to touch widgets.
        """
        if hasattr(self, "log_text"):
            self.log_text.configure(state="normal")
            self.log_text.insert(tk.END, f"{msg}\n")
            self.log_text.see(tk.END)          # auto‑scroll
            self.log_text.configure(state="disabled")
        else:
            # Fallback – should never happen, but keep a safety net
            print(msg)
    # ── MESSAGE QUEUE POLLING ─────────────────────────────────────────────
    def _poll_queue(self):
        try:
            while True:
                item = self._msg_queue.get_nowait()
                if isinstance(item, tuple):
                    typ = item[0]
                    if typ == "PROGRESS_START":
                        total = item[1]
                        self.progress_bar["maximum"] = total
                        self.progress_bar["value"] = 0
                        self.progress_label.config(text="0%")
                        self.progress_frame.pack(fill="x", padx=20, pady=(12, 0))
                    elif typ == "PROGRESS_STEP":
                        idx = item[1]
                        if idx > self._progress_current:
                            self._progress_current = idx
                            self.progress_bar["value"] = idx
                            pct = int((idx / self.progress_bar["maximum"]) * 100)
                            self.progress_label.config(text=f"{pct}%")
                            self.status_msg.config(text=f"Processing {idx}/{self.progress_bar['maximum']}")


                    elif typ == "PROGRESS_DONE":
                        self.after(500, self.progress_frame.pack_forget)
                        self.status_msg.config(text="")
                    elif typ == "SHOW_DIALOG":
                        _, title, body = item
                        messagebox.showinfo(title.upper(), body.upper())
                    elif typ == "REPORT_READY":
                        _, path = item
                        self.report_path.set(path)
                        if hasattr(self, "report_btn"):
                            self.report_btn.config(state="normal",
                                                    bg=C["cyan"], fg=C["bg_deep"])
                    else:
                        self._log(f"UNKNOWN QUEUE ITEM: {item}")
                else:
                    self._log(item)
        except queue.Empty:
            pass
        self.after(100, self._poll_queue)

    # ── HELPERS ───────────────────────────────────────────────────────────
    def _hsep(self, parent=None):
        target = self if parent is None else parent
        tk.Frame(target, bg=C["border"], height=1).pack(fill="x")

    def _make_tk_var(self, value):
        if isinstance(value, bool):
            return tk.BooleanVar(value=value)
        if isinstance(value, int):
            return tk.IntVar(value=value)
        if isinstance(value, float):
            return tk.DoubleVar(value=value)
        return tk.StringVar(value=value)

    def _get_params(self):
        out = {}
        for k, var in self.pvars.items():
            val = var.get()
            if isinstance(DEFAULTS.get(k), bool):
                out[k] = bool(val)
            elif isinstance(DEFAULTS.get(k), int):
                out[k] = int(val)
            elif isinstance(DEFAULTS.get(k), float):
                out[k] = float(val)
            else:
                out[k] = val
        return out

    # ── KEYBOARD SHORTCUTS ───────────────────────────────────────────────
    def _on_key_press(self, event):
        ks = event.keysym
        # -------------------------------------------------------------
        # 1️⃣  Ctrl‑key handling (unchanged)
        # -------------------------------------------------------------
        if ks in ("Control_L", "Control_R"):
            self._ctrl_down = True
            self._ab_pressed.clear()
            return

        # -------------------------------------------------------------
        # 2️⃣  Switch tabs with “1” / “2” after a successful login
        # -------------------------------------------------------------
        if self.logged_in and ks in ("1", "2"):
            if ks == "1":
                self.nb.select(self.tab1)
            else:   # ks == "2"
                self.nb.select(self.tab2)
            return
        if self.logged_in and ks == "3":
            self._logout()
            return
        # -------------------------------------------------------------
        # 3️⃣  Ctrl‑A + Ctrl‑B shortcut to open the login dialog
        # -------------------------------------------------------------
        if self._ctrl_down and ks.lower() in ("a", "b"):
            self._ab_pressed.add(ks.lower())
            if {"a", "b"}.issubset(self._ab_pressed):
                self._show_login_dialog()
                self._ab_pressed.clear()

    def _on_key_release(self, event):
        if event.keysym in ("Control_L", "Control_R"):
            self._ctrl_down = False
            self._ab_pressed.clear()

    # ── PROGRESS UI ───────────────────────────────────────────────────────
    def _init_progress_ui(self, parent=None):
        if parent is None:
            parent = self
        self.progress_frame = tk.Frame(parent, bg=C["bg_base"])
        self.progress_label = tk.Label(
            self.progress_frame, text="0 %", bg=C["bg_base"], fg=C["text_mid"],
            font=("Ubuntu", 9))
        self.progress_label.pack(side="left", padx=4)

        self.progress_bar = ttk.Progressbar(
            self.progress_frame, orient="horizontal", length=300,
            mode="determinate")
        self.progress_bar.pack(side="left", fill="x", expand=True, padx=4)

        self.progress_frame.pack(fill="x", padx=20, pady=(12, 0))
        self.progress_frame.pack_forget()

        self.status_msg = tk.Label(parent, text="", bg=C["bg_base"],
                                  fg=C["text_mid"], font=("Ubuntu", 9))
        self.status_msg.pack(fill="x", padx=20, pady=(4, 12))

    # ── TAB 1 – SINGLE IMAGE ───────────────────────────────────────────────
    def _build_tab1(self, parent):
        self._build_titlebar(parent); self._hsep(parent)
        self._build_info_bar(parent); self._hsep(parent)
        self._build_content(parent);  self._hsep(parent)
        self._build_navbar(parent)
        self.after(50, self._draw_empty_canvas)

    def _build_titlebar(self, parent):
        bar = tk.Frame(parent, bg=C["bg_base"]); bar.pack(fill="x")
        left = tk.Frame(bar, bg=C["bg_base"]); left.pack(side="left", padx=16, pady=10)
        tk.Frame(left, bg=C["cyan"], width=4, height=26).pack(side="left")
        tk.Label(left, text="Defect Detection", bg=C["bg_base"], fg=C["text_hi"],
                 font=("Ubuntu", 14, "bold")).pack(side="left")

        right = tk.Frame(bar, bg=C["bg_base"]); right.pack(side="right", padx=16, pady=8)
        tk.Button(right, text="▲  Load Image",
                   command=self._upload_image,
                   bg=C["cyan"], fg=C["bg_deep"], activebackground=C["cyan_glow"],
                   relief="flat", bd=0, cursor="hand2",
                   font=("Ubuntu", 9, "bold"), padx=8, pady=5).pack(side="right")
        tk.Button(right, text="Save Config",
                   command=self._save_config,
                   bg=C["amber"], fg=C["bg_deep"], activebackground=C["amber_dim"],
                   relief="flat", bd=0, cursor="hand2",
                   font=("Ubuntu", 9, "bold")).pack(side="right")
        tk.Button(right, text="Load Config",
                   command=self._load_config,
                   bg=C["amber"], fg=C["bg_deep"], activebackground=C["amber_dim"],
                   relief="flat", bd=0, cursor="hand2",
                   font=("Ubuntu", 9, "bold")).pack(side="right")

    def _build_info_bar(self, parent):
        bar  = tk.Frame(parent, bg=C["bg_base"]); bar.pack(fill="x")
        left = tk.Frame(bar, bg=C["bg_base"])
        left.pack(side="left", padx=16, fill="x", expand=True)
        self.step_tag_lbl = tk.Label(left, text="", bg=C["bg_base"], fg=C["purple"],
                                     font=("DejaVu Sans Mono", 9, "bold"))
        self.step_tag_lbl.pack(side="left")
        self.step_title_lbl = tk.Label(left, text="", bg=C["bg_base"], fg=C["text_hi"],
                                       font=("Ubuntu", 10, "bold"))
        self.step_title_lbl.pack(side="left", padx=(4, 16))
        self.step_desc_lbl = tk.Label(left, text="", bg=C["bg_base"], fg=C["text_mid"],
                                      font=("Ubuntu", 9), anchor="w", justify="left")
        self.step_desc_lbl.pack(side="left", fill="x", expand=True)

        right = tk.Frame(bar, bg=C["bg_base"]); right.pack(side="right", padx=16, pady=6)
        self.step_btns = []
        for i, s in enumerate(STEPS):
            col = tk.Frame(right, bg=C["bg_base"]); col.pack(side="left", padx=2)
            b = tk.Button(col, text=str(i), width=3,
                          bg=C["bg_raised"], fg=C["text_lo"],
                          activebackground=C["bg_hover"], activeforeground=C["text_hi"],
                          relief="flat", bd=0, cursor="hand2",
                          font=("Ubuntu", 8, "bold"),
                          command=lambda idx=i: self._jump_to(idx))
            b.pack()
            tk.Label(col, text=s["tag"], bg=C["bg_base"], fg=C["text_lo"],
                     font=("Ubuntu", 6)).pack()
            self.step_btns.append(b)

    def _build_content(self, parent):
        content = tk.Frame(parent, bg=C["bg_deep"]); content.pack(fill="both", expand=True)

        self.canvas = tk.Canvas(content, bg=C["bg_deep"], highlightthickness=0)
        self.canvas.pack(side="left", fill="both", expand=True, padx=12, pady=12)
        self.canvas.bind("<Configure>", self._redraw_canvas)

        self.canvas.bind("<ButtonPress-1>", self._roi_start_drag)
        self.canvas.bind("<B1-Motion>",    self._roi_drag_motion)
        self.canvas.bind("<ButtonRelease-1>", self._roi_end_drag)

        tk.Frame(content, bg=C["border"], width=1).pack(side="left", fill="y")

        right = tk.Frame(content, bg=C["bg_base"], width=390)
        right.pack(side="right", fill="y"); right.pack_propagate(False)

        # parameters panel header
        ph = tk.Frame(right, bg=C["bg_base"]); ph.pack(fill="x", padx=14, pady=(10, 6))
        tk.Frame(ph, bg=C["cyan"], width=3, height=14).pack(side="left", padx=(0, 8))
        tk.Label(ph, text="Parameters", bg=C["bg_base"], fg=C["text_hi"],
                 font=("Ubuntu", 9, "bold")).pack(side="left")
        tk.Frame(right, bg=C["border"]).pack(fill="x")

        # scrollable parameter area
        self.param_canvas = tk.Canvas(right, bg=C["bg_base"], highlightthickness=0)
        sb = tk.Scrollbar(right, orient="vertical", command=self.param_canvas.yview,
                          bg=C["bg_raised"], troughcolor=C["bg_base"], width=10)
        self.param_canvas.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.param_canvas.pack(side="left", fill="both", expand=True)
        self.param_frame = tk.Frame(self.param_canvas, bg=C["bg_base"])
        self._pw = self.param_canvas.create_window((0, 0), window=self.param_frame, anchor="nw")
        self.param_frame.bind("<Configure>",
            lambda e: self.param_canvas.configure(scrollregion=self.param_canvas.bbox("all")))
        self.param_canvas.bind("<Configure>",
            lambda e: self.param_canvas.itemconfig(self._pw, width=e.width))

        def _bind(e):
            self.param_canvas.bind_all("<MouseWheel>",
                lambda ev: self.param_canvas.yview_scroll(int(-1*(ev.delta/120)), "units"))
            self.param_canvas.bind_all("<Button-4>",
                lambda ev: self.param_canvas.yview_scroll(-1, "units"))
            self.param_canvas.bind_all("<Button-5>",
                lambda ev: self.param_canvas.yview_scroll(1, "units"))
        def _unbind(e):
            self.param_canvas.unbind_all("<MouseWheel>")
            self.param_canvas.unbind_all("<Button-4>")
            self.param_canvas.unbind_all("<Button-5>")
        self.param_canvas.bind("<Enter>", _bind)
        self.param_canvas.bind("<Leave>", _unbind)

    def _build_navbar(self, parent):
        nav = tk.Frame(parent, bg=C["bg_base"]); nav.pack(fill="x", side="bottom")
        row = tk.Frame(nav, bg=C["bg_base"]); row.pack(fill="x", padx=14, pady=10)

        self.prev_btn = tk.Button(row, text="◀   Previous", command=self._go_prev,
                                  bg=C["bg_raised"], fg=C["text_mid"],
                                  activebackground=C["bg_hover"], activeforeground=C["text_hi"],
                                  relief="flat", bd=0, cursor="hand2",
                                  font=("Ubuntu", 9, "bold"), padx=16, pady=8, state="disabled")
        self.prev_btn.pack(side="left")

        ctr = tk.Frame(row, bg=C["bg_base"]); ctr.pack(side="left", expand=True)
        self.step_ind_lbl = tk.Label(ctr, text="", bg=C["bg_raised"], fg=C["text_mid"],
                                     font=("Ubuntu", 9))
        self.step_ind_lbl.pack()
        dot_row = tk.Frame(ctr, bg=C["bg_base"]); dot_row.pack(pady=(5, 0))
        self.dots = []
        for _ in range(MAX_STEP + 1):
            d = tk.Canvas(dot_row, width=10, height=10, bg=C["bg_base"], highlightthickness=0)
            d.pack(side="left", padx=2)
            d.create_oval(1, 1, 9, 9, fill=C["bg_hover"], outline="")
            self.dots.append(d)

        self.next_btn = tk.Button(row, text="Next   ▶", command=self._go_next,
                                  bg=C["cyan"], fg=C["bg_deep"],
                                  activebackground=C["cyan_glow"], activeforeground=C["bg_deep"],
                                  relief="flat", bd=0, cursor="hand2",
                                  font=("Ubuntu", 9, "bold"), padx=16, pady=8, state="disabled")
        self.next_btn.pack(side="right")
        self._refresh_step_ui()

    # ── TAB 2 – BATCH PROCESS ───────────────────────────────────────────────
    def _build_tab2(self, parent):
        pad = dict(padx=20, pady=12)

        # --------------------------------------------------------------
        # 1️⃣  Project selector – **now placed at the very top**
        # --------------------------------------------------------------
        # --------------------------------------------------------------
        # 1️⃣  Combined grid: Project Name | Film Type
        #                     Rows        | Columns
        # -----------------------------------------------------------------
        grid_frame = tk.Frame(parent, bg=C["bg_base"])
        grid_frame.pack(fill="x", **pad)

        # ----- Project Name (left‑most) -----
        tk.Label(grid_frame, text="Project Name:",
                 bg=C["bg_base"], fg=C["text_mid"],
                 font=("Ubuntu", 15)).grid(row=0, column=0, sticky="e", padx=4, pady=4)

        tk.Entry(grid_frame,
                 textvariable=self.project_name_var,
                 bg=C["bg_deep"], fg=C["text_mid"],
                 insertbackground=C["text_mid"],
                 font=("Ubuntu", 12),
                 width=22).grid(row=0, column=1, sticky="w", padx=4, pady=4)

        # ----- Film Type (right‑most) -----
        tk.Label(grid_frame, text="Film Category:",
                 bg=C["bg_base"], fg=C["text_mid"],
                 font=("Ubuntu", 15)).grid(row=0, column=2, sticky="e", padx=4, pady=4)

        film_options = [
            "Tangential Shots",
            "Tracking Shots",
            "Inhibition Shots",
            "Joint J1",
            "Joint J11",
        ]

        ttk.Combobox(
            grid_frame,
            textvariable=self.film_type_var,
            values=film_options,
            state="readonly",
            width=20,
        ).grid(row=0, column=3, sticky="w", padx=4, pady=4)

        # ----- Rows (second row, left) -----
        tk.Label(grid_frame, text="Rows:",
                 bg=C["bg_base"], fg=C["text_mid"],
                 font=("Ubuntu", 15)).grid(row=1, column=0, sticky="e", padx=4, pady=4)



        tk.Spinbox(
            grid_frame,
            from_=1, to=32, width=4,
            textvariable=self.pvars["ROWS"],
            bg=C["bg_deep"], fg=C["text_mid"],
            insertbackground=C["text_mid"], relief="flat"
        ).grid(row=1, column=1, sticky="w", padx=4, pady=4)

        # ----- Columns (second row, right) -----
        tk.Label(grid_frame, text="Columns:",
                 bg=C["bg_base"], fg=C["text_mid"],
                 font=("Ubuntu", 15)).grid(row=1, column=2, sticky="e", padx=4, pady=4)

        tk.Spinbox(
            grid_frame,
            from_=1, to=50, width=4,
            textvariable=self.pvars["COLS"],
            bg=C["bg_deep"], fg=C["text_mid"],
            insertbackground=C["text_mid"], relief="flat"
        ).grid(row=1, column=3, sticky="w", padx=4, pady=4)

        # --------------------------------------------------------------
        # 2️⃣  Images Folder selector
        # --------------------------------------------------------------
        row1 = tk.Frame(parent, bg=C["bg_base"])
        row1.pack(fill="x", **pad)

        tk.Button(row1, text="Images Folder",
                  command=self._select_folder,
                  bg=C["cyan"], fg=C["bg_deep"], activebackground=C["cyan_glow"],
                  relief="flat", cursor="hand2",
                  font=("Ubuntu", 15, "bold"),width=30).grid(row=0, column=0,
                                                    sticky="ew")

        tk.Entry(row1, textvariable=self.folder_path, state="readonly",
                 bg=C["bg_deep"], fg=C["red"], insertbackground=C["text_hi"],
                 relief="flat", font=("Ubuntu", 15),width=80).grid(row=0, column=1,
                                                        sticky="ew", padx=6)

        tk.Button(row1, text="Browse",
                  command=self._select_folder,
                  bg=C["bg_base"], fg=C["cyan"], activebackground=C["bg_hover"],
                  relief="flat", cursor="hand2",
                  font=("Ubuntu", 9, "bold")).grid(row=0, column=2,
                                                        sticky="ew")

        row1.columnconfigure(0, weight=0)
        row1.columnconfigure(1, weight=0)
        row1.columnconfigure(2, weight=0)

        # --------------------------------------------------------------
        # 3️⃣  Output Folder selector
        # --------------------------------------------------------------
        row2 = tk.Frame(parent, bg=C["bg_base"])
        row2.pack(fill="x", **pad)

        tk.Button(row2, text="Output Folder",
                  command=self._select_output_folder,
                  bg=C["cyan"], fg=C["bg_deep"], activebackground=C["cyan_glow"],
                  relief="flat", cursor="hand2",
                  font=("Ubuntu", 15, "bold"),width=30).grid(row=0, column=0,
                                                    sticky="ew")

        tk.Entry(row2, textvariable=self.output_folder, state="readonly",
                 bg=C["bg_deep"], fg=C["red"], insertbackground=C["text_hi"],
                 relief="flat", font=("Ubuntu", 15),width=80).grid(row=0, column=1,
                                                        sticky="ew", padx=6)

        tk.Button(row2, text="Browse",
                  command=self._select_output_folder,
                  bg=C["bg_base"], fg=C["cyan"], activebackground=C["bg_hover"],
                  relief="flat", cursor="hand2",
                  font=("Ubuntu", 9, "bold")).grid(row=0, column=2,
                                                        sticky="ew")

        row2.columnconfigure(0, weight=0)
        row2.columnconfigure(1, weight=0)
        row2.columnconfigure(2, weight=0)

        # --------------------------------------------------------------
        # 3️⃣b  Report button (generated automatically during batch processing)
        # --------------------------------------------------------------
        row2b = tk.Frame(parent, bg=C["bg_base"])
        row2b.pack(fill="x", **pad)

        self.report_btn = tk.Button(
            row2b, text="Report",
            command=self._open_report,
            bg=C["cyan"], fg=C["bg_deep"], activebackground=C["cyan_glow"],
            relief="flat", cursor="hand2",
            font=("Ubuntu", 15, "bold"), width=30,
            )
        self.report_btn.grid(row=0, column=0, sticky="ew")

        tk.Entry(row2b, textvariable=self.report_path, state="readonly",
                 bg=C["bg_deep"], fg=C["red"], insertbackground=C["text_hi"],
                 relief="flat", font=("Ubuntu", 15), width=80).grid(row=0, column=1,
                                                        sticky="ew", padx=6)

        row2b.columnconfigure(0, weight=0)
        row2b.columnconfigure(1, weight=0)

        # --------------------------------------------------------------
        # 4️⃣  Rows / Columns controls (unchanged)
        # --------------------------------------------------------------
        self._build_layout_controls(parent)

        bot_btns = tk.Frame(parent, bg=C["bg_base"])
        bot_btns.pack(fill="x", **pad)

        self.start_btn = tk.Button(bot_btns, text="Start",
                                   command=self._process_folder,
                                   bg=C["cyan"], fg=C["bg_deep"], activebackground=C["cyan_glow"],
                                   relief="flat", cursor="hand2",
                                   font=("Ubuntu", 15, "bold"))
        self.start_btn.grid(row=0, column=0, sticky="ew", pady=8)

        self.stop_btn = tk.Button(bot_btns, text="Stop",
                                  command=self._stop_process,
                                  bg=C["cyan"], fg=C["bg_deep"], activebackground=C["cyan_glow"],
                                  relief="flat", cursor="hand2",
                                  font=("Ubuntu", 15, "bold"))
        self.stop_btn.grid(row=0, column=1, sticky="ew", padx=8, pady=8)

        tk.Button(bot_btns, text="Clear",
                  command=self._clear_process,
                  bg=C["cyan"], fg=C["bg_deep"], activebackground=C["cyan_glow"],
                  relief="flat", cursor="hand2",
                  font=("Ubuntu", 15, "bold")).grid(row=0, column=2,
                                                    sticky="ew", pady=8)

        self.viz_btn = tk.Button(bot_btns, text="Visualize",
                                 command=self._auto_viz_launch,
                                 bg=C["cyan"], fg=C["bg_deep"], activebackground=C["cyan_glow"],
                                 relief="flat", cursor="hand2",
                                 font=("Ubuntu", 15, "bold"))
        self.viz_btn.grid(row=0, column=3, sticky="ew", padx=8, pady=8)

        bot_btns.columnconfigure(0, weight=1)
        bot_btns.columnconfigure(1, weight=1)
        bot_btns.columnconfigure(2, weight=1)
        bot_btns.columnconfigure(3, weight=1)

    # ── FOLDER HELPERS ─────────────────────────────────────────────────────
    def _select_folder(self):
        path = filedialog.askdirectory(title="Select folder with images")
        if path:
            self.folder_path.set(path)

    def _select_output_folder(self):
        path = filedialog.askdirectory(title="Select folder for results")
        if path:
            self.output_folder.set(path)

    # ── BATCH PROCESSING ───────────────────────────────────────────────────
    # -----------------------------------------------------------------
    #  BATCH PROCESSING – now uses a thread‑pool (ThreadPoolExecutor)
    # -----------------------------------------------------------------
    def _process_folder(self):
        """Start the batch job – creates a pool of workers."""
        folder = self.folder_path.get()
        if not folder or not os.path.isdir(folder):
            messagebox.showwarning("No folder",
                                   "Select a folder containing images first.")
            return

        # initialise UI if it was never created
        if self.progress_bar is None:
            self._init_progress_ui(self.tab2)

        self._stop_event.clear()
        self._batch_thread = threading.Thread(target=self._run_batch, daemon=True)
        self._batch_thread.start()
        self._set_process_buttons(running=True)

    def _clear_process(self):
        if self.progress_bar is not None:
            self.progress_bar["value"] = 0
        if self.progress_label is not None:
            self.progress_label.config(text="0 %")
        if self.status_msg is not None:
            self.status_msg.config(text="")
        # ---- NEW: also clear the scrolling log widget -----------------
        if hasattr(self, "log_text"):
            # make the widget writable, delete all text, then lock it again
            self.log_text.configure(state="normal")
            self.log_text.delete("1.0", tk.END)
            self.log_text.configure(state="disabled")
        # ----------------------------------------------------------------
        messagebox.showinfo("Clear", "Progress and log cleared.")

    def _stop_process(self):
        if self._batch_thread and self._batch_thread.is_alive():
            self._stop_event.set()
            for f in getattr(self, "_futures", []):
                f.cancel()
            self._set_process_buttons(running=False)
            self._msg_queue.put("BATCH PROCESSING STOPPED BY USER")
        else:
            messagebox.showinfo("Stop Process", "No batch job is running.")
    def _set_process_buttons(self, running: bool):
        if hasattr(self, "start_btn"):
            self.start_btn.config(state="disabled" if running else "normal")
        if hasattr(self, "stop_btn"):
            self.stop_btn.config(state="normal" if running else "disabled")

    def _process_single_image(self, fname: str, params: dict, idx: int, total: int):
        """
        Helper used by the thread‑pool – processes one image and writes results.
        Returns a tuple ``(status, defect, has_defect)`` where *defect* is the
        dimension string and *has_defect* is True if blobs were found.
        """
        img_path = os.path.join(self.folder_path.get(), fname)
        img = cv2.imread(img_path, cv2.IMREAD_GRAYSCALE)
        if img is None:
            return ("SKIP", fname, None, False)          # no log message needed here
        if self._stop_event.is_set():
            return ("STOPPED", fname, None, False)
        batch_state = {
            "img0": img,
            "roi_rect": self.roi_rect,
            "rotation": self.rotation,
            "flip_h":   self.flip_h,
            "flip_v":   self.flip_v,
        }

        cache = {}
        for sid in range(len(STEP_RUNNERS)):
            try:
                cache[sid] = STEP_RUNNERS[sid](batch_state, params)
            except Exception as e:
                err = f"step {sid} error: {e}"
                self._msg_queue.put(err)
                self._log(err)
                cache[sid] = None
        if self._stop_event.is_set():
            return ("STOPPED", fname, None, False)

        name_no_ext = os.path.splitext(fname)[0]

        # ---- initial (rotated / flipped) image ---------------------------
        if cache.get(2) is not None:
            step2_path = os.path.join(self.initial_root, f"{name_no_ext}.png")
            cv2.imwrite(step2_path, cache[2])
            self._msg_queue.put(f"SAVED: {step2_path}")

        # ---- intermediate steps (only when logged‑in) --------------------
        if self.intermediate_root:
            img_dir = os.path.join(self.intermediate_root, name_no_ext)
            os.makedirs(img_dir, exist_ok=True)
            for step in STEPS[:-1]:
                sid = step["id"]
                out_fn = _ordered_step_name(sid, step["tag"])
                out_path = os.path.join(img_dir, out_fn)
                out_img = cache.get(sid)
                if out_img is not None:
                    cv2.imwrite(out_path, out_img)

        # ---- final result ---------------------------------------------
        final_path = os.path.join(self.final_root, f"{name_no_ext}.png")
        final_img = cache.get(MAX_STEP)
        if final_img is not None:
            cv2.imwrite(final_path, final_img)
            self._msg_queue.put(f"SAVED: {final_path}")

        # ---- save defective image to report folder (same level as report) ----
        blobs = batch_state.get("blobs")
        has_defect = blobs is not None and len(blobs) > 0
        if has_defect:
            # Save to report folder (same level as report output)
            base_folder = self.output_folder.get() or self.folder_path.get()
            report_img_path = os.path.join(
                base_folder,
                f"{name_no_ext}.png"
            )
            # Ensure directory exists
            os.makedirs(os.path.dirname(report_img_path), exist_ok=True)
            cv2.imwrite(report_img_path, final_img)
            self._msg_queue.put(f"SAVED DEFECTIVE: {report_img_path}")

        # ---- collect defect info for the report (only defected films) ----
        defect = None
        if has_defect:
            pixel_per_mm = params.get("PIXEL_PER_MM", 10.0)
            dims = ", ".join(
                f"{int(sigma * math.sqrt(2)) * 2 / pixel_per_mm:.1f}mm ({int(int(sigma * math.sqrt(2)) * 2)}px)"
                for _, _, sigma in blobs
            )
            defect = {"film": os.path.splitext(fname)[0], "dims": dims}

        return ("DONE", fname, defect, has_defect)

    def _run_batch(self):
        """Run the whole batch using a ThreadPoolExecutor while keeping log order."""
        self._msg_queue.put("BATCH PROCESSING STARTED")

        folder = self.folder_path.get()
        out_root = (
            os.path.join(self.output_folder.get(), "results")
            if self.output_folder.get() and os.path.isdir(self.output_folder.get())
            else os.path.join(folder, "results")
        )

        # ----- create output directories ---------------------------------
        self.final_root = os.path.join(out_root, "final")
        os.makedirs(self.final_root, exist_ok=True)

        self.initial_root = os.path.join(out_root, "initial")
        os.makedirs(self.initial_root, exist_ok=True)

        self.intermediate_root = None
        if self.logged_in:
            self.intermediate_root = os.path.join(out_root, "intermediate")
            os.makedirs(self.intermediate_root, exist_ok=True)

        exts = (".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff")
        files = [f for f in os.listdir(folder) if f.lower().endswith(exts)]
        total = len(files)
        if total == 0:
            self._msg_queue.put("NO SUPPORTED IMAGES FOUND")
            return

        self._msg_queue.put(f"FOUND {total} IMAGE{'S' if total != 1 else ''}")
        self._msg_queue.put(("PROGRESS_START", total))
        self._progress_current = 0

        # Reload the directory-local config for every batch run.
        if not self._load_config():
            self._msg_queue.put("BATCH ABORTED: Could not load local config.json")
            return

        params = self._get_params()
        defect_rows: list[dict] = []          # rows for the report
        defective_files: list[str] = []       # filenames with detected defects

        max_workers = min(30, os.cpu_count() or 1)
        completed = 0                         # <-- NEW COUNTER
        self._futures = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:

            self._futures = [
                executor.submit(self._process_single_image, fname, params, idx, total)
                for idx, fname in enumerate(files, 1)
            ]

            for future in concurrent.futures.as_completed(self._futures):
                if self._stop_event.is_set():
                    # stop reading further results – remaining futures are either
                    # already cancelled (via _stop_process) or will finish quickly
                    break

                # each future now returns (status, defect, has_defect)
                status, fname, defect, has_defect = future.result()

                if status == "DONE":
                    # ---- increment sequential counter ----
                    completed += 1

                    # ---- build the sequential log line using the *real* filename ----
                    log_msg = f"PROCESSED {completed}/{total}: {fname}"
                    self._msg_queue.put(log_msg)

                    # ---- update progress bar ----
                    self._msg_queue.put(("PROGRESS_STEP", completed))

                    # store defect info (may be None)
                    if defect is not None:
                        defect_rows.append(defect)

                    # track defective files
                    if has_defect:
                        defective_files.append(fname)
            if not self._stop_event.is_set():

                self._msg_queue.put("BATCH PROCESSING COMPLETED")

 # ---- auto-generate the defect detection report -----------------
                try:

                    report_path = self._generate_report(out_root, total, defect_rows, defective_files)

                    self._msg_queue.put(f"REPORT SAVED: {report_path}")

                    self._msg_queue.put(("REPORT_READY", report_path))

                except Exception as e:

                    self._msg_queue.put(f"REPORT GENERATION FAILED: {e}")


                self._msg_queue.put(("SHOW_DIALOG", "DONE", "ALL IMAGES PROCESSED"))

            else:

                self._msg_queue.put("BATCH PROCESSING ABORTED")

            self._msg_queue.put(("PROGRESS_DONE", None))
            self.after(0, lambda: self._set_process_buttons(running=False))
    # ── DEFECT DETECTION REPORT (.docx) ────────────────────────────────────
    def _generate_report(self, out_root: str, total_shots: int, defect_rows: list, defective_files: list) -> str:
        """
        Build 'report_defect_detection_<date>.docx' inside *out_root* using
        the current Project Name / Film Category and the list of defected
        films collected during the batch run. Returns the saved file path.
        Also includes a summary table of image types and lists defective images.
        """
        os.makedirs(out_root, exist_ok=True)
        today = datetime.date.today().isoformat()
        report_path = os.path.join(out_root, f"report_defect_detection_{today}.docx")

        doc = Document()

        title = doc.add_heading("DEFECT DETECTION REPORT", level=1)
        title.alignment = WD_ALIGN_PARAGRAPH.CENTER

        # ---- header block ----
        _add_labeled_value(doc, "Project Name", self.project_name_var.get())
        _add_labeled_value(doc, "Number Of Shots", str(total_shots))
        _add_labeled_value(doc, "Film Category", self.film_type_var.get())
        _add_labeled_value(doc, "Date", today)

        doc.add_paragraph()

        # ---- Image Type Summary Table (based on actual input image prefixes) ----
        exts = (".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff")
        type_data = {}  # Will hold {suffix_type: count} for all types found in input images
        if self.folder_path.get():
            input_folder = self.folder_path.get()
            for f in os.listdir(input_folder):
                if f.lower().endswith(exts):
                    # Extract the suffix type from filename (e.g., GS from 0A01GS.png)
                    # Remove extension first, then get the alphabetic suffix
                    name_no_ext = f.rsplit('.', 1)[0]
                    m = re.search(r'([A-Z]{2,4})$', name_no_ext, re.IGNORECASE)
                    if m:
                        key = m.group(1).upper()
                        # Only count known pattern types (GS, CC, BB, FF, DC, etc.)
                        # that follow the 0A01 pattern convention
                        if re.match(r'^[A-Z]{2,4}$', key):
                            if key in type_data:
                                type_data[key] += 1
                            else:
                                type_data[key] = 1

        # Only add table if there are image types found
        if type_data:
            doc.add_heading("Image Type Summary", level=3)
            type_table = doc.add_table(rows=1, cols=2)
            type_table.style = "Table Grid"
            type_table.alignment = WD_TABLE_ALIGNMENT.CENTER
            hdr_cells = type_table.rows[0].cells
            hdr_cells[0].text = "Image Type"
            hdr_cells[1].text = "No. of Images"
            for cell in hdr_cells:
                cell.paragraphs[0].runs[0].bold = True
                _set_cell_shading(cell, "D9D9D9")

            for itype, count in sorted(type_data.items()):
                row_cells = type_table.add_row().cells
                row_cells[0].text = itype
                row_cells[1].text = str(count)

        doc.add_paragraph()

        # ---- Visual observations: empty bordered box for manual entry ----
        doc.add_heading("Visual", level=3)
        obs_table = doc.add_table(rows=1, cols=1)
        obs_table.alignment = WD_TABLE_ALIGNMENT.CENTER
        obs_cell = obs_table.rows[0].cells[0]
        _set_cell_border_box(obs_cell)
        obs_cell.text = ""
        obs_para = obs_cell.paragraphs[0]
        obs_run = obs_para.add_run(" ")
        for _ in range(4):
            obs_cell.add_paragraph("")

        doc.add_paragraph()

        # ---- Radiography table: only defected films ----
        doc.add_heading("Radiography", level=3)
        rad_table = doc.add_table(rows=1, cols=3)
        rad_table.style = "Table Grid"
        rad_table.alignment = WD_TABLE_ALIGNMENT.CENTER

        hdr_cells = rad_table.rows[0].cells
        headers = ["Film", "Type of defect", "Dimensions(Diameter)"]
        for cell, text in zip(hdr_cells, headers):
            cell.text = text
            cell.paragraphs[0].runs[0].bold = True
            _set_cell_shading(cell, "D9D9D9")

        if defect_rows:
            for row in defect_rows:
                cells = rad_table.add_row().cells
                cells[0].text = row["film"]
                cells[1].text = "Void"
                cells[2].text = row["dims"]
        else:
            cells = rad_table.add_row().cells
            cells[0].text = "-"
            cells[1].text = "No defects detected"
            cells[2].text = "-"

        doc.add_paragraph()

        # ---- Embedded Defective Images ----
        doc.add_heading("Defective Images (Visual)", level=3)
        if defective_files:
            base_folder = self.output_folder.get() or self.folder_path.get()
            for i, fname in enumerate(defective_files):
                img_path = os.path.join(base_folder, fname)
                if os.path.exists(img_path):
                    # Add image to report with caption
                    try:
                        # Add image with width limit (approximately 4 inches)
                        width_inches = Inches(4)
                        doc.add_picture(img_path, width=width_inches)
                        # Add caption
                        caption_para = doc.add_paragraph()
                        caption_para.alignment = WD_ALIGN_PARAGRAPH.CENTER
                        run = caption_para.add_run(f"{fname} (defective)")
                        run.font.size = Pt(8)
                    except Exception as e:
                        # If image can't be added, add a note
                        doc.add_paragraph(f"Could not embed image {fname}: {str(e)[:50]}")
                else:
                    doc.add_paragraph(f"Image not found: {fname}")
        else:
            doc.add_paragraph("No defective images to display.")

        doc.save(report_path)
        return report_path

    def _open_report(self):
        """Open the most recently generated report in the OS default viewer."""
        path = self.report_path.get()
        if not path or not os.path.isfile(path):
            messagebox.showwarning("No Report", "No report has been generated yet.")
            return
        try:
            if sys.platform.startswith("win"):
                os.startfile(path)                       # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", path])
            else:
                subprocess.Popen(["xdg-open", path])
        except Exception as e:
            messagebox.showerror("Open Report Failed", str(e))

    # ── AUTO‑LAUNCH 3D VIEWER ─────────────────────────────────────────────
    def _auto_viz_launch(self):
        """
        Locate the `results/final` (mandatory) and `results/initial_images`
        (optional) directories and launch the visualiser script with them.
        """
        base = self.output_folder.get() or self.folder_path.get()
        if not base or not os.path.isdir(base):
            messagebox.showwarning(
                "No base folder",
                "Select a source folder (or an output folder) first.")
            return

        results_dir   = os.path.join(base, "results")
        final_folder   = os.path.join(results_dir, "final")
        initial_folder = os.path.join(results_dir, "initial")

        if not os.path.isdir(final_folder):
            messagebox.showwarning(
                "Missing final images",
                f"Folder not found:\n{final_folder}")
            return

        total_imgs, green_imgs = self._count_images_and_green(final_folder)
        no_green_imgs = total_imgs - green_imgs

        self.status_msg.config(
            text=(
                f"Total Images: {total_imgs}\n"
                f"Defected Images: {green_imgs}\n"
                f"Non Defect Images: {no_green_imgs}"
            )
        )

        rows = int(self.pvars["ROWS"].get())
        cols = int(self.pvars["COLS"].get())
#        project_name = self.project_var.get()          # <-- new line    
        project_name = self.project_name_var.get()    
        try:
           threading.Thread(
                target = run_visualiser,
                args = (
                    final_folder,
                    initial_folder if os.path.isdir(   initial_folder) else None,
#                    rows,  # new argument
                    cols,  # new argument
                    rows,
                    project_name,          # <-- pass project name                    
                ),
                daemon = True,
            ).start()
        except Exception as e:
           self.after(0, lambda: messagebox.showerror("Launch error", str(e)))

    @staticmethod
    def _count_images_and_green(folder: str) -> tuple[int, int]:
        """
        Scan *folder* for supported image files.
        Returns ``(total_images, green_dot_images)``.
        """
        exts = (".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff")
        total = 0
        green = 0
        for fn in os.listdir(folder):
            if not fn.lower().endswith(exts):
                continue
            total += 1
            path = os.path.join(folder, fn)
            try:
                img = Image.open(path).convert("RGB")
                arr = np.array(img)
                if np.any((arr[:, :, 1] > 200) &
                          (arr[:, :, 0] < 80) &
                          (arr[:, :, 2] < 80)):
                    green += 1
            except Exception:
                pass
        return total, green

    # ── SINGLE IMAGE – LOAD / SAVE / CONFIG ───────────────────────────────
    def _upload_image(self):
        path = filedialog.askopenfilename(
            filetypes=[("Image files","*.png *.jpg *.jpeg *.bmp *.tif *.tiff"),
                       ("All files","*.*")])
        if not path: return
        img = cv2.imread(path, cv2.IMREAD_GRAYSCALE)
        if img is None:
            messagebox.showerror("Load Error", "Cannot read selected file."); return

        self.img0 = img
        self.roi_rect = None
        self.rotation = 0; self.flip_h = False; self.flip_v = False
        self.state = {
            "img0": img,
            "roi_rect": None,
            "rotation": 0,
            "flip_h": False,
            "flip_v": False,
        }
        self.step_cache   = {}
        self.current      = 0
        self._current_pil = None

        self._refresh_step_ui()
        self._run_from(0)
        self._update_nav_buttons()

    def _save_config(self):
        """
        Prompt the user for a location to store the configuration.
        If the dialog is cancelled, fall back to the default user‑config path.
        """
        # ---- 1️⃣ Ask the user where to save ----
        default_path = str(_user_config_path())          # e.g. %APPDATA%\\BlobGUI\\config.json
        init_dir = os.path.dirname(default_path)
        init_file = os.path.basename(default_path)

        save_path = filedialog.asksaveasfilename(
            title="Save configuration",
            defaultextension=".json",
            filetypes=[("JSON files", "*.json"), ("All files", "*.*")],
            initialdir=init_dir,
            initialfile=init_file,
        )

        # ---- 2️⃣ If the user cancelled, keep the default location ----
        if not save_path:          # empty string → dialog cancelled
            save_path = default_path

        # ---- 3️⃣ Write the JSON file ----
        try:
            data = self._get_params()
            data["roi_rect"] = self.roi_rect
            data["rotation"] = self.rotation
            data["flip_h"]   = self.flip_h
            data["flip_v"]   = self.flip_v

            # Ensure the target directory exists
            os.makedirs(os.path.dirname(save_path), exist_ok=True)

            with open(save_path, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)

            messagebox.showinfo(
                "Configuration saved",
                f"Saved to\n{save_path}"
            )
        except Exception as e:
            messagebox.showerror("Save error", str(e))



    def _load_config(self, path: str | None = None):
        """
        Load configuration.
        • Prefer a user‑specific file (writable location).
        • Fall back to the bundled read‑only copy.
        """
        # 1️⃣  User‑specific file (if it exists)
        # Always load config.json from the same directory as gs3.py.
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")
        if not os.path.isfile(path):
            messagebox.showerror("Load error", f"Config not found:\n{path}")
            return False

        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception as e:
            messagebox.showerror("Load error", str(e))
            return False

        # ---- keep the original variable‑setting logic unchanged ----
        for k, v in data.items():
            if k not in self.pvars:
                continue
            var = self.pvars[k]
            if isinstance(var, tk.BooleanVar):
                var.set(bool(v))
            elif isinstance(var, tk.IntVar):
                var.set(int(v))
            elif isinstance(var, tk.DoubleVar):
                var.set(float(v))
            else:
                var.set(v)

        self.roi_rect = data.get("roi_rect")
        self.rotation = int(data.get("rotation", 0)) % 360
        self.flip_h   = bool(data.get("flip_h", False))
        self.flip_v   = bool(data.get("flip_v", False))

        self.state.update({
            "roi_rect": self.roi_rect,
            "rotation": self.rotation,
            "flip_h":   self.flip_h,
            "flip_v":   self.flip_v,
        })

        if self.img0 is not None:
            start_step = 2 if self.current >= 2 else self.current
            self._run_from(start_step)
        self._update_roi_status()
        self._update_rot_lbl()
        return True

    # ── ROI PANEL ────────────────────────────────────────────────────────
    def _build_roi_panel(self):
        cb = tk.Frame(self.param_frame, bg=C["border_hi"])
        cb.pack(fill="x", padx=12, pady=10)
        card = tk.Frame(cb, bg=C["bg_raised"]); card.pack(fill="x", padx=1, pady=1)

        hdr_row = tk.Frame(card, bg=C["bg_raised"]); hdr_row.pack(fill="x", padx=10, pady=(10,4))
        pill = tk.Frame(hdr_row, bg=C["purple"]); pill.pack(side="left")
        tk.Label(pill, text="  ROI RECTANGLE  ", bg=C["purple"], fg=C["bg_deep"],
                 font=("Ubuntu", 8, "bold"), pady=2).pack()

        self._roi_status_lbl = tk.Label(card, text="", bg=C["bg_raised"],
                                        fg=C["amber"], font=("Ubuntu", 9),
                                        wraplength=330, justify="left")
        self._roi_status_lbl.pack(fill="x", padx=10, pady=4)
        self._update_roi_status()

        tk.Label(card,
                 text="• Click‑drag on the image to draw a rectangle\n"
                      "• Release mouse button to finalize\n"
                      "• Use the buttons below to clear or save",
                 bg=C["bg_raised"], fg=C["text_lo"],
                 font=("Ubuntu", 8), justify="left").pack(anchor="w", padx=10, pady=(0, 8))

        sep = tk.Frame(card, bg=C["border"], height=1); sep.pack(fill="x")

        btn_frame = tk.Frame(card, bg=C["bg_raised"]); btn_frame.pack(fill="x", padx=10, pady=10)
        tk.Button(btn_frame, text="✖  Clear ROI",
                  command=self._roi_clear,
                  bg=C["red"], fg=C["bg_deep"], activebackground="#c0392b",
                  relief="flat", bd=0, cursor="hand2",
                  font=("Ubuntu", 9, "bold"), pady=7).pack(fill="x", pady=(0, 6))
        tk.Button(btn_frame, text="💾  Save ROI to Config",
                  command=self._roi_save_coords,
                  bg=C["amber"], fg=C["bg_deep"], activebackground=C["amber_dim"],
                  relief="flat", bd=0, cursor="hand2",
                  font=("Ubuntu", 9, "bold"), pady=7).pack(fill="x")

    # ── ROTATE / FLIP PANEL ───────────────────────────────────────────────
    def _build_rotate_panel(self):
        cb = tk.Frame(self.param_frame, bg=C["border_hi"])
        cb.pack(fill="x", padx=12, pady=10)
        card = tk.Frame(cb, bg=C["bg_raised"]); card.pack(fill="x", padx=1, pady=1)

        hdr_row = tk.Frame(card, bg=C["bg_raised"]); hdr_row.pack(fill="x", padx=10, pady=(10,4))
        pill = tk.Frame(hdr_row, bg=C["cyan"]); pill.pack(side="left")
        tk.Label(pill, text="  ROTATE / FLIP  ", bg=C["cyan"], fg=C["bg_deep"],
                 font=("Ubuntu", 8, "bold"), pady=2).pack()

        self._rot_lbl = tk.Label(card,
            text=f"Rotation: {self.rotation}°   |   H-Flip: {'ON' if self.flip_h else 'off'}   |   V-Flip: {'ON' if self.flip_v else 'off'}",
            bg=C["bg_raised"], fg=C["amber"],
            font=("DejaVu Sans Mono", 9))
        self._rot_lbl.pack(padx=10, pady=6)

        sep = tk.Frame(card, bg=C["border"], height=1); sep.pack(fill="x")

        btn_frame = tk.Frame(card, bg=C["bg_raised"]); btn_frame.pack(fill="x", padx=10, pady=10)

        rot_row = tk.Frame(btn_frame, bg=C["bg_raised"]); rot_row.pack(fill="x", pady=(0, 6))
        tk.Button(rot_row, text="↺  Left 90°",
                  command=self._rotate_left,
                  bg=C["cyan"], fg=C["bg_deep"], activebackground=C["cyan_glow"],
                  relief="flat", bd=0, cursor="hand2",
                  font=("Ubuntu", 10, "bold"), pady=8).pack(side="left", fill="x", expand=True, padx=(0, 4))
        tk.Button(rot_row, text="↻  Right 90°",
                  command=self._rotate_right,
                  bg=C["cyan"], fg=C["bg_deep"], activebackground=C["cyan_glow"],
                  relief="flat", bd=0, cursor="hand2",
                  font=("Ubuntu", 10, "bold"), pady=8).pack(side="left", fill="x", expand=True, padx=(4, 0))

        flip_row = tk.Frame(btn_frame, bg=C["bg_raised"]); flip_row.pack(fill="x", pady=(0, 6))
        tk.Button(flip_row, text="⇔  Flip Horizontal",
                  command=self._flip_h_toggle,
                  bg=C["purple"], fg=C["bg_deep"], activebackground="#a070dd",
                  relief="flat", bd=0, cursor="hand2",
                  font=("Ubuntu", 10, "bold"), pady=8).pack(side="left", fill="x", expand=True, padx=(0, 4))
        tk.Button(flip_row, text="⇕  Flip Vertical",
                  command=self._flip_v_toggle,
                  bg=C["purple"], fg=C["bg_deep"], activebackground="#a070dd",
                  relief="flat", bd=0, cursor="hand2",
                  font=("Ubuntu", 10, "bold"), pady=8).pack(side="left", fill="x", expand=True, padx=(4, 0))

        tk.Button(btn_frame, text="⟳  Reset All",
                  command=self._reset_rotation,
                  bg=C["red"], fg=C["bg_deep"], activebackground="#c0392b",
                  relief="flat", bd=0, cursor="hand2",
                  font=("Ubuntu", 9, "bold"), pady=7).pack(fill="x")

    # ── CANNY / DILATION / MASK / INPAINT PANELS ────────────────────────
    def _build_canny_panel(self):
        cb = tk.Frame(self.param_frame, bg=C["border_hi"])
        cb.pack(fill="x", padx=12, pady=10)
        card = tk.Frame(cb, bg=C["bg_raised"]); card.pack(fill="x", padx=1, pady=1)

        hdr = tk.Frame(card, bg=C["bg_raised"]); hdr.pack(fill="x", padx=10, pady=(10,4))
        pill = tk.Frame(hdr, bg=C["cyan"]); pill.pack(side="left")
        tk.Label(pill, text="  CANNY EDGE  ", bg=C["cyan"], fg=C["bg_deep"],
                 font=("Ubuntu", 8, "bold"), pady=2).pack()

        for meta in STEPS[5]["params"]:
            ParamControl(card, meta, self.pvars, on_change=self._param_changed
                        ).pack(fill="x", pady=4)

    def _build_dilation_panel(self):
        cb = tk.Frame(self.param_frame, bg=C["border_hi"])
        cb.pack(fill="x", padx=12, pady=10)
        card = tk.Frame(cb, bg=C["bg_raised"]); card.pack(fill="x", padx=1, pady=1)

        hdr = tk.Frame(card, bg=C["bg_raised"]); hdr.pack(fill="x", padx=10, pady=(10,4))
        pill = tk.Frame(hdr, bg=C["purple"]); pill.pack(side="left")
        tk.Label(pill, text="  DILATION  ", bg=C["purple"], fg=C["bg_deep"],
                 font=("Ubuntu", 8, "bold"), pady=2).pack()

        for meta in STEPS[6]["params"]:
            ParamControl(card, meta, self.pvars, on_change=self._param_changed
                        ).pack(fill="x", pady=4)

    def _build_mask_panel(self):
        cb = tk.Frame(self.param_frame, bg=C["border_hi"])
        cb.pack(fill="x", padx=12, pady=10)
        card = tk.Frame(cb, bg=C["bg_raised"]); card.pack(fill="x", padx=1, pady=1)

        hdr = tk.Frame(card, bg=C["bg_raised"]); hdr.pack(fill="x", padx=10, pady=(10,4))
        pill = tk.Frame(hdr, bg=C["amber"]); pill.pack(side="left")
        tk.Label(pill, text="  MASK – BINARY FILL HOLE  ", bg=C["amber"], fg=C["bg_deep"],
                 font=("Ubuntu", 8, "bold"), pady=2).pack()

        for meta in STEPS[7]["params"]:
            ParamControl(card, meta, self.pvars, on_change=self._param_changed
                        ).pack(fill="x", pady=4)

    def _build_inpaint_panel(self):
        cb = tk.Frame(self.param_frame, bg=C["border_hi"])
        cb.pack(fill="x", padx=12, pady=10)
        card = tk.Frame(cb, bg=C["bg_raised"]); card.pack(fill="x", padx=1, pady=1)

        hdr = tk.Frame(card, bg=C["bg_raised"]); hdr.pack(fill="x", padx=10, pady=(10,4))
        pill = tk.Frame(hdr, bg=C["green"]); pill.pack(side="left")
        tk.Label(pill, text="  INPAINT  ", bg=C["green"], fg=C["bg_deep"],
                 font=("Ubuntu", 8, "bold"), pady=2).pack()

        for meta in STEPS[8]["params"]:
            ParamControl(card, meta, self.pvars, on_change=self._param_changed
                        ).pack(fill="x", pady=4)

    # ── ROI DRAG HANDLERS ─────────────────────────────────────────────────
    def _roi_start_drag(self, event):
        if self.current != 1 or self.img0 is None:
            return
        ox, oy = self._img_offset
        scale = self._img_scale if self._img_scale > 0 else 1.0
        self._drag_start_img = (
            int((event.x - ox) / scale),
            int((event.y - oy) / scale)
        )
        if self._temp_rect_id:
            self.canvas.delete(self._temp_rect_id)
            self._temp_rect_id = None

    def _roi_drag_motion(self, event):
        if self.current != 1 or self.img0 is None or not hasattr(self, "_drag_start_img"):
            return
        ox, oy = self._img_offset
        scale = self._img_scale if self._img_scale > 0 else 1.0
        cur = (
            int((event.x - ox) / scale),
            int((event.y - oy) / scale)
        )
        if self._temp_rect_id:
            self.canvas.delete(self._temp_rect_id)
        x0 = self._drag_start_img[0] * scale + ox
        y0 = self._drag_start_img[1] * scale + oy
        x1 = cur[0] * scale + ox
        y1 = cur[1] * scale + oy
        self._temp_rect_id = self.canvas.create_rectangle(
            x0, y0, x1, y1, outline="red", width=2, dash=(4, 2))

    def _roi_end_drag(self, event):
        if self.current != 1 or self.img0 is None or not hasattr(self, "_drag_start_img"):
            return
        ox, oy = self._img_offset
        scale = self._img_scale if self._img_scale > 0 else 1.0
        end = (
            int((event.x - ox) / scale),
            int((event.y - oy) / scale)
        )
        x1, y1 = self._drag_start_img
        x2, y2 = end
        x1, x2 = sorted([x1, x2])
        y1, y2 = sorted([y1, y2])
        self.roi_rect = [(x1, y1), (x2, y2)]
        self.state["roi_rect"] = self.roi_rect

        if self._temp_rect_id:
            self.canvas.delete(self._temp_rect_id)
            self._temp_rect_id = None
        del self._drag_start_img

        self._run_from(1)
        self._update_roi_status()

    def _update_roi_status(self):
        if self._roi_status_lbl is None:
            return
        if self.roi_rect:
            (x1, y1), (x2, y2) = self.roi_rect
            msg = f"Rectangle: ({x1}, {y1}) – ({x2}, {y2})"
        else:
            msg = "Drag on the image to select a rectangular ROI"
        self._roi_status_lbl.config(text=msg)

    def _roi_clear(self):
        self.roi_rect = None
        self.state["roi_rect"] = None
        if self.img0 is not None and self.current == 1:
            self._run_from(1)
        self._update_roi_status()

    def _roi_save_coords(self):
        self._save_config()

    # ── ROTATION / FLIP HELPERS ────────────────────────────────────────
    def _rotate_left(self):
        self.rotation = (self.rotation - 90) % 360
        self.state["rotation"] = self.rotation
        self._run_from(2)
        self._update_rot_lbl()

    def _rotate_right(self):
        self.rotation = (self.rotation + 90) % 360
        self.state["rotation"] = self.rotation
        self._run_from(2)
        self._update_rot_lbl()

    def _flip_h_toggle(self):
        self.flip_h = not self.flip_h
        self.state["flip_h"] = self.flip_h
        self._run_from(2)
        self._update_rot_lbl()

    def _flip_v_toggle(self):
        self.flip_v = not self.flip_v
        self.state["flip_v"] = self.flip_v
        self._run_from(2)
        self._update_rot_lbl()

    def _reset_rotation(self):
        self.rotation = 0
        self.flip_h = False
        self.flip_v = False
        self.state.update({"rotation": 0, "flip_h": False, "flip_v": False})
        self._run_from(2)
        self._update_rot_lbl()

    def _update_rot_lbl(self):
        if self._rot_lbl is None:
            return
        fh = "ON" if self.flip_h else "off"
        fv = "ON" if self.flip_v else "off"
        self._rot_lbl.config(
            text=f"Rotation: {self.rotation}°   |   H-Flip: {fh}   |   V-Flip: {fv}")

    # ── PARAMETER CHANGE HANDLER ───────────────────────────────────────
    PARAM_TO_STEP = {
        "CANNY_VAR":    5, "CANNY_MAXERR": 5,
        "CANNY_LO":     5, "CANNY_HI":     5,
        "CANNY_AP":     5, "CANNY_L2":     5,
        "DIL_SHAPE":    6, "DIL_K":        6, "DIL_I":        6,
        "MASK_CONN":    7, "MASK_ERODE":   7,
        "MASK_DILATE":  7, "MASK_OVERLAY": 7,
        "MASK_INVERT":  7,
        "INPAINT_METHOD": 8, "INPAINT_R":   8,
        "PAD":          9,
        "CLIP_LIMIT":   4, "TILE_SIZE":   4,
        "INT":         12,
        "S_MIN":       13, "S_MAX":      13,
        "ALPHA":       14, "EPS":        14,
        "SEL":         15,
        "NORM":        16,
        "THRESHOLD":   17, "OVERLAP":    17,
        "NUM_SIGMA":   17,
    }

    def _param_changed(self, *_):
        if self.img0 is None:
            return
        params = self._get_params()
        changed = [k for k, v in params.items()
                   if self._last_params.get(k) != v]

        if changed:
            earliest = min(self.PARAM_TO_STEP.get(k, self.current) for k in changed)
        else:
            earliest = self.current

        self._last_params = params.copy()
        self._run_from(earliest)

    # ── PIPELINE EXECUTION ───────────────────────────────────────────────
    def _run_from(self, from_step: int) -> None:
        params = self._get_params()
        self._clear_cache_from(from_step)

        for sid in range(from_step, self.current + 1):
            try:
                self.step_cache[sid] = STEP_RUNNERS[sid](self.state, params)
            except Exception as e:
                self.step_cache[sid] = None
                err_msg = f"[Step {sid}] {e}"
                self._log(err_msg)

        self._display_current()
        self._update_nav_buttons()

    def _clear_cache_from(self, start_id: int) -> None:
        for sid in range(start_id, MAX_STEP + 1):
            self.step_cache.pop(sid, None)

    def _display_current(self):
        arr = self.step_cache.get(self.current)
        if arr is None:
            self._draw_empty_canvas(); return
        if arr.ndim == 3:
            arr_rgb = cv2.cvtColor(arr, cv2.COLOR_BGR2RGB)
        else:
            arr_rgb = cv2.cvtColor(arr.astype(np.uint8), cv2.COLOR_GRAY2RGB)
        self._current_pil = Image.fromarray(arr_rgb)
        self._redraw_canvas()


    # ── CANVAS DRAWING ───────────────────────────────────────────────────
    def _redraw_canvas(self, _=None):
        if self._current_pil is None: return
        cw = max(self.canvas.winfo_width(),  1)
        ch = max(self.canvas.winfo_height(), 1)
        orig_w, orig_h = self._current_pil.size
        img = self._current_pil.copy()
        img.thumbnail((cw, ch), Image.LANCZOS)
        iw, ih = img.size

        self._img_scale  = iw / orig_w if orig_w > 0 else 1.0
        ox = (cw - iw) // 2; oy = (ch - ih) // 2
        self._img_offset = (ox, oy)

        self._tk_img = ImageTk.PhotoImage(img)
        self.canvas.delete("all")
        self.canvas.create_rectangle(ox+4, oy+4, ox+iw+4, oy+ih+4,
                                     fill="#000000", outline="")
        self.canvas.create_rectangle(ox-1, oy-1, ox+iw+1, oy+ih+1,
                                     outline=C["border_hi"], fill="")
        self.canvas.create_image(cw//2, ch//2, anchor="center", image=self._tk_img)

    def _draw_empty_canvas(self):
        self.canvas.update_idletasks()
        cw = max(self.canvas.winfo_width(), 400)
        ch = max(self.canvas.winfo_height(), 300)
        self.canvas.delete("all")
        cx, cy = cw // 2, ch // 2
        self.canvas.create_rectangle(cx-80, cy-60, cx+80, cy+60,
                                     outline=C["border_hi"], dash=(4,4), width=1)
        self.canvas.create_text(cx, cy-14, text="▲", fill=C["border_hi"], font=("Ubuntu", 24))
        self.canvas.create_text(cx, cy+16, text="Load image to begin",
                                fill=C["border_hi"], font=("Ubuntu", 10, "bold"))
        self.canvas.create_text(cx, cy-24, text="PNG  ·  JPG  ·  BMP  ·  TIFF",
                                fill=C["text_lo"], font=("Ubuntu", 8))

    # ── NAVIGATION ───────────────────────────────────────────────────────
    def _jump_to(self, idx):
        if self.img0 is None: return
        old = self.current; self.current = idx
        self._run_from(old + 1 if idx > old else idx)
        self._refresh_step_ui(); self._update_nav_buttons()

    def _go_next(self):
        if self.current < MAX_STEP:
            self.current += 1; self._run_from(self.current)
            self._refresh_step_ui(); self._update_nav_buttons()

    def _go_prev(self):
        if self.current > 0:
            self.current -= 1; self._display_current()
            self._refresh_step_ui(); self._update_nav_buttons()

    # ── UI REFRESH ───────────────────────────────────────────────────────
    def _refresh_step_ui(self):
        step = STEPS[self.current]
        self.step_tag_lbl.config(
            text=f"[{step['tag']}]  STEP {self.current:02d}/{MAX_STEP:02d}  ·  ")
        self.step_title_lbl.config(text=step["title"].upper())
        self.step_desc_lbl.config(text=step["desc"])
        self.step_ind_lbl.config(
            text=f"STEP {self.current} OF {MAX_STEP}   ·   {step['title']}")

        self.canvas.config(cursor="crosshair" if self.current == 1 else "")

        for i, d in enumerate(self.dots):
            d.delete("all")
            if i < self.current:
                d.create_oval(1, 1, 9, 9, fill=C["cyan_dim"], outline="")
            elif i == self.current:
                d.create_oval(1, 1, 9, 9, fill=C["cyan"], outline="")
                d.create_oval(3, 3, 7, 7, fill=C["bg_deep"], outline="")
            else:
                d.create_oval(1, 1, 9, 9, fill=C["bg_hover"], outline="")

        for i, b in enumerate(self.step_btns):
            if i == self.current:
                b.config(bg=C["cyan"], fg=C["bg_deep"])
            elif i < self.current:
                b.config(bg=C["bg_raised"], fg=C["green"])
            else:
                b.config(bg=C["bg_raised"], fg=C["text_lo"])

        for w in self.param_frame.winfo_children():
            w.destroy()
        self._roi_status_lbl = None
        self._rot_lbl        = None

        if self.current == 1:
            self._build_roi_panel()
        elif self.current == 2:
            self._build_rotate_panel()
        elif self.current == 5:
            self._build_canny_panel()
        elif self.current == 6:
            self._build_dilation_panel()
        elif self.current == 7:
            self._build_mask_panel()
        elif self.current == 8:
            self._build_inpaint_panel()
        elif step["params"]:
            for meta in step["params"]:
                ParamControl(self.param_frame, meta, self.pvars,
                             on_change=self._param_changed).pack(fill="x")
        else:
            cb = tk.Frame(self.param_frame, bg=C["border_hi"])
            cb.pack(fill="x", padx=12, pady=14)
            card = tk.Frame(cb, bg=C["bg_raised"]); card.pack(fill="x", padx=1, pady=1)
            tk.Label(card, text="VIEW ONLY", bg=C["bg_raised"], fg=C["text_lo"],
                     font=("Ubuntu", 8, "bold"), pady=6).pack()
            tk.Label(card, text="No adjustable parameters.\nResult updates automatically.",
                     bg=C["bg_raised"], fg=C["text_lo"], font=("Ubuntu", 9),
                     justify="center", pady=10).pack()

        self.param_canvas.yview_moveto(0)
    def _init_log_ui(self, parent):

        log_frame = tk.Frame(parent, bg=C["bg_base"])
        log_frame.pack(fill="both", expand=True, padx=20, pady=(0, 12))

        self.log_text = scrolledtext.ScrolledText(
            log_frame,
            height=8,
            bg=C["bg_deep"],
            fg=C["text_mid"],
            insertbackground=C["text_mid"],
            font=("Ubuntu", 9),
            wrap="word",
            state="disabled",   # start as read‑only
            relief="flat",
            borderwidth=0,
        )
        self.log_text.pack(fill="both", expand=True)
    def _update_nav_buttons(self):
        has = self.img0 is not None
        self.prev_btn.config(
            state="normal" if has and self.current > 0 else "disabled",
            bg=C["bg_raised"] if has and self.current > 0 else C["bg_deep"],
            fg=C["text_mid"] if has and self.current > 0 else C["text_lo"])
        self.next_btn.config(
            state="normal" if has and self.current < MAX_STEP else "disabled",
            bg=C["cyan"]   if has and self.current < MAX_STEP else C["bg_deep"],
            fg=C["bg_deep"] if has and self.current < MAX_STEP else C["text_lo"])

    def _on_tab_changed(self, event=None):
        pass

    # ── CLEANUP ────────────────────────────────────────────────────────
    def destroy(self):
        try:
            if hasattr(self, "_viz_script") and os.path.exists(self._viz_script):
                pass  # viz.py is a permanent file; nothing to delete
        except Exception:
            pass
        super().destroy()


if __name__ == "__main__":
    app = BlobGUI()
    app.config_path = "config.json"
    app._load_config()
    app.mainloop()
