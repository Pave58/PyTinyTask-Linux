"""Scratch-style visual block workspace, virtualized layout engine, and live debugger."""

from __future__ import annotations

import logging
import os
import tkinter as tk
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from core.blocks import (
    BlockNode,
    blocks_from_actions,
    compile_blocks_to_actions,
)
from core.image_matcher import resolve_template_path
from editors.quick_capture import (
    QuickScreenPicker,
    compute_click_offset,
    save_template_image,
    test_template_on_screen,
)

logger = logging.getLogger(__name__)

BLOCK_COLORS: Dict[str, Tuple[str, str]] = {
    "click_vision": ("#ea580c", "#fb923c"),
    "wait_vision": ("#d97706", "#fbbf24"),
    "key_vision": ("#ea580c", "#fb923c"),
    "if_vision": ("#ca8a04", "#facc15"),
    "while_vision": ("#ca8a04", "#facc15"),
    "repeat_until_vision": ("#b45309", "#f59e0b"),
    "repeat_times": ("#b45309", "#f59e0b"),
    "wait": ("#475569", "#94a3b8"),
    "stop_macro": ("#b91c1c", "#f87171"),
    "jump_to": ("#0f766e", "#2dd4bf"),
    "click": ("#2563eb", "#60a5fa"),
    "key_press": ("#2563eb", "#60a5fa"),
    "recorded_group": ("#1d4ed8", "#60a5fa"),
    "set_variable": ("#9333ea", "#c084fc"),
    "increment_variable": ("#9333ea", "#c084fc"),
    "if_variable": ("#7e22ce", "#a855f7"),
    "action": ("#334155", "#64748b"),
}

PALETTE_ITEMS: List[Tuple[str, str, str, Dict[str, Any]]] = [
    ("Vision", "Click Image", "click_vision", {"confidence": 0.88, "timeout": 5.0, "button": "left"}),
    ("Vision", "Wait for Image", "wait_vision", {"confidence": 0.88, "condition": "visible", "timeout": 10.0}),
    ("Vision", "Key if Image", "key_vision", {"confidence": 0.88, "key": "space", "timeout": 5.0}),
    ("Vision", "If Image (AND/OR/NOT)", "if_vision", {"confidence": 0.88, "condition": "visible", "logic_op": "any", "timeout": 0.0}),
    ("Control", "While Image", "while_vision", {"confidence": 0.88, "condition": "visible", "interval": 0.1}),
    ("Control", "Repeat Until Image", "repeat_until_vision", {"confidence": 0.88, "condition": "visible", "interval": 0.1}),
    ("Control", "Repeat N Times", "repeat_times", {"count": 3}),
    ("Control", "Wait (s)", "wait", {"seconds": 0.5}),
    ("Control", "Jump / Go To Block", "jump_to", {"target_block_id": ""}),
    ("Control", "Stop Macro", "stop_macro", {}),
    ("Actions", "Click (x, y)", "click", {"x": 100, "y": 100, "button": "left"}),
    ("Actions", "Key Press", "key_press", {"key": "a", "hold_duration": 0.05}),
    ("Variables", "Set Variable", "set_variable", {"variable_name": "counter", "value": 0}),
    ("Variables", "Add to Variable", "increment_variable", {"variable_name": "counter", "delta": 1}),
    ("Variables", "If Variable", "if_variable", {"variable_name": "counter", "operator": "==", "compare_value": 1}),
]

ROW_HEIGHT = 38
ROW_GAP = 6
INDENT_PX = 24
C_HEADER_H = 36
C_MID_H = 24
C_FOOTER_H = 14
EMPTY_SLOT_H = 26


@dataclass(frozen=True)
class BlockLayoutRect:
    """Computed visual geometry for one block in the virtualized canvas."""

    block_id: str
    node: BlockNode
    x: int
    y: int
    width: int
    height: int
    depth: int
    is_container: bool
    then_y: int = 0
    then_h: int = 0
    else_y: int = 0
    else_h: int = 0


VISION_PARAM_KINDS = frozenset({
    "click_vision", "wait_vision", "key_vision", "if_vision", "while_vision", "repeat_until_vision",
})


def format_block_title(node: BlockNode, inherited_template: str = "") -> str:
    """Return a concise, human-readable Scratch-style label for a block."""
    p = node.params
    own_tmpl = str(p.get("template_path", "") or "").strip()
    eff_tmpl = own_tmpl or str(inherited_template or "").strip()
    if own_tmpl:
        tmpl = os.path.basename(own_tmpl)
    elif eff_tmpl:
        tmpl = f"inherited: {os.path.basename(eff_tmpl)}"
    else:
        tmpl = "⚠ no image"
    conf = max(0, min(100, int(round(float(p.get("confidence", 0.88) or 0.88) * 100))))
    cond_txt = "disappears (NOT)" if p.get("condition") == "hidden" else "appears"
    extras = [os.path.basename(str(x)) for x in (p.get("extra_templates") or []) if str(x or "").strip()]

    if node.kind == "click_vision":
        return f"🖱 Click [{tmpl}] ({conf}%)"
    if node.kind == "wait_vision":
        raw_timeout = p.get("timeout")
        timeout_val = float(raw_timeout) if raw_timeout is not None else 10.0
        timeout_txt = "∞" if timeout_val <= 0 else f"{timeout_val:g}s"
        return f"⏳ Wait [{tmpl}] {cond_txt} ({timeout_txt})"
    if node.kind == "key_vision":
        return f"⌨ Key [{p.get('key', '?')}] when [{tmpl}]"
    if node.kind == "if_vision":
        if extras:
            joiner = " AND " if p.get("logic_op") == "all" else " OR "
            names = joiner.join([tmpl] + extras)
            return f"❓ If [{names}] {cond_txt}"
        return f"❓ If [{tmpl}] {cond_txt} ({conf}%)"
    if node.kind == "while_vision":
        return f"🔁 While [{tmpl}] {cond_txt}"
    if node.kind == "repeat_until_vision":
        return f"↻ Repeat until [{tmpl}] {cond_txt}"
    if node.kind == "repeat_times":
        return f"↻ Repeat {int(p.get('count', 1) or 1)} times"
    if node.kind == "wait":
        return f"⏱ Wait {float(p.get('seconds', 0.5) or 0.0):.2f}s"
    if node.kind == "stop_macro":
        return "⏹ Stop Macro"
    if node.kind == "jump_to":
        tname = str(p.get("target_label", "") or "").strip() or "⚠ select target"
        return f"↪ Jump to [{tname}]"
    if node.kind == "click":
        return f"🖱 Click {p.get('button', 'left')} at ({p.get('x', 0)}, {p.get('y', 0)})"
    if node.kind == "key_press":
        return f"⌨ Key [{p.get('key', '')}]"
    if node.kind == "recorded_group":
        return node.label or f"🎬 Recorded group ({len(p.get('actions') or [])} actions)"
    if node.kind == "set_variable":
        return f"📦 Set {p.get('variable_name', 'var')} = {p.get('value', 0)}"
    if node.kind == "increment_variable":
        return f"➕ Add {p.get('variable_name', 'var')} += {p.get('delta', 1)}"
    if node.kind == "if_variable":
        return f"❓ If {p.get('variable_name', 'var')} {p.get('operator', '==')} {p.get('compare_value', 0)}"
    act = p.get("action") or {}
    act_type = act.get("type", "custom")
    if act_type == "label":
        return f"🔖 Marker [{act.get('label_name', '') or 'unnamed'}]"
    if act_type == "jump":
        return f"↪ Jump to [{act.get('target_label', '')}]"
    return f"⚙ Action [{act_type}]"


def inherit_parent_template(node: BlockNode, parent_template: str) -> None:
    """Populate ``node``'s ``template_path`` from its parent if it has none yet."""
    if node.kind not in VISION_PARAM_KINDS or not parent_template:
        return
    if not str(node.params.get("template_path", "") or "").strip():
        node.params["template_path"] = parent_template


def inherit_parent_confidence(node: BlockNode, parent_confidence: Optional[float]) -> None:
    """Propagate parent's confidence to ``node`` unless explicitly customized."""
    if node.kind not in VISION_PARAM_KINDS or parent_confidence is None:
        return
    if node.params.get("_custom_confidence"):
        return
    node.params["confidence"] = max(0.01, min(1.0, float(parent_confidence)))


def find_parent_confidence(
    blocks: Sequence[BlockNode],
    target_id: str,
    current_inherited: Optional[float] = None,
) -> Optional[float]:
    """Return the nearest ancestor vision confidence for ``target_id``."""
    for node in blocks:
        node_conf = current_inherited
        if node.kind in VISION_PARAM_KINDS and node.params.get("confidence") is not None:
            node_conf = max(0.01, min(1.0, float(node.params.get("confidence"))))
        if node.id == target_id:
            return current_inherited
        for child_list in (node.children, node.else_children):
            if any(c.id == target_id for c in child_list):
                return node_conf
            nested = find_parent_confidence(child_list, target_id, node_conf)
            if nested is not None:
                return nested
    return None


def find_parent_template(blocks: Sequence[BlockNode], target_id: str, current_inherited: str = "") -> str:
    """Return the nearest ancestor vision template for ``target_id``."""
    for node in blocks:
        node_tmpl = str(node.params.get("template_path", "") or "").strip() or current_inherited
        if node.id == target_id:
            return current_inherited
        for child_list in (node.children, node.else_children):
            if any(c.id == target_id for c in child_list):
                return node_tmpl
            nested = find_parent_template(child_list, target_id, node_tmpl)
            if nested:
                return nested
    return ""


def compute_block_layout(
    blocks: Sequence[BlockNode],
    *,
    start_x: int = 16,
    start_y: int = 16,
    base_width: int = 440,
) -> Tuple[List[BlockLayoutRect], int]:
    """Compute flat layout rectangles for all blocks, supporting virtualized culling."""
    rects: List[BlockLayoutRect] = []

    def layout_list(nodes: Sequence[BlockNode], x: int, y: int, depth: int) -> int:
        cur_y = y
        width = max(220, base_width - depth * INDENT_PX)
        for node in nodes:
            if node.kind in {"if_vision", "if_variable"}:
                then_y = cur_y + C_HEADER_H
                if node.children:
                    after_then = layout_list(node.children, x + INDENT_PX, then_y, depth + 1)
                else:
                    after_then = then_y + EMPTY_SLOT_H
                else_y = after_then + C_MID_H
                if node.else_children:
                    after_else = layout_list(node.else_children, x + INDENT_PX, else_y, depth + 1)
                else:
                    after_else = else_y + EMPTY_SLOT_H
                total_h = (after_else + C_FOOTER_H) - cur_y
                rects.append(BlockLayoutRect(
                    block_id=node.id, node=node, x=x, y=cur_y, width=width, height=total_h,
                    depth=depth, is_container=True,
                    then_y=then_y, then_h=after_then - then_y,
                    else_y=else_y, else_h=after_else - else_y,
                ))
                cur_y += total_h + ROW_GAP
            elif node.kind in {"while_vision", "repeat_until_vision", "repeat_times"}:
                body_y = cur_y + C_HEADER_H
                if node.children:
                    after_body = layout_list(node.children, x + INDENT_PX, body_y, depth + 1)
                else:
                    after_body = body_y + EMPTY_SLOT_H
                total_h = (after_body + C_FOOTER_H) - cur_y
                rects.append(BlockLayoutRect(
                    block_id=node.id, node=node, x=x, y=cur_y, width=width, height=total_h,
                    depth=depth, is_container=True,
                    then_y=body_y, then_h=after_body - body_y,
                ))
                cur_y += total_h + ROW_GAP
            else:
                rects.append(BlockLayoutRect(
                    block_id=node.id, node=node, x=x, y=cur_y, width=width, height=ROW_HEIGHT,
                    depth=depth, is_container=False,
                ))
                cur_y += ROW_HEIGHT + ROW_GAP
        return cur_y

    total_bottom = layout_list(blocks, start_x, start_y, 0)
    return rects, max(200, total_bottom + 24)


def visible_block_rects(
    rects: Sequence[BlockLayoutRect], view_top: int, view_bottom: int
) -> List[BlockLayoutRect]:
    """Return only rectangles intersecting the vertical viewport."""
    return [r for r in rects if (r.y + r.height) >= view_top and r.y <= view_bottom]


def find_block_by_id(
    blocks: List[BlockNode], target_id: str
) -> Optional[Tuple[List[BlockNode], int, BlockNode]]:
    """Locate ``(parent_list, index, node)`` anywhere in the block tree."""
    for idx, node in enumerate(blocks):
        if node.id == target_id:
            return blocks, idx, node
        if node.children:
            found = find_block_by_id(node.children, target_id)
            if found is not None:
                return found
        if node.else_children:
            found = find_block_by_id(node.else_children, target_id)
            if found is not None:
                return found
    return None


@dataclass(frozen=True)
class DropDecision:
    """Computed drop target and visual indicator line for drag-and-drop."""

    kind: str  # root_top | root_bottom | before | after | into_then | into_else
    target_id: Optional[str]
    indicator_x: int
    indicator_y: int
    indicator_w: int
    hint: str


def resolve_drop_action(
    blocks: Sequence[BlockNode],
    rects: Sequence[BlockLayoutRect],
    drag_id: str,
    x: int,
    y: int,
) -> Optional[DropDecision]:
    """Determine where ``drag_id`` should land when dropped at ``(x, y)``."""
    src_found = find_block_by_id(list(blocks), drag_id)
    if src_found is None:
        return None
    src_node = src_found[2]

    target = hit_test_block(rects, x, y)
    if target is None:
        if rects and y < rects[0].y:
            return DropDecision("root_top", None, rects[0].x, max(4, rects[0].y - 3), rects[0].width, "Drop at top (root)")
        bottom_y = (rects[-1].y + rects[-1].height + 3) if rects else 16
        width = rects[0].width if rects else 420
        start_x = rects[0].x if rects else 16
        return DropDecision("root_bottom", None, start_x, bottom_y, width, "Drop outside (root)")

    if target.block_id == drag_id or find_block_by_id([src_node], target.block_id) is not None:
        return None

    if target.is_container:
        if y <= target.y + C_HEADER_H // 2:
            return DropDecision("before", target.block_id, target.x, target.y - 2, target.width, "Drop above")
        if y >= target.y + target.height - C_FOOTER_H:
            return DropDecision("after", target.block_id, target.x, target.y + target.height + 2, target.width, "Drop below (outside)")
        if target.node.kind in {"if_vision", "if_variable"} and target.else_y and y >= target.else_y:
            return DropDecision("into_else", target.block_id, target.x + INDENT_PX, target.else_y + 2, max(180, target.width - INDENT_PX), "Drop in ELSE")
        return DropDecision("into_then", target.block_id, target.x + INDENT_PX, target.then_y + 2, max(180, target.width - INDENT_PX), "Drop inside")

    if y < target.y + target.height // 2:
        return DropDecision("before", target.block_id, target.x, target.y - 2, target.width, "Drop above")
    return DropDecision("after", target.block_id, target.x, target.y + target.height + 2, target.width, "Drop below")


def hit_test_block(rects: Sequence[BlockLayoutRect], x: int, y: int) -> Optional[BlockLayoutRect]:
    """Return the deepest (innermost) block rectangle containing ``(x, y)``."""
    best: Optional[BlockLayoutRect] = None
    for rect in rects:
        if rect.x <= x <= (rect.x + rect.width) and rect.y <= y <= (rect.y + rect.height):
            if best is None or rect.depth >= best.depth:
                best = rect
    return best


class BlocksWorkspaceMixin:
    """Scratch-style Blocks workspace integrated into VisualMacroMaker."""

    def _init_blocks_state(self) -> None:
        self.blocks: List[BlockNode] = []
        self._block_rects: List[BlockLayoutRect] = []
        self._block_ranges: Dict[str, Tuple[int, int]] = {}
        self._selected_block_id: Optional[str] = None
        self._selected_slot: Optional[Tuple[str, str]] = None
        self._block_status: Dict[str, Tuple[str, str]] = {}
        self._block_drag_id: Optional[str] = None
        self._block_drag_origin: Optional[Tuple[int, int]] = None
        self._block_dragging: bool = False
        self._blocks_thumb_photo = None
        self._blocks_thumb_cache: Dict[Tuple[str, float, Tuple[int, int]], Tuple[Any, int, int, int, int]] = {}
        self._session_created_templates: set = set()

    def _record_session_template(self, path: str) -> str:
        if path:
            self._session_created_templates.add(path)
        return path

    def _collect_used_templates(self) -> set:
        used = set()

        def walk_blocks(nodes: Sequence[BlockNode]):
            for node in nodes:
                tp = str(node.params.get("template_path", "") or "").strip()
                if tp:
                    used.add(tp)
                for ex in (node.params.get("extra_templates") or []):
                    if isinstance(ex, dict) and ex.get("template_path"):
                        used.add(str(ex["template_path"]))
                    elif isinstance(ex, str) and ex.strip():
                        used.add(ex.strip())
                walk_blocks(node.children)
                walk_blocks(node.else_children)

        if not getattr(self, "_blocks_dirty", False):
            walk_blocks(getattr(self, "blocks", []) or [])
        for act in getattr(self, "actions", []) or []:
            data = getattr(act, "data", {}) or {}
            if data.get("template_path"):
                used.add(str(data["template_path"]))
            tgt = data.get("target")
            if isinstance(tgt, dict) and tgt.get("template_path"):
                used.add(str(tgt["template_path"]))
            for item in (data.get("image_targets") or []):
                if isinstance(item, dict) and item.get("template_path"):
                    used.add(str(item["template_path"]))
        return used

    def _cleanup_unused_session_templates(self, *, include_current_doc: bool = True, templates_dir: Optional[str] = None) -> int:
        """Delete template PNGs created in this editor session that are no longer used."""
        created = getattr(self, "_session_created_templates", None)
        if not created:
            return 0
        used = self._collect_used_templates() if include_current_doc else set()
        removed = 0
        for path in list(created):
            if path in used:
                continue
            resolved = resolve_template_path(path, templates_dir) if templates_dir else resolve_template_path(path)
            if resolved and os.path.isfile(resolved):
                try:
                    os.remove(resolved)
                    removed += 1
                except OSError:
                    pass
            created.discard(path)
        return removed

    def _build_blocks_workspace(self, parent) -> tk.Frame:
        if not hasattr(self, "blocks"):
            self._init_blocks_state()

        root = tk.Frame(parent, bg="#0d1117")
        self.blocks_workspace_frame = root

        # Left Palette (scrollable so all categories/blocks remain accessible)
        palette = tk.Frame(root, bg="#161b22", width=204, relief="ridge", bd=1)
        palette.pack(side="left", fill="y", padx=(0, 4))
        palette.pack_propagate(False)
        tk.Label(palette, text="Blocks", fg="#f8fafc", bg="#111827", font=("Noto Sans", 11, "bold"), pady=8).pack(fill="x")

        pal_wrap = tk.Frame(palette, bg="#161b22")
        pal_wrap.pack(fill="both", expand=True)
        pal_scroll = tk.Scrollbar(pal_wrap, orient="vertical")
        pal_canvas = tk.Canvas(pal_wrap, bg="#161b22", highlightthickness=0, yscrollcommand=pal_scroll.set)
        pal_scroll.config(command=pal_canvas.yview)
        pal_scroll.pack(side="right", fill="y")
        pal_canvas.pack(side="left", fill="both", expand=True)

        pal_inner = tk.Frame(pal_canvas, bg="#161b22")
        pal_win = pal_canvas.create_window((0, 0), window=pal_inner, anchor="nw")
        pal_inner.bind("<Configure>", lambda _e: pal_canvas.configure(scrollregion=pal_canvas.bbox("all")))
        pal_canvas.bind("<Configure>", lambda e: pal_canvas.itemconfigure(pal_win, width=e.width))

        def on_pal_wheel(ev):
            delta = -1 if getattr(ev, "delta", 0) > 0 or getattr(ev, "num", 0) == 4 else 1
            pal_canvas.yview_scroll(delta * 2, "units")

        for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            pal_canvas.bind(seq, on_pal_wheel)
            pal_inner.bind(seq, on_pal_wheel)

        current_cat = None
        for cat, title, kind, defaults in PALETTE_ITEMS:
            if cat != current_cat:
                current_cat = cat
                lbl = tk.Label(pal_inner, text=cat.upper(), fg="#94a3b8", bg="#161b22", font=("Noto Sans", 8, "bold"), anchor="w")
                lbl.pack(fill="x", padx=8, pady=(8, 2))
                for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
                    lbl.bind(seq, on_pal_wheel)
            bg_col, _ = BLOCK_COLORS.get(kind, ("#334155", "#64748b"))
            btn = tk.Button(
                pal_inner,
                text=f"+ {title}",
                anchor="w",
                bg=bg_col,
                fg="white",
                activebackground="#475569",
                activeforeground="white",
                relief="flat",
                font=("Noto Sans", 9, "bold"),
                padx=8,
                pady=4,
                cursor="hand2",
                command=lambda k=kind, d=defaults: self._insert_palette_block(k, dict(d)),
            )
            btn.pack(fill="x", padx=8, pady=2)
            for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
                btn.bind(seq, on_pal_wheel)

        # Center Canvas
        center = tk.Frame(root, bg="#0a0a0a")
        center.pack(side="left", fill="both", expand=True)
        vbar = tk.Scrollbar(center, orient="vertical")
        self.blocks_canvas = tk.Canvas(center, bg="#0a0a0a", highlightthickness=0, yscrollcommand=vbar.set)
        vbar.config(command=self.blocks_canvas.yview)
        vbar.pack(side="right", fill="y")
        self.blocks_canvas.pack(side="left", fill="both", expand=True)

        self.blocks_canvas.bind("<Button-1>", self._on_blocks_click)
        self.blocks_canvas.bind("<B1-Motion>", self._on_blocks_drag)
        self.blocks_canvas.bind("<ButtonRelease-1>", self._on_blocks_release)
        self.blocks_canvas.bind("<Button-3>", self._on_blocks_context_menu)
        self.blocks_canvas.bind("<Configure>", lambda _e: self._render_blocks_canvas())
        for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            self.blocks_canvas.bind(seq, self._on_blocks_wheel)
        for seq in ("<Delete>", "<BackSpace>"):
            self.blocks_canvas.bind(seq, lambda _e: self._handle_blocks_delete_key())
        self.blocks_canvas.bind("<Alt-Up>", lambda _e: self._handle_blocks_move_key(-1))
        self.blocks_canvas.bind("<Alt-Down>", lambda _e: self._handle_blocks_move_key(1))
        self.blocks_canvas.bind("<Control-d>", lambda _e: self._handle_blocks_duplicate_key())
        self.blocks_canvas.bind("<Escape>", lambda _e: self._handle_blocks_escape_key())

        # Right Inspector (scrollable so long multi-image conditions stay accessible)
        insp = tk.Frame(root, bg="#161b22", width=340, relief="ridge", bd=1)
        insp.pack(side="right", fill="y", padx=(4, 0))
        insp.pack_propagate(False)
        tk.Label(insp, text="Block Inspector", fg="#f8fafc", bg="#111827", font=("Noto Sans", 11, "bold"), pady=8).pack(fill="x")

        insp_wrap = tk.Frame(insp, bg="#161b22")
        insp_wrap.pack(fill="both", expand=True)
        insp_scroll = tk.Scrollbar(insp_wrap, orient="vertical")
        self._blocks_insp_canvas = tk.Canvas(insp_wrap, bg="#161b22", highlightthickness=0, yscrollcommand=insp_scroll.set)
        insp_scroll.config(command=self._blocks_insp_canvas.yview)
        insp_scroll.pack(side="right", fill="y")
        self._blocks_insp_canvas.pack(side="left", fill="both", expand=True)

        self.blocks_inspector_body = tk.Frame(self._blocks_insp_canvas, bg="#161b22")
        insp_win = self._blocks_insp_canvas.create_window((0, 0), window=self.blocks_inspector_body, anchor="nw")
        self.blocks_inspector_body.bind(
            "<Configure>",
            lambda _e: self._blocks_insp_canvas.configure(scrollregion=self._blocks_insp_canvas.bbox("all")),
        )
        self._blocks_insp_canvas.bind(
            "<Configure>",
            lambda e: self._blocks_insp_canvas.itemconfigure(insp_win, width=max(260, e.width - 12)),
        )

        def on_insp_wheel(ev):
            delta = -1 if getattr(ev, "delta", 0) > 0 or getattr(ev, "num", 0) == 4 else 1
            self._blocks_insp_canvas.yview_scroll(delta * 2, "units")

        for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            self._blocks_insp_canvas.bind(seq, on_insp_wheel)
            self.blocks_inspector_body.bind(seq, on_insp_wheel)
        return root

    def _sync_blocks_from_actions(self) -> None:
        if not hasattr(self, "blocks"):
            self._init_blocks_state()
        self.blocks = blocks_from_actions(getattr(self, "actions", []))
        self._blocks_dirty = False
        self._render_blocks_canvas()
        self._render_block_inspector()
        if hasattr(self, "draw_timeline"):
            self.draw_timeline()

    def _commit_blocks_change(self, *, rebuild_inspector: bool = True) -> None:
        def apply():
            actions, ranges = compile_blocks_to_actions(self.blocks, return_ranges=True)
            self._block_ranges = ranges
            self._blocks_dirty = False
            self._timeline_block_spans_cache = None
            self.actions = actions
            self.selected_indices = []
            if getattr(self, "view_toolbar_mode", "preview") != "blocks":
                if hasattr(self, "draw_path"):
                    self.draw_path()
                elif hasattr(self, "draw_timeline"):
                    self.draw_timeline()
            else:
                if hasattr(self, "_invalidate_timeline_render_cache"):
                    self._invalidate_timeline_render_cache()
                if hasattr(self, "draw_timeline"):
                    self.draw_timeline()

        if hasattr(self, "_track_document_change"):
            self._track_document_change(apply)
        else:
            apply()
        self._render_blocks_canvas()
        if rebuild_inspector:
            self._render_block_inspector()
        else:
            self._refresh_inspector_title()

    def _refresh_inspector_title(self) -> None:
        lbl = getattr(self, "_blocks_inspector_title_lbl", None)
        if lbl is None or not self._selected_block_id:
            return
        found = find_block_by_id(self.blocks, self._selected_block_id)
        if found is None:
            return
        node = found[2]
        try:
            lbl.config(text=format_block_title(node, inherited_template=find_parent_template(self.blocks, node.id)))
        except Exception:
            pass

    def _ensure_blocks_synced(self) -> None:
        """Ensure ``self.blocks`` reflects ``self.actions`` before mutating from outside Blocks mode."""
        if not hasattr(self, "blocks"):
            self._init_blocks_state()
        actions = getattr(self, "actions", None)
        if not actions:
            return
        if not self.blocks or getattr(self, "view_toolbar_mode", "blocks") != "blocks":
            self.blocks = blocks_from_actions(actions)

    def _has_any_vision_block(self, nodes: Optional[Sequence[BlockNode]] = None) -> bool:
        for node in (self.blocks if nodes is None else nodes):
            if node.kind in VISION_PARAM_KINDS:
                return True
            if self._has_any_vision_block(node.children) or self._has_any_vision_block(node.else_children):
                return True
        return False

    def add_vision_block_from_capture(self, kind: str, template_path: str) -> None:
        """Create a vision block from QuickScreenPicker without losing existing macro actions."""
        self._ensure_blocks_synced()
        had_vision = self._has_any_vision_block()
        node = BlockNode(kind=kind, params={"template_path": self._record_session_template(template_path), "confidence": 0.88, "timeout": 5.0})
        self.blocks.append(node)
        self._selected_block_id = node.id
        self._commit_blocks_change()
        if (not had_vision or getattr(self, "view_toolbar_mode", "preview") != "blocks") and hasattr(self, "_set_view_toolbar_mode"):
            self._set_view_toolbar_mode("blocks")

    def _insert_palette_block(self, kind: str, params: Dict[str, Any]) -> None:
        self._ensure_blocks_synced()
        node = BlockNode(kind=kind, params=params)
        target_list = self.blocks
        insert_idx = len(target_list)
        parent_tmpl = ""
        parent_conf: Optional[float] = None

        if self._selected_slot is not None:
            parent_id, branch = self._selected_slot
            slot_found = find_block_by_id(self.blocks, parent_id)
            if slot_found is not None:
                parent_node = slot_found[2]
                parent_tmpl = str(parent_node.params.get("template_path", "") or "") or find_parent_template(self.blocks, parent_id)
                if parent_node.kind in VISION_PARAM_KINDS and parent_node.params.get("confidence") is not None:
                    parent_conf = float(parent_node.params.get("confidence"))
                else:
                    parent_conf = find_parent_confidence(self.blocks, parent_id)
                target_list = parent_node.else_children if branch == "else" else parent_node.children
                insert_idx = len(target_list)
        elif self._selected_block_id:
            found = find_block_by_id(self.blocks, self._selected_block_id)
            if found is not None:
                parent_list, idx, sel_node = found
                if sel_node.kind in {"if_vision", "if_variable", "while_vision", "repeat_until_vision", "repeat_times"}:
                    parent_tmpl = str(sel_node.params.get("template_path", "") or "") or find_parent_template(self.blocks, sel_node.id)
                    if sel_node.kind in VISION_PARAM_KINDS and sel_node.params.get("confidence") is not None:
                        parent_conf = float(sel_node.params.get("confidence"))
                    else:
                        parent_conf = find_parent_confidence(self.blocks, sel_node.id)
                    target_list = sel_node.children
                    insert_idx = len(target_list)
                else:
                    parent_tmpl = find_parent_template(self.blocks, sel_node.id)
                    parent_conf = find_parent_confidence(self.blocks, sel_node.id)
                    target_list = parent_list
                    insert_idx = idx + 1

        inherit_parent_template(node, parent_tmpl)
        inherit_parent_confidence(node, parent_conf)
        target_list.insert(insert_idx, node)
        self._selected_block_id = node.id
        self._selected_slot = None
        self._commit_blocks_change()

    def _render_blocks_canvas(self) -> None:
        canvas = getattr(self, "blocks_canvas", None)
        if canvas is None:
            return
        canvas.delete("all")
        w = max(480, canvas.winfo_width() - 32)
        rects, total_h = compute_block_layout(self.blocks, base_width=w)
        self._block_rects = rects
        canvas.config(scrollregion=(0, 0, w + 32, total_h))

        view_h = max(400, canvas.winfo_height())
        top_frac = canvas.yview()[0] if total_h > 0 else 0.0
        view_top = int(top_frac * total_h) - 60
        view_bottom = view_top + view_h + 120

        if not rects:
            canvas.create_text(
                w // 2, 120,
                text="Click a block in the left palette to start.\nOr click 'Image' to capture a button on screen.",
                fill="#94a3b8", font=("Noto Sans", 11), justify="center",
            )
            return

        for rect in visible_block_rects(rects, view_top, view_bottom):
            node = rect.node
            fill, border = BLOCK_COLORS.get(node.kind, ("#334155", "#64748b"))
            if not node.enabled:
                fill, border = "#1e293b", "#475569"
            is_selected = node.id == self._selected_block_id
            status, detail = self._block_status.get(node.id, ("", ""))
            if status == "running":
                border = "#38bdf8"
            elif status == "error":
                border = "#ef4444"
            elif status == "ok":
                border = "#22c55e"
            outline_w = 3 if (is_selected or status == "running") else 1

            if rect.is_container:
                canvas.create_rectangle(rect.x, rect.y, rect.x + rect.width, rect.y + C_HEADER_H,
                                        fill=fill, outline=border, width=outline_w)
                canvas.create_rectangle(rect.x, rect.y + C_HEADER_H, rect.x + 12, rect.y + rect.height - C_FOOTER_H,
                                        fill=fill, outline=border, width=1)
                if not node.children:
                    slot_sel = self._selected_slot == (node.id, "then")
                    canvas.create_rectangle(
                        rect.x + INDENT_PX, rect.then_y + 2, rect.x + rect.width - 8, rect.then_y + EMPTY_SLOT_H - 2,
                        fill="#0f172a", outline="#38bdf8" if slot_sel else "#22c55e", dash=(4, 2), width=2 if slot_sel else 1,
                    )
                    canvas.create_text(
                        rect.x + INDENT_PX + 10, rect.then_y + EMPTY_SLOT_H // 2,
                        text="+ Click here or drag a block (THEN)" if node.kind in {"if_vision", "if_variable"} else "+ Click here or drag a block",
                        anchor="w", fill="#86efac" if not slot_sel else "#38bdf8", font=("Noto Sans", 8),
                    )
                if node.kind in {"if_vision", "if_variable"}:
                    mid_y = rect.else_y - C_MID_H
                    canvas.create_rectangle(rect.x, mid_y, rect.x + rect.width, rect.else_y,
                                            fill=fill, outline=border, width=1)
                    canvas.create_text(rect.x + 18, mid_y + C_MID_H // 2, text="ELSE", anchor="w",
                                       fill="#fde047", font=("Noto Sans", 8, "bold"))
                    if not node.else_children:
                        slot_sel = self._selected_slot == (node.id, "else")
                        canvas.create_rectangle(
                            rect.x + INDENT_PX, rect.else_y + 2, rect.x + rect.width - 8, rect.else_y + EMPTY_SLOT_H - 2,
                            fill="#0f172a", outline="#38bdf8" if slot_sel else "#f59e0b", dash=(4, 2), width=2 if slot_sel else 1,
                        )
                        canvas.create_text(
                            rect.x + INDENT_PX + 10, rect.else_y + EMPTY_SLOT_H // 2,
                            text="+ Click here or drag a block (ELSE)",
                            anchor="w", fill="#fcd34d" if not slot_sel else "#38bdf8", font=("Noto Sans", 8),
                        )
                canvas.create_rectangle(rect.x, rect.y + rect.height - C_FOOTER_H,
                                        rect.x + rect.width, rect.y + rect.height,
                                        fill=fill, outline=border, width=1)
                text_y = rect.y + C_HEADER_H // 2
            else:
                canvas.create_rectangle(rect.x, rect.y, rect.x + rect.width, rect.y + rect.height,
                                        fill=fill, outline=border, width=outline_w)
                text_y = rect.y + rect.height // 2

            inherited = find_parent_template(self.blocks, node.id)
            title = format_block_title(node, inherited_template=inherited)
            if not node.enabled:
                title = f"[OFF] {title}"
            canvas.create_text(rect.x + 12, text_y, text=title, anchor="w",
                               fill="white" if node.enabled else "#94a3b8",
                               font=("Noto Sans", 9, "bold"))
            if detail:
                canvas.create_text(rect.x + rect.width - 10, text_y, text=detail, anchor="e",
                                   fill="#f8fafc", font=("Noto Sans", 8, "bold"))

    def _render_block_inspector(self) -> None:
        body = getattr(self, "blocks_inspector_body", None)
        if body is None:
            return
        for child in body.winfo_children():
            child.destroy()

        found = find_block_by_id(self.blocks, self._selected_block_id) if self._selected_block_id else None
        if found is None:
            tk.Label(body, text="Select a block to edit\nor test on screen.", fg="#94a3b8", bg="#161b22",
                     font=("Noto Sans", 10), justify="center").pack(pady=30)
            return

        _parent, _idx, node = found
        self._blocks_inspector_title_lbl = tk.Label(
            body,
            text=format_block_title(node, inherited_template=find_parent_template(self.blocks, node.id)),
            fg="#f8fafc", bg="#161b22",
            font=("Noto Sans", 10, "bold"), wraplength=290, justify="left",
        )
        self._blocks_inspector_title_lbl.pack(anchor="w", pady=(0, 8))

        p = node.params
        if node.kind in VISION_PARAM_KINDS:
            self._build_vision_inspector(body, node, p)
        elif node.kind == "wait":
            self._add_numeric_field(body, "Seconds", p, "seconds", float)
        elif node.kind == "repeat_times":
            self._add_numeric_field(body, "Repetitions", p, "count", int)
        elif node.kind == "key_press":
            self._add_text_field(body, "Key", p, "key")
        elif node.kind == "click":
            self._add_numeric_field(body, "X", p, "x", int)
            self._add_numeric_field(body, "Y", p, "y", int)
            self._build_segmented_toggle(
                body,
                "Button:",
                p,
                "button",
                [("left", "Left"), ("right", "Right"), ("middle", "Middle")],
                default="left",
            )
        elif node.kind == "recorded_group":
            raw_actions = p.get("actions") or []
            tk.Label(
                body,
                text=f"Contains {len(raw_actions)} recorded actions.\nUse Timeline to edit individual movements.",
                fg="#cbd5e1", bg="#161b22", font=("Noto Sans", 9), justify="left", wraplength=290,
            ).pack(anchor="w", pady=(0, 8))
            if hasattr(self, "_set_view_toolbar_mode"):
                tk.Button(
                    body, text="Open in Timeline", bg="#1d4ed8", fg="white", relief="flat",
                    font=("Noto Sans", 9, "bold"), pady=5, cursor="hand2",
                    command=lambda: self._set_view_toolbar_mode("timeline"),
                ).pack(fill="x", pady=(0, 8))
        elif node.kind == "stop_macro":
            tk.Label(
                body,
                text="Stops macro execution immediately when reached.",
                fg="#cbd5e1", bg="#161b22", font=("Noto Sans", 9), justify="left", wraplength=290,
            ).pack(anchor="w", pady=(0, 8))
        elif node.kind == "jump_to":
            self._build_jump_target_picker(body, node, p)
        elif node.kind == "action":
            act = p.get("action") or {}
            act_type = act.get("type", "unknown")
            tk.Label(
                body,
                text=f"Raw Action: {act_type}\nConverted from Timeline/legacy macro.",
                fg="#e2e8f0", bg="#161b22", font=("Noto Sans", 9, "bold"), justify="left", wraplength=290,
            ).pack(anchor="w", pady=(0, 6))
            details = [f"• {k}: {v}" for k, v in act.items() if k not in {"type", "timestamp"}]
            if details:
                tk.Label(
                    body,
                    text="\n".join(details[:10]),
                    fg="#94a3b8", bg="#0f172a", font=("Noto Sans", 8), justify="left",
                    wraplength=280, padx=8, pady=6,
                ).pack(fill="x", pady=(0, 8))
        elif node.kind in {"set_variable", "increment_variable", "if_variable"}:
            self._add_text_field(body, "Variable", p, "variable_name")
            if node.kind == "set_variable":
                self._add_numeric_field(body, "Value", p, "value", int)
            elif node.kind == "increment_variable":
                self._add_numeric_field(body, "Delta", p, "delta", int)
            else:
                self._add_text_field(body, "Operator (==, <, >)", p, "operator")
                self._add_numeric_field(body, "Compare to", p, "compare_value", int)

        tk.Button(
            body, text="Delete Block", bg="#dc2626", fg="white", relief="flat",
            font=("Noto Sans", 9, "bold"), pady=5, cursor="hand2",
            command=lambda: self._delete_block(node.id),
        ).pack(side="bottom", fill="x", pady=(12, 0))

    def _build_vision_inspector(self, body: tk.Frame, node: BlockNode, p: Dict[str, Any]) -> None:
        from PIL import Image, ImageTk

        resolved = resolve_template_path(p.get("template_path", "") or find_parent_template(self.blocks, node.id))
        thumb_frame = tk.Frame(body, bg="#0a0a0a", height=110)
        thumb_frame.pack(fill="x", pady=(0, 8))
        thumb_frame.pack_propagate(False)

        if resolved and os.path.isfile(resolved):
            cache = getattr(self, "_blocks_thumb_cache", None)
            if cache is None:
                cache = {}
                self._blocks_thumb_cache = cache
            try:
                mtime = os.path.getmtime(resolved)
            except OSError:
                mtime = 0.0
            cache_key = (resolved, mtime, (280, 96))
            cached = cache.get(cache_key)
            if cached is not None:
                photo, tw, th, pw, ph = cached
            else:
                img = Image.open(resolved)
                tw, th = img.size
                preview = img.copy()
                preview.thumbnail((280, 96))
                pw, ph = preview.size
                photo = ImageTk.PhotoImage(preview)
                if len(cache) >= 32:
                    cache.pop(next(iter(cache)))
                cache[cache_key] = (photo, tw, th, pw, ph)
            self._blocks_thumb_photo = photo
            lbl = tk.Label(thumb_frame, image=photo, bg="#0a0a0a", cursor="crosshair")
            lbl.pack(expand=True)
            if node.kind == "click_vision":
                def on_thumb_click(ev):
                    ox, oy = compute_click_offset(ev.x, ev.y, pw, ph, tw, th)
                    p["click_offset_x"], p["click_offset_y"] = ox, oy
                    self._commit_blocks_change()
                lbl.bind("<Button-1>", on_thumb_click)
        else:
            tk.Label(thumb_frame, text="No image captured", fg="#64748b", bg="#0a0a0a").pack(expand=True)

        def pick_new():
            def on_picked(image, _box):
                p["template_path"] = self._record_session_template(save_template_image(image))
                self._commit_blocks_change()
                self._cleanup_unused_session_templates(include_current_doc=True)
            QuickScreenPicker(self, on_picked=on_picked).start()

        btn_row = tk.Frame(body, bg="#161b22")
        btn_row.pack(fill="x", pady=(0, 6))
        tk.Button(btn_row, text="Capture / Replace", bg="#ea580c", fg="white", relief="flat",
                  font=("Noto Sans", 9, "bold"), pady=5, cursor="hand2", command=pick_new).pack(side="left", fill="x", expand=True, padx=(0, 4))

        result_lbl = tk.Label(body, text="", fg="#94a3b8", bg="#161b22", font=("Noto Sans", 9, "bold"))

        def _execute_screen_test():
            tmpl = p.get("template_path", "") or find_parent_template(self.blocks, node.id)
            res = test_template_on_screen(
                tmpl,
                confidence=float(p.get("confidence", 0.88) or 0.88),
                search_region=p.get("search_region"),
            )
            if hasattr(self, "deiconify"):
                try:
                    self.deiconify()
                    self.lift()
                    self.focus_force()
                except Exception:
                    pass
            pct = res.confidence * 100.0
            try:
                if res.error:
                    result_lbl.config(text=f"Error: {res.error}", fg="#f87171")
                elif res.found:
                    result_lbl.config(text=f"Found {pct:.1f}% in {res.elapsed_ms:.1f}ms ({res.x}, {res.y})", fg="#4ade80")
                else:
                    result_lbl.config(text=f"Not found (best {pct:.1f}% in {res.elapsed_ms:.1f}ms)", fg="#fbbf24")
            except Exception:
                pass

        def run_test():
            if hasattr(self, "withdraw") and hasattr(self, "after"):
                try:
                    self.withdraw()
                    self.after(220, _execute_screen_test)
                    return
                except Exception:
                    pass
            _execute_screen_test()

        tk.Button(btn_row, text="Test on Screen", bg="#0284c7", fg="white", relief="flat",
                  font=("Noto Sans", 9, "bold"), pady=5, cursor="hand2", command=run_test).pack(side="left", fill="x", expand=True)
        result_lbl.pack(anchor="w", pady=(0, 8))

        self._add_confidence_field(body, "Confidence (1 - 100%)", p, "confidence")
        if node.kind == "click_vision":
            self._build_segmented_toggle(
                body,
                "Button:",
                p,
                "button",
                [("left", "Left"), ("right", "Right"), ("middle", "Middle")],
                default="left",
            )
            ox, oy = int(p.get("click_offset_x", 0) or 0), int(p.get("click_offset_y", 0) or 0)
            off_row = tk.Frame(body, bg="#161b22")
            off_row.pack(fill="x", pady=3)
            tk.Label(off_row, text=f"Click offset: ({ox}, {oy}) px", fg="#94a3b8", bg="#161b22",
                     font=("Noto Sans", 8)).pack(side="left")
            if ox or oy:
                tk.Button(
                    off_row, text="Reset", bg="#334155", fg="white", relief="flat",
                    font=("Noto Sans", 8), cursor="hand2",
                    command=lambda: (p.__setitem__("click_offset_x", 0), p.__setitem__("click_offset_y", 0), self._commit_blocks_change()),
                ).pack(side="right")
        if node.kind in {"click_vision", "wait_vision", "key_vision"}:
            timeout_label = "Timeout (s, 0 = ∞)" if node.kind == "wait_vision" else "Timeout (s)"
            self._add_numeric_field(body, timeout_label, p, "timeout", lambda v: max(0.0, float(v)))
            if node.kind == "wait_vision":
                cur_t = p.get("timeout")
                is_forever = (float(cur_t) if cur_t is not None else 10.0) <= 0
                tk.Button(
                    body,
                    text="✓ Wait forever (∞) — click to set 10s" if is_forever else "∞ Set Wait Forever (Timeout = 0)",
                    bg="#0f766e" if is_forever else "#1e293b",
                    fg="white",
                    relief="flat",
                    font=("Noto Sans", 8, "bold"),
                    pady=4,
                    cursor="hand2",
                    command=lambda f=is_forever: (
                        p.__setitem__("timeout", 10.0 if f else 0.0),
                        self._commit_blocks_change(),
                    ),
                ).pack(fill="x", pady=(2, 4))
        if node.kind == "key_vision":
            self._add_text_field(body, "Key", p, "key")
        if node.kind in {"wait_vision", "if_vision", "while_vision", "repeat_until_vision"}:
            self._build_segmented_toggle(
                body,
                "Condition:",
                p,
                "condition",
                [("visible", "Appears"), ("hidden", "Disappears (NOT)")],
                default="visible",
            )

        if node.kind == "if_vision":
            self._build_segmented_toggle(
                body,
                "Logic Gate:",
                p,
                "logic_op",
                [("any", "OR (any)"), ("all", "AND (all)")],
                default="any",
            )
            self._build_condition_images_list(body, p)

    def _build_segmented_toggle(
        self,
        parent: tk.Frame,
        label: str,
        params: Dict[str, Any],
        key: str,
        options: List[Tuple[str, str]],
        *,
        default: str,
    ) -> None:
        """Render non-flickering segmented pill buttons (no hover-selected Tk bug)."""
        row = tk.Frame(parent, bg="#161b22")
        row.pack(fill="x", pady=4)
        tk.Label(row, text=label, fg="#cbd5e1", bg="#161b22", font=("Noto Sans", 9)).pack(side="left", padx=(0, 6))
        buttons: Dict[str, tk.Button] = {}

        def refresh_styles():
            cur = str(params.get(key, default) or default)
            for val, btn in buttons.items():
                active = val == cur
                btn.config(
                    bg="#0284c7" if active else "#1e293b",
                    fg="#ffffff" if active else "#94a3b8",
                    activebackground="#0369a1" if active else "#334155",
                    activeforeground="#ffffff",
                    relief="flat",
                )

        def select(val: str):
            if str(params.get(key, default) or default) == val:
                return
            params[key] = val
            refresh_styles()
            self._commit_blocks_change(rebuild_inspector=False)

        for val, text in options:
            btn = tk.Button(
                row, text=text, font=("Noto Sans", 8, "bold"),
                padx=8, pady=3, bd=0, highlightthickness=0, cursor="hand2",
                command=lambda v=val: select(v),
            )
            btn.pack(side="left", padx=2)
            buttons[val] = btn
        refresh_styles()

    def _build_condition_images_list(self, parent: tk.Frame, p: Dict[str, Any]) -> None:
        """Visual list of condition images with per-image confidence and add/replace/remove."""
        box = tk.Frame(parent, bg="#0f172a", padx=6, pady=6)
        box.pack(fill="x", pady=(6, 4))
        tk.Label(box, text="Condition Images (AND / OR):", fg="#e2e8f0", bg="#0f172a",
                 font=("Noto Sans", 8, "bold")).pack(anchor="w", pady=(0, 4))

        primary = str(p.get("template_path", "") or "").strip()
        extras = [str(x or "").strip() for x in (p.get("extra_templates") or []) if str(x or "").strip()]
        entries = ([("primary", primary)] if primary else []) + [("extra", item) for item in extras]
        confs = p.setdefault("image_confidences", {})

        if not entries:
            tk.Label(box, text="No images added yet.", fg="#64748b", bg="#0f172a",
                     font=("Noto Sans", 8)).pack(anchor="w", pady=2)

        def replace_entry(kind_tag: str, extra_idx: int):
            def on_picked(image, _box):
                saved = self._record_session_template(save_template_image(image))
                if kind_tag == "primary":
                    p["template_path"] = saved
                else:
                    cur = list(p.get("extra_templates") or [])
                    if 0 <= extra_idx < len(cur):
                        cur[extra_idx] = saved
                        p["extra_templates"] = cur
                self._commit_blocks_change()
                self._cleanup_unused_session_templates(include_current_doc=True)
            QuickScreenPicker(self, on_picked=on_picked).start()

        def remove_entry(kind_tag: str, extra_idx: int):
            cur_extras = [str(x or "").strip() for x in (p.get("extra_templates") or []) if str(x or "").strip()]
            if kind_tag == "primary":
                if cur_extras:
                    p["template_path"] = cur_extras.pop(0)
                    p["extra_templates"] = cur_extras
                else:
                    p["template_path"] = ""
            else:
                if 0 <= extra_idx < len(cur_extras):
                    cur_extras.pop(extra_idx)
                    p["extra_templates"] = cur_extras
            self._commit_blocks_change()

        extra_counter = 0
        for kind_tag, path in entries:
            idx_for_extra = extra_counter if kind_tag == "extra" else -1
            if kind_tag == "extra":
                extra_counter += 1
            row = tk.Frame(box, bg="#1e293b", pady=3, padx=6)
            row.pack(fill="x", pady=2)
            tk.Label(row, text=os.path.basename(path), fg="#f8fafc", bg="#1e293b",
                     font=("Noto Sans", 8)).pack(side="left", fill="x", expand=True, anchor="w")

            cur_conf = max(0.01, min(1.0, float(confs.get(path, p.get("confidence", 0.88)) or 0.88)))
            conf_var = tk.StringVar(value=f"{cur_conf * 100.0:g}")
            conf_entry = tk.Entry(row, textvariable=conf_var, width=5, bg="#0f172a", fg="#f8fafc",
                                  insertbackground="white", relief="flat", font=("Noto Sans", 8))
            conf_entry.pack(side="left", padx=(4, 1))
            tk.Label(row, text="%", fg="#94a3b8", bg="#1e293b", font=("Noto Sans", 8)).pack(side="left", padx=(0, 4))

            def commit_conf(_ev=None, img_path=path, var=conf_var, kt=kind_tag):
                try:
                    pct = max(1.0, min(100.0, float(var.get().strip().rstrip("%"))))
                    val = pct / 100.0
                    var.set(f"{pct:g}")
                    confs[img_path] = val
                    if kt == "primary":
                        p["confidence"] = val
                        p["_custom_confidence"] = True
                    self._commit_blocks_change(rebuild_inspector=False)
                except ValueError:
                    pass

            conf_entry.bind("<Return>", commit_conf)
            conf_entry.bind("<FocusOut>", commit_conf)

            tk.Button(row, text="✕", bg="#991b1b", fg="white", relief="flat", font=("Noto Sans", 8, "bold"),
                      padx=5, cursor="hand2",
                      command=lambda kt=kind_tag, ei=idx_for_extra: remove_entry(kt, ei)).pack(side="right", padx=(3, 0))
            tk.Button(row, text="📷", bg="#ea580c", fg="white", relief="flat", font=("Noto Sans", 8, "bold"),
                      padx=5, cursor="hand2",
                      command=lambda kt=kind_tag, ei=idx_for_extra: replace_entry(kt, ei)).pack(side="right")

        def add_image():
            def on_picked(image, _box):
                saved = self._record_session_template(save_template_image(image))
                if not str(p.get("template_path", "") or "").strip():
                    p["template_path"] = saved
                else:
                    cur = list(p.get("extra_templates") or [])
                    cur.append(saved)
                    p["extra_templates"] = cur
                self._commit_blocks_change()
            QuickScreenPicker(self, on_picked=on_picked).start()

        tk.Button(box, text="+ Add Image (AND/OR)", bg="#0284c7", fg="white", relief="flat",
                  font=("Noto Sans", 8, "bold"), pady=4, cursor="hand2", command=add_image).pack(fill="x", pady=(4, 0))

    def _build_jump_target_picker(self, parent: tk.Frame, node: BlockNode, p: Dict[str, Any]) -> None:
        """Let the user click any block in the macro as the Jump / Skip destination."""
        box = tk.Frame(parent, bg="#0f172a", padx=6, pady=6)
        box.pack(fill="x", pady=(4, 8))
        tk.Label(box, text="Jump / Teleport Destination:", fg="#e2e8f0", bg="#0f172a",
                 font=("Noto Sans", 8, "bold")).pack(anchor="w", pady=(0, 4))

        flat: List[Tuple[int, BlockNode]] = []

        def collect(nodes: Sequence[BlockNode], depth: int = 0):
            for item in nodes:
                if item.id != node.id:
                    flat.append((depth, item))
                if item.children:
                    collect(item.children, depth + 1)
                if item.else_children:
                    collect(item.else_children, depth + 1)

        collect(self.blocks)
        cur_tid = str(p.get("target_block_id", "") or "")
        for idx, (depth, cand) in enumerate(flat, start=1):
            indent = "  " * depth
            title = format_block_title(cand, inherited_template=find_parent_template(self.blocks, cand.id))
            short = f"{indent}#{idx} {title}"
            if len(short) > 36:
                short = short[:34] + ".."
            active = cand.id == cur_tid
            tk.Button(
                box, text=short, anchor="w",
                bg="#0f766e" if active else "#1e293b",
                fg="white" if active else "#cbd5e1",
                relief="flat", font=("Noto Sans", 8, "bold" if active else "normal"),
                padx=6, pady=3, cursor="hand2",
                command=lambda tid=cand.id, lbl=f"#{idx} {title[:22]}": (
                    p.__setitem__("target_block_id", tid),
                    p.__setitem__("target_label", lbl),
                    self._commit_blocks_change(),
                ),
            ).pack(fill="x", pady=1)

    def convert_selection_to_block(self) -> None:
        """Convert selected Timeline/Preview actions into a Scratch block and switch to Blocks."""
        selected = sorted(set(getattr(self, "selected_indices", []) or []))
        actions = list(getattr(self, "actions", []) or [])
        if not selected or not actions:
            return
        selected_set = set(selected)
        chosen = [actions[i] for i in selected if 0 <= i < len(actions)]
        if not chosen:
            return
        first_sel = selected[0]
        before = [actions[i] for i in range(first_sel) if i not in selected_set]
        after = [actions[i] for i in range(first_sel + 1, len(actions)) if i not in selected_set]

        if not hasattr(self, "blocks"):
            self._init_blocks_state()
        new_nodes = blocks_from_actions(chosen)
        if len(new_nodes) == 1 and new_nodes[0].kind == "recorded_group":
            dur = max(0.0, chosen[-1].timestamp - chosen[0].timestamp)
            new_nodes[0].label = f"Selected group ({len(chosen)} actions, {dur:.2f}s)"
        self.blocks = blocks_from_actions(before) + new_nodes + blocks_from_actions(after)
        self._selected_block_id = new_nodes[0].id if new_nodes else None
        self._commit_blocks_change()
        self._blocks_dirty = False
        if hasattr(self, "_set_view_toolbar_mode"):
            self._set_view_toolbar_mode("blocks")

    def _add_numeric_field(self, parent: tk.Frame, label: str, params: Dict[str, Any], key: str, cast_fn) -> None:
        row = tk.Frame(parent, bg="#161b22")
        row.pack(fill="x", pady=3)
        tk.Label(row, text=label, fg="#cbd5e1", bg="#161b22", font=("Noto Sans", 9)).pack(side="left")
        var = tk.StringVar(value=str(params.get(key, "")))
        entry = tk.Entry(row, textvariable=var, width=10, bg="#0f172a", fg="white", insertbackground="white", relief="flat")
        entry.pack(side="right")

        def commit(_ev=None):
            try:
                val = cast_fn(var.get().strip())
                params[key] = val
                var.set(str(val))
                self._commit_blocks_change()
            except ValueError:
                pass

        entry.bind("<Return>", commit)
        entry.bind("<FocusOut>", commit)

    def _add_confidence_field(self, parent: tk.Frame, label: str, params: Dict[str, Any], key: str = "confidence") -> None:
        row = tk.Frame(parent, bg="#161b22")
        row.pack(fill="x", pady=3)
        tk.Label(row, text=label, fg="#cbd5e1", bg="#161b22", font=("Noto Sans", 9)).pack(side="left")
        cur = max(0.01, min(1.0, float(params.get(key, 0.88) or 0.88)))
        var = tk.StringVar(value=f"{cur * 100.0:g}")
        entry = tk.Entry(row, textvariable=var, width=10, bg="#0f172a", fg="white", insertbackground="white", relief="flat")
        entry.pack(side="right")

        def commit(_ev=None):
            try:
                pct = max(1.0, min(100.0, float(var.get().strip().rstrip("%"))))
                params[key] = pct / 100.0
                params["_custom_confidence"] = True
                var.set(f"{pct:g}")
                self._commit_blocks_change()
            except ValueError:
                pass

        entry.bind("<Return>", commit)
        entry.bind("<FocusOut>", commit)

    def _add_text_field(self, parent: tk.Frame, label: str, params: Dict[str, Any], key: str) -> None:
        row = tk.Frame(parent, bg="#161b22")
        row.pack(fill="x", pady=3)
        tk.Label(row, text=label, fg="#cbd5e1", bg="#161b22", font=("Noto Sans", 9)).pack(side="left")
        var = tk.StringVar(value=str(params.get(key, "")))
        entry = tk.Entry(row, textvariable=var, width=14, bg="#0f172a", fg="white", insertbackground="white", relief="flat")
        entry.pack(side="right")

        def commit(_ev=None):
            params[key] = var.get().strip()
            self._commit_blocks_change()

        entry.bind("<Return>", commit)
        entry.bind("<FocusOut>", commit)

    def _delete_block(self, block_id: str) -> None:
        found = find_block_by_id(self.blocks, block_id)
        if found is None:
            return
        parent_list, idx, _node = found
        parent_list.pop(idx)
        if self._selected_block_id == block_id:
            self._selected_block_id = None
        self._commit_blocks_change()
        self._cleanup_unused_session_templates(include_current_doc=True)

    def _move_block(self, block_id: str, delta: int) -> None:
        found = find_block_by_id(self.blocks, block_id)
        if found is None:
            return
        parent_list, idx, node = found
        new_idx = max(0, min(len(parent_list) - 1, idx + delta))
        if new_idx != idx:
            parent_list.pop(idx)
            parent_list.insert(new_idx, node)
            self._commit_blocks_change()

    def _is_typing_in_entry(self) -> bool:
        try:
            return isinstance(self.focus_get(), tk.Entry)
        except Exception:
            return False

    def _handle_blocks_delete_key(self) -> None:
        if self._is_typing_in_entry() or not getattr(self, "_selected_block_id", None):
            return
        self._delete_block(self._selected_block_id)

    def _handle_blocks_move_key(self, delta: int) -> None:
        if self._is_typing_in_entry() or not getattr(self, "_selected_block_id", None):
            return
        self._move_block(self._selected_block_id, delta)

    def _handle_blocks_duplicate_key(self) -> None:
        if self._is_typing_in_entry() or not getattr(self, "_selected_block_id", None):
            return
        self._duplicate_block(self._selected_block_id)

    def _handle_blocks_escape_key(self) -> None:
        if self._is_typing_in_entry():
            return
        if self._selected_block_id is None and self._selected_slot is None:
            return
        self._selected_block_id = None
        self._selected_slot = None
        self._render_blocks_canvas()
        self._render_block_inspector()
        if hasattr(self, "draw_timeline"):
            self.draw_timeline()

    def _on_blocks_click(self, event) -> None:
        try:
            self.blocks_canvas.focus_set()
        except Exception:
            pass
        prev_bid = self._selected_block_id
        prev_slot = self._selected_slot
        cy = int(self.blocks_canvas.canvasy(event.y))
        hit = hit_test_block(self._block_rects, event.x, cy)
        self._selected_slot = None
        if hit is not None and hit.is_container:
            node = hit.node
            if not node.children and hit.then_y <= cy <= hit.then_y + EMPTY_SLOT_H:
                self._selected_slot = (node.id, "then")
            elif node.kind in {"if_vision", "if_variable"} and not node.else_children and hit.else_y <= cy <= hit.else_y + EMPTY_SLOT_H:
                self._selected_slot = (node.id, "else")
        self._selected_block_id = hit.block_id if hit else None
        self._block_drag_id = hit.block_id if hit and self._selected_slot is None else None
        self._block_drag_origin = (event.x, cy)
        self._block_dragging = False
        if self._selected_block_id == prev_bid and self._selected_slot == prev_slot:
            return
        self._render_blocks_canvas()
        self._render_block_inspector()
        if hasattr(self, "draw_timeline"):
            self.draw_timeline()

    def _on_blocks_drag(self, event) -> None:
        drag_id = self._block_drag_id
        if not drag_id:
            return
        cy = int(self.blocks_canvas.canvasy(event.y))
        if not self._block_dragging and self._block_drag_origin is not None:
            ox, oy = self._block_drag_origin
            if abs(event.x - ox) < 4 and abs(cy - oy) < 4:
                return
            self._block_dragging = True

        canvas = self.blocks_canvas
        canvas.delete("drag_overlay")
        decision = resolve_drop_action(self.blocks, self._block_rects, drag_id, event.x, cy)
        if decision is not None:
            x0, y0, x1 = decision.indicator_x, decision.indicator_y, decision.indicator_x + decision.indicator_w
            canvas.create_line(x0, y0, x1, y0, fill="#38bdf8", width=3, tags="drag_overlay")
            canvas.create_oval(x0 - 4, y0 - 4, x0 + 4, y0 + 4, fill="#38bdf8", outline="#0ea5e9", tags="drag_overlay")
            canvas.create_rectangle(x1 - 145, y0 - 16, x1, y0 - 2, fill="#0284c7", outline="#38bdf8", tags="drag_overlay")
            canvas.create_text(x1 - 6, y0 - 9, text=decision.hint, anchor="e", fill="white",
                               font=("Noto Sans", 8, "bold"), tags="drag_overlay")

        found = find_block_by_id(self.blocks, drag_id)
        if found is not None:
            drag_node = found[2]
            fill, _ = BLOCK_COLORS.get(drag_node.kind, ("#334155", "#64748b"))
            title = format_block_title(drag_node, inherited_template=find_parent_template(self.blocks, drag_id))
            gx, gy = event.x + 12, cy - 14
            canvas.create_rectangle(gx, gy, gx + 250, gy + 28, fill=fill, outline="#38bdf8", width=2, tags="drag_overlay")
            canvas.create_text(gx + 10, gy + 14, text=title[:34], anchor="w", fill="white",
                               font=("Noto Sans", 8, "bold"), tags="drag_overlay")

    def _apply_drop_decision(self, drag_id: str, decision: DropDecision) -> bool:
        src_found = find_block_by_id(self.blocks, drag_id)
        if src_found is None:
            return False
        src_list, src_idx, src_node = src_found
        src_list.pop(src_idx)

        if decision.kind == "root_top":
            self.blocks.insert(0, src_node)
            return True
        if decision.kind == "root_bottom" or decision.target_id is None:
            self.blocks.append(src_node)
            return True

        dst_found = find_block_by_id(self.blocks, decision.target_id)
        if dst_found is None:
            self.blocks.append(src_node)
            return True

        dst_list, dst_idx, dst_node = dst_found
        if decision.kind == "into_then":
            dst_node.children.append(src_node)
            inherit_parent_template(src_node, str(dst_node.params.get("template_path", "") or ""))
            inherit_parent_confidence(src_node, dst_node.params.get("confidence") if dst_node.kind in VISION_PARAM_KINDS else None)
        elif decision.kind == "into_else":
            dst_node.else_children.append(src_node)
            inherit_parent_template(src_node, str(dst_node.params.get("template_path", "") or ""))
            inherit_parent_confidence(src_node, dst_node.params.get("confidence") if dst_node.kind in VISION_PARAM_KINDS else None)
        elif decision.kind == "after":
            dst_list.insert(dst_idx + 1, src_node)
            inherit_parent_template(src_node, find_parent_template(self.blocks, dst_node.id))
            inherit_parent_confidence(src_node, find_parent_confidence(self.blocks, dst_node.id))
        else:  # "before"
            dst_list.insert(dst_idx, src_node)
            inherit_parent_template(src_node, find_parent_template(self.blocks, dst_node.id))
            inherit_parent_confidence(src_node, find_parent_confidence(self.blocks, dst_node.id))
        return True

    def _on_blocks_release(self, event) -> None:
        drag_id = self._block_drag_id
        was_dragging = self._block_dragging
        self._block_drag_id = None
        self._block_drag_origin = None
        self._block_dragging = False
        if hasattr(self, "blocks_canvas"):
            self.blocks_canvas.delete("drag_overlay")
        if not drag_id or not was_dragging:
            return
        cy = int(self.blocks_canvas.canvasy(event.y))
        decision = resolve_drop_action(self.blocks, self._block_rects, drag_id, event.x, cy)
        if decision is None:
            return
        if self._apply_drop_decision(drag_id, decision):
            self._commit_blocks_change()

    def _on_blocks_context_menu(self, event) -> None:
        cy = int(self.blocks_canvas.canvasy(event.y))
        hit = hit_test_block(self._block_rects, event.x, cy)
        if hit is None:
            return
        if self._selected_block_id != hit.block_id:
            self._selected_block_id = hit.block_id
            self._render_blocks_canvas()
            self._render_block_inspector()
            if hasattr(self, "draw_timeline"):
                self.draw_timeline()
        menu = tk.Menu(self, tearoff=0, bg="#1e293b", fg="white")
        node = hit.node
        menu.add_command(label="Move Up", command=lambda: self._move_block(node.id, -1))
        menu.add_command(label="Move Down", command=lambda: self._move_block(node.id, 1))
        menu.add_command(label="Duplicate", command=lambda: self._duplicate_block(node.id))
        menu.add_command(
            label="Disable" if node.enabled else "Enable",
            command=lambda: (setattr(node, "enabled", not node.enabled), self._commit_blocks_change()),
        )
        menu.add_separator()
        menu.add_command(label="Delete", command=lambda: self._delete_block(node.id))
        self._post_context_menu(menu, event.x_root, event.y_root)

    def _duplicate_block(self, block_id: str) -> None:
        found = find_block_by_id(self.blocks, block_id)
        if found is None:
            return
        parent_list, idx, node = found
        clone = node.clone()
        parent_list.insert(idx + 1, clone)
        self._selected_block_id = clone.id
        self._commit_blocks_change()

    def _on_blocks_wheel(self, event) -> None:
        delta = -1 if getattr(event, "delta", 0) > 0 or getattr(event, "num", 0) == 4 else 1
        self.blocks_canvas.yview_scroll(delta * 2, "units")
        self._render_blocks_canvas()

    def highlight_block(self, block_id: Optional[str], status: str = "running", detail: str = "") -> None:
        """Fase 4 live debugger: highlight an active/succeeded/failed block."""
        if not hasattr(self, "_block_status"):
            self._block_status = {}
        if block_id is None:
            self._block_status.clear()
        else:
            for bid in list(self._block_status):
                if self._block_status[bid][0] == "running":
                    self._block_status.pop(bid, None)
            self._block_status[block_id] = (status, detail)
        self._render_blocks_canvas()

    def highlight_action_index(self, action_index: int, status: str = "running", detail: str = "") -> None:
        """Map a running Player action index back to its Scratch BlockNode."""
        for bid, (start_idx, end_idx) in getattr(self, "_block_ranges", {}).items():
            if start_idx <= action_index <= end_idx:
                self.highlight_block(bid, status=status, detail=detail)
                return
