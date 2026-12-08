#!/usr/bin/env python3
"""convert_netlist_verif - convert a GF180MCU (gf180mcu_fd_sc_mcu7t5v0) gate-level netlist into a netlist of the primitives BUF NOT AND OR XOR DFF, usable by masking security verification tools SILVER, VERICA and MATCHI.

usage:  python3 convert_netlist_verif.py NETLIST.v
output: NETLIST.conv.v and NETLIST.conv.json (same hierarchy as the input)

The top module is the one no other module instantiates. Library cells are inlined following their Liberty function, muxes become NOT/AND/OR, buffers/clock buffers/delay cells become wires, tie cells constants (propagated across the hierarchy), fill/endcap/tap/antenna cells are removed. Cells and modules without a primitive equivalent (clock gates, latches, tristates, IO pads, IP macros) are kept as black boxes. Asynchronous set/reset pins must be inactive constants. Every run proves the output formally equivalent to the input (module by module, flip-flops matched 1:1); the run fails otherwise. Requires Yosys (native recommended for large designs; set $YOSYS to choose a binary).
"""
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zlib
from collections import Counter, defaultdict
from dataclasses import dataclass, field

PHYSICAL = "physical"      # no logic outputs (fill, endcap, tap, antenna) -> removed

TIE = "tie"                # constant outputs -> constants

IDENTITY = "identity"      # single output equal to one input (buf, clkbuf, dly) -> wire

COMB = "comb"              # combinational, decomposed into 2-input gates

FF = "ff"                  # posedge flip-flop, possibly with scan mux and async set/reset

NEG_FF = "neg_ff"          # negedge flip-flop                       -> unsupported

LATCH = "latch"            # latch                                   -> unsupported

TRISTATE = "tristate"      # three_state outputs                     -> unsupported

NOFUNC = "nofunc"          # output without a function (ICG, keeper) -> unsupported

SUPPORTED = {PHYSICAL, TIE, IDENTITY, COMB, FF}

@dataclass
class Pin:
    name: str
    direction: str = ""
    function: str = ""
    three_state: str = ""

@dataclass
class Cell:
    name: str
    pins: dict = field(default_factory=dict)
    ff: dict = None
    latch: dict = None
    cls: str = ""
    note: str = ""

    @property
    def inputs(self):
        return [p for p in self.pins.values() if p.direction == "input"]

    @property
    def outputs(self):
        return [p for p in self.pins.values() if p.direction in ("output", "inout")]

    @property
    def async_pins(self):
        """Input pins appearing in ff clear/preset expressions."""
        if not self.ff:
            return []
        expr = " ".join(self.ff.get(k, "") for k in ("clear", "preset"))
        return [p.name for p in self.inputs if re.search(rf"\b{re.escape(p.name)}\b", expr)]

    @property
    def clock_pin(self):
        if not self.ff:
            return None
        m = re.search(r"[A-Za-z_]\w*", self.ff.get("clocked_on", ""))
        return m.group(0) if m else None

def _strip(v):
    v = v.strip()
    if len(v) >= 2 and v[0] == '"' and v[-1] == '"':
        v = v[1:-1]
    return v.strip()

def _skip(text, i):
    depth = 1
    while depth and i < len(text):
        c = text[i]
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
        i += 1
    return i

_GROUP = re.compile(r"\s*([A-Za-z_]\w*)\s*\(([^)]*)\)\s*\{")

_ATTR = re.compile(r"\s*([A-Za-z_]\w*)\s*:\s*((?:\"[^\"]*\")|[^;]*);")

_CATTR = re.compile(r"\s*([A-Za-z_]\w*)\s*\(([^)]*)\)\s*;")

def _parse_group(text, i, sink):
    """Parse group body from i (after '{'); sink(kind, arg, attrs, children)."""
    attrs, children = {}, []
    n = len(text)
    while i < n:
        while i < n and text[i] in " \t\r\n":
            i += 1
        if i >= n:
            break
        if text[i] == "}":
            return i + 1, attrs, children
        g = _GROUP.match(text, i)
        if g:
            kind = g.group(1)
            if kind in ("cell", "pin", "ff", "latch", "bus", "bundle", "library"):
                i, a, ch = _parse_group(text, g.end(), sink)
                children.append((kind, _strip(g.group(2)), a, ch))
            else:
                i = _skip(text, g.end())
            continue
        a = _ATTR.match(text, i)
        if a:
            attrs[a.group(1)] = _strip(a.group(2))
            i = a.end()
            continue
        c = _CATTR.match(text, i)
        if c:
            i = c.end()
            continue
        i += 1
    return i, attrs, children

def read_liberty(path):
    text = open(path).read()
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S).replace("\\\n", " ")
    cells = {}
    for m in re.finditer(r"\bcell\s*\(\s*\"?(\w+)\"?\s*\)\s*\{", text):
        name = m.group(1)
        if name in cells:
            continue
        _, attrs, children = _parse_group(text, m.end(), None)
        cell = Cell(name)
        for kind, arg, a, _ in children:
            if kind == "pin":
                for pn in [x.strip().strip('"') for x in arg.split(",")]:
                    cell.pins[pn] = Pin(pn, a.get("direction", ""), a.get("function", ""),
                                        a.get("three_state", ""))
            elif kind == "ff":
                cell.ff = dict(a, _vars=arg)
            elif kind == "latch":
                cell.latch = dict(a, _vars=arg)
        classify(cell)
        cells[name] = cell
    return cells

def classify(cell):
    outs = cell.outputs
    if not outs:
        cell.cls, cell.note = PHYSICAL, "no outputs"
        return
    if any(p.three_state for p in outs):
        cell.cls, cell.note = TRISTATE, "three_state output"
        return
    if cell.latch:
        cell.cls, cell.note = LATCH, "latch group"
        return
    if any(not p.function for p in outs):
        cell.cls, cell.note = NOFUNC, "output without function (statetable/ICG/keeper)"
        return
    if cell.ff:
        clk = cell.ff.get("clocked_on", "").replace(" ", "")
        if clk.startswith("!") or clk.startswith("("):
            cell.cls, cell.note = NEG_FF, f"clocked_on {clk}"
            return
        cell.cls = FF
        notes = []
        if cell.async_pins:
            notes.append("async " + ",".join(cell.async_pins))
        ns_pins = set(re.findall(r"[A-Za-z_]\w*", cell.ff.get("next_state", "")))
        if len(ns_pins) > 1:
            notes.append("next_state " + cell.ff.get("next_state", ""))
        cell.note = "; ".join(notes)
        return
    funcs = [p.function.replace(" ", "") for p in outs]
    if all(f in ("0", "1", "1'b0", "1'b1") for f in funcs):
        cell.cls, cell.note = TIE, ",".join(funcs)
        return
    in_names = {p.name for p in cell.inputs}
    if len(outs) == 1 and funcs[0].strip("()") in in_names:
        cell.cls, cell.note = IDENTITY, f"{outs[0].name}={funcs[0]}"
        return
    cell.cls, cell.note = COMB, "; ".join(f"{p.name}={p.function}" for p in outs)

ONE = "00000000000000000000000000000001"

def load(path):
    with open(path) as f:
        return json.load(f)

def save(d, path):
    with open(path, "w") as f:
        json.dump(d, f, indent=1)

def is_true(attr):
    if attr is None:
        return False
    if isinstance(attr, int):
        return attr != 0
    s = str(attr)
    return s.strip("0") != "" and set(s) <= {"0", "1"}

def bit_names(mod):
    """bit -> preferred human-readable name 'net[i]' (public names first)."""
    names = {}
    for nn, info in sorted(mod.get("netnames", {}).items(),
                           key=lambda kv: (kv[1].get("hide_name", 0), len(kv[0]))):
        bits = info["bits"]
        for i, b in enumerate(bits):
            if isinstance(b, int) and b not in names:
                names[b] = nn if len(bits) == 1 else f"{nn}[{i}]"
    return names

def instances(design, top, user_modules):
    """Yield (path, module_name, cell_name, cell) for every cell, walking the
    user hierarchy from `top`. path is the dotted instance path of the parent."""
    stack = [(top, top)]
    while stack:
        path, mname = stack.pop()
        mod = design["modules"][mname]
        for cname, cell in mod.get("cells", {}).items():
            yield path, mname, cname, cell
            if cell["type"] in user_modules:
                stack.append((f"{path}.{cname}", cell["type"]))

def _big_stack():
    """Deep logic chains make some Yosys passes recurse deeply."""
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_STACK, (resource.RLIM_INFINITY, resource.RLIM_INFINITY))
    except (ValueError, OSError):
        pass

class YosysError(RuntimeError):
    pass

def yosys_bin():
    env = os.environ.get("YOSYS")
    if env:
        return env
    for b in ("yosys", "yowasp-yosys"):
        if shutil.which(b):
            return b
    raise YosysError("no yosys found (install yosys, or `pip install yowasp-yosys`, or set $YOSYS)")

def run_yosys(script, cwd, log=None):
    """Run a Yosys script (string). All paths in the script should be relative
    to `cwd` or absolute below it (yowasp-yosys only sees the cwd tree)."""
    fd, path = tempfile.mkstemp(suffix=".ys", dir=cwd)
    with os.fdopen(fd, "w") as f:
        f.write(script)
    try:
        cmd = [yosys_bin(), "-q"]
        if log:
            cmd += ["-l", log]
        cmd += ["-s", os.path.basename(path)]
        r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True,
                           preexec_fn=_big_stack)
        if r.returncode:
            msg = (r.stdout + r.stderr).strip().splitlines()
            raise YosysError("yosys failed:\n  " + "\n  ".join(msg[-15:]))
        return r.stdout
    finally:
        os.remove(path)

PRIM_BLACKBOX = """\
(* blackbox *) module BUF (input A, output Y); endmodule
(* blackbox *) module NOT (input A, output Y); endmodule
(* blackbox *) module AND (input A, input B, output Y); endmodule
(* blackbox *) module OR  (input A, input B, output Y); endmodule
(* blackbox *) module XOR (input A, input B, output Y); endmodule
(* blackbox *) module MUX (input A, input B, input S, output Y); endmodule
(* blackbox *) module DFF (input C, input D, output Q); endmodule
"""

PRIM_SIM = """\
module BUF (input A, output Y); assign Y = A; endmodule
module NOT (input A, output Y); assign Y = ~A; endmodule
module AND (input A, input B, output Y); assign Y = A & B; endmodule
module OR  (input A, input B, output Y); assign Y = A | B; endmodule
module XOR (input A, input B, output Y); assign Y = A ^ B; endmodule
module MUX (input A, input B, input S, output Y); assign Y = S ? B : A; endmodule
module DFF (input C, input D, output Q); reg q; always @(posedge C) q <= D; assign Q = q; endmodule
"""

_COMMON = r"""
module \$_BUF_  (input A, output Y);    BUF _TECHMAP_REPLACE_ (.A(A), .Y(Y)); endmodule
module \$_NOT_  (input A, output Y);    NOT _TECHMAP_REPLACE_ (.A(A), .Y(Y)); endmodule
module \$_AND_  (input A, B, output Y); AND _TECHMAP_REPLACE_ (.A(A), .B(B), .Y(Y)); endmodule
module \$_OR_   (input A, B, output Y); OR  _TECHMAP_REPLACE_ (.A(A), .B(B), .Y(Y)); endmodule
module \$_XOR_  (input A, B, output Y); XOR _TECHMAP_REPLACE_ (.A(A), .B(B), .Y(Y)); endmodule
module \$_NAND_ (input A, B, output Y); wire t; AND _TECHMAP_REPLACE_.a (.A(A), .B(B), .Y(t)); NOT _TECHMAP_REPLACE_ (.A(t), .Y(Y)); endmodule
module \$_NOR_  (input A, B, output Y); wire t; OR  _TECHMAP_REPLACE_.o (.A(A), .B(B), .Y(t)); NOT _TECHMAP_REPLACE_ (.A(t), .Y(Y)); endmodule
module \$_XNOR_ (input A, B, output Y); wire t; XOR _TECHMAP_REPLACE_.x (.A(A), .B(B), .Y(t)); NOT _TECHMAP_REPLACE_ (.A(t), .Y(Y)); endmodule
module \$_ANDNOT_ (input A, B, output Y); wire t; NOT _TECHMAP_REPLACE_.n (.A(B), .Y(t)); AND _TECHMAP_REPLACE_ (.A(A), .B(t), .Y(Y)); endmodule
module \$_ORNOT_  (input A, B, output Y); wire t; NOT _TECHMAP_REPLACE_.n (.A(B), .Y(t)); OR  _TECHMAP_REPLACE_ (.A(A), .B(t), .Y(Y)); endmodule
module \$_DFF_P_ (input C, D, output Q); DFF _TECHMAP_REPLACE_ (.C(C), .D(D), .Q(Q)); endmodule
"""

_MUX_GATES = r"""
module \$_MUX_ (input A, B, S, output Y);
  wire ns, a, b;
  NOT _TECHMAP_REPLACE_.ns (.A(S), .Y(ns));
  AND _TECHMAP_REPLACE_.a  (.A(A), .B(ns), .Y(a));
  AND _TECHMAP_REPLACE_.b  (.A(B), .B(S), .Y(b));
  OR  _TECHMAP_REPLACE_    (.A(a), .B(b), .Y(Y));
endmodule
"""

PRIM_MAP = _COMMON + _MUX_GATES


SPLIT_ANDNOT = r"""
module \$_ANDNOT_ (input A, B, output Y); wire t; \$_NOT_ n (.A(B), .Y(t)); \$_AND_ a (.A(A), .B(t), .Y(Y)); endmodule
module \$_ORNOT_  (input A, B, output Y); wire t; \$_NOT_ n (.A(B), .Y(t)); \$_OR_  o (.A(A), .B(t), .Y(Y)); endmodule
"""

def base_name(m):
    """'\\MSKreg$chip_top.a.b' -> 'MSKreg' (Yosys uniquified module names)."""
    return m.lstrip("\\").split("$", 1)[0]

def _inactive_value(cell, pin):
    expr = " ".join(cell.ff.get(k, "") for k in ("clear", "preset"))
    active_low = re.search(rf"!\s*\(?\s*{re.escape(pin)}\b", expr) is not None
    return "1" if active_low else "0"

class ConversionError(RuntimeError):
    pass

ONE_BIT = "00000000000000000000000000000001"
PRIMS = {"BUF", "NOT", "AND", "OR", "XOR", "MUX", "DFF"}

# logic-only Liberty of gf180mcu_fd_sc_mcu7t5v0 (229 cells), zlib + base64
LIBERTY = """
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
zo9f/g+x86IA
"""


class Converter:
    def __init__(self, netlist, out_prefix, work):
        self.netlist, self.out_prefix, self.work = netlist, out_prefix, work
        self.warnings = []
        self.stub_dirs = {}          # undefined module -> {pin: (dir, width)}
        self.unsup_used = set()      # library cells kept as black boxes

    def run(self):
        if not os.path.isfile(self.netlist):
            raise ConversionError(f"no such file: {self.netlist}")
        with open(os.path.join(self.work, "lib.lib"), "wb") as f:
            f.write(zlib.decompress(base64.b64decode(LIBERTY)))
        shutil.copy(self.netlist, os.path.join(self.work, "netlist.v"))
        self.libfile, self.netfile = "lib.lib", "netlist.v"
        self.cells = read_liberty(os.path.join(self.work, self.libfile))
        self._stage_a()
        self._stage_b()
        self._stage_c()
        self._stage_d()
        self._stage_e()
        self._write_output()
        return self

    def _write_output(self):
        self._w("prims_bb.v", PRIM_BLACKBOX)
        bbr = self._bb_reads()
        run_yosys(f"read_json c_named.json\nread_verilog -lib prims_bb.v\n{bbr}"
                  f"hierarchy -top {self._yid(self.top)}\nattrmap -remove convert_netlist_verif_src\n"
                  f"write_json out.json\nwrite_verilog -noattr out.v\n", cwd=self.work, log="f.log")
        for ext in ("json", "v"):
            shutil.copy(os.path.join(self.work, f"out.{ext}"), f"{self.out_prefix}.{ext}")
    def _w(self, name, text):
        with open(os.path.join(self.work, name), "w") as f:
            f.write(text)
        return name
    @staticmethod
    def _yid(name):
        """Module name as a Yosys command argument."""
        return name if name.startswith("\\") or name.startswith("$") else "\\" + name
    def _bb_reads(self):
        r = ""
        if self.stub_dirs:
            r += "read_verilog -lib bb_stubs.v\n"
        if self.unsup_used:
            r += "read_verilog -lib unsup_stubs.v\n"
        return r
    def _read_script(self, top_cmd, check):
        return (f"read_liberty -lib -ignore_miss_func {self.libfile}\n"
                + ("read_verilog -lib bb_stubs.v\n" if self.stub_dirs else "")
                + f"read_verilog -defer {self.netfile}\n"
                + f"hierarchy {'-check ' if check else ''}{top_cmd}\n")
    def _find_top(self):
        """The module no other module instantiates."""
        text = open(os.path.join(self.work, self.netfile)).read()
        defined = {x.lstrip("\\") for x in re.findall(r"^\s*module\s+(\\\S+|\w+)", text, re.M)}
        used = {x.lstrip("\\") for x in re.findall(r"(?:^|;)\s*(\\\S+|[A-Za-z_]\w*)\s+(?:\\\S+|\w+)\s*\(", text, re.M)
                if x not in ("module", "primitive", "macromodule")}
        tops = sorted(defined - used)
        if len(tops) != 1:
            raise ConversionError("cannot determine the top module; candidates: " + ", ".join(tops[:20]))
        return tops[0]
    def _stage_a(self):
        top = self._find_top()
        top_cmd = f"-top {self._yid(top)}"
        try:
            run_yosys(self._read_script(top_cmd, check=False) + "write_json a0.json\n",
                      cwd=self.work, log="a0.log")
        except YosysError as e:
            raise ConversionError(f"reading the netlist failed: {e}")
        d = load(os.path.join(self.work, "a0.json"))
        self.top = top
        self._infer_stubs(d)
        try:
            run_yosys(self._read_script(f"-top {self._yid(self.top)}", check=True)
                      + "write_json a.json\n", cwd=self.work, log="a.log")
        except YosysError as e:
            hint = ""
            if re.search(r"VDD|VSS|VNW|VPW", str(e)):
                hint = ("\nhint: this looks like a powered netlist; use the unpowered one "
                        "(LibreLane final/nl/*.v, not final/pnl).")
            raise ConversionError(f"reading the netlist failed: {e}{hint}")
        self.d = load(os.path.join(self.work, "a.json"))
    def _infer_stubs(self, d):
        """Undefined modules (IO pads, IP macros): infer each pin's direction from
        connectivity. A pin is an input if all its bits are driven by something
        else (cell output, module input/inout port, constant, or an already
        inferred output); otherwise it is an output."""
        mods = d["modules"]
        undefined = defaultdict(list)   # type -> [(module, cell)]
        for m, mod in mods.items():
            for cn, cell in mod.get("cells", {}).items():
                if cell["type"] not in mods and not cell["type"].startswith("$"):
                    undefined[cell["type"]].append((m, cell))
        if not undefined:
            return
        driven = {}
        for m, mod in mods.items():
            s = set()
            for p in mod.get("ports", {}).values():
                if p["direction"] in ("input", "inout"):
                    s.update(b for b in p["bits"] if isinstance(b, int))
            for cell in mod.get("cells", {}).values():
                for p, bits in cell["connections"].items():
                    if cell.get("port_directions", {}).get(p) == "output":
                        s.update(b for b in bits if isinstance(b, int))
            driven[m] = s
        dirs = {t: {} for t in undefined}   # also macros without any connection
        for _ in range(3):   # later passes see the outputs inferred before
            for t, insts in undefined.items():
                for m, cell in insts:
                    for p, bits in cell["connections"].items():
                        if dirs[t].get(p, ("",))[0] == "output":
                            continue
                        ints = [b for b in bits if isinstance(b, int)]
                        if any(b not in driven[m] for b in ints):
                            dirs[t][p] = ("output", len(bits))
                        else:
                            dirs[t][p] = ("input", len(bits))
            for t, insts in undefined.items():
                for m, cell in insts:
                    for p, bits in cell["connections"].items():
                        if dirs[t][p][0] == "output":
                            driven[m].update(b for b in bits if isinstance(b, int))
        self.stub_dirs = dict(dirs)
        lines = []
        for t, pins in sorted(self.stub_dirs.items()):
            decl = ", ".join(f"{d_} {'[%d:0] ' % (w - 1) if w > 1 else ''}{p}"
                             for p, (d_, w) in sorted(pins.items()))
            lines.append(f"(* blackbox *) module {self._vid(t)} ({decl}); endmodule")
        self._w("bb_stubs.v", "\n".join(lines) + "\n")
        self.warnings.append(
            "undefined modules kept as black boxes, port directions inferred from connectivity: " + "; ".join(
                f"`{t}` ({', '.join(f'{p}:{d_[0]}' for p, d_ in sorted(pins.items()))})"
                for t, pins in sorted(self.stub_dirs.items())))
    @staticmethod
    def _vid(name):
        name = name.lstrip("\\")
        return name if re.fullmatch(r"[A-Za-z_]\w*", name) else "\\" + name + " "
    def _stage_b(self):
        d, cells = self.d, self.cells
        mods = d["modules"]
        is_bb = lambda m: is_true(mods[m].get("attributes", {}).get("blackbox"))  # noqa: E731
        self.user = {m for m in mods if not is_bb(m) and m not in cells}

        # ---- inventory
        inv, blackboxed = Counter(), defaultdict(list)
        for path, mname, cname, cell in instances(d, self.top, self.user):
            t = cell["type"]
            if t in self.user:
                continue
            inv[t] += 1
            if t in cells and cells[t].cls not in SUPPORTED:
                blackboxed[t].append(f"{path}.{cname}")
                self.unsup_used.add(t)
            elif t not in cells and not t.startswith("$"):
                blackboxed[t].append(f"{path}.{cname}")
        self.blackboxed = blackboxed
        if self.unsup_used:
            stubs = []
            for t in sorted(self.unsup_used):
                c = cells[t]
                decl = ", ".join(f"{'input' if p.direction == 'input' else 'output'} {p.name}"
                                 for p in c.pins.values())
                stubs.append(f"(* blackbox *) module {t} ({decl}); endmodule")
            self._w("unsup_stubs.v", "\n".join(stubs) + "\n")

        const = {m: {} for m in self.user}

        # ---- constant propagation through tie/identity cells and hierarchy
        def val(m, b):
            if isinstance(b, str):
                return b if b in ("0", "1") else None
            return const[m].get(b)

        changed = True
        while changed:
            changed = False
            portvals = defaultdict(list)
            for m in self.user:
                for cname, cell in mods[m].get("cells", {}).items():
                    t, conn = cell["type"], cell["connections"]
                    c = cells.get(t)
                    if c and c.cls == TIE:
                        for p in c.outputs:
                            v = "1" if "1" in p.function.split("'")[-1] else "0"
                            for b in conn.get(p.name, []):
                                if isinstance(b, int) and const[m].get(b) != v:
                                    const[m][b] = v
                                    changed = True
                    elif c and c.cls == IDENTITY:
                        o = c.outputs[0]
                        src = o.function.strip("() ")
                        for bi, bo in zip(conn.get(src, []), conn.get(o.name, [])):
                            v = val(m, bi)
                            if v is not None and isinstance(bo, int) and const[m].get(bo) != v:
                                const[m][bo] = v
                                changed = True
                    elif t in self.user:
                        for p, bits in conn.items():
                            if cell.get("port_directions", {}).get(p) == "input":
                                for i, b in enumerate(bits):
                                    portvals[(t, p, i)].append(val(m, b))
            for (t, p, i), vs in portvals.items():
                if vs and all(v is not None for v in vs) and len(set(vs)) == 1:
                    b = mods[t]["ports"][p]["bits"][i]
                    if isinstance(b, int) and const[t].get(b) != vs[0]:
                        const[t][b] = vs[0]
                        changed = True

        # ---- substitute constants on cell inputs, check async pins
        for m in self.user:
            names = None
            for cname, cell in list(mods[m].get("cells", {}).items()):
                t = cell["type"]
                c = cells.get(t)
                if c and c.cls == PHYSICAL:
                    del mods[m]["cells"][cname]
                    continue
                dirs = cell.get("port_directions", {})
                for p, bits in cell["connections"].items():
                    if dirs.get(p) == "input":
                        cell["connections"][p] = [val(m, b) or b for b in bits]
                if c and c.cls == FF:
                    for p in c.async_pins:
                        inactive = _inactive_value(c, p)
                        b = cell["connections"][p][0]
                        v = val(m, b)
                        if v == inactive:
                            continue
                        names = names or bit_names(mods[m])
                        where = f"{m}/{cname}.{p}"
                        if v is not None:
                            raise ConversionError(f"{where} is constantly ACTIVE ({v}); the flop "
                                                  f"is permanently set/reset")
                        raise ConversionError(
                            f"async set/reset {where} is driven by net '{names.get(b, b)}', "
                            f"which is not a constant (the tools have no async reset)")
        dead = []
        for m in self.user:
            used = set()
            for p in mods[m]["ports"].values():
                if p["direction"] in ("output", "inout"):
                    used.update(b for b in p["bits"] if isinstance(b, int))
            for cell in mods[m]["cells"].values():
                for p, bits in cell["connections"].items():
                    if cell.get("port_directions", {}).get(p) != "output":
                        used.update(b for b in bits if isinstance(b, int))
            for cname, cell in mods[m]["cells"].items():
                c = cells.get(cell["type"])
                if c and c.cls in (COMB, FF, IDENTITY):
                    outs = [b for p in c.outputs for b in cell["connections"].get(p.name, [])]
                    if outs and not any(b in used for b in outs if isinstance(b, int)):
                        dead.append(f"{m}/{cname} ({cell['type']})")
        if dead:
            self.warnings.append(f"{len(dead)} library cells drive nothing and are removed by the "
                                 f"conversion (they are still in silicon; check them separately if they combine shares): " + ", ".join(f"`{x}`" for x in dead[:20])
                                 + (" ..." if len(dead) > 20 else ""))
        # black-box and user-module instances must survive dead-logic removal
        for m in self.user:
            for cell in mods[m]["cells"].values():
                t = cell["type"]
                if t in self.user or t not in cells or cells[t].cls not in SUPPORTED:
                    cell.setdefault("attributes", {})["keep"] = ONE_BIT
        for t in list(mods):
            if t not in self.user:
                del mods[t]
        save(d, os.path.join(self.work, "b.json"))
    def _stage_c(self):
        self._w("prims_bb.v", PRIM_BLACKBOX)
        self._w("map_target.v", PRIM_MAP)
        self._w("split_andnot.v", SPLIT_ANDNOT)
        run_yosys(f"""
read_json b.json
setattr -mod -set convert_netlist_verif_user 1 *
{self._bb_reads()}setattr -mod -set keep 1 A:blackbox
setattr -mod -set keep 1 A:convert_netlist_verif_user
read_liberty -nooverwrite -ignore_miss_func {self.libfile}
hierarchy -top {self._yid(self.top)}
setattr -mod -set keep_hierarchy 1 A:convert_netlist_verif_user
flatten
setattr -mod -unset keep_hierarchy -unset convert_netlist_verif_user *
simplemap
techmap -map split_andnot.v
opt_expr
opt_dff -nodffe -nosdff
opt_expr
opt_dff -nodffe -nosdff
opt_expr
opt_dff -nodffe -nosdff
opt_clean
write_json c_pre.json
""", cwd=self.work, log="c.log")
        pre = load(os.path.join(self.work, "c_pre.json"))
        bad = defaultdict(list)
        ok = {"$_DFF_P_", "$_NOT_", "$_AND_", "$_OR_", "$_XOR_", "$_NAND_", "$_NOR_", "$_XNOR_",
              "$_ANDNOT_", "$_ORNOT_", "$_MUX_", "$_BUF_", "$scopeinfo"}
        for m, mod in pre["modules"].items():
            if is_true(mod.get("attributes", {}).get("blackbox")):
                continue
            for cname, cell in mod.get("cells", {}).items():
                t = cell["type"]
                if t not in ok and t not in pre["modules"]:
                    bad[t].append(f"{m}/{self._origin(cname)}")
        if bad:
            expl = {"$_DFF_N_": "flop on an inverted clock (odd number of clock inverters, "
                                "or a negedge cell)",
                    "$_DFF_PN0_": "async reset still active-capable", "$_DFF_PN1_": "async set",
                    "$_DFF_PP0_": "async reset", "$_DFF_PP1_": "async set",
                    "$_DFFSR_PNN_": "async set+reset", "$_DFFSR_PPP_": "async set+reset"}
            raise ConversionError("constructs without a primitive equivalent remain:\n  " + "\n  ".join(
                f"{t} ({expl.get(t, 'unsupported')}): {', '.join(v[:8])}" for t, v in bad.items()))
        run_yosys(f"""
read_json c_pre.json
read_verilog -lib prims_bb.v
techmap -map map_target.v
opt_clean
setattr -mod -unset keep *
setattr -unset keep c:*
write_json c.json
""", cwd=self.work, log="c2.log")
        self.c = load(os.path.join(self.work, "c.json"))
    @staticmethod
    def _origin(cname):
        """Library-cell instance a flattened cell came from:
        '$flatten\\i_chip_core.driver._12_.$auto$liberty...' -> 'i_chip_core.driver._12_'.
        Instance names may contain dots (escaped identifiers); the cell-internal
        part always starts with '.$'."""
        if cname.startswith("$flatten\\"):
            rest = cname[len("$flatten\\"):]
            i = rest.find(".$")
            return rest[:i] if i >= 0 else rest
        return cname
    def _stage_d(self):
        d = self.c
        allmods = d["modules"]
        self.bbmods = {m for m, v in allmods.items() if is_true(v.get("attributes", {}).get("blackbox"))
                       and m not in PRIMS}
        mods = {m: v for m, v in allmods.items()
                if not is_true(v.get("attributes", {}).get("blackbox"))}
        keep_name = set(mods) | self.bbmods
        # ---- readable cell names: <original instance>__<k>
        for m, mod in mods.items():
            scopes = {c for c, cell in mod.get("cells", {}).items() if cell["type"] == "$scopeinfo"}
            owners = Counter()
            for nn, info in mod["netnames"].items():
                for b in info["bits"]:
                    owners[b if isinstance(b, int) else None] += 1
            for nn in list(mod["netnames"]):
                head = nn.rsplit(".", 1)[0] if "." in nn else None
                if head in scopes and all(isinstance(b, int) and owners[b] > 1
                                          for b in mod["netnames"][nn]["bits"]):
                    for b in mod["netnames"][nn]["bits"]:
                        owners[b] -= 1
                    del mod["netnames"][nn]
            used, newcells = Counter(), {}
            for cname, cell in mod.get("cells", {}).items():
                if cell["type"] == "$scopeinfo":
                    continue
                if cell["type"] in keep_name:
                    newcells[cname] = cell
                    continue
                o = self._origin(cname)
                if o.startswith("$"):
                    o = "g"
                used[o] += 1
                cell.setdefault("attributes", {})["convert_netlist_verif_src"] = o
                newcells[f"{o}__{used[o]}"] = cell
            mod["cells"] = newcells
        self.mods = mods
        for m in [m for m, v in d["modules"].items()
                  if is_true(v.get("attributes", {}).get("blackbox"))]:
            del d["modules"][m]
        save(d, os.path.join(self.work, "c_named.json"))
    def _stage_e(self):
        """Compositional sequential equivalence with register correspondence.
        Every user module is checked on its own: reference (input module, library
        cells inlined with their Liberty function) vs output module. Flip-flops,
        black boxes and submodule instances are cut on both sides (their outputs
        become primary inputs, their inputs primary outputs, named after the
        instance; flops after the library cell they come from) and the remaining
        combinational logic is proven equivalent with SAT, which is complete.
        Equivalence of every module with identical cuts implies equivalence of
        the whole hierarchy. Modules are checked in batches to bound memory."""
        self._w("prims_sim.v", PRIM_SIM)
        self._w("dff_keep.v", "module DFF (input C, D, output Q); "
                "\\$_DFF_P_ _TECHMAP_REPLACE_ (.C(C), .D(D), .Q(Q)); endmodule\n")
        ck = load(os.path.join(self.work, "c_named.json"))
        for m, mod in ck["modules"].items():
            mod.setdefault("attributes", {})["keep_hierarchy"] = ONE_BIT
            for cell in mod.get("cells", {}).values():
                if cell["type"] in self.bbmods or cell["type"] in ck["modules"]:
                    cell.setdefault("attributes", {})["keep"] = ONE_BIT
        save(ck, os.path.join(self.work, "c_named_keep.json"))
        top = self._yid(self.top)
        run_yosys(f"""
read_json b.json
setattr -mod -set keep_hierarchy 1 *
{self._bb_reads()}read_liberty -nooverwrite -ignore_miss_func {self.libfile}
hierarchy -top {top}
flatten
simplemap
techmap -map split_andnot.v
opt_expr
opt_dff -nodffe -nosdff
opt_expr
opt_dff -nodffe -nosdff
opt_clean
write_json eq_gold.json
""", cwd=self.work, log="equiv_gold.log")
        run_yosys(f"""
read_json c_named_keep.json
{self._bb_reads()}techmap -map dff_keep.v t:DFF
read_verilog prims_sim.v
hierarchy -top {top}
flatten
proc
opt_clean
write_json eq_gate.json
""", cwd=self.work, log="equiv_gate.log")
        sides = {s_: load(os.path.join(self.work, f"eq_{s_}.json"))["modules"] for s_ in ("gold", "gate")}
        user = [m for m in sides["gate"] if m in self.mods]
        cut = {"gold": {}, "gate": {}}
        tot = Counter()
        for side in ("gold", "gate"):
            mods = sides[side]
            for m in user:
                mod = mods.get(m)
                if mod is None:
                    raise ConversionError(f"equivalence: module {m} missing on the {side} side")
                ports = {}
                for pn, pi in mod["ports"].items():
                    ports["p$" + pn] = pi
                keys, n = set(), Counter()
                for cname, cell in list(mod["cells"].items()):
                    t = cell["type"]
                    if t in ("$_DFF_P_", "$dff"):
                        if t == "$dff" and cell["parameters"].get("CLK_POLARITY") not in (1, "1", ONE_BIT):
                            raise ConversionError(f"equivalence: unexpected negedge flop {m}/{cname}")
                        key = "ff$" + self._ff_key(cname, cell)
                        if key + "$q" in keys:
                            raise ConversionError(f"equivalence: two {side} flops map to {m}/{key}")
                        for suf, pin, dr in (("$q", "Q", "input"), ("$d", "D", "output"),
                                             ("$c", "C", "output")):
                            ports[key + suf] = {"direction": dr, "bits": cell["connections"][pin][:1]}
                            keys.add(key + suf)
                        n["ff"] += 1
                        del mod["cells"][cname]
                    elif t in mods and t not in ("$_DFF_P_",):
                        kind = "inst" if t in self.mods else "bb"
                        key = f"{kind}$" + self._inst_key(cname)
                        for p, bits in cell["connections"].items():
                            dr = cell.get("port_directions", {}).get(p, "input")
                            for i, b in enumerate(bits):
                                ports[f"{key}.{p}[{i}]"] = {"direction": "input" if dr == "output"
                                                            else "output", "bits": [b]}
                        n[kind] += 1
                        del mod["cells"][cname]
                    elif t.startswith("$_DFF") or t.startswith("$adff") or t.startswith("$_DLATCH"):
                        raise ConversionError(f"equivalence: {side} still has {t} ({m}/{cname})")
                mod["ports"] = {re.sub(r"[^\w.$\[\]]", "_", k): v for k, v in ports.items()}
                mod["attributes"] = {}
                cut[side][m] = (mod, n)
                tot[side + "_ff"] += n["ff"]
                tot[side + "_bb"] += n["bb"]
        bad = [m for m in user if cut["gold"][m][1] != cut["gate"][m][1]
               or set(cut["gold"][m][0]["ports"]) != set(cut["gate"][m][0]["ports"])]
        if bad:
            m = bad[0]
            a, b = set(cut["gold"][m][0]["ports"]), set(cut["gate"][m][0]["ports"])
            raise ConversionError(f"equivalence: cut points differ in {len(bad)} modules, e.g. {m}: "
                                  f"only in input {sorted(a - b)[:6]}, only in output {sorted(b - a)[:6]}")
        nprim_dff = sum(1 for mod in self.mods.values() for c in mod["cells"].values() if c["type"] == "DFF")
        if tot["gate_ff"] != nprim_dff or tot["gold_ff"] != nprim_dff:
            raise ConversionError(f"equivalence setup: {tot['gold_ff']}/{tot['gate_ff']} flops cut, "
                                  f"expected {nprim_dff}")
        # batches of modules, merged into one module pair per batch (disjoint bit ranges)
        proven = total = 0
        batch, size, bi = [], 0, 0

        def flush(batch, bi):
            for side in ("gold", "gate"):
                merged = {"attributes": {}, "ports": {}, "cells": {}, "netnames": {}}
                off = 2
                for k, m in enumerate(batch):
                    mod = cut[side][m][0]
                    mx = max([b for v in mod["ports"].values() for b in v["bits"] if isinstance(b, int)]
                             + [b for c in mod["cells"].values() for bits in c["connections"].values()
                                for b in bits if isinstance(b, int)] + [0])
                    rb = lambda bits: [b + off if isinstance(b, int) else b for b in bits]  # noqa: E731
                    for pn, pi in mod["ports"].items():
                        merged["ports"][f"m{k}${pn}"] = {"direction": pi["direction"], "bits": rb(pi["bits"])}
                    for cn, c in mod["cells"].items():
                        c = dict(c)
                        c["connections"] = {p: rb(b) for p, b in c["connections"].items()}
                        merged["cells"][f"m{k}${cn}"] = c
                    off += mx + 1
                save({"modules": {f"convert_netlist_verif_{side}": merged}},
                        os.path.join(self.work, f"eq_{side}_b{bi}.json"))
            try:
                run_yosys(f"""
read_json eq_gold_b{bi}.json
read_json eq_gate_b{bi}.json
equiv_make convert_netlist_verif_gold convert_netlist_verif_gate convert_netlist_verif_equiv
hierarchy -top convert_netlist_verif_equiv
equiv_simple
equiv_status -assert
""", cwd=self.work, log=f"equiv_b{bi}.log")
            except YosysError as e:
                raise ConversionError("FORMAL EQUIVALENCE CHECK FAILED - the converted netlist does "
                                      f"not match the input (modules {batch[:3]}..., see "
                                      f"work/equiv_b{bi}.log):\n{e}")
            log = open(os.path.join(self.work, f"equiv_b{bi}.log")).read()
            mm = re.search(r"Found (\d+) \$equiv cells.*?Of those cells (\d+) are proven", log, re.S)
            return (int(mm.group(2)), int(mm.group(1))) if mm else (0, 0)

        for m in user:
            batch.append(m)
            size += len(cut["gold"][m][0]["cells"])
            if size > 60000:
                p_, t_ = flush(batch, bi)
                proven += p_
                total += t_
                batch, size, bi = [], 0, bi + 1
        if batch:
            p_, t_ = flush(batch, bi)
            proven += p_
            total += t_
        if proven != total:
            raise ConversionError(f"FORMAL EQUIVALENCE CHECK FAILED: {total - proven} points unproven")
        self.equiv_msg = (f"{len(user)} modules checked individually; {tot['gate_ff']} flip-flops "
                          f"matched 1:1 to their source cells"
                          + (f", {tot['gate_bb']} black boxes matched" if tot['gate_bb'] else "")
                          + f"; {proven}/{total} equivalence points proven (incl. flop clock pins)")
    @staticmethod
    def _ff_key(cname, cell):
        """Origin of a flattened flop: hierarchy path + library-cell instance.
        input side : '$flatten\\u0.$flatten\\_261_.$auto$liberty...' -> 'u0._261_'
        output side: 'u0._261___4' (DFF primitive kept its name)       -> 'u0._261_'"""
        if cname.startswith("$flatten\\"):        # input side
            rest = cname[len("$flatten\\"):]
            i = rest.find(".$")
            return rest[:i] if i >= 0 else rest
        src = cell.get("attributes", {}).get("convert_netlist_verif_src")
        if isinstance(src, str) and src and not set(src) <= {"0", "1"}:
            return src                                      # output side, recorded origin
        return re.sub(r"__\d+$", "", cname.lstrip("\\"))   # output side, from the name
    @staticmethod
    def _inst_key(cname):
        return cname.replace("$flatten\\", "").replace("\\", "")


def main():
    if len(sys.argv) != 2 or sys.argv[1].startswith("-"):
        print(__doc__.strip().split("\n\n")[0] + "\n\nusage: python3 convert_netlist_verif.py NETLIST.v")
        return 1
    src = sys.argv[1]
    prefix = re.sub(r"(\.nl)?\.s?v$", "", src) + ".conv"
    work = tempfile.mkdtemp(prefix="convert_netlist_verif_")
    try:
        c = Converter(src, prefix, work).run()
    except (ConversionError, YosysError) as e:
        print(f"convert_netlist_verif: error: {e}", file=sys.stderr)
        print(f"(intermediate files kept in {work})", file=sys.stderr)
        return 2
    for w in c.warnings:
        print("warning:", w)
    print(f"top: {c.top}; black boxes: {sum(len(v) for v in c.blackboxed.values())}; {c.equiv_msg}")
    print(f"wrote {prefix}.v and {prefix}.json")
    shutil.rmtree(work, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
