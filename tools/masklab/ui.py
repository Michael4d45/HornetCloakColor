"""Local Tk review desk. All model work runs outside the UI thread."""

import json
import tkinter as tk
import webbrowser
from pathlib import Path
from queue import Empty, Queue
from threading import Thread
from tkinter import filedialog, messagebox, ttk

import colors
import cv2
import detector
import numpy as np
import safety
from holdout import Holdout
from model import (
    SHEETS,
    TILE,
    WORK,
    discover,
    mask_path,
    profile_path,
    review,
    training_paths,
)
from PIL import Image, ImageTk
from regions import sprite_at
from review import approve

STRIP_PIXELS = 1 << 15


def display_path(path):
    return str(path.relative_to(SHEETS) if path.is_relative_to(SHEETS) else path)


def profile_train_options(target):
    """Preserve neural v8 (residual vs standalone) mode when retraining an existing profile."""
    path = Path(target)
    if not path.is_file():
        return {"use_neural": False, "standalone": False}
    with np.load(path, allow_pickle=False) as saved:
        if int(saved["version"]) != 8:
            return {"use_neural": False, "standalone": False}
        arch = json.loads(str(saved["arch"]))
        return {"use_neural": True, "standalone": not arch.get("residual", False)}


def render(rgba, old, proposal, draft, mode, *, tint="Overlay"):
    """Composite only the visible viewport."""
    if mode == "Draft mask":
        return draft
    # Every pixel is independent, so short strips only keep the float temporaries small.
    height, width = rgba.shape[:2]
    rows = max(1, STRIP_PIXELS // width)
    out = np.empty((height, width, 3), np.uint8)
    for top in range(0, height, rows):
        strip = np.s_[top : top + rows]
        layers = (None if a is None else a[strip] for a in (old, proposal, draft))
        out[strip] = composite(rgba[strip], *layers, mode, tint)
    return out


def composite(rgba, old, proposal, draft, mode, tint):
    layer = None
    if mode not in ("Original", "Difference"):
        layer = {"Existing": old, "Draft": draft}.get(mode, proposal)
        if tint and tint != "Overlay" and layer is not None:
            return colors.render(rgba, layer, tint)
    rgb = colors.over_backdrop(rgba)
    if mode == "Difference" and old is not None:
        diff = (proposal.astype(np.float32) - old) / 255
        rgb *= 0.55
        rgb += np.maximum(diff, 0)[:, :, None] * [24, 215, 188]
        rgb += np.maximum(-diff, 0)[:, :, None] * [255, 107, 40]
    elif mode != "Original" and layer is not None:
        weight = layer[:, :, None].astype(np.float32) / 255 * 0.76
        rgb = rgb * (1 - weight) + [45, 222, 222] * weight
    return np.clip(rgb, 0, 255).astype(np.uint8)


class Desk:
    def __init__(self, root):
        self.root = root
        root.title("Mask Lab   /   Hornet Cloak Color")
        root.geometry("1220x820")
        root.minsize(940, 720)
        self.result = None
        self.shrunk, self.shrunk_view = [], None
        self.busy = self.dirty = False
        self.history = []
        self.paths = discover()
        self.status = tk.StringVar(value="Choose a profile or train one from your labelled sheets.")
        self.summary = tk.StringVar(value="Open a sheet to inspect its cloak mask.")
        self.position = tk.StringVar(value="No region selected")
        self.mode = tk.StringVar(value="Draft")
        self.tool = tk.StringVar(value="Pan")
        self.radius = tk.IntVar(value=6)
        self.filter_regions = tk.BooleanVar(value=True)
        self.changes = tk.StringVar(value="All regions")
        self.tint = tk.StringVar(value="Overlay")
        self.motion = tk.BooleanVar(value=True)
        self.edges = tk.BooleanVar(value=True)
        top = ttk.Frame(root, padding=10)
        top.pack(fill="x")
        self.sheet = ttk.Combobox(top, state="readonly", width=36)
        self.refresh_paths()
        self.sheet.pack(side="left", expand=True, fill="x")
        ttk.Button(top, text="Browse…", command=self.browse).pack(side="left", padx=5)
        self.profile = ttk.Combobox(top, state="readonly", width=18)
        self.profiles()
        self.profile.pack(side="left")
        ttk.Button(top, text="Train profile…", command=self.train).pack(side="left", padx=5)
        ttk.Checkbutton(top, text="Sprite filter", variable=self.filter_regions).pack(
            side="left", padx=4
        )
        blur = ttk.Checkbutton(top, text="Motion", variable=self.motion)
        ttk.Checkbutton(
            top,
            text="Refine edges",
            variable=self.edges,
            command=lambda: blur.configure(state="normal" if self.edges.get() else "disabled"),
        ).pack(side="left", padx=4)
        blur.pack(side="left", padx=4)
        ttk.Button(top, text="Predict", command=self.predict).pack(side="left")
        summary_row = ttk.Frame(root)
        summary_row.pack(fill="x")
        ttk.Button(summary_row, text="Animation review…", command=self.animate).pack(
            side="right", padx=10
        )
        ttk.Label(summary_row, textvariable=self.summary, padding=(12, 3, 12, 9)).pack(side="left")
        ttk.Label(root, textvariable=self.status, padding=8).pack(side="bottom", anchor="w")
        side = ttk.Frame(root, padding=(12, 0, 12, 8))
        side.pack(side="left", fill="y")

        def section(text):
            ttk.Label(
                side,
                text=text,
                font=("TkDefaultFont", 10, "bold"),
                padding=(0, 8, 0, 4),
            ).pack(anchor="w")

        def button(text, command):
            ttk.Button(side, text=text, command=command).pack(fill="x", pady=1)

        section("View")
        self.views = {}
        for mode in (
            "Original",
            "Existing",
            "Before edges",
            "Before filter",
            "Prediction",
            "Difference",
            "Draft",
            "Draft mask",
        ):
            radio = ttk.Radiobutton(
                side, text=mode, value=mode, variable=self.mode, command=self.draw
            )
            radio.pack(anchor="w")
            self.views[mode] = radio
        ttk.Label(side, text="Diff   + teal    − orange").pack(anchor="w", pady=4)
        row = ttk.Frame(side)
        row.pack(fill="x")
        ttk.Button(row, text="Fit sheet", command=self.fit).pack(side="left")
        palette = ttk.Combobox(
            row,
            textvariable=self.tint,
            state="readonly",
            width=8,
            values=("Overlay", "Cyan", *colors.CHECKS),
        )
        palette.bind("<<ComboboxSelected>>", lambda _: self.draw())
        palette.pack(side="right")
        self.change_toggle = ttk.Combobox(
            side, textvariable=self.changes, state="disabled", width=18
        )
        self.change_toggle.bind("<<ComboboxSelected>>", lambda _: self.change_queue())
        self.change_toggle.pack(anchor="w", pady=(6, 0))
        ttk.Label(side, textvariable=self.position).pack(anchor="w")
        row = ttk.Frame(side)
        row.pack(fill="x")
        for name, step in [("‹ Prev", -1), ("Next ›", 1)]:
            ttk.Button(row, text=name, width=8, command=lambda s=step: self.jump(s)).pack(
                side="left", fill="x", expand=True
            )
        button("Use prediction in box", lambda: self.copy_region(True))
        self.recover = ttk.Button(
            side,
            text="Recover filtered pixels",
            command=self.recover_pixels,
            state="disabled",
        )
        self.recover.pack(fill="x", pady=1)
        button("Restore box", lambda: self.copy_region(False))
        section("Edit draft")
        ttk.Combobox(
            side,
            textvariable=self.tool,
            values=(
                "Pan",
                "Paint",
                "Erase",
                "Copy prediction",
                "Clear sprite",
                "Recover sprite",
            ),
            state="readonly",
            width=17,
        ).pack(fill="x")
        row = ttk.Frame(side)
        row.pack(anchor="w", pady=4)
        ttk.Label(row, text="Radius   ").pack(side="left")
        ttk.Spinbox(row, from_=1, to=128, textvariable=self.radius, width=4, state="readonly").pack(
            side="left"
        )
        button("Undo", self.undo)
        button("Use entire prediction", self.replace_all)
        button("Approve and save…", self.save)
        self.canvas = tk.Canvas(root, bg="#12151a", highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", lambda e: self.draw())
        for event in ("<Button-4>", "<Button-5>", "<MouseWheel>"):
            self.canvas.bind(event, self.zoom)
        for n in (1, 2, 3):
            self.canvas.bind(f"<ButtonPress-{n}>", self.press)
            self.canvas.bind(f"<B{n}-Motion>", self.drag)
        root.protocol("WM_DELETE_WINDOW", self.close)

    def profiles(self, selected=None):
        names = sorted(p.stem for p in (WORK / "profiles").glob("*.npz"))
        self.profile.configure(values=names)
        if names:
            self.profile.set(selected or names[0])

    def refresh_paths(self):
        self.sheet.configure(values=[display_path(p) for p in self.paths])
        if self.paths:
            self.sheet.current(0)

    def browse(self):
        files = filedialog.askopenfilenames(filetypes=[("Sprite sheets", "*.png")])
        if files:
            for path in map(Path, files):
                if path not in self.paths:
                    self.paths.append(path)
            self.refresh_paths()
            self.sheet.current(self.paths.index(Path(files[0])))

    def run(self, task, done):
        self.busy = True
        self.status.set("Working…")
        queue = Queue()

        def worker():
            try:
                queue.put(("result", task(lambda s: queue.put(("status", s)))))
            except Exception as exc:  # noqa: BLE001 - propagate worker failures to the Tk thread
                queue.put(("error", str(exc)))

        def poll():
            try:
                while True:
                    kind, value = queue.get_nowait()
                    if kind == "status":
                        self.status.set(value)
                        continue
                    self.busy = False
                    if kind == "error":
                        self.status.set("Operation failed")
                        messagebox.showerror("Mask Lab", value)
                    else:
                        done(value)
                    return
            except Empty:
                self.root.after(60, poll)

        Thread(target=worker, daemon=True).start()
        poll()

    def animate(self):
        from animation import run
        from animation_index import INDEX, build_index

        if self.busy:
            return
        if not INDEX.exists():
            folder = filedialog.askdirectory(
                title="Select Hollow Knight Silksong_Data to index animations"
            )
            if folder:
                self.run(lambda progress: build_index(Path(folder)), lambda path: self.animate())
            return
        window = tk.Toplevel(self.root, padx=16, pady=16)
        window.title("Animation review")
        window.transient(self.root)
        window.grab_set()
        ttk.Label(window, text="Clip name contains (leave blank for all clips)").pack(anchor="w")
        entry = ttk.Entry(window, width=44)
        entry.pack(fill="x", pady=6)
        entry.focus_set()
        name = self.profile.get()
        compare = tk.BooleanVar(value=bool(name))
        ttk.Checkbutton(
            window,
            text=f"Compare with {name or 'profile'} predictions",
            state="normal" if name else "disabled",
            variable=compare,
        ).pack(anchor="w")
        ttk.Label(
            window,
            text="Uses saved masks and default prediction settings.\nUnsaved edits stay in the desk.",
        ).pack(anchor="w", pady=8)

        def done(target):
            self.status.set(f"Review saved in {target.parent}")
            webbrowser.open(target.resolve().as_uri())

        def start():
            query = entry.get().strip()
            profile = profile_path(name) if compare.get() else None
            window.destroy()
            self.run(
                lambda progress: run(filters=[query], profile=profile, progress=progress), done
            )

        ttk.Button(window, text="Build playback", command=start).pack(anchor="e")

    def train(self):
        if self.busy:
            return
        reserved = {SHEETS / path for path in Holdout().paths}
        pairs = [p for p in self.paths if p not in reserved and mask_path(p).is_file()]
        if not pairs:
            messagebox.showinfo("Training", "Browse to original PNGs with matching masks first.")
            return
        window = tk.Toplevel(self.root, padx=16, pady=16)
        window.title("Train a profile")
        window.transient(self.root)
        window.grab_set()
        ttk.Label(window, text="Profile name").pack(anchor="w")
        entry = ttk.Entry(window)
        entry.pack(fill="x", pady=6)
        entry.focus_set()
        ttk.Label(
            window,
            text="Training skips unreviewed blanks, duplicates and benchmark sheets.",
        ).pack()
        listing = ttk.Frame(window)
        listing.pack(fill="both", expand=True, pady=6)
        scroll = ttk.Scrollbar(listing)
        scroll.pack(side="right", fill="y")
        box = tk.Listbox(
            listing,
            selectmode="multiple",
            width=72,
            height=18,
            exportselection=False,
            yscrollcommand=scroll.set,
        )
        box.pack(fill="both", expand=True)
        scroll.configure(command=box.yview)
        for path in pairs:
            box.insert("end", display_path(path))
        box.select_set(0, "end")

        def start():
            name = entry.get().strip()
            try:
                target = profile_path(name)
            except ValueError as exc:
                messagebox.showerror("Training", str(exc), parent=window)
                return
            sources = [pairs[i] for i in box.curselection()]
            if not sources:
                return
            if target.exists() and not messagebox.askyesno(
                "Training",
                f"Validate a replacement for {name}? The current profile stays active if any check fails.",
                parent=window,
            ):
                return
            window.destroy()

            def done(records):
                self.profiles(name)
                self.status.set(f"Saved {name}   ·   {len(records)} distinct training sheets")

            train_opts = profile_train_options(target)
            self.run(lambda progress: safety.train(target, sources, progress, **train_opts), done)

        ttk.Button(window, text="All", command=lambda: box.select_set(0, "end")).pack(side="left")
        ttk.Button(window, text="None", command=lambda: box.select_clear(0, "end")).pack(
            side="left"
        )
        if self.profile.get():

            def load_selection():
                name = self.profile.get()
                paths = set(training_paths(profile_path(name)))
                box.select_clear(0, "end")
                for i, path in enumerate(pairs):
                    if path.resolve() in paths:
                        box.select_set(i)
                        paths.remove(path.resolve())
                entry.delete(0, "end")
                entry.insert(0, name)
                if paths:
                    messagebox.showwarning(
                        "Missing pairs",
                        f"{len(paths)} training sheets unavailable. Browse to them before retraining.",
                        parent=window,
                    )

            ttk.Button(window, text="Load selected profile", command=load_selection).pack(
                side="left"
            )
        ttk.Button(window, text="Train", command=start).pack(side="right")

    def predict(self):
        if self.busy:
            return
        if self.sheet.current() < 0 or not self.profile.get():
            messagebox.showinfo("Predict", "Select a sheet and a trained profile first.")
            return
        if self.dirty and not messagebox.askyesno("Replace draft", "Discard the unsaved draft?"):
            return
        path = self.paths[self.sheet.current()]
        profile = profile_path(self.profile.get())
        use_filter = self.filter_regions.get()
        use_edges = self.edges.get()
        use_motion = self.motion.get()
        self.run(
            lambda progress: detector.inspect(
                review(
                    profile,
                    path,
                    progress,
                    filter_regions=use_filter,
                    refine_edges=use_edges,
                    refine_motion=use_motion,
                ),
                progress,
            ),
            self.open,
        )

    def open(self, result):
        self.result = result
        self.shrunk = []
        self.index = -1
        self.tiles = result.tiles
        self.position.set(f"{len(self.tiles)} regions")
        self.changes.set("All regions")
        choices = ["All regions"]
        self.risks = {"Prediction risk": result.prediction_risks, "Saved risk": result.saved_risks}
        choices.extend(name for name, rows in self.risks.items() if rows)
        if result.color_checks:
            choices.append("Four colors")
        if result.tint_tiles:
            choices.append("Tint changes")
        if result.edge_tiles:
            choices.append("Edge changes")
        if result.filtered_tiles:
            choices.append("Filter changes")
        self.change_toggle.configure(state="readonly", values=choices)
        self.views["Before edges"].configure(
            state="normal" if result.coarse is not None else "disabled"
        )
        self.recover.configure(state="normal" if result.filtered_tiles else "disabled")
        self.views["Before filter"].configure(
            state="normal" if result.unfiltered is not None else "disabled"
        )
        self.history.clear()
        self.dirty = False
        self.tool.set("Pan")
        self.draft = self.initial().copy()
        self.last = (0, 0)
        self.panning = True
        for view in ("Difference", "Existing"):
            self.views[view].configure(state="disabled" if result.old is None else "normal")
        self.mode.set("Prediction" if result.old is None else "Difference")
        score = result.metrics
        if score is None:
            info = "New sheet   ·   Visual review only   ·   Draft starts with prediction"
        else:
            info = (
                f"Overlap {score['soft_iou']:.1%}   ·   +{score['added']:,} / −{score['removed']:,} px"
                "   ·   Draft starts with existing mask"
            )
        if result.errors and result.errors["edge_mae"] is not None:
            info += f"   ·   Edge error {result.errors['edge_mae']:.1f}/255"
        label = result.profile + (" (model held out)" if result.held_out else "")
        if result.reviewed_matches:
            label += f"   /   {result.reviewed_matches} reviewed matches"
        if result.coarse is not None:
            label += f"   /   Edges on · {result.swirl_count} swirls · {result.flash_count} flashes"
        else:
            label += "   /   Edges off"
        if result.motion_active:
            label += f" · {result.motion_count} blurred"
        if result.unfiltered is None:
            label += "   /   Filter off"
        else:
            label += f"   /   Sprite filter changed {len(result.filtered_tiles)} regions"
            if result.baseline:
                info += f"   ·   Before filter {result.baseline['soft_iou']:.1%}"
        self.summary.set(f"{display_path(result.source)}   /   {label}\n{info}")
        self.status.set("Wheel to zoom   ·   Right-drag to pan   ·   Next jumps to a ranked area")
        self.fit()

    def initial(self):
        return self.result.proposal if self.result.old is None else self.result.old

    def fit(self):
        if self.result is None:
            return
        h, w = self.draft.shape
        self.scale = min(self.canvas.winfo_width() / w, self.canvas.winfo_height() / h)
        self.center(w / 2, h / 2)

    def center(self, x, y):
        self.left = self.canvas.winfo_width() / 2 - x * self.scale
        self.top = self.canvas.winfo_height() / 2 - y * self.scale
        self.draw()

    def zoom(self, e):
        if self.result is None:
            return
        factor = 1.25 if e.num == 4 or e.delta > 0 else 0.8
        scale = min(32, max(0.025, self.scale * factor))
        self.left = e.x - (e.x - self.left) * scale / self.scale
        self.top = e.y - (e.y - self.top) * scale / self.scale
        self.scale = scale
        self.draw()

    def draw(self):
        if self.result is None:
            return
        c, s, r = self.canvas, self.scale, self.result
        c.delete("all")
        h, w = self.draft.shape
        x, y = max(0, int(-self.left / s)), max(0, int(-self.top / s))
        end_x = min(w, int((c.winfo_width() - self.left) / s) + 1)
        end_y = min(h, int((c.winfo_height() - self.top) / s) + 1)
        if end_x <= x or end_y <= y:
            return
        size = (max(1, round((end_x - x) * s)), max(1, round((end_y - y) * s)))

        # Zoomed out, the result's layers only need shrinking again when the view moves.
        shrunk_view = (x, y, end_x, end_y, size)
        if self.shrunk_view != shrunk_view:
            self.shrunk, self.shrunk_view = [], shrunk_view

        def crop(a):
            if a is None:
                return None
            if s >= 1:
                return a[y:end_y, x:end_x]
            for source, small in self.shrunk:
                if source is a:
                    return small
            small = cv2.resize(a[y:end_y, x:end_x], size, interpolation=cv2.INTER_AREA)
            if a is not self.draft:  # Strokes edit the draft in place.
                self.shrunk.append((a, small))
            return small

        mode = self.mode.get()
        proposal_src = {"Before edges": r.coarse, "Before filter": r.unfiltered}.get(
            mode, r.proposal
        )
        view = render(
            None if mode == "Draft mask" else crop(r.rgba),
            crop(r.old) if mode in ("Difference", "Existing") else None,
            crop(proposal_src) if mode not in ("Original", "Existing", "Draft", "Draft mask") else None,
            crop(self.draft) if mode in ("Draft", "Draft mask") else None,
            mode,
            tint=self.tint.get(),
        )
        if s >= 1:  # Composite each source texel once, then enlarge the finished pixels.
            view = cv2.resize(view, size, interpolation=cv2.INTER_NEAREST)
        self.photo = ImageTk.PhotoImage(Image.fromarray(view))
        c.create_image(self.left + x * s, self.top + y * s, anchor="nw", image=self.photo)
        if self.index >= 0:
            x, y, right, bottom = self.selected_box()
            c.create_rectangle(
                self.left + x * s,
                self.top + y * s,
                self.left + right * s,
                self.top + bottom * s,
                outline="#ffde82",
                width=2,
            )

    def selected_box(self):
        risk = self.risks.get(self.changes.get())
        if risk:
            return risk[self.index]["box"]
        x, y = self.tiles[self.index]
        h, w = self.draft.shape
        return x, y, min(x + TILE, w), min(y + TILE, h)

    def change_queue(self):
        if self.result is None:
            return
        self.index = -1
        choice = self.changes.get()
        if choice == "Four colors":
            self.tiles = [
                (max(0, x - TILE // 2), max(0, y - TILE // 2))
                for row in self.result.color_checks or []
                for x, y in [row["center"]]
            ]
            mode = "Prediction"
        elif choice == "Prediction risk":
            self.tiles, mode = self.risks["Prediction risk"] or [], "Prediction"
        elif choice == "Saved risk":
            self.tiles, mode = self.risks["Saved risk"] or [], "Existing"
        else:
            self.tiles, mode = {
                "Edge changes": (self.result.edge_tiles, "Before edges"),
                "Tint changes": (self.result.tint_tiles, "Prediction"),
                "Filter changes": (self.result.filtered_tiles, "Before filter"),
                "All regions": (self.result.tiles, "Prediction"),
            }[choice]
        if choice == "Tint changes":
            self.tint.set("Cyan")
        self.position.set(f"{len(self.tiles)} regions")
        self.mode.set(mode)
        if self.tiles:
            self.jump(1)
        else:
            self.fit()

    def jump(self, step):
        if not self.result or not self.tiles:
            return
        self.index = (self.index + step) % len(self.tiles) if self.index >= 0 else 0
        if self.changes.get() == "Four colors":
            self.tint.set(self.result.color_checks[self.index]["color"])
        risk = self.risks.get(self.changes.get())
        if risk:
            row = risk[self.index]
            self.status.set(
                f"Review priority {row['score']:.1f}   ·   {row['cue']}   ·   {tuple(row['box'][:2])}   ·   {detector.agreement(row)}"
            )
        self.position.set(f"{self.index + 1} of {len(self.tiles)}")
        x, y, u, v = self.selected_box()
        side = 64 if risk else TILE
        self.scale = min(self.canvas.winfo_height(), self.canvas.winfo_width()) / (side * 1.6)
        self.center((x + u) / 2, (y + v) / 2)

    def remember(self):
        self.history.append(self.draft.copy())
        del self.history[:-6]
        self.dirty = True
        if self.mode.get() != "Draft mask":
            self.mode.set("Draft")

    def undo(self):
        if self.history and not self.busy:
            self.draft = self.history.pop()
            self.mode.set("Draft")
            self.draw()

    def copy_region(self, use_prediction):
        if self.busy or not self.result or self.index < 0:
            return
        x, y, u, v = self.selected_box()
        self.remember()
        source = self.result.proposal if use_prediction else self.initial()
        self.draft[y:v, x:u] = source[y:v, x:u]
        self.draw()

    def recover_pixels(self):
        if self.busy or not self.result or self.index < 0 or self.result.unfiltered is None:
            return
        x, y, u, v = self.selected_box()
        box = np.s_[y:v, x:u]
        raw = self.result.unfiltered[box]
        self.remember()
        np.copyto(self.draft[box], raw, where=raw > self.result.proposal[box])
        self.draw()

    def replace_all(self):
        if self.result and not self.busy:
            self.remember()
            self.draft[:] = self.result.proposal
            self.draw()

    def press(self, e):
        if self.result is None:
            return
        self.last = (e.x, e.y)
        self.panning = self.tool.get() == "Pan" or e.num in (2, 3)
        if not self.panning and not self.busy:
            if self.tool.get() in ("Clear sprite", "Recover sprite"):
                selected = sprite_at(self.result.rgba, *self.point(e.x, e.y))
                if selected is None:
                    return
                self.remember()
                if self.tool.get() == "Clear sprite":
                    self.draft[selected] = 0
                else:
                    raw = self.result.unfiltered
                    np.copyto(
                        self.draft,
                        self.result.proposal if raw is None else raw,
                        where=selected,
                    )
                self.draw()
                return
            self.remember()
            self.drag(e)

    def point(self, x, y):
        return int((x - self.left) // self.scale), int((y - self.top) // self.scale)

    def drag(self, e):
        if self.result is None:
            return
        changed = False
        if self.panning:
            self.left += e.x - self.last[0]
            self.top += e.y - self.last[1]
            changed = True
        elif not self.busy and self.tool.get() in ("Paint", "Erase", "Copy prediction"):
            start, end = self.point(*self.last), self.point(e.x, e.y)
            radius = self.radius.get()
            width = radius * 2 - 1
            if self.tool.get() == "Copy prediction":
                h, w = self.draft.shape
                pad = radius + 1
                x0 = max(0, min(start[0], end[0]) - pad)
                y0 = max(0, min(start[1], end[1]) - pad)
                x1 = min(w, max(start[0], end[0]) + pad + 1)
                y1 = min(h, max(start[1], end[1]) + pad + 1)
                if x1 > x0 and y1 > y0:
                    stroke = np.zeros((y1 - y0, x1 - x0), dtype=np.uint8)
                    cv2.line(stroke, (start[0] - x0, start[1] - y0), (end[0] - x0, end[1] - y0), 255, width)
                    cv2.copyTo(self.result.proposal[y0:y1, x0:x1], stroke, self.draft[y0:y1, x0:x1])
            else:
                cv2.line(
                    self.draft,
                    start,
                    end,
                    255 if self.tool.get() == "Paint" else 0,
                    width,
                )
            changed = True
        self.last = (e.x, e.y)
        if changed:
            self.draw()

    def save(self):
        if self.busy or not self.result:
            return
        self.mode.set("Draft")
        self.draw()
        self.root.update_idletasks()
        path = mask_path(self.result.source)
        if not messagebox.askyesno(
            "Approve draft",
            f"Write the displayed draft to\n{path}?\n\n"
            "Any existing file will be backed up in .masklab/reviews.",
        ):
            return
        try:
            folder = approve(self.result, self.draft)
        except (ValueError, OSError) as exc:
            messagebox.showerror("Save failed", str(exc))
            return
        self.dirty = False
        self.result = None
        self.shrunk = []
        self.canvas.delete("all")
        self.history.clear()
        self.position.set("No region selected")
        self.summary.set(f"Saved {display_path(path)}")
        self.status.set(f"Review saved in {folder}")

    def close(self):
        if not (self.busy or self.dirty) or messagebox.askyesno(
            "Close Mask Lab", "Cancel active work and discard unsaved edits?"
        ):
            self.root.destroy()


def launch():
    root = tk.Tk()
    Desk(root)
    root.mainloop()
