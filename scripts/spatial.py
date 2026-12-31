"""Conservative box filtering. Exact tests and their input order stay with the caller."""
from math import floor, isfinite


def bounds(rect):
    return (rect["x"], rect["top"] - rect["height"],
            rect["x"] + rect["width"], rect["top"])


# Use one bit per item in the current snapshot. An item spanning a bin boundary
# is registered on both sides, but returned once, in the original order.
class BoxIndex:
    __slots__ = ("items", "cols", "rows", "all_items")
    def __init__(self, items):
        self.items = items
        cols, rows = {}, {}
        self.cols, self.rows = cols, rows
        self.all_items = (1 << len(items))-1
        for index, item in enumerate(items):
            a,b,c,d = item["box"]
            x, y, u, v = floor(a/64), floor(b/64), floor(c/64), floor(d/64)
            if max(u-x, v-y)>256:
                # An oversized annotation must never drop out of consideration.
                self.cols = self.rows = None
                return
            bit = 1 << index
            for slot in range(x, u+1):
                cols[slot] = cols.get(slot, 0) | bit
            for slot in range(y, v+1):
                rows[slot] = rows.get(slot, 0) | bit

    def select(self, a, b, c, d):
        if self.cols is None or not isfinite(a+c+b+d):
            return self.items
        x, y, u, v = floor(a/64), floor(b/64), floor(c/64), floor(d/64)
        if max(u-x, v-y)>256:
            return self.items
        cols = self.cols
        mask = cols.get(x, 0)
        if x!=u:
            for slot in range(x+1, u+1):
                mask |= cols.get(slot, 0)
        if not mask:
            return ()
        rows = self.rows
        row = rows.get(y, 0)
        if y!=v:
            for slot in range(y+1, v+1):
                row |= rows.get(slot, 0)
        mask &= row
        if not mask:
            return ()
        if mask == self.all_items:
            return self.items
        result = []
        items = self.items
        while mask:
            bit = mask & -mask
            result.append(items[bit.bit_length()-1])
            mask ^= bit
        return result


def selector(items, requests):
    # Small lists are faster to scan. Avoid excessive bitsets on sparse outliers.
    if 48 <= len(items) <= 16384 and requests >= 10:
        return BoxIndex(items).select
    return None
