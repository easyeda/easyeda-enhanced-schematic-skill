"""Conservative circuit consistency checks for a declared single-sheet design."""

import re
from collections import defaultdict
from math import isclose


def passive_quantity(value, family):
    val = str(value or "").strip().replace("μ", "u").replace("µ", "u")
    if family == "R":
        decimal = re.fullmatch(r"(\d+)([RrKkM])(\d+)\s*(?:[Ωω]|[Oo][Hh][Mm]s?)?", val)
        if decimal:
            whole, scale, fraction = decimal.groups()
            return float(whole + "." + fraction) * {"R": 1, "K": 1000, "M": 1000000}[scale.upper()]
    match = re.fullmatch(
        r"(\d+(?:\.\d+)?|\.\d+)\s*([pnumkKM]?)(?:([ΩωFfRr]|[Oo][Hh][Mm]s?))?(?:\s+[/±\d].*)?", val
    )
    if not match:
        return None
    n, p, u = match.groups()
    if family == "C" and (u or "").upper() != "F":
        return None
    if family == "R" and u and u.upper() == "F":
        return None
    if not p and not u:
        return None
    return float(n) * {"p": 1e-12, "n": 1e-9, "u": 1e-6, "m": 1e-3, "": 1, "k": 1e3, "K": 1e3, "M": 1e6}[p]


def electrical(table, rails, returns):
    """Look for contradictions. Never infer a missing connection or alter a net."""
    findings = []

    def flag(code, ref, **extra):
        findings.append(dict(code=code, ref=ref, **extra))

    pins = defaultdict(list)
    ties = defaultdict(set)
    supplies = defaultdict(list)
    rails = set(rails)
    returns = set(returns)
    for r, item in table.items():
        nets = item["nets"]
        for n, signal in nets.items():
            if signal:
                pins[signal].append((r, n))
            name = item["pinNames"].get(n, "").strip().upper()
            if name and re.fullmatch(r"(?:VDD[A-Z]*|VCC[A-Z]*|AVDD|VBAT|AVCC)(?:_?\d+)?", name):
                supplies[name].append((r, n, signal))
                if signal in returns and re.fullmatch(r"(U|IC)\d+[A-Z]?", r.upper()):
                    flag("supply_pin_on_return", r, pin=n, name=name, net=signal)
            if signal in rails and re.fullmatch(r"(?:GND|AGND|DGND|PGND|VSS[A-Z]*|AVSS)(?:_?\d+)?", name):
                flag("return_pin_on_rail", r, pin=n, name=name, net=signal)
        if len(nets) != 2:
            continue
        family = r[0].upper()
        if re.fullmatch("[RC][_-]?[0-9]+[A-Z]?", r, re.I):
            val = passive_quantity(item.get("value"), family)
            stock = passive_quantity(item.get("nominal"), family)
            if val is not None and stock is not None and not isclose(val, stock, rel_tol=1e-6):
                flag("part_value_mismatch", r, shown=item["value"], selected=item["nominal"])
        if re.fullmatch(r"(?:R|FB|F)[_-]?\d+[A-Z]?", r, re.I) and all(nets.values()):
            a, b = nets.values()
            ties[a].add(b)
            ties[b].add(a)
    for r, item in table.items():
        nets = item["nets"]
        if len(nets) != 2:
            continue
        if re.fullmatch(r"(?:FB|BEAD)[_-]?\d+[A-Z]?", r, re.I):
            for n, signal in nets.items():
                if not signal:
                    continue
                peers = [x for x, p in pins[signal] if x != r]
                if peers and all(re.fullmatch(r"(?:C|CAP)[_-]?\d+[A-Z]?", q, re.I) for q in peers):
                    # A filter with just shunt capacitors on its far side powers no pin.
                    targets = [a + "." + b for a, b, net in supplies[signal.upper()] if net != signal]
                    flag(
                        "bead_only_feeds_capacitors",
                        r,
                        net=signal,
                        pin=n,
                        loads=peers,
                        otherSupplyPins=targets,
                    )
        description = " ".join(str(item.get(key) or "") for key in ("value", "mpn"))
        if re.fullmatch(r"LED[_-]?\d+[A-Z]?", r, re.I) or (
            re.fullmatch(r"D[_-]?\d+[A-Z]?", r, re.I) and re.search(r"LED|发光|指示灯", description, re.I)
        ):
            sides = {name.upper(): nets[pin] for pin, name in item["pinNames"].items()}
            anode = sides.get("A") or sides.get("+")
            cathode = sides.get("K") or sides.get("C") or sides.get("-")
            if not anode or not cathode:
                continue
            if (
                anode in returns
                and cathode in rails | set(n for x in rails for n in ties[x])
                or cathode in rails
                and anode in set(n for x in returns for n in ties[x])
            ):
                flag("check_indicator_polarity", r, anode=anode, cathode=cathode)
    return findings


def interface_review(table, rails, returns):
    """Conservative connector-side reminders. Never infer integrated device features."""
    findings = []
    returns = set(returns)
    rails = set(rails)
    low = defaultdict(set)
    resistors = defaultdict(list)
    shunts = defaultdict(float)
    feeds = defaultdict(set)

    for ref, part in table.items():
        nets = part["nets"]
        names = part.get("pinNames", {})
        if len(nets) == 2 and all(nets.values()):
            family = ref[0].upper()
            value = passive_quantity(part.get("nominal"), family)
            if value is None:
                value = passive_quantity(part.get("value"), family)
            a, b = nets.values()
            # Only trace unswitched passive links for nominal input capacitance.
            # Do not merge nets, bypass regulators, or traverse signal resistors.
            is_series = re.fullmatch(r"(?:F|FU|FUSE|PTC|FB)[_-]?\d+[A-Z]?", ref, re.I)
            is_strap = value == 0 and re.fullmatch(r"R[_-]?\d+[A-Z]?", ref, re.I)
            if (is_series or is_strap) and a != b and not {a, b} & returns:
                feeds[a].add(b)
                feeds[b].add(a)
            if value is not None and re.fullmatch(r"R[_-]?\d+[A-Z]?", ref, re.I):
                resistors[a].append((value, b))
                resistors[b].append((value, a))
                if value <= 100 and not {a, b} & (rails | returns):
                    low[a].add(b)
                    low[b].add(a)
            if value is not None and re.fullmatch(r"C[_-]?\d+[A-Z]?", ref, re.I):
                if (a in returns) != (b in returns):
                    shunts[b if a in returns else a] += value
        # Repeated channel names on feed-through protection parts are hints
        # for tracing only. The actual netlist is never joined or modified.
        channels = defaultdict(set)
        for n, name in names.items():
            if nets.get(n) and re.fullmatch(r"I/?O\d+", name.upper()):
                channels[name.upper()].add(nets[n])
        for pair in channels.values():
            if len(pair) == 2 and not pair & (rails | returns):
                a, b = pair
                low[a].add(b)
                low[b].add(a)

    def reachable(start, graph=low):
        todo = sorted(start)
        seen = set()
        while todo:
            x = todo.pop()
            if x in seen:
                continue
            seen.add(x)
            todo.extend(sorted(graph[x] - seen))
        return seen

    def has_bias(start, resistance, direction):
        return any(
            isclose(value, resistance, rel_tol=0.01) and other in direction
            for net in reachable(start)
            for value, other in resistors[net]
        )

    def check_device_bias(dp, dm):
        # Only an identified FS transceiver with its own data pins actually
        # connected to this port qualifies for a mandatory external pull-up.
        # Other MCU families and alternate functions retain advisory review.
        plus_path, minus_path = reachable(dp), reachable(dm)
        result = []
        for unit, device in table.items():
            model = str(device.get("mpn", "")).strip().upper()
            if not re.match(r"^STM32F10[23](?:[A-Z0-9-]|$)", model):
                continue
            assigned = {
                name.strip().upper().split("/")[0]: (pin, device["nets"].get(pin))
                for pin, name in device.get("pinNames", {}).items()
            }
            if not {"PA11", "PA12"} <= set(assigned):
                continue
            pin, positive = assigned["PA12"]
            _, negative = assigned["PA11"]
            if not positive or not negative or positive in rails | returns or negative in rails | returns:
                continue
            if positive in minus_path and negative in plus_path:
                result.append(
                    dict(code="usb_data_polarity", controller=unit, dp="PA12", dm="PA11", blocking=True)
                )
                continue
            if positive not in plus_path or negative not in minus_path:
                continue
            candidates = {
                out
                for x in plus_path
                for value, out in resistors[x]
                if isclose(value, 1500, rel_tol=0.01) and out not in (plus_path | minus_path | returns)
            }
            valid = set()
            for candidate in candidates:
                text = candidate.upper().strip("+ ")
                label = re.fullmatch(r"(?:VCC|VDD)?(\d+)(?:[.V](\d+))?V?", text)
                if label:
                    voltage = float(label[1] + "." + (label[2] or "0"))
                    if 3 <= voltage <= 3.6:
                        valid.add(candidate)
                elif text not in ("VBUS", "USB_VBUS", "VIN_5V"):
                    valid.add(candidate)
            if not valid:
                result.append(
                    dict(
                        code="fs_external_Dplus_pullup_required",
                        controller=unit,
                        pin=pin,
                        net=positive,
                        ohms=1500,
                        biasVoltage="3.0..3.6 V",
                        blocking=True,
                    )
                )
            elif not valid & rails:
                result.append(dict(code="verify_switched_Dplus_bias", controller=unit, nets=sorted(valid)))
        return result

    for ref, part in table.items():
        groups = defaultdict(list)
        for n, name in part.get("pinNames", {}).items():
            key = name.strip().upper().replace("USB_", "").replace(" ", "")
            if re.fullmatch(r"D(?:P|\+)[12]?", key):
                key = "DP"
            elif re.fullmatch(r"D(?:N|M|-)[12]?", key):
                key = "DM"
            groups[key].append(part["nets"].get(n))
        if re.fullmatch(r"(?:U|IC)\d+", ref, re.I) and len(part["nets"]) > 3:
            unused = [
                n
                for n, label in part.get("pinNames", {}).items()
                if not part["nets"].get(n)
                and re.fullmatch(
                    r"(?:VDD[A-Z]*|AVDD|VCC[A-Z]*|VBAT|VSS[A-Z]*|GND|AGND|DGND)(?:_?\d+)?",
                    label.strip(),
                    re.I,
                )
            ]
            if unused:
                findings.append(dict(ref=ref, code="check_unconnected_supply_pins", pins=unused))
        if re.fullmatch(r"(?:X|Y|XTAL)[_-]?\d+", ref, re.I) and len(part["nets"]) == 2:
            if any(x and x not in returns for x in groups["GND"]):
                findings.append(dict(ref=ref, code="check_crystal_terminal_named_ground"))
        has_cc = bool(groups["CC1"] and groups["CC2"])
        if not (has_cc or (groups["VBUS"] and groups["DP"] and groups["DM"])):
            continue

        def remind(code, **facts):
            findings.append(dict(ref=ref, code=code, **facts))

        plus, minus = (set(groups[k]) - {None} for k in ("DP", "DM"))
        if has_cc:
            a, b = groups["CC1"][0], groups["CC2"][0]
            if not a or not b or a == b:
                remind("check_separate_CC1_CC2")
            elif not all(has_bias([net], 5100, returns) for net in (a, b)):
                remind("check_CC_controller_or_sink_Rd")
        if plus or minus:
            if not plus or not minus or plus & minus:
                remind("check_USB_data_pair")
            elif any(len(set(groups[k])) > 1 for k in ("DP", "DM")):
                remind("check_USB_reversible_data_contacts")
            status = check_device_bias(plus, minus)
            findings.extend(dict(ref=ref, **row) for row in status)
            if plus and not status and not has_bias(plus, 1500, rails):
                remind("check_FS_device_Dplus_1k5_or_integrated_bias", nets=sorted(plus))
        for net in sorted(x for x in set(groups["VBUS"]) if x and x not in returns):
            extra = sorted(x for x in reachable([net], feeds) if x != net and shunts.get(x, 0) > 0)
            direct = shunts.get(net, 0)
            total = direct + sum(shunts[x] for x in extra)
            if total > 10.00001e-6:
                info = dict(net=net, direct_uF=round(direct * 1e6, 3))
                if extra:
                    info.update(
                        passive_uF=round((total - direct) * 1e6, 3),
                        total_uF=round(total * 1e6, 3),
                        otherNets=extra,
                    )
                remind("check_VBUS_inrush", **info)
    return findings
