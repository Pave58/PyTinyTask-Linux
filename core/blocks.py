"""Scratch-style visual block AST, JSON serialization, and compiler to Player Actions.

This module decouples the user-facing block representation (nested C-blocks
such as ``if_vision``, ``repeat_until_vision``, ``repeat_times``, and
collapsible ``recorded_group``s) from the flat timestamped ``Action`` stream
executed by :class:`core.player.Player`.
"""

from __future__ import annotations

import copy
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from core.action import (
    Action,
    _normalize_vision_target,
    deserialize_actions_payload,
    get_image_match_confidence,
)
from core.image_matcher import canonicalize_template_path
from core.macro_format import MACRO_FORMAT, MACRO_SCHEMA_VERSION

BLOCKS_SCHEMA_VERSION = 1

CONTROL_BLOCK_KINDS = frozenset({
    "if_vision",
    "while_vision",
    "repeat_until_vision",
    "repeat_times",
    "if_variable",
    "jump_to",
    "recorded_group",
})

VISION_BLOCK_KINDS = frozenset({
    "click_vision",
    "wait_vision",
    "key_vision",
})

BASIC_BLOCK_KINDS = frozenset({
    "wait",
    "stop_macro",
    "click",
    "key_press",
    "set_variable",
    "increment_variable",
    "action",
})

VALID_BLOCK_KINDS = CONTROL_BLOCK_KINDS | VISION_BLOCK_KINDS | BASIC_BLOCK_KINDS

_RECORDED_RAW_TYPES = frozenset({
    "move",
    "mouse_delta",
    "click",
    "release",
    "press",
    "key_release",
    "scroll",
})


def _new_block_id() -> str:
    return uuid.uuid4().hex[:12]


@dataclass
class BlockNode:
    """One node in a Scratch-style macro block tree."""

    kind: str
    params: Dict[str, Any] = field(default_factory=dict)
    children: List["BlockNode"] = field(default_factory=list)
    else_children: List["BlockNode"] = field(default_factory=list)
    id: str = field(default_factory=_new_block_id)
    enabled: bool = True
    label: str = ""

    def __post_init__(self) -> None:
        if self.kind not in VALID_BLOCK_KINDS:
            raise ValueError(f"Unsupported block kind: {self.kind!r}")
        if not self.id:
            self.id = _new_block_id()
        self.enabled = bool(self.enabled)
        self.label = str(self.label or "")
        self.params = copy.deepcopy(dict(self.params or {}))
        self.children = list(self.children or [])
        self.else_children = list(self.else_children or [])

    def clone(self) -> "BlockNode":
        """Return an independent deep copy with a fresh block id."""
        return BlockNode(
            kind=self.kind,
            params=copy.deepcopy(self.params),
            children=[c.clone() for c in self.children],
            else_children=[c.clone() for c in self.else_children],
            id=_new_block_id(),
            enabled=self.enabled,
            label=self.label,
        )

    def to_dict(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "id": self.id,
            "kind": self.kind,
            "enabled": self.enabled,
            "params": copy.deepcopy(self.params),
        }
        if self.label:
            payload["label"] = self.label
        if self.children:
            payload["children"] = [child.to_dict() for child in self.children]
        if self.else_children:
            payload["else_children"] = [child.to_dict() for child in self.else_children]
        return payload

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "BlockNode":
        if not isinstance(data, dict):
            raise ValueError("Block entry must be an object")
        kind = str(data.get("kind", "") or "").strip()
        if kind not in VALID_BLOCK_KINDS:
            raise ValueError(f"Unsupported block kind: {kind!r}")
        raw_children = data.get("children") or []
        raw_else = data.get("else_children") or []
        return cls(
            id=str(data.get("id") or _new_block_id()),
            kind=kind,
            enabled=bool(data.get("enabled", True)),
            label=str(data.get("label", "") or ""),
            params=dict(data.get("params") or {}),
            children=[cls.from_dict(item) for item in raw_children],
            else_children=[cls.from_dict(item) for item in raw_else],
        )


def _vision_target_payload(params: Dict[str, Any], inherited_template: str = "") -> Dict[str, Any]:
    tmpl = canonicalize_template_path(params.get("template_path", "")) or canonicalize_template_path(inherited_template)
    return _normalize_vision_target({
        "template_path": tmpl,
        "confidence": params.get("confidence", 0.88),
        "search_region": params.get("search_region"),
        "scale_range": params.get("scale_range", [1.0, 1.0]),
        "scale_steps": params.get("scale_steps", 1),
        "use_edges": params.get("use_edges", False),
        "name": params.get("name", ""),
    })


def _vision_group_targets(params: Dict[str, Any], inherited_template: str = "") -> Optional[List[Dict[str, Any]]]:
    """Return multi-target list when ``extra_templates`` are configured for AND/OR logic."""
    raw_extras = params.get("extra_templates") or []
    if not raw_extras:
        return None
    per_image_conf = params.get("image_confidences") if isinstance(params.get("image_confidences"), dict) else {}
    default_conf = params.get("confidence", 0.88)
    primary = _vision_target_payload(params, inherited_template=inherited_template)
    primary_path = primary.get("template_path", "")
    if primary_path and primary_path in per_image_conf:
        primary["confidence"] = _normalize_vision_target({"confidence": per_image_conf[primary_path]})["confidence"]
    targets = [primary] if primary_path else []
    for item in raw_extras:
        if isinstance(item, dict):
            path = canonicalize_template_path(item.get("template_path", ""))
            conf = item.get("confidence", per_image_conf.get(path, default_conf))
        else:
            path = canonicalize_template_path(item)
            conf = per_image_conf.get(path, default_conf)
        if not path:
            continue
        targets.append(_normalize_vision_target({
            "template_path": path,
            "confidence": conf,
            "search_region": params.get("search_region"),
        }))
    return targets if len(targets) > 1 else None


class _CompilerState:
    def __init__(self, jump_targets: Optional[set] = None) -> None:
        self.actions: List[Action] = []
        self.timestamp: float = 0.0
        self.counter: int = 0
        self.block_ranges: Dict[str, Tuple[int, int]] = {}
        self.end_label: str = "__blk_macro_end"
        self.jump_targets: set = set(jump_targets or ())
        self.has_stop: bool = False

    def next_id(self, prefix: str) -> str:
        self.counter += 1
        return f"__blk_{prefix}_{self.counter}"

    def emit(self, action_type: str, step: float = 0.001, **data: Any) -> int:
        idx = len(self.actions)
        self.actions.append(Action(action_type, self.timestamp, **data))
        self.timestamp += max(0.0, float(step))
        return idx


def _collect_jump_targets(blocks: Sequence[BlockNode]) -> set:
    targets = set()
    for node in blocks:
        if node.enabled and node.kind == "jump_to":
            tid = str(node.params.get("target_block_id", "") or "").strip()
            if tid:
                targets.add(tid)
        if node.children:
            targets.update(_collect_jump_targets(node.children))
        if node.else_children:
            targets.update(_collect_jump_targets(node.else_children))
    return targets


def _compile_node(node: BlockNode, state: _CompilerState, inherited_template: str = "") -> None:
    if not node.enabled:
        return

    if node.id in state.jump_targets:
        state.emit("label", step=0.001, label_name=f"__blk_tgt_{node.id}")

    start_idx = len(state.actions)
    kind = node.kind
    p = node.params

    if kind == "wait":
        seconds = max(0.0, float(p.get("seconds", 0.5) or 0.0))
        state.emit("label", step=seconds, label_name=state.next_id("wait"))

    elif kind == "stop_macro":
        state.has_stop = True
        state.emit("jump", step=0.001, target_label=state.end_label)

    elif kind == "jump_to":
        tid = str(p.get("target_block_id", "") or "").strip()
        if tid:
            state.emit("jump", step=0.001, target_label=f"__blk_tgt_{tid}")

    elif kind == "click":
        hold = max(0.0, float(p.get("hold_duration", 0.03) or 0.0))
        x = int(p.get("x", 0) or 0)
        y = int(p.get("y", 0) or 0)
        button = str(p.get("button", "left") or "left").lower()
        state.emit("click", step=hold, x=x, y=y, button=button)
        state.emit("release", step=0.001, x=x, y=y, button=button)

    elif kind == "key_press":
        hold = max(0.0, float(p.get("hold_duration", 0.03) or 0.0))
        key = str(p.get("key", "") or "")
        if key:
            state.emit("press", step=hold, key=key)
            state.emit("key_release", step=0.001, key=key)

    elif kind == "set_variable":
        name = str(p.get("variable_name", "") or "").strip()
        if name:
            state.emit("set_variable", step=0.001, variable_name=name, value=int(p.get("value", 0) or 0))

    elif kind == "increment_variable":
        name = str(p.get("variable_name", "") or "").strip()
        if name:
            state.emit("increment_variable", step=0.001, variable_name=name, delta=int(p.get("delta", 1) or 0))

    elif kind == "click_vision":
        target = _vision_target_payload(p, inherited_template=inherited_template)
        state.emit(
            "vision_click",
            step=0.001,
            target=target,
            button=str(p.get("button", "left") or "left").lower(),
            click_offset_x=int(p.get("click_offset_x", 0) or 0),
            click_offset_y=int(p.get("click_offset_y", 0) or 0),
            hold_duration=max(0.0, float(p.get("hold_duration", 0.05) or 0.0)),
            timeout=max(0.0, float(p.get("timeout", 5.0) or 0.0)),
            interval=max(0.05, float(p.get("interval", 0.1) or 0.1)),
            on_timeout=str(p.get("on_timeout", "continue") or "continue"),
        )

    elif kind == "wait_vision":
        target = _vision_target_payload(p, inherited_template=inherited_template)
        state.emit(
            "vision_wait",
            step=0.001,
            target=target,
            condition=str(p.get("condition", "visible") or "visible"),
            timeout=max(0.0, float(p.get("timeout", 10.0) or 0.0)),
            interval=max(0.05, float(p.get("interval", 0.1) or 0.1)),
            on_timeout=str(p.get("on_timeout", "continue") or "continue"),
        )

    elif kind == "key_vision":
        target = _vision_target_payload(p, inherited_template=inherited_template)
        state.emit(
            "image_key",
            step=0.001,
            template_path=target["template_path"],
            confidence=target["confidence"],
            search_region=target["search_region"],
            scale_range=target["scale_range"],
            scale_steps=target["scale_steps"],
            use_edges=target["use_edges"],
            key=str(p.get("key", "") or ""),
            hold_duration=max(0.0, float(p.get("hold_duration", 0.05) or 0.0)),
            timeout=max(0.0, float(p.get("timeout", 5.0) or 0.0)),
            on_timeout=str(p.get("on_timeout", "continue") or "continue"),
        )

    elif kind == "if_vision":
        target = _vision_target_payload(p, inherited_template=inherited_template)
        child_inherit = target["template_path"] or inherited_template
        group_targets = _vision_group_targets(p, inherited_template=inherited_template)
        logic_op = str(p.get("logic_op", "any") or "any").lower()
        extra_kwargs: Dict[str, Any] = {}
        if group_targets is not None:
            extra_kwargs["image_targets"] = group_targets
            extra_kwargs["image_logic"] = "all" if logic_op == "all" else "any"
        if_idx = state.emit(
            "vision_if",
            step=0.001,
            target=target,
            condition=str(p.get("condition", "visible") or "visible"),
            timeout=max(0.0, float(p.get("timeout", 0.0) or 0.0)),
            interval=max(0.05, float(p.get("interval", 0.1) or 0.1)),
            **extra_kwargs,
        )
        then_start = len(state.actions)
        for child in node.children:
            _compile_node(child, state, inherited_template=child_inherit)
        then_end = len(state.actions) - 1

        else_start = len(state.actions)
        for child in node.else_children:
            _compile_node(child, state, inherited_template=child_inherit)
        else_end = len(state.actions) - 1

        if_action = state.actions[if_idx]
        if then_end >= then_start:
            if_action.data["then_block_start_index"] = then_start
            if_action.data["then_block_end_index"] = then_end
        if else_end >= else_start:
            if_action.data["else_block_start_index"] = else_start
            if_action.data["else_block_end_index"] = else_end

    elif kind == "while_vision":
        target = _vision_target_payload(p, inherited_template=inherited_template)
        child_inherit = target["template_path"] or inherited_template
        loop_lbl = state.next_id("while_start")
        done_lbl = state.next_id("while_end")
        state.emit("label", step=0.001, label_name=loop_lbl)
        if_idx = state.emit(
            "vision_if",
            step=0.001,
            target=target,
            condition=str(p.get("condition", "visible") or "visible"),
            timeout=max(0.0, float(p.get("timeout", 0.0) or 0.0)),
            interval=max(0.05, float(p.get("interval", 0.1) or 0.1)),
        )
        body_start = len(state.actions)
        for child in node.children:
            _compile_node(child, state, inherited_template=child_inherit)
        state.emit("jump", step=0.001, target_label=loop_lbl)
        body_end = len(state.actions) - 1
        end_idx = state.emit("label", step=0.001, label_name=done_lbl)
        if_action = state.actions[if_idx]
        if_action.data["then_block_start_index"] = body_start
        if_action.data["then_block_end_index"] = body_end
        if_action.data["else_block_start_index"] = end_idx
        if_action.data["else_block_end_index"] = end_idx

    elif kind == "repeat_until_vision":
        # "Repeat until visible" is "while hidden": the body sits in the
        # then-branch of an inverted vision_if and jumps back to its own top
        # label, the same shape while_vision uses. A vision_until backward
        # jump would stop after `repeat_limit` (1 by default) passes.
        target = _vision_target_payload(p, inherited_template=inherited_template)
        child_inherit = target["template_path"] or inherited_template
        condition = str(p.get("condition", "visible") or "visible")
        loop_lbl = state.next_id("until_start")
        done_lbl = state.next_id("until_end")
        state.emit("label", step=0.001, label_name=loop_lbl)
        if_idx = state.emit(
            "vision_if",
            step=0.001,
            target=target,
            condition="hidden" if condition == "visible" else "visible",
            timeout=max(0.0, float(p.get("timeout", 0.0) or 0.0)),
            interval=max(0.05, float(p.get("interval", 0.1) or 0.1)),
        )
        body_start = len(state.actions)
        for child in node.children:
            _compile_node(child, state, inherited_template=child_inherit)
        state.emit("jump", step=0.001, target_label=loop_lbl)
        body_end = len(state.actions) - 1
        end_idx = state.emit("label", step=0.001, label_name=done_lbl)
        if_action = state.actions[if_idx]
        if_action.data["then_block_start_index"] = body_start
        if_action.data["then_block_end_index"] = body_end
        if_action.data["else_block_start_index"] = end_idx
        if_action.data["else_block_end_index"] = end_idx

    elif kind == "repeat_times":
        count = max(0, int(p.get("count", 1) or 0))
        if count > 0:
            var_name = state.next_id("cnt")
            loop_lbl = state.next_id("for_start")
            body_lbl = state.next_id("for_body")
            end_lbl = state.next_id("for_end")
            state.emit("set_variable", step=0.001, variable_name=var_name, value=0)
            state.emit("label", step=0.001, label_name=loop_lbl)
            state.emit(
                "if_condition",
                step=0.001,
                condition_type="variable",
                variable_name=var_name,
                operator="<",
                compare_value=count,
                true_label=body_lbl,
                false_label=end_lbl,
            )
            state.emit("label", step=0.001, label_name=body_lbl)
            for child in node.children:
                _compile_node(child, state, inherited_template=inherited_template)
            state.emit("increment_variable", step=0.001, variable_name=var_name, delta=1)
            state.emit("jump", step=0.001, target_label=loop_lbl)
            state.emit("label", step=0.001, label_name=end_lbl)

    elif kind == "if_variable":
        then_lbl = state.next_id("var_then")
        else_lbl = state.next_id("var_else")
        end_lbl = state.next_id("var_end")
        state.emit(
            "if_condition",
            step=0.001,
            condition_type="variable",
            variable_name=str(p.get("variable_name", "") or "").strip(),
            operator=str(p.get("operator", "==") or "=="),
            compare_value=int(p.get("compare_value", 0) or 0),
            true_label=then_lbl,
            false_label=else_lbl,
        )
        state.emit("label", step=0.001, label_name=then_lbl)
        for child in node.children:
            _compile_node(child, state, inherited_template=inherited_template)
        state.emit("jump", step=0.001, target_label=end_lbl)
        state.emit("label", step=0.001, label_name=else_lbl)
        for child in node.else_children:
            _compile_node(child, state, inherited_template=inherited_template)
        state.emit("label", step=0.001, label_name=end_lbl)

    elif kind == "recorded_group":
        raw_actions = p.get("actions") or []
        if raw_actions:
            parsed, _errors, _total = deserialize_actions_payload({
                "format": MACRO_FORMAT,
                "version": MACRO_SCHEMA_VERSION,
                "actions": raw_actions,
            })
            if parsed:
                base_ts = parsed[0].timestamp
                group_start = state.timestamp
                for act in parsed:
                    rel_ts = max(0.0, act.timestamp - base_ts)
                    state.timestamp = max(state.timestamp, group_start + rel_ts)
                    act.timestamp = state.timestamp
                    state.actions.append(act)
                state.timestamp += 0.001

    elif kind == "action":
        raw = p.get("action")
        if isinstance(raw, dict):
            parsed, _errors, _total = deserialize_actions_payload({
                "format": MACRO_FORMAT,
                "version": MACRO_SCHEMA_VERSION,
                "actions": [raw],
            })
            if parsed:
                act = parsed[0]
                act.timestamp = state.timestamp
                state.actions.append(act)
                state.timestamp += 0.001

    end_idx = len(state.actions) - 1
    if end_idx >= start_idx:
        state.block_ranges[node.id] = (start_idx, end_idx)


def compile_blocks_to_actions(
    blocks: Sequence[BlockNode], *, return_ranges: bool = False
) -> List[Action] | Tuple[List[Action], Dict[str, Tuple[int, int]]]:
    """Compile a tree of :class:`BlockNode`s into a flat list of Player ``Action``s."""
    state = _CompilerState(jump_targets=_collect_jump_targets(blocks))
    for node in blocks:
        _compile_node(node, state)
    if state.has_stop:
        state.emit("label", step=0.0, label_name=state.end_label)
    if return_ranges:
        return state.actions, state.block_ranges
    return state.actions


def _target_params_from_action(action: Action) -> Dict[str, Any]:
    data = action.data if isinstance(action.data, dict) else {}
    target = data.get("target") if isinstance(data.get("target"), dict) else data
    return {
        "template_path": canonicalize_template_path(target.get("template_path", data.get("template_path", ""))),
        "confidence": get_image_match_confidence(target, default=get_image_match_confidence(data, default=0.88)),
        "search_region": copy.deepcopy(target.get("search_region", data.get("search_region"))),
        "scale_range": copy.deepcopy(target.get("scale_range", data.get("scale_range", [1.0, 1.0]))),
        "scale_steps": int(target.get("scale_steps", data.get("scale_steps", 1)) or 1),
        "use_edges": bool(target.get("use_edges", data.get("use_edges", False))),
        "name": str(target.get("name", data.get("target_name", "")) or ""),
    }


def blocks_from_actions(actions: Sequence[Action]) -> List[BlockNode]:
    """Convert an existing flat ``Action`` list into a clean Scratch-style block list."""
    action_list = list(actions or ())
    if not action_list:
        return []

    def convert_slice(start: int, end: int) -> List[BlockNode]:
        out: List[BlockNode] = []
        idx = start
        raw_buffer: List[Action] = []

        def flush_raw() -> None:
            if not raw_buffer:
                return
            duration = max(0.0, raw_buffer[-1].timestamp - raw_buffer[0].timestamp)
            out.append(BlockNode(
                kind="recorded_group",
                label=f"Recorded group ({len(raw_buffer)} actions, {duration:.2f}s)",
                params={
                    "collapsed": True,
                    "actions": [a.to_dict() for a in raw_buffer],
                },
            ))
            raw_buffer.clear()

        while idx <= end:
            act = action_list[idx]
            if act.type in _RECORDED_RAW_TYPES:
                raw_buffer.append(act)
                idx += 1
                continue

            flush_raw()

            if act.type in {"vision_click", "image_click"}:
                params = _target_params_from_action(act)
                raw_timeout = act.data.get("timeout")
                params.update({
                    "button": act.data.get("button", "left"),
                    "click_offset_x": int(act.data.get("click_offset_x", 0) or 0),
                    "click_offset_y": int(act.data.get("click_offset_y", 0) or 0),
                    "hold_duration": float(act.data.get("hold_duration", 0.05)) if act.data.get("hold_duration") is not None else 0.05,
                    "timeout": float(raw_timeout) if raw_timeout is not None else 5.0,
                    "on_timeout": act.data.get("on_timeout", "continue"),
                })
                out.append(BlockNode(kind="click_vision", params=params))
                idx += 1
                continue

            if act.type in {"vision_wait", "image_wait"}:
                params = _target_params_from_action(act)
                raw_timeout = act.data.get("timeout")
                params.update({
                    "condition": act.data.get("condition", "visible"),
                    "timeout": float(raw_timeout) if raw_timeout is not None else 10.0,
                    "on_timeout": act.data.get("on_timeout", "continue"),
                })
                out.append(BlockNode(kind="wait_vision", params=params))
                idx += 1
                continue

            if act.type == "image_key":
                params = _target_params_from_action(act)
                raw_timeout = act.data.get("timeout")
                params.update({
                    "key": act.data.get("key", ""),
                    "hold_duration": float(act.data.get("hold_duration", 0.05)) if act.data.get("hold_duration") is not None else 0.05,
                    "timeout": float(raw_timeout) if raw_timeout is not None else 5.0,
                    "on_timeout": act.data.get("on_timeout", "continue"),
                })
                out.append(BlockNode(kind="key_vision", params=params))
                idx += 1
                continue

            if act.type == "vision_if":
                params = _target_params_from_action(act)
                params.update({
                    "condition": act.data.get("condition", "visible"),
                    "timeout": float(act.data.get("timeout", 0.0) or 0.0),
                    "interval": float(act.data.get("interval", 0.1) or 0.1),
                })
                t_start = int(act.data.get("then_block_start_index", -1) or -1)
                t_end = int(act.data.get("then_block_end_index", -1) or -1)
                e_start = int(act.data.get("else_block_start_index", -1) or -1)
                e_end = int(act.data.get("else_block_end_index", -1) or -1)
                then_nodes = (
                    convert_slice(max(idx + 1, t_start), min(end, t_end))
                    if 0 <= t_start <= t_end and t_start > idx
                    else []
                )
                else_nodes = (
                    convert_slice(max(idx + 1, e_start), min(end, e_end))
                    if 0 <= e_start <= e_end and e_start > idx
                    else []
                )
                out.append(BlockNode(
                    kind="if_vision",
                    params=params,
                    children=then_nodes,
                    else_children=else_nodes,
                ))
                next_idx = idx + 1
                if 0 <= t_end <= end:
                    next_idx = max(next_idx, t_end + 1)
                if 0 <= e_end <= end:
                    next_idx = max(next_idx, e_end + 1)
                idx = next_idx
                continue

            if act.type == "set_variable":
                out.append(BlockNode(kind="set_variable", params={
                    "variable_name": act.data.get("variable_name", ""),
                    "value": int(act.data.get("value", 0) or 0),
                }))
                idx += 1
                continue

            if act.type == "increment_variable":
                out.append(BlockNode(kind="increment_variable", params={
                    "variable_name": act.data.get("variable_name", ""),
                    "delta": int(act.data.get("delta", 1) or 0),
                }))
                idx += 1
                continue

            if act.type == "label":
                lbl_name = str(act.data.get("label_name", "") or "")
                if lbl_name.startswith("__blk_wait_"):
                    next_ts = action_list[idx + 1].timestamp if idx + 1 <= end else act.timestamp
                    out.append(BlockNode(kind="wait", params={"seconds": round(max(0.0, next_ts - act.timestamp), 3)}))
                    idx += 1
                    continue
                if lbl_name.startswith("__blk_"):
                    idx += 1
                    continue

            out.append(BlockNode(kind="action", params={"action": act.to_dict()}))
            idx += 1

        flush_raw()
        return out

    return convert_slice(0, len(action_list) - 1)


def blocks_to_payload(blocks: Sequence[BlockNode]) -> Dict[str, Any]:
    """Serialize a block tree into a JSON-friendly dict."""
    return {
        "blocks_schema_version": BLOCKS_SCHEMA_VERSION,
        "blocks": [node.to_dict() for node in blocks],
    }


def blocks_from_payload(payload: Dict[str, Any]) -> List[BlockNode]:
    """Load blocks from a macro payload, falling back to ``actions`` for legacy macros."""
    if not isinstance(payload, dict):
        return []
    raw_blocks = payload.get("blocks")
    if isinstance(raw_blocks, list):
        return [BlockNode.from_dict(item) for item in raw_blocks]
    if isinstance(payload.get("actions"), list):
        actions, _errors, _total = deserialize_actions_payload(payload)
        return blocks_from_actions(actions)
    return []
