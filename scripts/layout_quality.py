"""Compare already-feasible drawings. Scores never authorize schematic changes."""
from collections import Counter, defaultdict

from physical_review import OUT
from route_grid import GRID, BEND_COST, dist


def measure(trees, parts, proofs):
    """Return observable costs in drawing units. Lower is better for the same plan."""
    bends = segments = length = branches = rotated = 0
    for tree in trees:
        marker = tree["marker"]
        for line in tree["lines"]:
            segments += len(line)-1
            bends += len(line)-2  # unbranched() has already removed straight splits
            length += sum(dist(p,q) for p,q in zip(line,line[1:]))
        if marker["kind"]=="label":
            branches += int(len(tree["lines"])>1 and not marker.get("inline"))
            rotated += int(bool(marker.get("rotation")))
    pins = {(c["designator"],p["number"]): p for c in parts.values() for p in c["pins"]}
    lane_offsets = defaultdict(Counter)
    positions = defaultdict(list)
    off_axis = 0
    for proof in proofs:
        hop = proof["hops"][-1]
        ref, terminal = hop["start"]
        a = pins[ref,terminal]
        b = pins[tuple(hop["end"])]
        u,v = OUT[a["side"]]
        dx,dy = b["x"]-a["x"], b["y"]-a["y"]
        along,cross = u*dx+v*dy, u*dy-v*dx
        if OUT[b["side"]]==(-u,-v) and (cross or along<=0):
            off_axis += 1
        key = ref,a["side"],b["side"]
        lane_offsets[key][round(along/GRID)] += 1
        positions[key].append((u*a["y"]-v*a["x"],along,cross))
    # Compare only peers with the same pin orientation on the same IC side.
    uneven = stepped = 0
    for key,counts in lane_offsets.items():
        rows = sorted(positions[key])
        # Equal-pitch, perpendicular parts may need a deliberately stepped
        # fan. Distinguish a regular fan from arbitrary offsets.
        steps = {(b[0]-a[0],b[1]-a[1],b[2]-a[2]) for a,b in zip(rows,rows[1:])}
        if (len(rows)>=3 and len(steps)==1 and key[1] in ("left","right") and
                key[2] in ("top","bottom") and
                all(dx>0 and abs(dy) in (GRID,2*GRID) and dc==0 for dx,dy,dc in steps)):
            stepped += 1
        else:
            uneven += sum(counts.values())-max(counts.values())
    # Soft costs are equivalent lengths. They apply only to complete candidates.
    cost = length + BEND_COST*bends + 55*branches + 25*rotated + 30*off_axis + 15*uneven
    return dict(wireLength=round(length,4), bends=bends, segments=segments,
                extraLabelBranches=branches, rotatedLabels=rotated, offAxisRc=off_axis,
                unevenRcOffsets=uneven, steppedRcGroups=stepped, cost=round(cost,4))


def rank(batch):
    q = batch["quality"]
    return (q["cost"], q["bends"], len(batch["moves"]), len(batch["attributes"]))


def clean(batch):
    q = batch["quality"]
    return not any(q[k] for k in ("extraLabelBranches","rotatedLabels","offAxisRc","unevenRcOffsets"))
