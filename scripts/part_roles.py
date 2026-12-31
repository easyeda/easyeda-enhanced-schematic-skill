"""Central policy for ambiguous designators. Unknown roles never exempt generic R/C."""
import re


def is_rc(designator):
    """Conservative fallback for resistor/capacitor networks and section suffixes."""
    return bool(isinstance(designator, str) and
                re.fullmatch(r"(?:[RC][NAP]?|RES|CAP)[_-]?\d+(?:[._-]\d+)?(?:[._-]?[A-Z]\d*)?",
                             designator.strip(), re.I))


def _role(ref, plan):
    return plan.get("parts", {}).get(ref, {}).get("role")


def _cn(ref):
    return isinstance(ref, str) and bool(re.fullmatch(r"CN[_-]?\d+[A-Z]?", ref, re.I))


def connector_exceptions(plan):
    """Only the ambiguous CN prefix can be resolved away from automatic RC detection."""
    return sorted(ref for ref in plan.get("parts", {})
                  if _cn(ref) and _role(ref, plan) == "connector" and ref not in plan.get("rc", {}))


def is_passive(ref, plan):
    if ref in plan.get("rc", {}) or _role(ref, plan) in ("resistor", "capacitor"):
        return True
    return is_rc(ref) and not (_cn(ref) and _role(ref, plan) == "connector")


def is_connector(ref, plan):
    if is_passive(ref, plan):
        return False
    return (_role(ref, plan) == "connector" or
            bool(re.fullmatch(r"(?:J|JP|P|CON|CONN|HDR|TP|PORT)\d+[A-Z]?", ref, re.I)))
