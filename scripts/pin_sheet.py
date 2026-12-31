"""独立单页编译的完整公开接口。无需手写坐标、底层图元或网表。

build(job, output, parts_dir="parts") 一次生成原生导入文件和同名 .intent.json。
job 可以是设计字典或它的文件路径。output 是工作区尚不存在的文件名。
compile_sheet(job, parts_dir="parts") 只在内存中返回 (drawing, intent, stats)。
改版时读原设计字典，只更新变化的行，另存新文件。库几何与符号自动沿用。

job 必填 title、rails、blocks、links。可选 subtitle、note、returns、paper、autoGroup。
blocks 每项必填 title、parts，可选 columns、note。parts 元素为 [位号, 库编号, 显示值, 脚表, 可选角度]。
脚表优先用真实脚号为键的字典。连接名用短字符串，空脚填 "-"。
links 元素为 ["根位号.脚号", [支路位号, 库编号, 显示值, 远端网络, 可选近端脚号], ...]。
同一行向外串联，不同行可共享起点。近端继承起点网络。所有普通双端阻容都写入 links。
独立新图可设置 autoGroup=True，超距时优化按键、指示、接口或电源支路的实线接入点，并核对电路不变。
"""

import json
from pathlib import Path

from pin_layout import (
    Design,
    check,
    draft_checks,
    group_strokes,
    layout,
    load_json,
    regroup,
    relieve_banks,
    relieve_channels,
    same_circuit,
)
from pin_rules import electrical, interface_review

__all__ = [
    "build",
    "compile_sheet",
    "Design",
    "check",
    "draft_checks",
    "layout",
    "load_json",
    "group_strokes",
    "same_circuit",
]


def compile_sheet(job, parts_dir="parts"):
    g = Design(job, parts_dir)
    intent = g.intent()
    issues = electrical(intent["devices"], g.rails, g.returns)
    interface = interface_review(intent["devices"], g.rails, g.returns)
    issues.extend(item for item in interface if item.get("blocking"))
    check(not issues, "Circuit review: " + json.dumps(issues, ensure_ascii=False))
    out, paper = layout(g)
    longest, far = draft_checks(g, out)
    if far and job.get("autoGroup") is True:
        best = None
        loss = (len(far), longest)
        for method in (regroup, relieve_banks, relieve_channels):
            alternative = method(job, g, far)
            if alternative is None:
                continue
            candidate, moved = alternative
            try:
                doc2, intent2, stats2 = compile_sheet(candidate, parts_dir)
            except ValueError:
                pass  # Invalid layout or insufficient paper. Keep the original pin plan.
            else:
                check(same_circuit(intent, intent2), "Grouping changed an electrical assignment")
                rank = (len(stats2["routeReview"]), stats2["maxWire"])
                if rank < loss:
                    stats2["regrouped"] = moved
                    loss, best = rank, (doc2, intent2, stats2)
                    if not rank[0]:
                        break
        if best is not None:
            return best
    return (
        out,
        intent,
        dict(
            paper=paper,
            parts=len(g.devices),
            nets=len(g.frequency),
            wires=len(out["wires"]),
            anchored=len(g.proofs),
            maxWire=longest,
            routeReview=far,
            interfaceReview=interface,
            onePinNets=g.singles,
        ),
    )


def build(job, output, parts_dir="parts"):
    if isinstance(job, (str, Path)):
        job = load_json(job)
    doc, intent, stats = compile_sheet(job, parts_dir)
    path = Path(output)
    side = path.with_suffix(".intent.json")
    check(path != side and not path.exists() and not side.exists(), "Choose a fresh output filename")
    for target in (path, side):
        check(
            not target.resolve().is_relative_to(Path(__file__).resolve().parents[1]), "Output inside skill"
        )
    for p, obj in ((side, intent), (path, doc)):
        with p.open("x", encoding="utf8") as f:
            json.dump(obj, f, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return dict(file=str(path), intent=str(side), **stats)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job")
    parser.add_argument("output")
    parser.add_argument("--parts-dir", default="parts")
    args = parser.parse_args()
    print(json.dumps(build(args.job, args.output, args.parts_dir), ensure_ascii=False))
