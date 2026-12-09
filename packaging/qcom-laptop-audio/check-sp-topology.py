#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""Check a decoded AudioReach topology (alsatplg -d) for speaker protection.

  check-sp-topology.py BOARDS.TSV BOARD DECODED.conf

For a board whose speakers are not "off" in boards.tsv:
- every data path into a WSA/WSA2 CODEC_DMA_SINK passes a speaker protection
  module (0x070010E2) that requires calibration (token 277);
- every such SP module has exactly one VI module (0x070010E3, token 277)
  whose control link (278-283) points at it with intent 0x08001204 on the
  0x80000000 control ports, and whose speaker count (284) is the board's;
- each VI module is fed only by a WSA/WSA2 CODEC_DMA_SOURCE;
- the VI subgraph has a tap to a capture FE that is S32_LE only with
  2 x speakers channels;
- the modules that require calibration are exactly the topology instance ids
  of the board's sp_map (the calibration file carries records for those).
For a board marked "off" the topology must not contain speaker protection
modules (nothing would provide their calibration). Exit 1 with the reasons
on any failure."""
import re
import sys

MODULE_ID_SP = 0x070010E2
MODULE_ID_SP_VI = 0x070010E3
MODULE_ID_CODEC_DMA_SINK = 0x07001023
MODULE_ID_CODEC_DMA_SOURCE = 0x07001024
WSA_IF_TYPES = {2, 7}  # LPAIF_INTF_TYPE_WSA, LPAIF_INTF_TYPE_WSA2
INTENT_ID_SP = 0x08001204
SP_CTRL_PORT = 0x80000000
TKN_DAI_INDEX = 1
TKN_MODULE_ID = 200
TKN_IID = 201
TKN_HW_IF_TYPE = 251
TKN_CAL_REQUIRED = 277
TKN_CTRL_SRC_PORT = 278
TKN_CTRL_DST_IID = 279
TKN_CTRL_DST_PORT = 280
TKN_CTRL_INTENT = 281
TKN_SP_NUM_SPEAKERS = 284
DST_IID_TOKENS = (209, 212, 215, 218, 221, 224, 227, 230)


def section(text, name):
    m = re.search(rf"^{name} \{{\n(.*?)^\}}", text, re.M | re.S)
    return m.group(1) if m else ""


def parse(text):
    """-> modules {iid: {token: value, 'widget': name}}, pcm caps, route lines"""
    modules = {}
    tuples = section(text, "SectionVendorTuples")
    for name, body in re.findall(r"^\t'([^']+)' \{\n(.*?)^\t\}", tuples, re.M | re.S):
        values = {int(t): int(v) for t, v in re.findall(r"^\t\t\t\ttoken(\d+) (\d+)$", body, re.M)}
        if TKN_IID in values and TKN_MODULE_ID in values:
            iid = values[TKN_IID]
            if iid in modules:
                raise SystemExit(f"instance id {iid:#x} used twice")
            values["widget"] = re.sub(r":tuple\d+$", "", name)
            modules[iid] = values
    caps = {}
    for name, body in re.findall(r"^\t'([^']+)' \{\n(.*?)^\t\}", section(text, "SectionPCMCapabilities"),
                                 re.M | re.S):
        caps[name] = dict(re.findall(r"^\t\t(\w+) (.+)$", body, re.M))
    lines = re.findall(r"'([^',]+), ([^',]*), ([^',]+)'", section(text, "SectionGraph"))
    return modules, caps, lines


def edges(modules):
    out = {iid: set() for iid in modules}
    into = {iid: set() for iid in modules}
    for iid, m in modules.items():
        for tkn in DST_IID_TOKENS:
            dst = m.get(tkn, 0)
            if dst:
                out[iid].add(dst)
                into.setdefault(dst, set()).add(iid)
    return out, into


def unprotected_entries(sink, into, blocked):
    """Modules with no input link (data from outside: an FE, another
    subgraph) that reach sink without passing a module in blocked."""
    seen, stack, found = {sink}, [sink], []
    while stack:
        iid = stack.pop()
        if not into.get(iid):
            found.append(iid)
        for src in into.get(iid, ()):
            if src not in blocked and src not in seen:
                seen.add(src)
                stack.append(src)
    return found


def upstream(iid, into):
    seen, stack = set(), [iid]
    while stack:
        for src in into.get(stack.pop(), ()):
            if src not in seen:
                seen.add(src)
                stack.append(src)
    return seen


def board_row(path, board):
    with open(path, encoding="utf-8") as f:
        for line in f:
            if line.startswith("#") or not line.strip():
                continue
            cols = line.rstrip("\n").split("\t")
            if cols[0].rsplit("/", 1)[-1].removesuffix(".m4") == board:
                return cols
    raise SystemExit(f"{path}: no row for {board}")


def check(modules, caps, lines, speakers, amps, sp_map):
    bad = []
    sps = {i: m for i, m in modules.items() if m[TKN_MODULE_ID] == MODULE_ID_SP}
    vis = {i: m for i, m in modules.items() if m[TKN_MODULE_ID] == MODULE_ID_SP_VI}
    cal = {i for i, m in modules.items() if m.get(TKN_CAL_REQUIRED)}
    if speakers == "off":
        if sps or vis or cal:
            bad.append("speakers off but the topology has speaker protection modules")
        return bad

    out, into = edges(modules)
    for iid, m in modules.items():
        for dst in out[iid]:
            if dst not in modules:
                bad.append(f"{m['widget']}: links to missing module {dst:#x}")
    protected = {i for i, m in sps.items() if m.get(TKN_CAL_REQUIRED) == 1}
    sinks = [i for i, m in modules.items()
             if m[TKN_MODULE_ID] == MODULE_ID_CODEC_DMA_SINK and m.get(TKN_HW_IF_TYPE) in WSA_IF_TYPES]
    if not sinks:
        bad.append("no WSA codec DMA sink")
    for sink in sinks:
        for entry in unprotected_entries(sink, into, protected):
            bad.append(f"{modules[sink]['widget']}: reachable from {modules.get(entry, {}).get('widget', hex(entry))}"
                       " without speaker protection")

    for sp in sorted(protected):
        links = [v for v, m in vis.items() if m.get(TKN_CTRL_DST_IID) == sp]
        if len(links) != 1:
            bad.append(f"{sps[sp]['widget']}: {len(links)} VI modules link to it, want 1")
            continue
        vi = vis[links[0]]
        name = vi["widget"]
        if vi.get(TKN_CAL_REQUIRED) != 1:
            bad.append(f"{name}: does not require calibration")
        if vi.get(TKN_CTRL_INTENT) != INTENT_ID_SP or vi.get(TKN_CTRL_SRC_PORT) != SP_CTRL_PORT \
                or vi.get(TKN_CTRL_DST_PORT) != SP_CTRL_PORT:
            bad.append(f"{name}: control link is not SP intent {INTENT_ID_SP:#x} on ports {SP_CTRL_PORT:#x}")
        if vi.get(TKN_SP_NUM_SPEAKERS) != amps:
            bad.append(f"{name}: {vi.get(TKN_SP_NUM_SPEAKERS)} speakers, board has {amps}")
        feeds = upstream(links[0], into)
        sources = [i for i in feeds if not into.get(i)]
        if not sources or any(modules[i][TKN_MODULE_ID] != MODULE_ID_CODEC_DMA_SOURCE
                              or modules[i].get(TKN_HW_IF_TYPE) not in WSA_IF_TYPES for i in sources):
            bad.append(f"{name}: not fed only by a WSA codec DMA source")
        # The tap: an FE capture route from a module of the VI subgraph.
        dai = vi.get(TKN_DAI_INDEX)
        widgets = {m["widget"] for m in modules.values() if m.get(TKN_DAI_INDEX) == dai}
        fes = {s.removesuffix(" Mixer") for s, _, src in lines if src in widgets and s.endswith(" Mixer")}
        if len(fes) != 1:
            bad.append(f"{name}: {len(fes)} capture FEs tap the VI subgraph, want 1")
        for fe in fes:
            c = caps.get(f"{fe} Capture")
            want = str(2 * amps)
            if not c or c.get("formats") != "'S32_LE'" or c.get("channels_min") != want \
                    or c.get("channels_max") != want:
                bad.append(f"{fe} Capture: VI tap must be S32_LE {want} ch, is {c}")
    for v, m in vis.items():
        if m.get(TKN_CTRL_DST_IID) not in protected:
            bad.append(f"{m['widget']}: links to {m.get(TKN_CTRL_DST_IID, 0):#x}, not a protected SP")

    want = {}
    for item in sp_map.split(","):
        _, mid, tiid = (int(x, 0) for x in item.split(":"))
        want[tiid] = mid
    for tiid, mid in want.items():
        if modules.get(tiid, {}).get(TKN_MODULE_ID) != mid:
            bad.append(f"sp_map: topology iid {tiid:#x} is not module {mid:#x}")
    if cal != set(want):
        bad.append(f"calibrated modules {sorted(map(hex, cal))} != sp_map {sorted(map(hex, want))}")
    return bad


def main(argv):
    if len(argv) != 4:
        raise SystemExit(__doc__)
    cols = board_row(argv[1], argv[2])
    if len(cols) != 10:
        raise SystemExit(f"{argv[1]}: {argv[2]} has {len(cols)} columns, want 10")
    speakers, sp_map = cols[2], cols[7]
    amps = int(cols[3]) if cols[3].isdigit() else 0
    with open(argv[3], encoding="utf-8") as f:
        modules, caps, lines = parse(f.read())
    bad = check(modules, caps, lines, speakers, amps, sp_map)
    if bad:
        raise SystemExit("\n".join(f"{argv[3]}: {b}" for b in bad))
    print(f"{argv[3]}: speaker protection topology checks pass ({argv[2]}, speakers {speakers})")


if __name__ == "__main__":
    main(sys.argv)
