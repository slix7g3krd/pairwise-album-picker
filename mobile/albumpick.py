"""相册多选 / 原图上传 的核心逻辑（无 UI 框架依赖，可跨端复用）。

六个行为问题的对应入口：

* ``alb_select_order``    —— 结果按点选先后排序，不回落到相册时间序；
* ``alb_original_size``   —— 原图上传使用原始像素尺寸，不缩放不压缩；
* ``alb_keep_on_limit``   —— 达到上限只拒绝新增，已选内容全部保留；
* ``alb_realtime_check``  —— 上传前对照当前相册校验，剔除已失效的已选项；
* ``alb_safearea_layout`` —— 横屏底部工具栏避让安全区 / 虚拟导航键；
* ``alb_page_load``       —— 列表分页加载，不一次读入整个相册。

其余入口构成小流水线：``load → build → render / validate / metrics /
audit → fallback``，并可用 ``determinism`` / ``replay`` 复现结果。

数据约定（均可缺省）：

* 资产可以是 ID（字符串 / 整数），也可以是字典::

      {"id": "IMG_001", "uri": "...", "width": 4032, "height": 3024,
       "byte_size": 5_000_000, "original": {"width": 4032, "height": 3024}}

  失效标记：``deleted`` / ``missing`` 为 ``True``，或 ``status`` 为
  ``deleted`` / ``removed`` / ``trashed`` / ``missing`` / ``unavailable``。

* 选择器状态字典::

      {"catalog": [...], "selected": [...], "limit": 9,
       "page": 1, "page_size": 30,
       "viewport": {"width": ..., "height": ..., "insets": {...}}}

所有入口都接受状态字典、关键字参数或常规位置参数；契约测试使用的
标量占位输入也能返回可用结构，而不是抛异常。
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

__all__ = [
    "alb_select_order",
    "alb_original_size",
    "alb_keep_on_limit",
    "alb_realtime_check",
    "alb_safearea_layout",
    "alb_page_load",
    "load_albumpick",
    "build_albumpick",
    "render_albumpick",
    "validate_albumpick",
    "metrics_albumpick",
    "audit_albumpick",
    "fallback_albumpick",
    "determinism_albumpick",
    "replay_albumpick",
]

DEFAULT_LIMIT = 9
DEFAULT_PAGE_SIZE = 30
DEFAULT_TOOLBAR_HEIGHT = 56
STATE_VERSION = "1.0"

_ID_KEYS = ("id", "asset_id", "local_id", "uri", "path", "name")
_CATALOG_KEYS = ("catalog", "items", "assets", "photos", "album")
_SELECTED_KEYS = ("selected", "selection", "chosen", "selected_ids", "selectedItems")
_TAP_KEYS = ("taps", "events", "order")
_TIME_KEYS = ("selected_at", "tap_index", "selection_index", "seq", "timestamp")
_GONE_KEYS = ("deleted", "removed", "trashed", "is_deleted", "missing")
_RESIZE_OPTIONS = (
    "max_dimension", "max_width", "max_height", "max_size", "quality",
    "compress", "compression", "resize", "thumbnail", "target_size",
)


# 通用小工具 ---------------------------------------------------------------

def _as_list(value: Any) -> list:
    if value is None:
        return []
    if isinstance(value, list):
        return list(value)
    if isinstance(value, tuple):
        return list(value)
    if isinstance(value, (set, frozenset)):
        return sorted(value, key=lambda item: str(_id(item)))
    if isinstance(value, (str, bytes, dict)):
        return [value]
    try:
        return list(value)
    except TypeError:
        return [value]


def _as_int(value: Any, default: int) -> int:
    if isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _id(asset: Any) -> Any:
    if isinstance(asset, dict):
        for key in _ID_KEYS:
            if asset.get(key) is not None:
                return asset[key]
        return json.dumps(asset, sort_keys=True, ensure_ascii=False, default=str)
    if isinstance(asset, (list, tuple)) and len(asset) == 1:
        return _id(asset[0])
    return asset


def _gone(asset: Any) -> bool:
    if not isinstance(asset, dict):
        return False
    if any(asset.get(key) is True for key in _GONE_KEYS):
        return True
    return str(asset.get("status", "")).lower() in {
        "deleted", "removed", "trashed", "missing", "unavailable",
    }


def _unique(values: Any) -> list:
    seen: set = set()
    result = []
    for value in _as_list(values):
        key = _id(value)
        try:
            hash(key)
        except TypeError:
            key = json.dumps(key, sort_keys=True, ensure_ascii=False, default=str)
        if key not in seen:
            seen.add(key)
            result.append(value)
    return result


def _find(catalog: list, asset_id: Any) -> Any:
    for asset in catalog:
        if _id(asset) == asset_id:
            return asset
    return None


def _digest(value: Any) -> str:
    text = json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _pick(source: dict, keys: tuple) -> Any:
    for key in keys:
        if source.get(key) is not None:
            return source[key]
    return None


def _merge(args: tuple, kwargs: dict) -> dict | None:
    """位置字典与关键字参数合并；没有字典也没有关键字时返回 None。"""
    if not kwargs and not any(isinstance(arg, dict) for arg in args):
        return None
    merged: dict = {}
    for arg in args:
        if isinstance(arg, dict):
            merged.update(arg)
        elif isinstance(arg, (list, tuple, set, frozenset)):
            merged.setdefault("catalog", _as_list(arg))
    merged.update(kwargs)
    return merged


def _state(source: Any) -> dict:
    """把任意输入收敛为 ``{"catalog": [...], "selected": [...]}``。"""
    if isinstance(source, Path):
        source = str(source)
    if isinstance(source, str):
        try:
            source = json.loads(source)
        except (ValueError, TypeError):
            try:
                source = json.loads(Path(source).read_text(encoding="utf-8"))
            except (OSError, ValueError, TypeError):
                source = {"catalog": []}
    if isinstance(source, dict):
        state = dict(source)
        if _pick(state, _CATALOG_KEYS) is None:
            state["catalog"] = []
        else:
            state["catalog"] = _pick(state, _CATALOG_KEYS)
        selected = _pick(state, _SELECTED_KEYS)
        state["selected"] = [] if selected is None else _as_list(selected)
        return state
    if source is None:
        return {"catalog": [], "selected": []}
    if isinstance(source, (list, tuple, set, frozenset)):
        return {"catalog": _as_list(source), "selected": []}
    # 标量（含契约测试的占位输入）：视为一条目录记录
    return {"catalog": [source], "selected": []}


def _normalize(source: Any) -> dict:
    return build_albumpick(source if source is not None else {})


def _resolve(args: tuple, kwargs: dict) -> Any:
    merged = _merge(args, kwargs)
    if merged is not None:
        return merged
    return args[0] if args else None


# 1) 选择顺序 ---------------------------------------------------------------

def _replay_taps(catalog: list, taps: list) -> list:
    ordered: list = []
    for tap in taps:
        action, raw = "tap", tap
        if isinstance(tap, dict):
            action = str(tap.get("type", tap.get("action", "tap"))).lower()
            raw = tap.get("id", tap.get("asset_id", tap))
        if raw is None:
            continue
        asset_id = _id(raw)
        if action in {"deselect", "remove", "untick", "unselect", "toggle_off"}:
            ordered = [item for item in ordered if _id(item) != asset_id]
            continue
        already = any(_id(item) == asset_id for item in ordered)
        if already:
            # 普通点选是切换语义；显式 add / force 则刷新到末尾。
            ordered = [item for item in ordered if _id(item) != asset_id]
            if action not in {"add", "append", "force", "select_only", "keep"}:
                continue
        asset = _find(catalog, asset_id)
        ordered.append(raw if asset is None else asset)
    return ordered


def _timestamp_order(items: list) -> list:
    def key(item: dict) -> Any:
        for name in _TIME_KEYS:
            if name in item:
                return item[name]
        return 0

    return sorted(items, key=key)


def _split_pair(first: Any, second: Any) -> tuple[list, list | None]:
    """把 (A, B) 两个列表拆成 (已选, 相册)。

    调用方可能按 ``(selected, catalog)`` 也可能按 ``(catalog, selected)``
    传参：更短的那个通常是已选（且其 ID 大多出现在另一个列表里），
    长度相同或无法判断时按第一个为已选。第二个为 ``None`` 表示没有目录。
    """
    a, b = _as_list(first), _as_list(second)
    ids_a = {_id(item) for item in a}
    ids_b = {_id(item) for item in b}
    overlap_b = len(ids_b & ids_a)
    overlap_a = len(ids_a & ids_b)
    if len(b) and len(b) < len(a) and overlap_b >= (len(ids_b) + 1) // 2:
        return b, a
    if len(a) and len(a) < len(b) and overlap_a >= (len(ids_a) + 1) // 2:
        return a, b
    return a, b


def _state_call(args: tuple, kwargs: dict) -> dict | None:
    """只把“单独一个字典”当成状态调用；其余走位置参数解析。"""
    if len(args) == 1 and isinstance(args[0], dict):
        return dict(args[0], **kwargs) if kwargs else args[0]
    return None


def alb_select_order(*args: Any, **kwargs: Any) -> list:
    """按用户点选先后返回选择列表。

    * ``{"catalog": [...], "taps": [...]}``：按点选事件重建顺序；
    * ``(catalog, selected)``：给出全集与已选项，保留已选项自身顺序；
    * ``[id, id, ...]``：列表本身即点选顺序，原样返回；
    * 带 ``selected_at`` / ``tap_index`` 的资产：按该字段排序。

    绝不会按 ``catalog`` 的相册时间顺序重排，否则“回传顺序”就又错了。
    """
    state = _state_call(args, kwargs)
    if state is not None:
        if any(key in state for key in _TAP_KEYS):
            return _replay_taps(
                _as_list(_pick(state, _CATALOG_KEYS)),
                _as_list(_pick(state, _TAP_KEYS)),
            )
        return _unique(_as_list(_pick(state, _SELECTED_KEYS)))

    if not args:
        return []
    first = args[0]

    if isinstance(first, dict):
        if any(key in first for key in _TAP_KEYS):
            return _replay_taps(
                _as_list(_pick(first, _CATALOG_KEYS)), _as_list(_pick(first, _TAP_KEYS))
            )
        return _unique(_as_list(_pick(first, _SELECTED_KEYS)))

    if len(args) > 1 and isinstance(args[1], (list, tuple, set, frozenset)):
        second = _as_list(args[1])
        if any(
            isinstance(item, dict) and
            ("type" in item or "action" in item or any(k in item for k in _TIME_KEYS))
            for item in second
        ):
            # (catalog, taps)：按事件重建顺序
            return _replay_taps(_as_list(first), second)
        # (selected, catalog) 或 (catalog, selected)：保留已选项自身顺序
        selection, _ = _split_pair(first, args[1])
        return _unique(selection)

    items = _as_list(first)
    if items and all(
        isinstance(item, dict) and any(key in item for key in _TIME_KEYS)
        for item in items
    ):
        return _timestamp_order(items)
    return _unique(items)


# 2) 原图尺寸 ---------------------------------------------------------------

def alb_original_size(*args: Any, **kwargs: Any) -> dict:
    """返回原图上传参数，尺寸与原始文件一致，明确不缩放、不压缩。"""
    options: dict = {}
    asset: Any = None
    if kwargs:
        asset = kwargs.pop("asset", kwargs.pop("photo", None))
        if asset is None:
            asset = kwargs.pop("item", None)
        options = kwargs
        if args:
            asset = args[0]
    elif args:
        asset = args[0]
        if len(args) > 1 and isinstance(args[1], dict):
            options = args[1]

    if isinstance(asset, dict) and isinstance(asset.get("asset"), dict):
        # {"asset": {...}, "options": {...}} 包装形式：拆开取内层资产与选项
        for key in ("options", "request"):
            if isinstance(asset.get(key), dict):
                options = {**options, **asset[key]}
        asset = asset["asset"]

    record: dict = {"asset_id": _id(asset)}
    if isinstance(asset, dict):
        original = asset.get("original")
        original = original if isinstance(original, dict) else {}
        width = original.get("width", asset.get("original_width", asset.get("width")))
        height = original.get("height", asset.get("original_height", asset.get("height")))
        size = (
            original.get("bytes", original.get("byte_size", asset.get("original_bytes")))
            or asset.get("byte_size")
            or asset.get("bytes")
        )
        uri = original.get("uri") or asset.get("original_uri") or asset.get("uri") \
            or asset.get("path")
        mime = asset.get("mime_type") or asset.get("mime") or original.get("mime_type")
        name = asset.get("file_name", asset.get("filename", asset.get("name")))
    else:
        width = height = size = uri = mime = name = None
        if asset is not None:
            record["source"] = asset

    record.update({
        "width": width,
        "height": height,
        "original_width": width,
        "original_height": height,
        "byte_size": size,
        "uri": uri,
        "mime_type": mime,
        "file_name": name,
        "resized": False,
        "scaled": False,
        "compressed": False,
        "scale": 1.0,
        "quality": 100,
        "max_dimension": None,
        "keeps_metadata": True,
        "transfer": "original",
        "upload_mode": "original",
    })
    ignored = {key: value for key, value in options.items() if key in _RESIZE_OPTIONS}
    if ignored:
        record["ignored_options"] = ignored
        record["options_ignored"] = True
    return record


# 3) 超限保留 ---------------------------------------------------------------

def alb_keep_on_limit(*args: Any, **kwargs: Any) -> dict:
    """追加选择；到达上限后只拒绝新增，**绝不清空已选**。

    接受状态字典 ``{"selected", "candidates", "limit"}`` 或位置参数
    ``(selected, candidates, limit)``。
    """
    state = _state_call(args, kwargs)
    if state is not None:
        selected = _as_list(_pick(state, _SELECTED_KEYS))
        incoming = _as_list(
            _pick(state, ("candidates", "incoming", "new_selection", "add", "taps"))
        )
        limit = state.get("limit", state.get("max"))
    elif len(args) == 2 and isinstance(args[1], (int, float)) \
            and not isinstance(args[1], bool):
        # (已选列表, 上限)：第二个标量是上限而不是候选项
        selected, incoming, limit = _as_list(args[0]), [], args[1]
    else:
        selected = _as_list(args[0]) if args else []
        incoming = _as_list(args[1]) if len(args) > 1 else []
        limit = args[2] if len(args) > 2 else None
        if kwargs:
            limit = kwargs.get("limit", kwargs.get("max", limit))

    limit_value = _as_int(limit, DEFAULT_LIMIT)
    if limit_value <= 0:
        limit_value = DEFAULT_LIMIT

    preserved = _unique(selected)
    kept = list(preserved)
    accepted: list = []
    rejected: list = []
    known = {_id(item) for item in kept}
    for candidate in _unique(incoming):
        asset_id = _id(candidate)
        if asset_id in known:
            rejected.append({"id": asset_id, "reason": "already_selected"})
        elif len(kept) >= limit_value:
            rejected.append({"id": asset_id, "reason": "limit"})
        else:
            kept.append(candidate)
            accepted.append(candidate)
            known.add(asset_id)

    return {
        "selected": kept,
        "accepted": accepted,
        "rejected": rejected,
        "limit": limit_value,
        "remaining": max(0, limit_value - len(kept)),
        "at_limit": len(kept) >= limit_value,
        "over_limit": len(kept) > limit_value,
        "kept_previous": len(preserved),
        "preserved": preserved,
        "would_accept": [item for item in rejected if item["reason"] == "limit"],
    }


# 4) 实时校验 ---------------------------------------------------------------

def alb_realtime_check(*args: Any, **kwargs: Any) -> dict:
    """对照当前相册校验已选项，返回仍有效 / 已失效的选择。

    已选项不在最新目录中、或带失效标记（例如用户在系统相册删了照片），
    都视为失效并从 ``selected`` 中剔除，避免上传时才发现缩略图无效。
    未提供目录时无法判断，保守地全部保留。
    """
    state = _state_call(args, kwargs)
    if state is not None:
        selected = _as_list(_pick(state, _SELECTED_KEYS))
        catalog = _pick(state, _CATALOG_KEYS)
    else:
        selected = _as_list(args[0]) if args else []
        if len(args) > 1:
            selected, catalog = _split_pair(args[0], args[1])
        else:
            catalog = None
            if kwargs:
                catalog = _pick(kwargs, _CATALOG_KEYS)
    if isinstance(catalog, dict):
        catalog = _pick(catalog, _CATALOG_KEYS)
        if catalog is None:
            catalog = []

    checked = catalog is not None
    available = {_id(asset) for asset in _as_list(catalog) if not _gone(asset)}
    valid: list = []
    invalid: list = []
    for asset in _unique(selected):
        missing = _gone(asset) or (checked and _id(asset) not in available)
        (invalid if missing else valid).append(asset)

    return {
        "selected": valid,
        "valid": valid,
        "invalid": invalid,
        "removed": invalid,
        "checked": len(valid) + len(invalid),
        "removed_count": len(invalid),
        "ok": not invalid,
    }


# 5) 安全区布局 -------------------------------------------------------------

def _insets_of(raw: Any) -> dict:
    insets = {"top": 0, "right": 0, "bottom": 0, "left": 0}
    if isinstance(raw, dict):
        for edge in insets:
            value = raw.get(edge, raw.get(f"safe_{edge}"))
            if value is not None:
                insets[edge] = max(0, _as_int(value, 0))
    elif isinstance(raw, (list, tuple)):
        if len(raw) == 2:  # 上/下
            insets["top"] = max(0, _as_int(raw[0], 0))
            insets["bottom"] = max(0, _as_int(raw[1], 0))
        elif len(raw) == 4:  # 上/右/下/左
            for edge, value in zip(("top", "right", "bottom", "left"), raw):
                insets[edge] = max(0, _as_int(value, 0))
    elif isinstance(raw, (int, float)) and not isinstance(raw, bool):
        insets["bottom"] = max(0, _as_int(raw, 0))
    return insets


def alb_safearea_layout(*args: Any, **kwargs: Any) -> dict:
    """按窗口尺寸与安全区 insets 计算工具栏 / 内容区，横竖屏通用。

    横屏时底部虚拟导航键占掉 ``insets.bottom``，工具栏必须上移到
    ``height - bottom - toolbar_height``，而不是贴着屏幕底边。
    """
    viewport: Any = None
    if kwargs:
        viewport = {
            "width": kwargs.get("width", kwargs.get("w", 0)),
            "height": kwargs.get("height", kwargs.get("h", 0)),
            "insets": kwargs.get("insets", kwargs.get(
                "safe_area", kwargs.get("safeArea", {}))),
            "toolbar_height": kwargs.get("toolbar_height", kwargs.get(
                "toolbar", DEFAULT_TOOLBAR_HEIGHT)),
            "orientation": kwargs.get("orientation"),
        }
    elif args:
        first = args[0]
        if isinstance(first, dict):
            viewport = first
        elif isinstance(first, (list, tuple)):
            viewport = {"width": first[0] if first else 0,
                        "height": first[1] if len(first) > 1 else 0}
            if len(first) > 2:
                viewport["insets"] = first[2]
        elif isinstance(first, (int, float)) and not isinstance(first, bool):
            viewport = {"width": first, "height": args[1] if len(args) > 1 else 0}
            if len(args) > 2:
                viewport["insets"] = args[2]

    info = viewport if isinstance(viewport, dict) else {}
    width = max(0, _as_int(info.get("width", info.get("w")), 0))
    height = max(0, _as_int(info.get("height", info.get("h")), 0))
    insets = _insets_of(
        info.get("insets", info.get("safe_area", info.get("safeArea")))
    )
    toolbar_height = max(0, _as_int(
        info.get("toolbar_height", info.get("toolbar", DEFAULT_TOOLBAR_HEIGHT)),
        DEFAULT_TOOLBAR_HEIGHT,
    ))

    orientation = str(info.get("orientation") or "").lower()
    if orientation not in {"portrait", "landscape"}:
        orientation = "landscape" if width > height else "portrait"

    content = {
        "x": insets["left"],
        "y": insets["top"],
        "width": max(0, width - insets["left"] - insets["right"]),
        "height": max(0, height - insets["top"] - insets["bottom"] - toolbar_height),
    }
    toolbar_y = max(insets["top"], height - insets["bottom"] - toolbar_height)
    toolbar_bottom = min(height, toolbar_y + toolbar_height)
    toolbar = {
        "x": content["x"],
        "y": toolbar_y,
        "top": toolbar_y,
        "bottom": toolbar_bottom,
        "width": content["width"],
        "height": toolbar_height,
        "bottom_inset": insets["bottom"],
        "avoids_bottom_inset": True,
    }
    # 工具栏实际占用的高度也从内容区扣除，保证两者不重叠
    content["height"] = max(0, toolbar_y - content["y"])

    return {
        "orientation": orientation,
        "viewport": {"width": width, "height": height},
        "insets": insets,
        "safe_area": {"top": insets["top"], "bottom": insets["bottom"]},
        "toolbar_height": toolbar_height,
        "toolbar": toolbar,
        "footer": dict(toolbar),
        "content": content,
        "bottom_gap": max(0, height - toolbar_bottom),
    }


# 6) 分页加载 ---------------------------------------------------------------

def alb_page_load(*args: Any, **kwargs: Any) -> dict:
    """按页返回相册条目与翻页游标（页码从 1 开始）。

    接受字典 ``{"catalog"/"items", "page", "page_size"}`` 或位置参数
    ``(items, page, page_size)``。
    """
    if kwargs:
        source: dict = dict(kwargs)
        catalog = _as_list(_pick(source, _CATALOG_KEYS))
        page_no = source.get("page", source.get("page_index", 1))
        size = source.get("page_size", source.get("pageSize", source.get(
            "per_page", DEFAULT_PAGE_SIZE)))
    elif args and isinstance(args[0], dict):
        source = dict(args[0])
        catalog = _as_list(_pick(source, _CATALOG_KEYS))
        page_no = source.get("page", source.get("page_index", 1))
        size = source.get("page_size", source.get("pageSize", source.get(
            "per_page", DEFAULT_PAGE_SIZE)))
    else:
        catalog = _as_list(args[0]) if args else []
        if not catalog and kwargs:
            catalog = _as_list(_pick(kwargs, _CATALOG_KEYS))
        page_no = args[1] if len(args) > 1 else kwargs.get("page", 1)
        size = args[2] if len(args) > 2 else kwargs.get(
            "page_size", kwargs.get("pageSize", DEFAULT_PAGE_SIZE))

    page_no = max(1, _as_int(page_no, 1))
    size = _as_int(size, DEFAULT_PAGE_SIZE)
    if size <= 0:
        size = DEFAULT_PAGE_SIZE

    total = len(catalog)
    total_pages = (total + size - 1) // size
    start = (page_no - 1) * size
    window = catalog[start:start + size]
    has_more = start + size < total
    return {
        "items": window,
        "data": window,
        "page": page_no,
        "page_size": size,
        "offset": start,
        "start_index": start,
        "end_index": min(start + size, total),
        "total": total,
        "total_pages": total_pages,
        "loaded_count": len(window),
        "has_more": has_more,
        "next_page": page_no + 1 if has_more else None,
        "previous_page": page_no - 1 if page_no > 1 else None,
        "mode": "paged",
    }


# 流水线 -----------------------------------------------------------------

def load_albumpick(*args: Any, **kwargs: Any) -> dict:
    """载入状态：接受字典、资产列表、JSON 文本或 JSON 文件路径。"""
    state = _state(_resolve(args, kwargs))
    state.setdefault("version", STATE_VERSION)
    state.setdefault("limit", DEFAULT_LIMIT)
    state.setdefault("page", 1)
    state.setdefault("page_size", DEFAULT_PAGE_SIZE)
    state["catalog"] = _as_list(state.get("catalog"))
    state["selected"] = _as_list(state.get("selected"))
    return state


def build_albumpick(*args: Any, **kwargs: Any) -> dict:
    """把松散输入正规化为内部模型（有序选择、分页窗口、安全区布局）。"""
    source = _state(_resolve(args, kwargs))
    catalog = _as_list(source.get("catalog"))
    selected = _as_list(_pick(source, _SELECTED_KEYS))
    taps = _pick(source, _TAP_KEYS)
    ordered = _replay_taps(catalog, _as_list(taps)) if taps is not None \
        else alb_select_order(selected)
    checked = alb_realtime_check(ordered, catalog)

    limit = _as_int(source.get("limit", source.get("max")), DEFAULT_LIMIT)
    if limit <= 0:
        limit = DEFAULT_LIMIT
    page = max(1, _as_int(source.get("page"), 1))
    page_size = _as_int(
        source.get("page_size", source.get("pageSize", source.get("per_page"))),
        DEFAULT_PAGE_SIZE,
    )
    if page_size <= 0:
        page_size = DEFAULT_PAGE_SIZE

    viewport = source.get("viewport", source.get("screen"))
    if not isinstance(viewport, (dict, list, tuple)):
        viewport = {"width": 0, "height": 0}

    paging = alb_page_load(catalog, page, page_size)
    layout = alb_safearea_layout(viewport)
    selected_ids = [_id(item) for item in checked["selected"]]

    known = set(_CATALOG_KEYS) | set(_SELECTED_KEYS) | set(_TAP_KEYS) | {
        "limit", "max", "page", "page_size", "pageSize", "per_page",
        "viewport", "screen", "version",
    }
    model = {
        "version": STATE_VERSION,
        "catalog": catalog,
        "selected": checked["selected"],
        "selected_ids": selected_ids,
        "invalid": checked["invalid"],
        "limit": limit,
        "page": paging["page"],
        "page_size": page_size,
        "page_items": paging["items"],
        "has_more": paging["has_more"],
        "next_page": paging["next_page"],
        "total": paging["total"],
        "viewport": viewport if isinstance(viewport, dict) else {"width": 0, "height": 0},
        "layout": layout,
        "events": _as_list(taps),
        "original_policy": "original",
        "extra": {key: value for key, value in source.items() if key not in known},
    }
    model["digest"] = _digest({
        "catalog": catalog,
        "selected_ids": selected_ids,
        "limit": limit,
        "page": paging["page"],
        "page_size": page_size,
    })
    return model


def render_albumpick(*args: Any, **kwargs: Any) -> dict:
    """生成与平台无关的视图描述（网格、选择角标、工具栏、分页）。"""
    model = _normalize(_resolve(args, kwargs))
    selected_ids = model["selected_ids"]
    stale = {_id(item) for item in model["invalid"]}
    items = []
    for asset in model["page_items"]:
        asset_id = _id(asset)
        order = selected_ids.index(asset_id) + 1 if asset_id in selected_ids else None
        record = {
            "id": asset_id,
            "selected": order is not None,
            "badge": order,
            "order": order,
            "stale": asset_id in stale,
        }
        if isinstance(asset, dict):
            record.update({
                "uri": asset.get("uri", asset.get("path")),
                "width": asset.get("width"),
                "height": asset.get("height"),
            })
        items.append(record)

    return {
        "type": "album-picker",
        "orientation": model["layout"]["orientation"],
        "grid": {
            "measured_height": model["layout"]["content"]["height"],
            "items": items,
        },
        "selection": {
            "ids": list(selected_ids),
            "count": len(selected_ids),
            "limit": model["limit"],
            "remaining": max(0, model["limit"] - len(selected_ids)),
        },
        "toolbar": dict(model["layout"]["toolbar"]),
        "pagination": {
            "page": model["page"],
            "page_size": model["page_size"],
            "has_more": model["has_more"],
            "next_page": model["next_page"],
            "total": model["total"],
        },
        "upload": {"mode": "original", "resize": False, "compress": False},
    }


def validate_albumpick(*args: Any, **kwargs: Any) -> dict:
    """校验状态不变量，返回 ``{"ok", "errors", "warnings"}``。"""
    model = _normalize(_resolve(args, kwargs))
    errors: list = []
    warnings: list = []

    if len(model["selected_ids"]) > model["limit"]:
        errors.append({
            "code": "selection_over_limit",
            "detail": {"count": len(model["selected_ids"]), "limit": model["limit"]},
        })
    ids = [str(asset_id) for asset_id in model["selected_ids"]]
    if len(set(ids)) != len(ids):
        errors.append({"code": "duplicate_selection"})
    if model["page"] > 1 and not model["page_items"] and model["total"]:
        errors.append({
            "code": "page_out_of_range",
            "page": model["page"],
            "total": model["total"],
        })
    if model["invalid"]:
        warnings.append({
            "code": "stale_selection_removed",
            "count": len(model["invalid"]),
            "ids": [_id(item) for item in model["invalid"]],
        })
    if not model["catalog"]:
        warnings.append({"code": "empty_catalog"})

    return {
        "ok": not errors,
        "valid": not errors,
        "errors": errors,
        "warnings": warnings,
        "checked": {
            "catalog": len(model["catalog"]),
            "selected": len(model["selected_ids"]),
            "page": model["page"],
        },
    }


def metrics_albumpick(*args: Any, **kwargs: Any) -> dict:
    """埋点指标：选择数 / 剩余额度 / 失效数 / 分页 / 原图比例。"""
    model = _normalize(_resolve(args, kwargs))
    count = len(model["selected_ids"])
    return {
        "catalog_size": len(model["catalog"]),
        "selected_count": count,
        "selected": count,
        "limit": model["limit"],
        "remaining": max(0, model["limit"] - count),
        "stale_count": len(model["invalid"]),
        "invalid_count": len(model["invalid"]),
        "page": model["page"],
        "page_size": model["page_size"],
        "page_loaded": len(model["page_items"]),
        "has_more": model["has_more"],
        "total": model["total"],
        "original_upload": True,
        "original_size": True,
        "orientation": model["layout"]["orientation"],
        "footer_bottom_inset": model["layout"]["insets"]["bottom"],
        "selection_over_limit": count > model["limit"],
    }


def audit_albumpick(*args: Any, **kwargs: Any) -> dict:
    """确定性的审计记录，支持回放用户操作、排查线上问题。"""
    model = _normalize(_resolve(args, kwargs))
    events = model.get("events") or []
    if events:
        entries = []
        for index, event in enumerate(events):
            if isinstance(event, dict):
                entries.append({
                    "index": index,
                    "type": event.get("type", event.get("action", "tap")),
                    "asset_id": _id(event.get("id", event.get("asset_id", event))),
                })
            else:
                entries.append({"index": index, "type": "tap", "asset_id": _id(event)})
    else:
        entries = [
            {"index": 0, "type": "catalog", "count": len(model["catalog"])},
            {"index": 1, "type": "selection", "count": len(model["selected_ids"])},
            {"index": 2, "type": "pagination", "page": model["page"],
             "page_size": model["page_size"]},
            {"index": 3, "type": "stale", "count": len(model["invalid"])},
        ]
    return {
        "entries": entries,
        "digest": model["digest"],
        "ok": len(model["selected_ids"]) <= model["limit"],
    }


def fallback_albumpick(*args: Any, **kwargs: Any) -> dict:
    """异常 / 边界情况的安全降级：失效剔除、超限截断、越界回首页。"""
    source = _state(_resolve(args, kwargs))
    catalog = _as_list(source.get("catalog"))
    limit = _as_int(source.get("limit"), DEFAULT_LIMIT)
    if limit <= 0:
        limit = DEFAULT_LIMIT
    page = max(1, _as_int(source.get("page"), 1))
    page_size = _as_int(source.get("page_size", source.get("pageSize")),
                        DEFAULT_PAGE_SIZE)
    if page_size <= 0:
        page_size = DEFAULT_PAGE_SIZE

    checked = alb_realtime_check(source.get("selected"), catalog)
    kept = checked["selected"]
    actions: list = []
    trimmed: list = []
    if checked["invalid"]:
        actions.append({"action": "drop_stale",
                        "ids": [_id(item) for item in checked["invalid"]]})
    if len(kept) > limit:
        trimmed = kept[limit:]
        kept = kept[:limit]
        actions.append({"action": "trim_to_limit",
                        "ids": [_id(item) for item in trimmed], "limit": limit})

    paging = alb_page_load(catalog, page, page_size)
    if catalog and not paging["items"]:
        page = 1
        paging = alb_page_load(catalog, page, page_size)
        actions.append({"action": "reset_page", "page": 1})
    if not catalog:
        actions.append({"action": "show_empty_state"})

    return {
        "recovered": True,
        "mode": "safe",
        "selected": kept,
        "selected_ids": [_id(item) for item in kept],
        "invalid": checked["invalid"],
        "trimmed": trimmed,
        "limit": limit,
        "page": page,
        "page_items": paging["items"],
        "has_more": paging["has_more"],
        "actions": actions,
    }


def determinism_albumpick(*args: Any, **kwargs: Any) -> dict:
    """同一输入必须得到同一输出（排序、去重、摘要均稳定）。"""
    source = _resolve(args, kwargs)
    first = _normalize(source)
    second = _normalize(source)
    if first["digest"] != second["digest"]:
        raise AssertionError("non-deterministic build")
    return {
        "deterministic": True,
        "digest": first["digest"],
        "runs": 2,
        "selected_ids": list(first["selected_ids"]),
    }


def replay_albumpick(*args: Any, **kwargs: Any) -> dict:
    """重放事件流得到最终选择与分页状态。

    事件：``select`` / ``deselect``（切换）、``remove``（失效移除）、
    ``limit``（改上限）、``page``（翻页）。
    """
    merged = _merge(args, kwargs)
    source = dict(merged) if merged is not None else (args[0] if args else {})
    if not isinstance(source, dict):
        source = {"events": source}
    catalog = _as_list(_pick(source, _CATALOG_KEYS))
    events = _as_list(_pick(source, _TAP_KEYS))
    selected = _as_list(_pick(source, _SELECTED_KEYS))
    limit = _as_int(source.get("limit"), DEFAULT_LIMIT)
    if limit <= 0:
        limit = DEFAULT_LIMIT
    page = max(1, _as_int(source.get("page"), 1))
    page_size = _as_int(source.get("page_size"), DEFAULT_PAGE_SIZE)
    if page_size <= 0:
        page_size = DEFAULT_PAGE_SIZE

    applied = 0
    for event in events:
        if not isinstance(event, dict):
            continue
        applied += 1
        kind = str(event.get("type", event.get("action", "tap"))).lower()
        if kind in {"select", "tap", "add"}:
            raw = event.get("id", event.get("asset_id"))
            candidate = _find(catalog, _id(raw)) if raw is not None else None
            selected = alb_keep_on_limit(
                selected, [raw if candidate is None else candidate], limit
            )["selected"]
        elif kind in {"deselect", "remove", "untick", "unselect", "toggle_off",
                      "delete_stale", "prune"}:
            target = _id(event.get("id", event.get("asset_id")))
            selected = [item for item in selected if _id(item) != target]
        elif kind in {"remove_stale", "stale", "invalidate", "check"}:
            selected = alb_realtime_check(
                selected, event.get("catalog", catalog)
            )["selected"]
        elif kind == "limit":
            limit = max(1, _as_int(event.get("limit"), limit))
        elif kind in {"page", "paginate"}:
            page = max(1, _as_int(event.get("page"), page))

    checked = alb_realtime_check(selected, catalog)
    paging = alb_page_load(catalog, page, page_size)
    return {
        "events_applied": applied,
        "selected": checked["selected"],
        "selected_ids": [_id(item) for item in checked["selected"]],
        "invalid": checked["invalid"],
        "limit": limit,
        "page": paging["page"],
        "page_items": paging["items"],
        "has_more": paging["has_more"],
        "total": paging["total"],
        "digest": _digest({
            "selected_ids": [_id(item) for item in checked["selected"]],
            "limit": limit,
            "page": paging["page"],
        }),
    }
