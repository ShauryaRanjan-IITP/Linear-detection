"""
Circular Void Ground Truth Annotator
------------------------------------
Dependencies:
    pip install numpy Pillow

Tkinter is included with standard Windows Python installations.

Coordinate convention:
    Annotations are stored in Step-2 coordinates:
    after GS3 ROI crop + rotation + flips, before padding.
    The same transformations are read from GS3 config.json.
"""

import os
import sys
import json
import tkinter as tk
from tkinter import filedialog, messagebox
from PIL import Image, ImageTk, ImageOps, ImageDraw, ImageFont

EXTS = (".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff")
JSON_NAME = "ground_truth.json"
OUTPUT_FOLDER = "ground_truth"

BG = "#202124"
PANEL = "#292b30"
TEXT = "#f1f3f4"
MUTED = "#aeb4bc"
GREEN = "#43a66b"
RED = "#e05b5b"
YELLOW = "#ffd166"
BLUE = "#58a6ff"


def load_config(path):
    """Read only the geometric settings used by GS3 Steps 1 and 2."""
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)

    roi = data.get("roi_rect")
    rotation = int(data.get("rotation", 0)) % 360
    flip_h = bool(data.get("flip_h", False))
    flip_v = bool(data.get("flip_v", False))

    if rotation not in (0, 90, 180, 270):
        raise ValueError("GS3 rotation must be 0, 90, 180, or 270 degrees.")

    return {
        "roi_rect": roi,
        "rotation": rotation,
        "flip_h": flip_h,
        "flip_v": flip_v,
    }


def apply_gs3_geometry(image, config):
    """
    Match GS3 run_step1 + run_step2:
      ROI crop -> clockwise rotation -> horizontal flip -> vertical flip.
    The ROI operation in GS3 is equivalent to this crop for the resulting
    ROI image (the outside mask is discarded by the crop).
    """
    roi = config["roi_rect"]
    if roi:
        (x1, y1), (x2, y2) = roi
        x1, x2 = sorted((int(x1), int(x2)))
        y1, y2 = sorted((int(y1), int(y2)))
        x1 = max(0, min(image.width, x1))
        x2 = max(0, min(image.width, x2))
        y1 = max(0, min(image.height, y1))
        y2 = max(0, min(image.height, y2))
        if x2 <= x1 or y2 <= y1:
            raise ValueError(f"Invalid ROI rectangle: {roi}")
        image = image.crop((x1, y1, x2, y2))

    rotation = config["rotation"]
    if rotation == 90:
        image = image.transpose(Image.Transpose.ROTATE_270)  # clockwise
    elif rotation == 180:
        image = image.transpose(Image.Transpose.ROTATE_180)
    elif rotation == 270:
        image = image.transpose(Image.Transpose.ROTATE_90)   # counter-clockwise

    if config["flip_h"]:
        image = ImageOps.mirror(image)
    if config["flip_v"]:
        image = ImageOps.flip(image)

    return image


def load_display_image(path):
    """Load as grayscale; normalize high-bit-depth images for display."""
    image = Image.open(path)

    if image.mode in ("I;16", "I;16B", "I;16L", "I", "F"):
        import numpy as np
        arr = np.asarray(image).astype("float32")
        lo = float(np.percentile(arr, 0.5))
        hi = float(np.percentile(arr, 99.5))
        if hi <= lo:
            hi = lo + 1.0
        arr = ((arr - lo) / (hi - lo) * 255.0).clip(0, 255).astype("uint8")
        image = Image.fromarray(arr, mode="L")
    else:
        image = image.convert("L")

    return image


class CircularVoidAnnotator:
    def __init__(self, root, image_folder, config, config_path):
        self.root = root
        self.image_folder = image_folder
        self.config = config
        self.config_path = config_path

        self.output_folder = os.path.join(os.path.dirname(image_folder), OUTPUT_FOLDER)
        os.makedirs(self.output_folder, exist_ok=True)
        self.json_path = os.path.join(self.output_folder, JSON_NAME)

        self.files = sorted(
            f for f in os.listdir(image_folder)
            if f.lower().endswith(EXTS)
        )
        if not self.files:
            messagebox.showerror("No images", f"No supported images found in:\n{image_folder}")
            root.destroy()
            return

        self.annotations = self.load_annotations()
        self.index = 0

        self.image = None
        self.tk_image = None
        self.image_width = 0
        self.image_height = 0

        self.scale = 1.0
        self.offset_x = 0.0
        self.offset_y = 0.0

        self.drag_start = None
        self.preview_circle = None
        self.pan_start = None

        self._build_ui()
        self._resume_position()
        self.root.after(120, lambda: self.load_image(self.index))

    # --------------------------- persistence ---------------------------

    def load_annotations(self):
        if not os.path.exists(self.json_path):
            return {}

        try:
            with open(self.json_path, "r", encoding="utf-8") as f:
                payload = json.load(f)
            return payload.get("images", {})
        except Exception as exc:
            messagebox.showwarning(
                "Could not load annotations",
                f"{exc}\nA new annotation session will be started. "
                "The existing file will not be overwritten until you save."
            )
            return {}

    def save(self):
        payload = {
            "schema_version": 1,
            "coordinate_system": "gs3_step2_after_roi_rotation_flip_before_padding",
            "source_image_folder": os.path.abspath(self.image_folder),
            "gs3_config_path": os.path.abspath(self.config_path) if self.config_path else None,
            "transform": self.config,
            "images": self.annotations,
        }

        tmp_path = self.json_path + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)
        os.replace(tmp_path, self.json_path)
        self.refresh_image_list()

    def current_record(self):
        filename = self.files[self.index]
        if filename not in self.annotations:
            self.annotations[filename] = {
                "reviewed": False,
                "contains_void": None,
                "width": self.image_width,
                "height": self.image_height,
                "center": None,
                "radius": None,
            }
        rec = self.annotations[filename]
        rec["width"] = self.image_width
        rec["height"] = self.image_height
        return rec

    def _resume_position(self):
        for i, filename in enumerate(self.files):
            if not self.annotations.get(filename, {}).get("reviewed", False):
                self.index = i
                return
        self.index = 0

    # ------------------------------ UI ---------------------------------

    def _build_ui(self):
        self.root.title("Circular Void — Ground Truth Annotator")
        self.root.geometry("1450x900")
        self.root.minsize(1050, 650)
        self.root.configure(bg=BG)

        top = tk.Frame(self.root, bg=PANEL, padx=12, pady=8)
        top.pack(side="top", fill="x")

        tk.Label(
            top, text="CIRCULAR VOID  /  GROUND TRUTH",
            bg=PANEL, fg=TEXT, font=("Segoe UI", 13, "bold")
        ).pack(side="left")

        self.transform_label = tk.Label(
            top,
            text=self._transform_summary(),
            bg=PANEL, fg=MUTED, font=("Segoe UI", 9)
        )
        self.transform_label.pack(side="right")

        body = tk.Frame(self.root, bg=BG)
        body.pack(fill="both", expand=True)

        # Left image list
        left = tk.Frame(body, bg=PANEL, width=250)
        left.pack(side="left", fill="y", padx=(8, 4), pady=8)
        left.pack_propagate(False)

        tk.Label(
            left, text="IMAGES  ·  ✓ reviewed",
            bg=PANEL, fg=TEXT, font=("Segoe UI", 10, "bold"), anchor="w"
        ).pack(fill="x", padx=10, pady=(10, 6))

        list_frame = tk.Frame(left, bg=PANEL)
        list_frame.pack(fill="both", expand=True, padx=6, pady=(0, 8))
        scrollbar = tk.Scrollbar(list_frame)
        scrollbar.pack(side="right", fill="y")

        self.listbox = tk.Listbox(
            list_frame, yscrollcommand=scrollbar.set,
            bg="#18191c", fg=TEXT, selectbackground="#315b7d",
            selectforeground="white", relief="flat",
            font=("Consolas", 10), activestyle="none",
            exportselection=False
        )
        self.listbox.pack(side="left", fill="both", expand=True)
        scrollbar.config(command=self.listbox.yview)
        self.listbox.bind("<<ListboxSelect>>", self.on_list_select)

        # Main image canvas
        center = tk.Frame(body, bg=BG)
        center.pack(side="left", fill="both", expand=True, padx=4, pady=8)

        self.canvas = tk.Canvas(
            center, bg="#111214", highlightthickness=1,
            highlightbackground="#41444b", cursor="crosshair"
        )
        self.canvas.pack(fill="both", expand=True)

        self.canvas.bind("<Configure>", lambda _e: self.redraw())
        self.canvas.bind("<ButtonPress-1>", self.on_left_press)
        self.canvas.bind("<B1-Motion>", self.on_left_drag)
        self.canvas.bind("<ButtonRelease-1>", self.on_left_release)
        self.canvas.bind("<MouseWheel>", self.on_mouse_wheel)
        self.canvas.bind("<Button-4>", self.on_mouse_wheel)
        self.canvas.bind("<Button-5>", self.on_mouse_wheel)
        self.canvas.bind("<ButtonPress-3>", self.on_pan_start)
        self.canvas.bind("<B3-Motion>", self.on_pan_move)

        # Right controls
        right = tk.Frame(body, bg=PANEL, width=245)
        right.pack(side="right", fill="y", padx=(4, 8), pady=8)
        right.pack_propagate(False)

        tk.Label(
            right, text="ANNOTATION",
            bg=PANEL, fg=TEXT, font=("Segoe UI", 11, "bold")
        ).pack(anchor="w", padx=12, pady=(12, 8))

        self.file_label = tk.Label(
            right, text="", bg=PANEL, fg=BLUE,
            font=("Segoe UI", 10, "bold"), wraplength=215
        )
        self.file_label.pack(anchor="w", padx=12, pady=4)

        self.class_label = tk.Label(
            right, text="Void status: Not reviewed",
            bg=PANEL, fg=YELLOW, font=("Segoe UI", 10)
        )
        self.class_label.pack(anchor="w", padx=12, pady=(10, 8))

        self._button(right, "YES — VOID PRESENT", GREEN, self.mark_positive)
        self._button(right, "NO — NO VOID", RED, self.mark_negative)

        tk.Frame(right, bg="#45484f", height=1).pack(fill="x", padx=12, pady=12)

        tk.Label(
            right, text="CIRCLE DETAILS",
            bg=PANEL, fg=TEXT, font=("Segoe UI", 10, "bold")
        ).pack(anchor="w", padx=12, pady=(0, 6))

        self.details_label = tk.Label(
            right, text="Centre: —\nRadius: —",
            bg=PANEL, fg=MUTED, font=("Consolas", 10),
            justify="left"
        )
        self.details_label.pack(anchor="w", padx=12, pady=4)

        self._button(right, "CLEAR / REDRAW CIRCLE", "#555b66", self.clear_circle)
        self._button(right, "MARK REVIEWED  →", BLUE, self.confirm_and_next)

        tk.Frame(right, bg="#45484f", height=1).pack(fill="x", padx=12, pady=12)

        self._button(right, "PREVIOUS  ←", "#3c414a", lambda: self.go(-1))
        self._button(right, "NEXT  →", "#3c414a", lambda: self.go(1))
        self._button(right, "FIT IMAGE  (F)", "#3c414a", self.fit_image)
        self._button(right, "SAVE NOW", "#3c414a", self.save)

        help_text = (
            "HOW TO ANNOTATE\n"
            "1. Mark YES or NO.\n"
            "2. For YES: left-click the centre,\n"
            "   drag to the circumference,\n"
            "   then release.\n"
            "3. Drag again to replace the circle.\n\n"
            "Mouse wheel: zoom\n"
            "Right-drag: pan\n"
            "F: fit image\n"
            "← / →: previous / next\n"
            "Enter: mark reviewed + next"
        )
        tk.Label(
            right, text=help_text, bg=PANEL, fg=MUTED,
            font=("Segoe UI", 8), justify="left", wraplength=220
        ).pack(anchor="w", padx=12, pady=(12, 8))

        self.status = tk.StringVar(value="Ready")
        tk.Label(
            self.root, textvariable=self.status,
            bg="#17181b", fg=MUTED, anchor="w",
            font=("Consolas", 9), padx=8, pady=5
        ).pack(side="bottom", fill="x")

        self.root.bind("<Left>", lambda _e: self.go(-1))
        self.root.bind("<Right>", lambda _e: self.go(1))
        self.root.bind("<Return>", lambda _e: self.confirm_and_next())
        self.root.bind("f", lambda _e: self.fit_image())
        self.root.bind("F", lambda _e: self.fit_image())
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

        self.refresh_image_list()

    def _button(self, parent, text, color, command):
        tk.Button(
            parent, text=text, command=command,
            bg=color, fg="#101114", activebackground=color,
            activeforeground="#101114", relief="flat", bd=0,
            cursor="hand2", font=("Segoe UI", 9, "bold"),
            pady=8
        ).pack(fill="x", padx=12, pady=3)

    def _transform_summary(self):
        roi = "ROI" if self.config["roi_rect"] else "Full image"
        return (
            f"{roi}  |  Rotation {self.config['rotation']}°  |  "
            f"H-flip {self.config['flip_h']}  |  V-flip {self.config['flip_v']}"
        )

    # ------------------------- image handling --------------------------

    def load_image(self, index):
        if not self.files:
            return
        self.index = max(0, min(len(self.files) - 1, index))
        filename = self.files[self.index]
        path = os.path.join(self.image_folder, filename)

        try:
            raw = load_display_image(path)
            self.image = apply_gs3_geometry(raw, self.config)
        except Exception as exc:
            messagebox.showerror("Image error", f"{filename}\n\n{exc}")
            return

        self.image_width, self.image_height = self.image.size
        self.drag_start = None
        self.preview_circle = None

        rec = self.annotations.get(filename)
        if rec:
            rec["width"] = self.image_width
            rec["height"] = self.image_height

        self.fit_image()
        self.refresh_image_list()
        self.update_controls()
        self.status.set(
            f"[{self.index + 1}/{len(self.files)}] {filename}  |  "
            f"{self.image_width} × {self.image_height} px"
        )

    def fit_image(self):
        if self.image is None:
            return
        cw = max(self.canvas.winfo_width(), 100)
        ch = max(self.canvas.winfo_height(), 100)
        self.scale = min(cw / self.image_width, ch / self.image_height)
        self.offset_x = (cw - self.image_width * self.scale) / 2
        self.offset_y = (ch - self.image_height * self.scale) / 2
        self.redraw()

    def refresh_image_list(self):
        if not hasattr(self, "listbox"):
            return
        self.listbox.delete(0, "end")
        for filename in self.files:
            rec = self.annotations.get(filename, {})
            reviewed = "✓" if rec.get("reviewed") else "·"
            status = rec.get("contains_void")
            mark = "VOID" if status is True else ("EMPTY" if status is False else "—")
            self.listbox.insert("end", f"{reviewed} {filename}  [{mark}]")
        if self.files:
            self.listbox.selection_clear(0, "end")
            self.listbox.selection_set(self.index)
            self.listbox.see(self.index)

    def on_list_select(self, _event):
        selected = self.listbox.curselection()
        if selected and selected[0] != self.index:
            self.save()
            self.load_image(selected[0])
        self.canvas.focus_set()

    # ---------------------- coordinate conversion ----------------------

    def canvas_to_image(self, cx, cy):
        return (
            (cx - self.offset_x) / self.scale,
            (cy - self.offset_y) / self.scale
        )

    def image_to_canvas(self, ix, iy):
        return (
            self.offset_x + ix * self.scale,
            self.offset_y + iy * self.scale
        )

    def inside_image(self, x, y):
        return 0 <= x < self.image_width and 0 <= y < self.image_height

    # ------------------------- annotation logic ------------------------

    def mark_positive(self):
        rec = self.current_record()
        rec["contains_void"] = True
        rec["center"] = None
        rec["radius"] = None
        rec["reviewed"] = False
        self.save()
        self.update_controls()
        self.redraw()

    def mark_negative(self):
        rec = self.current_record()
        rec["contains_void"] = False
        rec["center"] = None
        rec["radius"] = None
        rec["reviewed"] = False
        self.save()
        self.update_controls()
        self.redraw()

    def clear_circle(self):
        rec = self.current_record()
        rec["center"] = None
        rec["radius"] = None
        rec["reviewed"] = False
        self.save()
        self.update_controls()
        self.redraw()

    def on_left_press(self, event):
        if self.image is None:
            return
        self.canvas.focus_set()
        self.drag_start = self.canvas_to_image(event.x, event.y)
        if not self.inside_image(*self.drag_start):
            self.drag_start = None
            return
        rec = self.annotations.get(self.files[self.index], {})
        if rec.get("contains_void") is not True:
            self.status.set("Mark YES — VOID PRESENT before drawing a circle.")
            self.drag_start = None
            return
        self.preview_circle = (self.drag_start[0], self.drag_start[1], 0.0)

    def on_left_drag(self, event):
        if self.drag_start is None:
            return
        x, y = self.canvas_to_image(event.x, event.y)
        cx, cy = self.drag_start
        radius = ((x - cx) ** 2 + (y - cy) ** 2) ** 0.5
        self.preview_circle = (cx, cy, radius)
        self.redraw()

    def on_left_release(self, event):
        if self.drag_start is None:
            return
        x, y = self.canvas_to_image(event.x, event.y)
        cx, cy = self.drag_start
        radius = ((x - cx) ** 2 + (y - cy) ** 2) ** 0.5
        self.drag_start = None
        self.preview_circle = None

        if radius < 1:
            self.redraw()
            return

        rec = self.current_record()
        rec["center"] = [round(cx, 3), round(cy, 3)]
        rec["radius"] = round(radius, 3)
        rec["reviewed"] = False
        self.save()
        self.update_controls()
        self.redraw()

    def update_controls(self):
        if not self.files:
            return
        filename = self.files[self.index]
        rec = self.annotations.get(filename, {})
        status = rec.get("contains_void")
        reviewed = rec.get("reviewed", False)

        if status is True:
            text = "Void status: YES"
            color = GREEN
        elif status is False:
            text = "Void status: NO"
            color = RED
        else:
            text = "Void status: Not set"
            color = YELLOW

        if reviewed:
            text += "  ·  REVIEWED"
        self.class_label.config(text=text, fg=color)
        self.file_label.config(text=filename)

        center = rec.get("center")
        radius = rec.get("radius")
        if center is not None and radius is not None:
            details = (
                f"Centre: ({center[0]:.2f}, {center[1]:.2f})\n"
                f"Radius: {radius:.2f} px"
            )
        else:
            details = "Centre: —\nRadius: —"
        self.details_label.config(text=details)

    # ------------------------------ drawing ----------------------------

    def redraw(self):
        if self.image is None or not hasattr(self, "canvas"):
            return

        canvas = self.canvas
        canvas.delete("all")

        cw = max(canvas.winfo_width(), 1)
        ch = max(canvas.winfo_height(), 1)
        scale = self.scale if self.scale > 0 else 1.0

        # Draw only the visible portion to avoid resizing huge source images.
        x0 = max(0, int((-self.offset_x) / scale))
        y0 = max(0, int((-self.offset_y) / scale))
        x1 = min(self.image_width, int((cw - self.offset_x) / scale) + 1)
        y1 = min(self.image_height, int((ch - self.offset_y) / scale) + 1)

        if x1 > x0 and y1 > y0:
            crop = self.image.crop((x0, y0, x1, y1))
            w = max(1, int(round((x1 - x0) * scale)))
            h = max(1, int(round((y1 - y0) * scale)))
            resample = Image.Resampling.NEAREST if scale >= 2 else Image.Resampling.BILINEAR
            crop = crop.resize((w, h), resample)
            self.tk_image = ImageTk.PhotoImage(crop)
            canvas.create_image(
                self.offset_x + x0 * scale,
                self.offset_y + y0 * scale,
                anchor="nw", image=self.tk_image
            )

        rec = self.annotations.get(self.files[self.index], {})
        center = rec.get("center")
        radius = rec.get("radius")

        if center is not None and radius is not None:
            self._draw_circle(center[0], center[1], radius, GREEN, 2)

        if self.preview_circle is not None:
            cx, cy, r = self.preview_circle
            self._draw_circle(cx, cy, r, YELLOW, 2)

    def _draw_circle(self, cx, cy, radius, color, width):
        px, py = self.image_to_canvas(cx, cy)
        pr = radius * self.scale
        self.canvas.create_oval(
            px - pr, py - pr, px + pr, py + pr,
            outline=color, width=width
        )
        self.canvas.create_line(px - 7, py, px + 7, py, fill=color, width=1)
        self.canvas.create_line(px, py - 7, px, py + 7, fill=color, width=1)
        self.canvas.create_oval(
            px - 2, py - 2, px + 2, py + 2,
            fill=color, outline=color
        )

    # -------------------------- zoom and pan ---------------------------

    def on_mouse_wheel(self, event):
        if self.image is None:
            return
        if getattr(event, "num", None) == 4 or getattr(event, "delta", 0) > 0:
            factor = 1.25
        else:
            factor = 0.8

        new_scale = min(max(self.scale * factor, 0.02), 50.0)
        factor = new_scale / self.scale

        self.offset_x = event.x - (event.x - self.offset_x) * factor
        self.offset_y = event.y - (event.y - self.offset_y) * factor
        self.scale = new_scale
        self.redraw()

    def on_pan_start(self, event):
        self.pan_start = (event.x, event.y, self.offset_x, self.offset_y)

    def on_pan_move(self, event):
        if self.pan_start is None:
            return
        sx, sy, ox, oy = self.pan_start
        self.offset_x = ox + event.x - sx
        self.offset_y = oy + event.y - sy
        self.redraw()

    # ---------------------------- navigation ---------------------------

    def confirm_and_next(self):
        rec = self.current_record()
        status = rec.get("contains_void")

        if status is None:
            messagebox.showwarning(
                "Classification required",
                "Mark whether this image contains a void (YES or NO)."
            )
            return
        if status is True and (rec.get("center") is None or rec.get("radius") is None):
            messagebox.showwarning(
                "Circle required",
                "This image is marked positive. Draw the void centre and radius first."
            )
            return

        rec["reviewed"] = True
        self.save()
        self.update_controls()

        if self.index < len(self.files) - 1:
            self.load_image(self.index + 1)
        else:
            self.refresh_image_list()
            messagebox.showinfo("Dataset reviewed", "You have reached the last image.")

    def go(self, step):
        target = self.index + step
        if 0 <= target < len(self.files):
            self.save()
            self.load_image(target)

    def on_close(self):
        try:
            self.save()
        finally:
            self.root.destroy()


def main():
    root = tk.Tk()
    root.withdraw()

    script_dir = os.path.dirname(os.path.abspath(__file__))
    default_config = os.path.join(script_dir, "config.json")

    if os.path.isfile(default_config):
        use_default = messagebox.askyesno(
            "GS3 configuration",
            f"Use the config.json beside this annotator?\n\n{default_config}"
        )
        config_path = default_config if use_default else filedialog.askopenfilename(
            title="Select the config.json used by GS3",
            filetypes=[("JSON files", "*.json"), ("All files", "*.*")]
        )
    else:
        config_path = filedialog.askopenfilename(
            title="Select the config.json used by GS3",
            filetypes=[("JSON files", "*.json"), ("All files", "*.*")]
        )

    if config_path:
        try:
            config = load_config(config_path)
        except Exception as exc:
            messagebox.showerror("Configuration error", str(exc))
            root.destroy()
            return
    else:
        if not messagebox.askyesno(
            "No GS3 config selected",
            "No config.json was selected. Continue with identity geometry "
            "(no ROI, no rotation, no flips)?\n\nOnly do this if GS3 uses those same settings."
        ):
            root.destroy()
            return
        config = {
            "roi_rect": None,
            "rotation": 0,
            "flip_h": False,
            "flip_v": False,
        }
        config_path = None

    image_folder = filedialog.askdirectory(title="Select the folder containing the 19 images")
    if not image_folder:
        root.destroy()
        return

    root.deiconify()
    CircularVoidAnnotator(root, image_folder, config, config_path)
    root.mainloop()


if __name__ == "__main__":
    main()
