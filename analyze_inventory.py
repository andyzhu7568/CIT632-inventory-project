#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
从 XML 库存文件中抽取结构化数据，进行低库存预警与库存价值汇总。

流程：结构盘点（可选）→ 解析与字段标准化 → 数值清洗与校验 → 汇总与输出。
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator, Optional


# ---------------------------------------------------------------------------
# 数值清洗（数量与金额/成本共用策略，在报告中说明假设）
# ---------------------------------------------------------------------------

_CURRENCY_CHARS = "$€£¥元"


def parse_number(raw: Any) -> tuple[Optional[float], Optional[str]]:
    """
    将字符串转为 float。返回 (值, 失败原因)。
    假设：同时存在「逗号与点」时，以靠右者为小数分隔符（兼容 1.234,56 与 1,234.56）。
    仅逗号时：若整体形如 -?\\d{1,3}(,\\d{3})+ 视为千分位；否则将逗号视为小数点。
    """
    if raw is None:
        return None, "空值"
    s = str(raw).strip()
    if not s:
        return None, "空字符串"

    # 去掉货币符号与空白（保留数字、逗号、点、负号）
    t = re.sub(r"[\s" + re.escape(_CURRENCY_CHARS) + r"]", "", s)
    if not t:
        return None, "去除符号后无内容"
    if not re.search(r"\d", t):
        return None, "无数字字符"

    neg = t.startswith("-")
    if neg:
        t = t[1:]

    if "," in t and "." in t:
        if t.rfind(",") > t.rfind("."):
            t = t.replace(".", "").replace(",", ".")
        else:
            t = t.replace(",", "")
    elif "," in t:
        if re.fullmatch(r"\d{1,3}(,\d{3})+", t):
            t = t.replace(",", "")
        else:
            t = t.replace(",", ".")

    try:
        v = float(t)
    except ValueError:
        return None, f"无法解析为数字: {raw!r}"
    return (-v if neg else v), None


# ---------------------------------------------------------------------------
# 数据结构
# ---------------------------------------------------------------------------


@dataclass
class InventoryRow:
    """标准化后的一条物品记录（用于分析与输出）。"""

    source_index: int
    id_value: str
    quantity: Optional[float]
    unit_price: Optional[float]
    line_value: Optional[float]
    raw_quantity: Optional[str]
    raw_unit_price: Optional[str]
    quantity_issue: Optional[str] = None
    price_issue: Optional[str] = None
    extra: dict[str, str] = field(default_factory=dict)


@dataclass
class AnalysisSummary:
    """汇总指标与异常统计。"""

    parsed_item_count: int
    low_stock_count: int
    threshold: float
    total_inventory_value: float
    currency_hint: Optional[str]
    value_included_rows: int
    value_excluded_rows: int
    missing_quantity: int
    missing_unit_price: int
    unparseable_quantity: int
    unparseable_unit_price: int
    methodology: str
    xml_root_tag: str
    item_tag: str


# ---------------------------------------------------------------------------
# XML 结构盘点
# ---------------------------------------------------------------------------


def _local_tag(tag: str) -> str:
    if "}" in tag:
        return tag.split("}", 1)[1]
    return tag


def inspect_xml_structure(path: Path, max_depth: int = 6, sample_items: int = 3) -> str:
    """对 XML 做轻量结构盘点：根元素、常见重复子标签、示例路径。"""
    tree = ET.parse(path)
    root = tree.getroot()
    lines: list[str] = []
    lines.append(f"根元素: <{_local_tag(root.tag)}>，属性: {dict(root.attrib)}")
    tag_counts: Counter[str] = Counter()
    text_samples: dict[str, list[str]] = defaultdict(list)

    def walk(el: ET.Element, depth: int, path: list[str]) -> None:
        if depth > max_depth:
            return
        p = path + [_local_tag(el.tag)]
        for ch in el:
            lt = _local_tag(ch.tag)
            tag_counts[lt] += 1
            txt = (ch.text or "").strip()
            if txt and len(text_samples[lt]) < 2:
                text_samples[lt].append(txt[:80])
            walk(ch, depth + 1, p)

    walk(root, 0, [])
    lines.append("子标签出现次数（全树，用于猜测物品节点/字段）:")
    for tag, cnt in tag_counts.most_common(25):
        samp = text_samples.get(tag, [])
        samp_txt = f"，文本示例: {samp}" if samp else ""
        lines.append(f"  - {tag}: {cnt}{samp_txt}")
    lines.append("")
    lines.append("根元素下一层子节点:")
    for ch in list(root)[:20]:
        lines.append(f"  - <{_local_tag(ch.tag)}> 子项数={len(list(ch))}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 解析与抽取
# ---------------------------------------------------------------------------


def iter_item_elements(root: ET.Element, item_tag: str) -> Iterator[tuple[int, ET.Element]]:
    """在整棵树下查找指定标签的物品元素（本地标签名，忽略命名空间前缀）。"""
    want = item_tag
    idx = 0
    for el in root.iter():
        if _local_tag(el.tag) == want:
            idx += 1
            yield idx, el


def _child_text(el: ET.Element, field_tag: str) -> Optional[str]:
    for ch in el:
        if _local_tag(ch.tag) == field_tag:
            t = (ch.text or "").strip()
            return t if t else None
    return None


def _attr_value(el: ET.Element, attr_name: Optional[str]) -> Optional[str]:
    if not attr_name:
        return None
    v = el.attrib.get(attr_name)
    if v is None:
        return None
    v = v.strip()
    return v if v else None


def row_from_element(
    source_index: int,
    el: ET.Element,
    *,
    id_field: str,
    id_attr: Optional[str],
    qty_field: str,
    price_field: str,
    extra_fields: Optional[list[str]] = None,
) -> InventoryRow:
    id_val = _attr_value(el, id_attr)
    if id_val is None:
        id_val = _child_text(el, id_field) or ""

    raw_q = _child_text(el, qty_field)
    raw_p = _child_text(el, price_field)

    q, q_err = parse_number(raw_q) if raw_q is not None else (None, "缺失")
    p, p_err = parse_number(raw_p) if raw_p is not None else (None, "缺失")

    extra: dict[str, str] = {}
    if extra_fields:
        for ef in extra_fields:
            tv = _child_text(el, ef)
            if tv is not None:
                extra[ef] = tv

    line_val: Optional[float] = None
    if q is not None and p is not None:
        line_val = q * p

    return InventoryRow(
        source_index=source_index,
        id_value=id_val,
        quantity=q,
        unit_price=p,
        line_value=line_val,
        raw_quantity=raw_q,
        raw_unit_price=raw_p,
        quantity_issue=q_err if q is None else None,
        price_issue=p_err if p is None else None,
        extra=extra,
    )


def analyze_rows(
    rows: list[InventoryRow],
    threshold: float,
    *,
    xml_root_tag: str,
    item_tag: str,
    currency_hint: Optional[str],
) -> tuple[list[InventoryRow], AnalysisSummary]:
    """低库存筛选 + 总价值；并填充异常计数。"""
    missing_q = missing_p = bad_q = bad_p = 0
    value_sum = 0.0
    value_included = 0
    for r in rows:
        if r.raw_quantity is None:
            missing_q += 1
        elif r.quantity is None:
            bad_q += 1
        if r.raw_unit_price is None:
            missing_p += 1
        elif r.unit_price is None:
            bad_p += 1
        if r.line_value is not None:
            value_sum += r.line_value
            value_included += 1

    low: list[InventoryRow] = []
    for r in rows:
        if r.quantity is None:
            continue
        if r.quantity < threshold:
            low.append(r)
    low.sort(key=lambda x: (x.quantity is not None, x.quantity or 0.0, x.id_value))

    methodology = (
        "总库存价值 = 对每条记录求 (库存数量 × 单位成本/单价) 后求和；"
        "仅当数量与单价均可解析为数值时计入该行；"
        "无法相乘的行在「价值排除行数」中统计，并在明细中标注原因。"
        "低库存判定：数量 < 阈值；数量缺失或不可解析的记录不参与低库存判定。"
    )

    summary = AnalysisSummary(
        parsed_item_count=len(rows),
        low_stock_count=len(low),
        threshold=threshold,
        total_inventory_value=value_sum,
        currency_hint=currency_hint,
        value_included_rows=value_included,
        value_excluded_rows=len(rows) - value_included,
        missing_quantity=missing_q,
        missing_unit_price=missing_p,
        unparseable_quantity=bad_q,
        unparseable_unit_price=bad_p,
        methodology=methodology,
        xml_root_tag=xml_root_tag,
        item_tag=item_tag,
    )
    return low, summary


def rows_to_jsonable(rows: Iterable[InventoryRow]) -> list[dict[str, Any]]:
    out = []
    for r in rows:
        d = asdict(r)
        out.append(d)
    return out


def write_csv(rows: list[InventoryRow], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = [
        "source_index",
        "id_value",
        "quantity",
        "unit_price",
        "line_value",
        "raw_quantity",
        "raw_unit_price",
        "quantity_issue",
        "price_issue",
        "extra_json",
    ]
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        for r in rows:
            d = asdict(r)
            d["extra_json"] = json.dumps(d.pop("extra"), ensure_ascii=False)
            w.writerow(d)


def build_text_report(
    summary: AnalysisSummary,
    low_stock: list[InventoryRow],
    all_rows: list[InventoryRow],
) -> str:
    lines: list[str] = []
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    lines.append("=" * 72)
    lines.append("库存分析报告（由 analyze_inventory.py 生成）")
    lines.append(f"生成时间: {now}")
    lines.append("=" * 72)
    lines.append("")
    lines.append("一、统计口径")
    lines.append(f"  - {summary.methodology}")
    if summary.currency_hint:
        lines.append(f"  - XML 根或元数据提示币种/单位: {summary.currency_hint}（脚本不自动换算汇率）")
    lines.append(f"  - 解析物品节点: <{summary.item_tag}>（根元素: <{summary.xml_root_tag}>）")
    lines.append("")
    lines.append("二、关键指标")
    lines.append(f"  - 解析到的物品总数: {summary.parsed_item_count}")
    lines.append(f"  - 低库存阈值: {summary.threshold}")
    lines.append(f"  - 低库存物品数量（数量可解析且 < 阈值）: {summary.low_stock_count}")
    lines.append(f"  - 总库存价值（可计算行累加）: {summary.total_inventory_value:.2f}")
    lines.append(f"  - 计入价值的行数: {summary.value_included_rows}")
    lines.append(f"  - 未计入价值的行数: {summary.value_excluded_rows}")
    lines.append("")
    lines.append("三、数据质量 / 缺失与异常统计")
    lines.append(f"  - 数量字段缺失: {summary.missing_quantity}")
    lines.append(f"  - 单价/成本字段缺失: {summary.missing_unit_price}")
    lines.append(f"  - 数量不可解析: {summary.unparseable_quantity}")
    lines.append(f"  - 单价不可解析: {summary.unparseable_unit_price}")
    lines.append("")
    lines.append("四、低库存明细（按数量升序）")
    if not low_stock:
        lines.append("  （无）")
    else:
        for r in low_stock:
            name = r.extra.get("Name") or r.extra.get("name") or ""
            name_part = f" 名称={name}" if name else ""
            q = f"{r.quantity:.4g}" if r.quantity is not None else "None"
            u = f"{r.unit_price:.4g}" if r.unit_price is not None else "None"
            lv = f"{r.line_value:.2f}" if r.line_value is not None else "None"
            lines.append(f"  - id={r.id_value!r}{name_part} qty={q} unit={u} line={lv}")
    lines.append("")
    lines.append("五、未计入价值或存在字段问题的记录（便于复核）")
    for r in all_rows:
        if r.line_value is not None and not r.quantity_issue and not r.price_issue:
            continue
        reasons = []
        if r.quantity_issue:
            reasons.append(f"数量:{r.quantity_issue}")
        if r.price_issue:
            reasons.append(f"单价:{r.price_issue}")
        if r.line_value is None and not reasons:
            reasons.append("行价值无法计算")
        lines.append(
            f"  - #{r.source_index} id={r.id_value!r} raw_qty={r.raw_quantity!r} raw_price={r.raw_unit_price!r} "
            f"=> {'; '.join(reasons)}"
        )
    lines.append("")
    lines.append("=" * 72)
    return "\n".join(lines)


def main(argv: Optional[list[str]] = None) -> int:
    p = argparse.ArgumentParser(description="分析 XML 库存：低库存预警 + 库存价值汇总")
    p.add_argument("xml_path", type=Path, help="库存 XML 文件路径")
    p.add_argument(
        "--threshold",
        type=float,
        default=20.0,
        help="低库存阈值（默认 20）",
    )
    p.add_argument("--item-tag", type=str, default="Item", help="物品元素标签名（本地名，默认 Item）")
    p.add_argument("--id-field", type=str, default="SKU", help="物品标识子元素标签（默认 SKU）")
    p.add_argument("--id-attr", type=str, default=None, help="若标识在属性上，指定属性名（可选）")
    p.add_argument("--qty-field", type=str, default="Quantity", help="数量子元素标签")
    p.add_argument("--price-field", type=str, default="UnitCost", help="单价/成本子元素标签")
    p.add_argument(
        "--extra-fields",
        type=str,
        default="Name",
        help="额外输出到 CSV/JSON 的子字段，逗号分隔（默认 Name）",
    )
    p.add_argument("--inspect-only", action="store_true", help="仅输出 XML 结构盘点后退出")
    p.add_argument("--report", type=Path, default=None, help="文本报告输出路径")
    p.add_argument("--csv", type=Path, dest="csv_path", default=None, help="全量明细 CSV")
    p.add_argument("--json", type=Path, dest="json_path", default=None, help="全量明细 JSON")

    args = p.parse_args(argv)
    xml_path: Path = args.xml_path
    if not xml_path.is_file():
        print(f"错误: 找不到文件 {xml_path}", file=sys.stderr)
        return 2

    if args.inspect_only:
        print(inspect_xml_structure(xml_path))
        return 0

    tree = ET.parse(xml_path)
    root = tree.getroot()
    currency_hint = root.attrib.get("currency") or root.attrib.get("Currency")

    extra_list = [x.strip() for x in args.extra_fields.split(",") if x.strip()]

    rows: list[InventoryRow] = []
    for idx, el in iter_item_elements(root, args.item_tag):
        rows.append(
            row_from_element(
                idx,
                el,
                id_field=args.id_field,
                id_attr=args.id_attr,
                qty_field=args.qty_field,
                price_field=args.price_field,
                extra_fields=extra_list,
            )
        )

    if not rows:
        print(
            f"警告: 未找到任何 <{args.item_tag}> 元素。请使用 --inspect-only 查看结构并调整 --item-tag / 字段参数。",
            file=sys.stderr,
        )

    low, summary = analyze_rows(
        rows,
        args.threshold,
        xml_root_tag=_local_tag(root.tag),
        item_tag=args.item_tag,
        currency_hint=currency_hint,
    )

    report_text = build_text_report(summary, low, rows)
    print(report_text)

    if args.report:
        args.report.write_text(report_text, encoding="utf-8")
        print(f"\n已写入文本报告: {args.report.resolve()}", file=sys.stderr)

    if args.csv_path:
        write_csv(rows, args.csv_path)
        print(f"已写入 CSV: {args.csv_path.resolve()}", file=sys.stderr)

    if args.json_path:
        payload = {
            "summary": asdict(summary),
            "low_stock": rows_to_jsonable(low),
            "all_items": rows_to_jsonable(rows),
        }
        args.json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"已写入 JSON: {args.json_path.resolve()}", file=sys.stderr)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
