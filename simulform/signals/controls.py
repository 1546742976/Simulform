"""Only offer manual settings used by the chosen circuit or geometry source."""

from __future__ import annotations


def inactive(model, values, *, routed=False, network=None):
    """Read categorical settings only. Also usable while a user edits numbers."""
    attached = network is not None
    v = values
    skip = set()
    if model in {"eye", "usb", "ethernet", "ddr", "pcie", "hdmi"}:
        if routed or attached:
            skip.update(("length_mm", "er_eff", "z0", "rdc"))
        if attached:
            skip.update(("ac_loss", "tan_d"))
            if network.nports != 4 or network.order:
                skip.add("pin_order")
            if network.placeholder:
                skip.update(("rs", "rl"))
        else:
            skip.update(("delay_override", "pin_order"))
        if not routed:
            skip.update(("pair_mode", "resolution"))
        if v.get("pair_mode") == "single":
            skip.add("resolution")
    if model == "tdr":
        if routed:
            skip.update(("length_mm", "er_eff", "z0"))
        if v["load"] != "resistor":
            skip.add("rl")
    if model in {"xtalk", "skew"}:
        if v["termination"] != "fixed":
            skip.update(("rs", "rl"))
        if routed:
            skip.update(
                ("geometry", "length_mm", "height_mm", "width_mm", "upper_mm", "er", "copper_um", "gap_mm")
            )
        if v["geometry"] != "stripline":
            skip.add("upper_mm")
    if model in {"dipole", "array"} and v["element"] != "custom":
        skip.add("length")
    if model == "patch":
        if v["geometry"] == "manual":
            skip.update(("pad", "reference"))
        else:
            skip.update(("board_x", "board_y", "feed", "width", "length"))
        if v["geometry"] == "board":
            skip.update(("er", "height"))
        if v["solver"] != "openems":
            skip.update(("mesh", "boundary", "layers", "decay"))
        if v["observe"] != "fixed":
            skip.add("hz")
    if model == "rfline":
        if routed:
            skip.update(
                (
                    "kind",
                    "rho",
                    "reference",
                    "length_mm",
                    "width_mm",
                    "h_mm",
                    "top_mm",
                    "copper_um",
                    "er",
                    "impedance",
                    "launch_mm",
                )
            )
        else:
            skip.update(("via_l", "via_c"))
            if v["kind"] in ("stripline", "ideal"):
                skip.update(("launch_mm", "steps", "reference"))
            elif v["reference"] == "trl":
                skip.add("zref")
            elif v["steps"] == "off":
                skip.add("launch_mm")
            if v["kind"] == "ideal":
                skip.add("h_mm")
                if v["loss"] not in ("both", "copper"):
                    skip.update(("width_mm", "copper_um"))
        if v["kind"] != "stripline":
            skip.add("top_mm")
        if v["kind"] != "ideal":
            skip.add("impedance")
        if v["loss"] not in ("both", "copper"):
            skip.update(("rough_um", "rho"))
        if v["loss"] not in ("both", "dielectric"):
            skip.update(("tand", "f_ref"))
        if v["disp"] != "wide" or v.get("tand") == 0:
            skip.add("f_ref")
    if model in {"touchstone", "rfmatch"} and attached:
        skip.update(("start", "stop", "axis", "count", "r_load", "l_load", "c_load", "ref_filter", "fc"))
    if model == "touchstone":
        from .rf_circuits import transmission_only

        single = attached and network.nports == 1
        if not single:
            skip.add("role")
        else:
            skip.update(("in_port", "out_port", "mode", "pairs"))
            forward = v["role"] == "forward" or v["role"] == "auto" and transmission_only(network)
            if forward:
                skip.add("new_ref")
            else:
                skip.add("delay_out")
        if attached and network.placeholder:
            skip.add("new_ref")
        if v["mode"] != "mixed":
            skip.add("pairs")
    if model == "rfmatch":
        if v["method"] != "manual":
            skip.update(("se_kind", "pa_kind", "location"))
        elif v["se_kind"] == "wire" or v["pa_kind"] == "open":
            skip.add("location")
            if v["se_kind"] == "wire" and v["pa_kind"] == "open":
                skip.add("quality")
        for prefix in ("se", "pa"):
            for kind in ("L", "C"):
                if v["method"] != "manual" or v[prefix + "_kind"] != kind:
                    skip.add(prefix + "_" + kind.lower())
    return skip


# Retain the user's draft in hidden editors, but do not pass an incompatible
# old port/geometry option to a solver after switching files or line types.
EXCLUSIVE = {
    "rfline": {"launch_mm", "reference"},
    "touchstone": {"out_port", "in_port", "mode", "role", "new_ref", "delay_out"},
}
