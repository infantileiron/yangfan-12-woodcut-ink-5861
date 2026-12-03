from random import Random


PAPERS = (("Z", "厚竹纸", 0.92, 370), ("C", "压光棉纸", 1.42, 680))


def sample(sample_id, split, paper, batch, density, ink_mass):
    return {
        "sample_id": sample_id,
        "split": split,
        "paper": paper,
        "batch": batch,
        "density": round(density, 2),
        "ink_mass": round(ink_mass),
    }


def demo_rows():
    rng = Random(52112)
    rows = []
    for prefix, paper, density, ink in PAPERS:
        for split, count, stage in (("基准", 72, "B"), ("留出", 24, "H")):
            for index in range(count):
                fluctuation = rng.gauss(0, 0.65)
                rows.append(sample(
                    f"SL-{prefix}{stage}{index+1:03}", split, paper, f"{prefix}-{stage}-25",
                    density + 0.11 * fluctuation, ink + 56 * fluctuation + rng.uniform(-11, 11),
                ))
        offsets = [-6, -1.9, -1.55, -1.4, -1.25, -1.1, -0.9, -0.55] if prefix == "Z" else [
            0, 0.16, 0.32, -0.48, -0.26, -0.15, 0.44, 1.7,
        ]
        for index, offset in enumerate(offsets, start=1):
            rows.append(sample(
                f"SL-{prefix}{index:02}", "待查", paper, f"{prefix}-TEST-1125",
                density + 0.11 * offset, ink + 52 * offset,
            ))
    return rows


PRESSURE_QUALIFIED = 24
PRESSURE_PLATES = (("Z", "厚竹纸", 0.92, 370, -0.10, 0.02), ("C", "压光棉纸", 1.42, 680, 0.03, 0.18))


def _pressure_row(sample_id, paper, plate, role, level, order, sequence, baseline, head, density, ink):
    return {
        "sample_id": sample_id, "paper": paper, "plate": plate, "role": role,
        "level": level, "order": order, "sequence": sequence, "baseline": baseline,
        "head": bool(head), "density": round(density, 3), "ink_mass": round(ink, 1),
    }


def pressure_rows(base_rows=None):
    """生成印压轮换试印演示数据：每纸两个印版，两种先后次序，头印单列。"""
    rng = Random(73011)
    qualified_source = {}
    if base_rows:
        for row in base_rows:
            if row["split"] == "基准":
                qualified_source.setdefault(row["paper"], []).append(row)
    rows = []
    for prefix, paper, density, ink, light_offset, heavy_offset in PRESSURE_PLATES:
        source = qualified_source.get(paper, [])
        for index in range(PRESSURE_QUALIFIED):
            if source:
                picked = source[index % len(source)]
                d, m = picked["density"], picked["ink_mass"]
            else:
                d = density + 0.11 * rng.gauss(0, 0.65)
                m = ink + 56 * rng.gauss(0, 0.65)
            rows.append(_pressure_row(
                f"SL-{prefix}Q{index+1:03}", paper, "", "合格样", "", "", "",
                "", False, d, m,
            ))
        baseline = "轻"
        for plate_index in (1, 2):
            plate = f"{prefix}-PLATE-{plate_index}"
            for order, leading in (("轻→重", "轻"), ("重→轻", "重")):
                levels = [leading, "重" if leading == "轻" else "轻", leading,
                          "重" if leading == "轻" else "轻", leading,
                          "重" if leading == "轻" else "轻"]
                for position, level in enumerate(levels, start=1):
                    head = position == 1
                    offset = heavy_offset if level == "重" else light_offset
                    noise_d = 0.008 * rng.gauss(0, 1)
                    noise_m = 5.5 * rng.gauss(0, 1)
                    head_d = -0.06 if head else 0.0
                    head_m = -12.0 if head else 0.0
                    rows.append(_pressure_row(
                        f"SL-{prefix}P{plate_index}{order[0]}{position:02}",
                        paper, plate, "试印", level, order, position, baseline, head,
                        density + offset + head_d + noise_d,
                        ink + 52 * offset / 0.11 + head_m + noise_m,
                    ))
    return rows
