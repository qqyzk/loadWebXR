#!/usr/bin/env python3
"""
Collect the formal Pixel 6 / Fast 4G sessions into one results file.

Reads experiment/results/<session>/summary.csv (written by analyze.py) for the
three sessions and writes, next to the revision notes,
  revision1/实验/正式实验结果.md   tables in Chinese (TTFF, smoothness, ablation, chunk choice)
  revision1/实验/正式实验结果.csv  every metric (mean, std, median, ci95) per app x config

Usage: python3 experiment/collect_formal.py   (run analyze.py on each session first)
"""
from __future__ import annotations

import csv
from pathlib import Path

EXP_DIR = Path(__file__).resolve().parent
OUT_DIR = EXP_DIR.parents[1] / "revision1" / "实验"

APPS = [  # session app key, paper abbreviation, Chinese name
    ("taleheavy", "ET", "Ellie Tale"),
    ("halloheavy", "HW", "Halloween"),
    ("musheavy", "VM", "Virtual Museum"),
]
SESSION = "pixel6-{}-fast4g"
# Cross-network round (baseline, final PrismLoader, pl-none); Fast 4G comes from the main sessions.
NETS = [("5g", "5G"), ("fast4g", "Fast 4G"), ("slow4g", "Slow 4G"), ("3g", "3G"), ("usb", "不限速（USB）")]
# Real Wi-Fi round (kept for reference only; too noisy, replaced by the unthrottled USB round)
WIFI = ("wifi", "真实 Wi-Fi")
# Paper's current Heterogeneity rows for Pixel 6 + Chrome (Local Wifi, 3 runs): baseline/PL TTFF (s), Unthrottled/PL MaxFT (ms)
OLD_HETERO = {"taleheavy": (6.55, 1.74, 82.7, 40.7), "halloheavy": (3.47, 2.48, 79.2, 44.4), "musheavy": (34.99, 17.64, 74.7, 35.6)}
PROFILES = [("4g_20", "#120"), ("4g_30", "#130"), ("4g_50", "#150")]
NAMES = {
    "baseline": "基线（全部加载后渲染）",
    "progressive": "常规渐进加载",
    "via": "VIA",
    "pl-nochunk": "去分块（W/o chunk）",
    "pl-none": "都去掉（只按优先级）",
}
for p, label in PROFILES:
    NAMES[f"pl-{p}"] = f"PrismLoader {label}"
    NAMES[f"pl-nobudget-{p}"] = f"去预算 {label}"
SMOOTH = [("max_ft", "MaxFT (ms)"), ("top3_ft", "Top3-FT (ms)"), ("ftsd", "FTSD (ms)"),
          ("p99_ft", "P99 (ms)"), ("low1_fps", "1% low (fps)"), ("missed_ratio", "掉帧率 (%)")]


def load(app: str) -> dict:
    path = EXP_DIR / "results" / SESSION.format(app) / "summary.csv"
    return {r["config"]: r for r in csv.DictReader(path.open(encoding="utf-8"))}


def load_net(app: str, net: str) -> dict | None:
    path = EXP_DIR / "results" / f"pixel6-{app}-{net}" / "summary.csv"
    if not path.exists():
        return None
    return {r["config"]: r for r in csv.DictReader(path.open(encoding="utf-8"))}


def gain(old: float | None, new: float | None) -> str:
    """Relative change of new vs old, e.g. −77% or +15%."""
    if not old or new is None:
        return "–"
    return f"{(new / old - 1) * 100:+.0f}%".replace("-", "−")


def num(row: dict, key: str) -> float | None:
    v = row.get(key)
    return float(v) if v not in (None, "") else None


def ms(row, key, scale=1.0, digits=1, std=True):
    m, s = num(row, f"{key}_mean"), num(row, f"{key}_std")
    if m is None:
        return "–"
    text = f"{m * scale:.{digits}f}"
    return f"{text} ± {s * scale:.{digits}f}" if std and s is not None else text


def best_profile(rows: dict) -> str:
    return min((p for p, _ in PROFILES), key=lambda p: num(rows[f"pl-{p}"], "max_ft_mean"))


def main() -> None:
    data = {app: load(app) for app, _, _ in APPS}
    best = {app: best_profile(data[app]) for app, _, _ in APPS}
    label = dict(PROFILES)
    n_runs = {app: int(next(iter(rows.values()))["n"]) for app, rows in data.items()}

    md = []
    w = md.append
    w("# 正式实验结果（Pixel 6，Chrome，Fast 4G）\n")
    w("由 `code/experiment/collect_formal.py` 从各会话的 `summary.csv` 生成，不要手改；重新生成：先对每个会话跑 `analyze.py`，再跑本脚本。\n")
    w("## 实验条件\n")
    w("- 设备：Google Pixel 6，Chrome 147，浏览器在手机前台运行，首帧视口 411×788（所有运行一致）。")
    w("- 网络：Chrome DevTools 的 Fast 4G 预设（CDP `Network.emulateNetworkConditions`），每次运行前清空缓存并禁用缓存。")
    w("- 每个配置 10 次；同一会话内按轮次打乱配置顺序，运行之间冷却 30 s，电池温度 24.5–28.3 °C。")
    w("- 时间：2026-11-26 21:43 到 11-27 04:00；330 次运行全部一次成功（无重点、无重跑）。")
    w("- 应用：ET = Ellie Tale，HW = Halloween，VM = Virtual Museum（实验用的是 `realCase/*-heavy` 版本）。\n")
    w("## 数据位置\n")
    w("| 内容 | 位置 |\n|---|---|")
    for app, abbr, _ in APPS:
        w(f"| {abbr} 原始数据（每次运行一个 JSON：完整帧时间序列、逐资源加载时间、点击记录、电池/温度） | `code/experiment/results/{SESSION.format(app)}/{app}/<配置>/run_NN.json` |")
    w("| 每个会话的汇总（均值、标准差、中位数、95% 置信区间） | `code/experiment/results/<会话>/summary.csv`，逐次结果 `runs.csv` |")
    w("| 运行日志 | `code/experiment/results/logs/` |")
    w("| 本文件的完整数值版 | `revision1/实验/正式实验结果.csv` |\n")
    w("数据不提交 git。\n")
    w("## 测了哪些指标\n")
    w("- **TTFF**：点击开始按钮到 P1 模型全部加载后渲染出的第一帧。")
    w("- **加载阶段流畅度**：首帧之后、全部资源加载完之前的帧（跳过前 3 帧，与原论文分析相同）。常规渐进和 VIA 从第一帧就开始渲染，从第一帧算起；基线在全部加载完才渲染，没有加载阶段，所以没有流畅度数据。")
    w("  - MaxFT：最长帧时间；Top3-FT：最长 3 帧的均值；FTSD：帧时间标准差；P99：第 99 百分位帧时间；1% low：最慢 1% 帧的平均帧率；掉帧率：按该次运行的中位帧时间计，错过的显示周期占比。")
    w("- **全部加载时间**（load）：点击到全部资源加载完。")
    w("- 另外每次运行还记录了逐资源的下载/处理时间和调度器任务日志（可用于 R2-1 的成本拆分）。\n")

    w("## 1. 最终分块配置（按 MaxFT 选）\n")
    w("论文流程：离线比较各分块配置，选 MaxFT 最低的作为 PrismLoader 的最终方案，消融只针对这个配置。被分块的都是 P2/P3 模型，所以各配置 TTFF 几乎相同，只能按 MaxFT 选。\n")
    w("| 应用 | 去分块 #100 | " + " | ".join(l for _, l in PROFILES) + " | 最终方案 |")
    w("|---|---|" + "---|" * len(PROFILES) + "---|")
    for app, abbr, _ in APPS:
        rows = data[app]
        cells = [ms(rows["pl-nochunk"], "max_ft")]
        for p, _ in PROFILES:
            c = ms(rows[f"pl-{p}"], "max_ft")
            cells.append(f"**{c}**" if p == best[app] else c)
        w(f"| {abbr} | " + " | ".join(cells) + f" | {label[best[app]]}（`{best[app]}`） |")
    w("\n表中为 MaxFT（ms，均值 ± 标准差）。#120/#130/#150 是沿用论文表格列名的叫法，实际对应实验配置 `4g_20`/`4g_30`/`4g_50`（按单块处理时间不超过帧预算的 80%/70%/50% 切分）。论文把 #120/#130/#150 定义为“块数上限为原模型数的 120%/130%/150%”，与这里的切分方式不同，写作时要改这段定义。\n")

    w("## 2. TTFF（s，均值 ± 标准差）\n")
    w("| 应用 | 基线 | 常规渐进 | VIA | PrismLoader | 相对基线 |")
    w("|---|---|---|---|---|---|")
    for app, abbr, _ in APPS:
        rows = data[app]
        pl = rows[f"pl-{best[app]}"]
        base = num(rows["baseline"], "ttff_ms_mean")
        red = (1 - num(pl, "ttff_ms_mean") / base) * 100
        w(f"| {abbr} | {ms(rows['baseline'], 'ttff_ms', 1e-3, 2)} | {ms(rows['progressive'], 'ttff_ms', 1e-3, 2)} | "
          f"{ms(rows['via'], 'ttff_ms', 1e-3, 2)} | **{ms(pl, 'ttff_ms', 1e-3, 2)}** | −{red:.0f}% |")
    w("\nPrismLoader 列为最终方案；各 PrismLoader 变体（不同分块、去分块、去预算、都去掉）的 TTFF 都相同（见第 4 节），因为它们的 P1 加载方式一样。\n")

    w("## 3. 消融与基线对比（最终方案，加载阶段流畅度）\n")
    order = lambda app: [f"pl-{best[app]}", "pl-nochunk", f"pl-nobudget-{best[app]}", "pl-none", "progressive", "via"]
    for app, abbr, name in APPS:
        rows = data[app]
        w(f"### {abbr}（{name}，最终方案 {label[best[app]]}）\n")
        w("| 配置 | " + " | ".join(h for _, h in SMOOTH) + " |")
        w("|---|" + "---|" * len(SMOOTH))
        for c in order(app):
            r = rows[c]
            cells = [ms(r, k, 100 if k == "missed_ratio" else 1, 1, std=k in ("max_ft", "ftsd")) for k, _ in SMOOTH]
            nm = NAMES[c].replace(label[best[app]], "").strip() if c.startswith("pl-nobudget") else NAMES[c]
            if c == f"pl-{best[app]}":
                nm = "**PrismLoader（完整）**"
            w(f"| {nm} | " + " | ".join(cells) + " |")
        w("")
    w("MaxFT、FTSD 为均值 ± 标准差，其余为均值。去预算 = 同一分块配置、关闭帧预算调度；都去掉 = 不分块、不调度，只按优先级加载（论文原来的 “Unthrottled” 实际就是这一组）。\n")

    w("## 4. 全部配置一览\n")
    for app, abbr, _ in APPS:
        rows = data[app]
        w(f"### {abbr}\n")
        w("| 配置 | TTFF (s) | 全部加载 (s) | MaxFT | Top3-FT | FTSD | P99 | 1% low | 掉帧率 (%) |")
        w("|---|---|---|---|---|---|---|---|---|")
        for c in ["baseline", "progressive", "via"] + [f"pl-{p}" for p, _ in PROFILES] + ["pl-nochunk"] + \
                 [f"pl-nobudget-{p}" for p, _ in PROFILES] + ["pl-none"]:
            r = rows[c]
            w(f"| {NAMES[c]} | {ms(r, 'ttff_ms', 1e-3, 2)} | {ms(r, 'load_ms', 1e-3, 1, False)} | {ms(r, 'max_ft')} | "
              f"{ms(r, 'top3_ft', std=False)} | {ms(r, 'ftsd')} | {ms(r, 'p99_ft', std=False)} | "
              f"{ms(r, 'low1_fps', std=False)} | {ms(r, 'missed_ratio', 100, 1, False)} |")
        w("")
    w("## 5. 观察\n")
    w("- TTFF：PrismLoader 明显低于基线；常规渐进和 VIA 与基线几乎相同——它们一次发出全部请求，P1 资源要和其他资源争带宽，只改顺序不缩短首帧。")
    w("- 流畅度：三个应用中最终方案的 MaxFT、Top3-FT、FTSD、1% low 都最好；去掉分块或预算任一项都明显变差，常规渐进和 VIA 更差或相当。")
    w("- 去预算有时比都去掉还略差（ET）：没有帧预算时，分块只增加处理和合并的开销。")
    w("- P99：VM 和 ET 中 PrismLoader 比对照组高 1–4 ms，HW 中最低。预算调度把工作分摊到更多帧，单帧略长，但没有长卡顿。")

    nets = {(app, net): load_net(app, net) for app, _, _ in APPS for net, _ in NETS}
    w("\n## 6. 跨网络（5G、Fast 4G、Slow 4G、3G、不限速）\n")
    w("对应论文 Fig. `fig:loadreal`（5 种网络 TTFF）和 Table `tbl:smoothness-network`（跨网络流畅度）。每种网络只测 3 个配置：基线、PrismLoader（第 1 节定下的最终分块方案）、都去掉（论文的 Unthrottled），各 10 次。"
      "Fast 4G 直接取上面的正式会话；其余网络是单独的会话（`code/experiment/results/pixel6-<app>-<网络>/`），条件与 Fast 4G 相同（同一手机、Chrome 前台、清缓存、打乱顺序、冷却 30 s）。"
      "5G 是论文的自定义参数（100/50 Mbps，10 ms），Slow 4G、3G 是 DevTools 预设；不限速 = 不做网络限速，手机经 USB 转发（adb reverse）访问电脑，和其他网络走同一条连接，替代论文原来的 Local Wifi（真实 Wi-Fi 波动太大，见 6.4）。\n")
    w("### 6.1 TTFF（s，均值 ± 标准差）\n")
    w("| 网络 | 应用 | 基线 | PrismLoader | 相对基线 | 都去掉 | 次数 |")
    w("|---|---|---|---|---|---|---|")
    for net, nname in NETS:
        for app, abbr, _ in APPS:
            rows = nets[(app, net)]
            pl = f"pl-{best[app]}"
            if not rows or pl not in rows or "baseline" not in rows:
                w(f"| {nname} | {abbr} | 未完成 | | | | |")
                continue
            b, r = num(rows["baseline"], "ttff_ms_mean"), num(rows[pl], "ttff_ms_mean")
            n = "/".join(rows[c]["n"] for c in ("baseline", pl, "pl-none") if c in rows)
            w(f"| {nname} | {abbr} | {ms(rows['baseline'], 'ttff_ms', 1e-3, 2)} | {ms(rows[pl], 'ttff_ms', 1e-3, 2)} | {gain(b, r)} | "
              f"{ms(rows['pl-none'], 'ttff_ms', 1e-3, 2) if 'pl-none' in rows else '–'} | {n} |")
    w("\n### 6.2 加载阶段流畅度：PrismLoader 对比都去掉（Unthrottled）\n")
    w("| 网络 | 应用 | 加载阶段帧数 | MaxFT PL / 都去掉 (ms) | 降低 | FTSD PL / 都去掉 (ms) | 降低 | Top3-FT PL / 都去掉 (ms) | 降低 |")
    w("|---|---|---|---|---|---|---|---|---|")
    avg = {}
    for net, nname in NETS:
        for app, abbr, _ in APPS:
            rows = nets[(app, net)]
            pl = f"pl-{best[app]}"
            if not rows or pl not in rows or "pl-none" not in rows:
                w(f"| {nname} | {abbr} | 未完成 | | | | | | |")
                continue
            cells = [f"{num(rows[pl], 'n_frames_mean'):.0f}"]
            for k in ("max_ft", "ftsd", "top3_ft"):
                a, c = num(rows["pl-none"], f"{k}_mean"), num(rows[pl], f"{k}_mean")
                cells += [f"{ms(rows[pl], k, std=False)} / {ms(rows['pl-none'], k, std=False)}", gain(a, c)]
                if a and c is not None:
                    avg.setdefault((net, k), []).append((1 - c / a) * 100)
            w(f"| {nname} | {abbr} | " + " | ".join(cells) + " |")
    w("\n### 6.3 三个应用平均的相对改善（论文 `tbl:smoothness-network` 的格式，PrismLoader 相对都去掉）\n")
    w("| 网络 | FTSD (%) | MaxFT (%) | Top3-FT (%) |")
    w("|---|---|---|---|")
    for net, nname in NETS:
        vals = [avg.get((net, k)) for k in ("ftsd", "max_ft", "top3_ft")]
        w(f"| {nname} | " + " | ".join(f"{sum(v) / len(v):.1f}" if v and len(v) == len(APPS) else "未完成" for v in vals) + " |")
    w("\n加载阶段帧数：首帧之后、全部加载完之前的帧数（PrismLoader 一组的均值）。网络越快，这段越短；5G 和不限速下只有几十到一百多帧，流畅度指标的样本较少。\n")
    w("### 6.4 真实 Wi-Fi（只作参考，不用于论文）\n")
    w("第一次按论文原来的接法测 Local Wifi：手机和电脑都无线连到家用路由器，不限速。结果波动太大，改用上面的 USB 不限速。")
    w("- 按逐资源的下载记录算，HW 同一配置每次的下载吞吐在 9–150 Mbps 之间变化，单次 TTFF 在 0.5–4.2 s 之间。")
    w("- PrismLoader 和都去掉加载 P1 的方式完全相同，ET 中两者的 TTFF 仍差 0.4 s，差异主要来自网络噪声。\n")
    w("| 应用 | TTFF 基线 (s) | TTFF PrismLoader (s) | 相对基线 | MaxFT 都去掉 / PL (ms) |")
    w("|---|---|---|---|---|")
    for app, abbr, _ in APPS:
        rows = load_net(app, WIFI[0])
        pl = f"pl-{best[app]}"
        if not rows:
            continue
        b, r = num(rows["baseline"], "ttff_ms_mean"), num(rows[pl], "ttff_ms_mean")
        w(f"| {abbr} | {ms(rows['baseline'], 'ttff_ms', 1e-3, 2)} | {ms(rows[pl], 'ttff_ms', 1e-3, 2)} | {gain(b, r)} | "
          f"{ms(rows['pl-none'], 'max_ft', std=False)} / {ms(rows[pl], 'max_ft', std=False)} |")
    w("")

    w("## 7. Heterogeneity 中 Pixel 6 + Chrome 一行新旧对照\n")
    w("论文 Heterogeneity 两张表的 Pixel 6 + Chrome 行用的是 Local Wifi 数据（旧值为 3 次运行）。这里对照新测的不限速（USB）结果，用来判断其他设备（Firefox、iPhone 12、Nova 3）的旧数据能否保留。\n")
    w("| 应用 | 旧 TTFF 基线 / PL (s) | 旧降低 | 新 TTFF 基线 / PL (s) | 新降低 | 旧 MaxFT Unthrottled / PL (ms) | 旧降低 | 新 MaxFT 都去掉 / PL (ms) | 新降低 |")
    w("|---|---|---|---|---|---|---|---|---|")
    for app, abbr, _ in APPS:
        ob, op, ou, opm = OLD_HETERO[app]
        rows = nets[(app, "usb")]
        pl = f"pl-{best[app]}"
        old_cells = f"{ob:.2f} / {op:.2f} | {gain(ob, op)}"
        old_ft = f"{ou:.1f} / {opm:.1f} | {gain(ou, opm)}"
        if not rows or pl not in rows or "pl-none" not in rows or "baseline" not in rows:
            w(f"| {abbr} | {old_cells} | 未完成 | | {old_ft} | 未完成 | |")
            continue
        nb, npl = num(rows["baseline"], "ttff_ms_mean") / 1000, num(rows[pl], "ttff_ms_mean") / 1000
        nu, npm = num(rows["pl-none"], "max_ft_mean"), num(rows[pl], "max_ft_mean")
        w(f"| {abbr} | {old_cells} | {nb:.2f} / {npl:.2f} | {gain(nb, npl)} | {old_ft} | {nu:.1f} / {npm:.1f} | {gain(nu, npm)} |")
    w("")

    (OUT_DIR / "正式实验结果.md").write_text("\n".join(md) + "\n", encoding="utf-8")

    keys = ["n", "ttff_ms", "load_ms", "n_frames", "ftsd", "max_ft", "top3_ft", "p99_ft", "low1_fps", "missed_ratio"]
    with (OUT_DIR / "正式实验结果.csv").open("w", newline="", encoding="utf-8-sig") as fh:
        out = csv.writer(fh)
        head = ["network", "app", "abbr", "config", "name", "final"]
        for k in keys[1:]:
            head += [f"{k}_{s}" for s in ("mean", "std", "median", "ci95")]
        out.writerow(head[:6] + ["n"] + head[6:])
        sets = [("fast4g", app, abbr, data[app]) for app, abbr, _ in APPS]
        sets += [(net, app, abbr, nets[(app, net)]) for net, _ in NETS if net != "fast4g"
                 for app, abbr, _ in APPS if nets[(app, net)]]
        sets += [(WIFI[0], app, abbr, load_net(app, WIFI[0])) for app, abbr, _ in APPS if load_net(app, WIFI[0])]
        for net, app, abbr, rows in sets:
            for c, r in rows.items():
                row = [net, app, abbr, c, NAMES.get(c, c), "yes" if c == f"pl-{best[app]}" else ""]
                row.append(r["n"])
                for k in keys[1:]:
                    row += [r.get(f"{k}_{s}", "") for s in ("mean", "std", "median", "ci95")]
                out.writerow(row)
    print(f"[done] {OUT_DIR / '正式实验结果.md'}; runs per config: {n_runs}; final: {best}")


if __name__ == "__main__":
    main()
