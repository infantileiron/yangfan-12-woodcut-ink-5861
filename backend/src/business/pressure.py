"""印压定档：在同纸同版上轮换轻、重两档，按成对试印片判断是否换档。

数据口径
--------
每个印版必须在同一种纸上分别完成「轻→重」和「重→轻」两种先后次序的轮换试印，
每种次序至少有两对非头印的成对读数。头印单独描述，不进入压力比较。
判定时分别看光密度和墨层增重：只有待换档位在这两项上都更接近同纸合格样，并且
相对原档的接近度有足够优势、两种次序的档位差异方向一致，才建议换档；否则沿用原档。
"""
import csv
import io
import math
from collections import defaultdict
from statistics import median, pstdev

from .proofs import INDICATORS

LEVELS = ("轻", "重")
ORDERS = ("轻→重", "重→轻")
QUALIFIED = "合格样"
TRIAL = "试印"
MIN_PAIRS = 2
MIN_QUALIFIED = 4
DEFAULT_GAIN = 0.1

INDICATOR_LABELS = {"density": "光密度", "ink_mass": "墨层增重"}

_HEADERS = {
    "sample_id": {"sample_id", "sample", "sampleid", "试印片", "样张编号", "编号"},
    "paper": {"paper", "纸面", "承印纸面", "纸张"},
    "plate": {"plate", "plate_id", "版号", "印版", "同版"},
    "role": {"role", "kind", "type", "类别", "用途", "sample_role"},
    "level": {"level", "pressure", "档位", "压力档", "印压档", "压力"},
    "order": {"order", "sequence_order", "次序", "先后次序", "顺序", "轮换次序"},
    "sequence": {"sequence", "seq", "position", "print_no", "序号", "印次", "次序号"},
    "baseline": {"baseline", "original_level", "original", "current_level", "原档", "原压力", "原档位"},
    "density": {"density", "反射光密度", "光密度"},
    "ink_mass": {"ink_mass", "ink", "墨层增重", "墨层增重（mg/m²）", "墨层增重(mg/m²)"},
    "head": {"head", "first", "is_head", "头印", "首印"},
}

_ROLE_VALUES = {
    "合格样": QUALIFIED, "合格": QUALIFIED, "qualified": QUALIFIED, "qc": QUALIFIED, "reference": QUALIFIED,
    "试印": TRIAL, "trial": TRIAL, "test": TRIAL, "sample": TRIAL,
}


def _key(value):
    return str(value).strip().lower().replace(" ", "").replace("﻿", "")


def is_pressure_header(fieldnames):
    keys = {_key(name) for name in fieldnames or []}
    has_level = bool(keys & _HEADERS["level"])
    has_plate = bool(keys & _HEADERS["plate"])
    has_design = bool(keys & (_HEADERS["order"] | _HEADERS["sequence"]))
    return has_level and has_plate and has_design


def pressure_columns():
    return ["sample_id", "paper", "plate", "role", "level", "order", "sequence", "baseline", "head", "density", "ink_mass"]


def _header_map(fieldnames):
    mapping = {}
    for index, name in enumerate(fieldnames):
        key = _key(name)
        for canonical, aliases in _HEADERS.items():
            if key in aliases:
                if canonical in mapping:
                    raise ValueError(f"CSV 表头重复映射到「{canonical}」。")
                mapping[canonical] = index
                break
        else:
            raise ValueError(f"无法识别压力试印 CSV 列：{name}")
    missing = {"sample_id", "paper", "plate", "level", "density", "ink_mass"} - set(mapping)
    if missing:
        raise ValueError("压力试印 CSV 缺少列：" + "、".join(sorted(missing)))
    return mapping


def normalize_level(value):
    key = _key(value)
    if key in {"轻", "轻档", "light", "l", "低", "低档"}:
        return "轻"
    if key in {"重", "重档", "heavy", "h", "高", "高档"}:
        return "重"
    if key in {"合格", "合格样", "qualified", "qc"}:
        return "合格"
    raise ValueError(f"无法识别印压档位：{value}")


def normalize_order(value):
    key = _key(value).replace("→", "").replace("->", "").replace("—", "").replace(">", "").replace(">", "")
    if key in {"轻重", "先轻后重", "轻后重", "lh", "轻先"}:
        return "轻→重"
    if key in {"重轻", "先重后轻", "重后轻", "hl", "重先"}:
        return "重→轻"
    raise ValueError(f"无法识别轮换先后次序：{value}")


def _truthy(value):
    return _key(value) in {"1", "true", "yes", "y", "是", "头印", "首印"}


def parse_pressure_csv(contents, columns):
    ranges = {field["key"]: field for field in columns if field["key"] in INDICATORS}
    try:
        reader = csv.reader(io.StringIO(contents.lstrip("﻿"), newline=""), strict=True)
        header = next(reader, None)
        if not header:
            raise ValueError("压力试印 CSV 至少需要表头。")
        mapping = _header_map(header)
        rows = []
        seen = set()
        for line, record in enumerate(reader, start=2):
            if len(rows) == 5000:
                raise ValueError("每份数据最多 5,000 条。")
            if not record or len(record) != len(header):
                raise ValueError(f"第 {line} 行列数与表头不符。")
            values = {name: record[index].strip() for name, index in mapping.items()}
            sample_id = values.get("sample_id", "")
            if not sample_id:
                raise ValueError(f"第 {line} 行「试印片」不能为空。")
            if len(sample_id) > 120:
                raise ValueError(f"第 {line} 行「试印片」最多 120 字符。")
            if sample_id in seen:
                raise ValueError(f"第 {line} 行样本编号重复：{sample_id}")
            seen.add(sample_id)

            paper = values.get("paper", "")
            if not paper:
                raise ValueError(f"第 {line} 行「承印纸面」不能为空。")
            if len(paper) > 120:
                raise ValueError(f"第 {line} 行「承印纸面」最多 120 字符。")
            plate = values.get("plate", "")
            if len(plate) > 120:
                raise ValueError(f"第 {line} 行「印版」最多 120 字符。")

            raw_level = values.get("level", "")
            raw_role = values.get("role", "")
            if raw_role:
                role = _ROLE_VALUES.get(_key(raw_role))
                if role is None:
                    raise ValueError(f"第 {line} 行「类别」应为 合格样 或 试印。")
            elif _key(raw_level) in {"合格", "合格样", "qualified", "qc"}:
                role = QUALIFIED
            else:
                role = TRIAL

            level = None
            if role == TRIAL:
                if not raw_level:
                    raise ValueError(f"第 {line} 行试印片缺少「档位」。")
                level = normalize_level(raw_level)
                if level == "合格":
                    raise ValueError(f"第 {line} 行试印片的档位不能是合格。")
            elif raw_level:
                try:
                    level = normalize_level(raw_level)
                except ValueError:
                    level = None
                if level == "合格":
                    level = None

            order = None
            sequence = None
            baseline = None
            head = False
            if role == TRIAL:
                if not plate:
                    raise ValueError(f"第 {line} 行试印片缺少「印版」。")
                if not values.get("order"):
                    raise ValueError(f"第 {line} 行试印片缺少「轮换次序」。")
                order = normalize_order(values["order"])
                if not values.get("sequence"):
                    raise ValueError(f"第 {line} 行试印片缺少「印次」。")
                sequence = _integer(values["sequence"], line, "印次")
                if sequence < 1:
                    raise ValueError(f"第 {line} 行「印次」应大于等于 1。")
                if values.get("baseline"):
                    baseline = normalize_level(values["baseline"])
                    if baseline == "合格":
                        raise ValueError(f"第 {line} 行「原档」应为轻或重。")
                head = _truthy(values["head"]) if values.get("head") else sequence == 1
            else:
                if values.get("order"):
                    order = normalize_order(values["order"])
                if values.get("sequence"):
                    sequence = _integer(values["sequence"], line, "印次")
                if values.get("baseline"):
                    baseline = normalize_level(values["baseline"])
                    if baseline == "合格":
                        baseline = None

            numbers = {}
            for indicator in INDICATORS:
                raw = values.get(indicator, "")
                if not raw:
                    raise ValueError(f"第 {line} 行「{INDICATOR_LABELS[indicator]}」不能为空。")
                try:
                    number = float(raw)
                except ValueError as exc:
                    raise ValueError(f"第 {line} 行「{INDICATOR_LABELS[indicator]}」应为数字。") from exc
                field = ranges[indicator]
                if not math.isfinite(number) or number < field.get("min", -math.inf) or number > field.get("max", math.inf):
                    raise ValueError(f"第 {line} 行「{INDICATOR_LABELS[indicator]}」超出允许范围。")
                numbers[indicator] = 0.0 if number == 0 else number

            rows.append({
                "sample_id": sample_id, "paper": paper, "plate": plate,
                "role": role, "level": level, "order": order, "sequence": sequence,
                "baseline": baseline, "head": head,
                "density": numbers["density"], "ink_mass": numbers["ink_mass"],
            })
    except csv.Error as exc:
        raise ValueError(f"CSV 格式错误：{exc}") from exc
    if not rows:
        raise ValueError("压力试印 CSV 至少需要一条记录。")
    return rows


def _integer(value, line, label):
    try:
        return int(value)
    except ValueError as exc:
        raise ValueError(f"第 {line} 行「{label}」应为整数。") from exc


def _median(values):
    return median(values) if values else None


def _robust_scale(values):
    if len(values) < 2:
        return None
    center = median(values)
    mad = median([abs(value - center) for value in values])
    scale = 1.4826 * mad
    if scale <= 0:
        ordered = sorted(values)
        low = ordered[int(0.25 * (len(ordered) - 1))]
        high = ordered[int(0.75 * (len(ordered) - 1))]
        scale = (high - low) / 1.349
    if scale <= 0:
        scale = pstdev(values)
    return scale if scale > 0 else 1e-9


def _distance(value, center, scale):
    return abs(value - center) / scale


def _closer(candidate, baseline, gain):
    """候选档是否以足够相对优势更接近合格样中心，且原档本身有可改善空间。"""
    if candidate is None or baseline is None or baseline <= 0:
        return False
    if candidate >= baseline:
        return False
    return (baseline - candidate) / baseline >= gain


def _ordered(group):
    return sorted(group, key=lambda row: (row["sequence"] or 0, row["sample_id"]))


def _pairs(group):
    """按印次相邻两两成对；遇到同档相邻则顺延，避免把同档读成一对。"""
    ordered = _ordered(group)
    pairs = []
    index = 0
    while index < len(ordered) - 1:
        left, right = ordered[index], ordered[index + 1]
        if left["level"] != right["level"]:
            pairs.append((left, right))
            index += 2
        else:
            index += 1
    return pairs


def _steady_pairs(group):
    """头印先剔除，再按印次相邻成对，避免把带头印的一对当成压力读数。"""
    return _pairs([row for row in group if not row["head"]])


def _plate_evidence(plate_rows):
    """检查一个印版是否同时具备两种次序、每种次序至少两对非头印成对读数。"""
    reasons = []
    baselines = {row["baseline"] for row in plate_rows if row["baseline"]}
    baseline = None
    if not baselines:
        reasons.append("缺少原档位")
    elif len(baselines) > 1:
        reasons.append("同版原档位不一致")
    else:
        baseline = next(iter(baselines))
    present_orders = {row["order"] for row in plate_rows if row["order"]}
    if set(ORDERS) - present_orders:
        reasons.append("缺少一种轮换先后次序")
    paired = {}
    steady_count = {}
    for order in ORDERS:
        group = [row for row in plate_rows if row["order"] == order]
        sequences = [row["sequence"] for row in group if row["sequence"] is not None]
        if len(sequences) != len(set(sequences)):
            reasons.append(f"{order} 印次重复")
        levels = {row["level"] for row in group}
        if levels != set(LEVELS):
            reasons.append(f"{order} 未同时包含轻、重两档")
        steady = _steady_pairs(group)
        if len(steady) < MIN_PAIRS:
            reasons.append(f"{order} 非头印成对读数不足 {MIN_PAIRS} 对")
        paired[order] = {"total": len(_pairs(group)), "steady": len(steady)}
        steady_count[order] = len(steady)
    unique = list(dict.fromkeys(reasons))
    return {
        "plate": plate_rows[0]["plate"] if plate_rows else "",
        "sufficient": not unique,
        "reasons": unique,
        "baseline": baseline,
        "paired": paired,
        "steady_pairs": steady_count,
    }


def _plate_effects(plate_rows):
    """返回一个印版的非头印配对差值（重档 - 轻档）与头印差值。"""
    effects = []
    for order in ORDERS:
        for left, right in _steady_pairs([row for row in plate_rows if row["order"] == order]):
            heavy = left if left["level"] == "重" else right
            light = right if left["level"] == "重" else left
            effects.append({
                "order": order,
                "heavy": heavy["sample_id"],
                "light": light["sample_id"],
                "density": heavy["density"] - light["density"],
                "ink_mass": heavy["ink_mass"] - light["ink_mass"],
            })
    heads = [row for row in plate_rows if row["head"]]
    steady = [row for row in plate_rows if not row["head"] and row["order"]]
    head_effect = {
        indicator: (
            median([row[indicator] for row in heads]) - median([row[indicator] for row in steady])
            if heads and steady else None
        )
        for indicator in INDICATORS
    }
    return effects, head_effect


def _consistent(per_order):
    """两种次序的配对差值中位数方向是否一致且非零。"""
    if any(per_order[order] is None for order in ORDERS):
        return False
    first, second = per_order[ORDERS[0]], per_order[ORDERS[1]]
    return first != 0 and second != 0 and (first > 0) == (second > 0)


def analyze_pressure(rows, parameter=None):
    gain = DEFAULT_GAIN if parameter is None else float(parameter)
    qualified = defaultdict(list)
    for row in rows:
        if row["role"] == QUALIFIED:
            qualified[row["paper"]].append(row)

    plates = defaultdict(list)
    for row in rows:
        if row["role"] == TRIAL:
            plates[(row["paper"], row["plate"])].append(row)

    evidence = {}
    valid_keys = set()
    for key, plate_rows in plates.items():
        item = _plate_evidence(plate_rows)
        evidence[key] = item
        if item["sufficient"]:
            valid_keys.add(key)

    used_trial_ids = set()
    pair_rows = []
    paper_effects = defaultdict(list)
    paper_heads = defaultdict(list)
    for key in sorted(valid_keys):
        paper, _ = key
        effects, head_effect = _plate_effects(plates[key])
        paper_effects[paper].extend(effects)
        paper_heads[paper].append(head_effect)
        for effect in effects:
            used_trial_ids.add(effect["heavy"])
            used_trial_ids.add(effect["light"])
            pair_rows.append(effect)

    papers = sorted(set(qualified) | {paper for paper, _ in plates})
    recommendations = []
    paper_views = []
    for paper in papers:
        reference = qualified.get(paper, [])
        q_ids = [row["sample_id"] for row in reference]
        q_median = {indicator: _median([row[indicator] for row in reference]) for indicator in INDICATORS}
        q_scale = {indicator: _robust_scale([row[indicator] for row in reference]) for indicator in INDICATORS}

        paper_plates = [key[1] for key in valid_keys if key[0] == paper]
        invalid_plates = [
            evidence[key] for key in sorted(evidence)
            if key[0] == paper and key not in valid_keys
        ]
        baselines = {evidence[key]["baseline"] for key in valid_keys if key[0] == paper}
        baseline = next(iter(baselines)) if len(baselines) == 1 else None
        # 证据不足时仍如实带出数据里申报的原档，签发沿用原档而不是空值。
        declared = {row["baseline"] for row in rows if row["role"] == TRIAL and row["paper"] == paper and row["baseline"]}
        if baseline is None and len(declared) == 1:
            baseline = next(iter(declared))

        steady_rows = [
            row for row in rows
            if row["role"] == TRIAL and row["paper"] == paper
            and (paper, row["plate"]) in valid_keys and not row["head"]
            and row["sample_id"] in used_trial_ids
        ]
        levels = {}
        for level in LEVELS:
            values = [row for row in steady_rows if row["level"] == level]
            entry = {
                "count": len(values),
                "density_median": _median([row["density"] for row in values]),
                "ink_mass_median": _median([row["ink_mass"] for row in values]),
            }
            for indicator in INDICATORS:
                entry[f"{indicator}_distance"] = (
                    round(_distance(entry[f"{indicator}_median"], q_median[indicator], q_scale[indicator]), 4)
                    if entry[f"{indicator}_median"] is not None and q_median[indicator] is not None and q_scale[indicator]
                    else None
                )
            levels[level] = entry

        effects = paper_effects.get(paper, [])
        pressure_effect = {}
        order_effect = {}
        consistency = {}
        for indicator in INDICATORS:
            per_order = {
                order: _median([item[indicator] for item in effects if item["order"] == order])
                for order in ORDERS
            }
            overall = _median([item[indicator] for item in effects])
            pressure_effect[indicator] = {
                "overall": round(overall, 4) if overall is not None else None,
                **{order: round(per_order[order], 4) if per_order[order] is not None else None for order in ORDERS},
            }
            order_effect[indicator] = (
                round(abs(per_order[ORDERS[0]] - per_order[ORDERS[1]]), 4)
                if per_order[ORDERS[0]] is not None and per_order[ORDERS[1]] is not None else None
            )
            consistency[indicator] = _consistent(per_order)

        head_effect = {
            indicator: (
                round(_median([item[indicator] for item in paper_heads.get(paper, []) if item[indicator] is not None]), 4)
                if any(item[indicator] is not None for item in paper_heads.get(paper, [])) else None
            )
            for indicator in INDICATORS
        }

        reasons = []
        sufficient = True
        if len(reference) < MIN_QUALIFIED:
            sufficient = False
            reasons.append(f"同纸合格样不足 {MIN_QUALIFIED} 张")
        if not paper_plates:
            sufficient = False
            reasons.append("没有同时具备两种先后次序成对读数的印版")
        if len(baselines) > 1:
            sufficient = False
            reasons.append("同纸各印版原档位不一致")
        if not baseline:
            sufficient = False
            reasons.append("缺少可沿用的原档位")
        for level in LEVELS:
            if levels[level]["count"] == 0:
                sufficient = False
                reasons.append(f"{level}档没有可用的非头印成对读数")
            for indicator in INDICATORS:
                if levels[level][f"{indicator}_distance"] is None:
                    sufficient = False
                    reasons.append(f"{level}档{INDICATOR_LABELS[indicator]}缺少可比的同纸合格样")
        for indicator in INDICATORS:
            if not consistency[indicator]:
                sufficient = False
                reasons.append(f"{INDICATOR_LABELS[indicator]}在两种轮换次序下的档位差异方向不一致")

        candidate = ("重" if baseline == "轻" else "轻") if baseline else None
        closer = {}
        if sufficient:
            closer = {
                indicator: _closer(
                    levels[candidate][f"{indicator}_distance"],
                    levels[baseline][f"{indicator}_distance"],
                    gain,
                )
                for indicator in INDICATORS
            }
            if all(closer.values()):
                changed = True
                recommended = candidate
                reasons.append(
                    f"光密度和墨层增重都更接近同纸合格样，相对原档的改善达到 {gain:.0%}。"
                )
            else:
                changed = False
                recommended = baseline
                missed = [INDICATOR_LABELS[key] for key, value in closer.items() if not value]
                reasons.append("、".join(missed) + "未同时更接近同纸合格样，证据不足，沿用原档。")
        else:
            changed = False
            recommended = baseline
            if not reasons:
                reasons.append("证据不足，沿用原档。")

        sample_ids = sorted(
            row["sample_id"] for row in steady_rows
        )
        recommendation = {
            "paper": paper,
            "action": "建议换档" if changed else "沿用原档",
            "changed": changed,
            "baseline": baseline,
            "candidate": candidate,
            "recommended": recommended or baseline,
            "sample_ids": sample_ids,
            "reference_sample_ids": q_ids,
            "pressure_effect": pressure_effect,
            "first_impression": head_effect,
            "order_effect": order_effect,
            "reasons": reasons,
        }
        recommendations.append(recommendation)
        paper_views.append({
            "paper": paper,
            "baseline": baseline,
            "candidate": candidate,
            "recommended": recommended or baseline,
            "changed": changed,
            "sufficient": sufficient,
            "reasons": reasons,
            "levels": levels,
            "qualified": {
                "count": len(reference),
                "density_median": q_median["density"],
                "ink_mass_median": q_median["ink_mass"],
                "density_scale": round(q_scale["density"], 4) if q_scale["density"] else None,
                "ink_mass_scale": round(q_scale["ink_mass"], 4) if q_scale["ink_mass"] else None,
                "sample_ids": q_ids,
            },
            "pressure_effect": pressure_effect,
            "first_impression": head_effect,
            "order_effect": order_effect,
            "valid_plates": sorted(paper_plates),
            "plate_evidence": [
                evidence[key] for key in sorted(evidence) if key[0] == paper
            ],
            "invalid_plates": invalid_plates,
        })

    row_views = []
    for row in rows:
        if row["role"] == QUALIFIED:
            used = bool(qualified.get(row["paper"]))
            exclusion = "" if used else "同纸没有可供比较的合格样"
        elif (row["paper"], row["plate"]) not in valid_keys:
            used = False
            exclusion = "印版成对证据不足"
        elif row["head"]:
            used = False
            exclusion = "头印不计入压力比较"
        elif row["sample_id"] not in used_trial_ids:
            used = False
            exclusion = "未进入成对读数，不计入比较"
        else:
            used = True
            exclusion = ""
        row_views.append({
            "sample_id": row["sample_id"], "paper": row["paper"], "plate": row["plate"],
            "role": row["role"], "level": row["level"] or "", "order": row["order"] or "",
            "sequence": row["sequence"] if row["sequence"] is not None else "",
            "density": row["density"], "ink_mass": row["ink_mass"],
            "used": "是" if used else "否", "exclusion": exclusion,
        })

    changed_count = sum(item["changed"] for item in recommendations)
    keep_count = len(recommendations) - changed_count
    used_total = sum(1 for row in row_views if row["used"] == "是" and row["role"] == TRIAL)
    reference_total = sum(len(item["reference_sample_ids"]) for item in recommendations)
    parts = [
        f"{item['paper']}{item['action']}（{item['baseline'] or '原档'}→{item['recommended'] or '原档'}）"
        for item in recommendations
    ]
    summary = (
        f"{len(recommendations)} 种纸面：{changed_count} 种建议换档、{keep_count} 种沿用原档；"
        f"判定使用 {used_total} 张非头印试印片和 {reference_total} 张同纸合格样。"
    )
    if parts:
        summary = "；".join(parts) + "。" + summary

    return {
        "kind": "pressure",
        "summary": summary,
        "recommendations": recommendations,
        "papers": paper_views,
        "rows": row_views,
        "metrics": [
            {"label": "建议换档纸面", "value": changed_count},
            {"label": "沿用原档纸面", "value": keep_count},
            {"label": "判定用试印片", "value": used_total},
            {"label": "同纸合格样", "value": reference_total},
        ],
        "notes": [
            "轻重两档必须在同纸同版上按两种先后次序轮换试印，每种次序至少两对非头印成对读数。",
            "头印和轮换次序各自给出描述量；头印不进入压力比较，压力影响按同版相邻成对读数估计。",
            "光密度和墨层增重必须同时更接近同纸合格样，并达到所需相对改善，才建议换档；否则沿用原档。",
            "补录测量记录后以最新数据版本重新计算，签发只认最新证据；同份证据重试沿用已有计算单。",
            "调压单签发后按签发时的内容留档，结果附上参与判定的样张编号。",
        ],
    }
