#!/usr/bin/env python3
"""Put the synthesis hierarchy back into a flat LibreLane post-layout netlist.

    reconstruct_hierarchy.py build SYNTH_JSON FINAL_NL_V OUT_V
    reconstruct_hierarchy.py check FINAL_NL_V SYNTH_JSON FLAT_JSON
    reconstruct_hierarchy.py equiv GOLD.conv.json GATE.conv.json [YOSYS]

build:

SYNTH_JSON   the synthesis netlist (chip_top.nl.v) read into Yosys and written
             as JSON, so cell names are the ones OpenROAD kept
FINAL_NL_V   the flat post-layout netlist (final/nl/chip_top.nl.v)
OUT_V        hierarchical post-layout netlist: the synthesis modules and ports,
             filled with the post-layout cells

Every post-layout cell goes into the module instance named by its path prefix
(OpenROAD names flattened cells <inst>/<inst>/.../<cell>, and names the cells it
inserts after the instance it inserts them in). Each port bit of each instance
is bound to the post-layout net that crosses the instance boundary and carries
the port's signal, identified through the synthesis cells on the port's
synthesis net. To give every signal one crossing net and every module its
synthesis interface back, three kinds of place-and-route edits are undone; none
changes the function, and none matters to SILVER, VERICA or MATCHI after
conversion (which turns buffers into wires and propagates constants):
  - buffers and delay cells it inserted (design/timing repair, clock tree,
    hold fixing) become wires: their trees cross instance boundaries on
    several nets per signal;
  - synthesis buffers it removed are put back (on a module port, removal
    merged the input and output nets);
  - synthesis tie cells are put back in their own modules, driving all their
    loads again, in place of the one-tie-per-load cells OpenROAD made (these
    are named after their load, which would move a constant that reaches a
    module through a port into that module).
Physical-only cells (fill, decap, tap, endcap, antenna diodes, pad corners)
are dropped. Cells resized by place-and-route keep their new size, and cells
whose equivalent inputs it swapped (A1/A2 of an xor2, ...) keep the swap.

check:

FLAT_JSON is the rebuilt netlist after Yosys `hierarchy; flatten`. It must be
the post-layout netlist again: the same cells with the same types (sizes) and
the same connectivity (identical partition of all cell pins and top-level ports
into nets), up to exactly the edits build undoes: buffers inserted or removed
by place-and-route count as wires, and tie cells as the constants they drive.

equiv:

For every module present in both: same ports, same flip-flops (by name), same
submodule/black-box instances (by name and type); then every port output,
flip-flop D input and instance input is proven equal as a function of the port
inputs, flip-flop Q outputs and instance outputs (Yosys equiv_make/equiv_simple).
This shows each module, gadgets included, computes exactly what it did after
synthesis, with the same registers and the same interface.
"""
import collections
import json
import os
import re
import subprocess
import sys
import tempfile

ID = r'(?:\\\S+\s|[A-Za-z_][\w$]*)'


def parse(path):
    text = open(path).read()
    m = re.search(r'\bmodule\s+(\S+)\s*\((.*?)\);', text, re.S)
    top = m.group(1)
    body = text[m.end():text.rindex('endmodule')]
    ports = {}
    wires = {}
    cells = {}
    # split into statements at ';' (escaped names never contain ';' here)
    for st in body.split(';'):
        st = st.strip()
        if not st:
            continue
        kw = st.split(None, 1)[0]
        if kw in ('input', 'output', 'inout', 'wire'):
            mm = re.match(r'(\w+)\s*(\[(\d+):(\d+)\])?\s*(.*)$', st, re.S)
            name = mm.group(5).strip()
            rng = (int(mm.group(3)), int(mm.group(4))) if mm.group(2) else None
            (ports if kw != 'wire' else wires)[name] = (kw, rng)
            continue
        if kw == 'assign':
            raise SystemExit('assign statements not supported: ' + st[:100])
        mm = re.match(r'(\S+)\s+(\\\S+|\S+)\s*\((.*)\)\s*$', st, re.S)
        if not mm:
            raise SystemExit('cannot parse: ' + st[:200])
        ctype, name, conns = mm.groups()
        name = name[1:] if name.startswith('\\') else name
        pins = {}
        for pm in re.finditer(r'\.(\w+)\s*\(\s*(.*?)\s*\)\s*(?=,|$)', conns, re.S):
            e = pm.group(2).strip()
            if e == '':
                continue
            if e.startswith('{'):
                raise SystemExit('concatenation not supported: ' + name)
            if e.startswith('\\'):
                e = e[1:].strip()
            pins[pm.group(1)] = e
        cells[name] = (ctype, pins)
    return top, ports, wires, cells


PHYSICAL = re.compile(r'__(fill|fillcap|filltie|endcap|antenna|cor|dvdd|dvss)')
IDENT = re.compile(r'__(buf|clkbuf|dly[a-d])_\d+$')     # Z = I


class UF:
    def __init__(self):
        self.p = {}

    def find(self, x):
        p = self.p
        while p.get(x, x) != x:
            p[x] = p.get(p[x], p[x])
            x = p[x]
        return x

    def union(self, a, b):
        a, b = self.find(a), self.find(b)
        if a != b:
            self.p[a] = b


def vid(name):
    return name if re.fullmatch(r'[A-Za-z_][A-Za-z0-9_$]*', name) else '\\' + name + ' '


def main(synth_json, final_v, out_v):
    S = json.load(open(synth_json))['modules']
    usermods = {n for n, m in S.items() if 'blackbox' not in m['attributes']}
    used = {c['type'] for n in usermods for c in S[n]['cells'].values()}
    tops = sorted(usermods - used)
    assert len(tops) == 1, f'top module not unique: {tops[:5]}'
    top = tops[0]

    # ---- synthesis instance tree and synthesis flat nets
    inst = {}                    # path -> module
    def walk(m, p):
        inst[p] = m
        for cn, c in S[m]['cells'].items():
            if c['type'] in usermods:
                walk(c['type'], f'{p}/{cn}' if p else cn)
    walk(top, '')
    mods_used = collections.Counter(inst.values())
    assert max(mods_used.values()) == 1, 'synthesis netlist is not uniquified'

    suf = UF()
    leaf_on = collections.defaultdict(list)     # synth node -> [(cell, pin)]
    synleaf = {}
    const_at = []                               # (synth node, '0'/'1')
    for p, m in inst.items():
        for cn, c in S[m]['cells'].items():
            if c['type'] in usermods:
                cp = f'{p}/{cn}' if p else cn
                for q, bits in c['connections'].items():
                    for pb, cb in zip(bits, S[c['type']]['ports'][q]['bits']):
                        if isinstance(pb, int):
                            suf.union((p, pb), (cp, cb))
                        elif pb in ('0', '1'):
                            const_at.append(((cp, cb), pb))
            else:
                full = f'{p}/{cn}' if p else cn
                synleaf[full] = c['type']
                for q, bits in c['connections'].items():
                    for b in bits:
                        if isinstance(b, int):
                            leaf_on[(p, b)].append((full, q))
                tie = re.search(r'__tie([lh])$', c['type'])
                if tie:
                    for q, bits in c['connections'].items():
                        if isinstance(bits[0], int):
                            const_at.append(((p, bits[0]), '0' if tie.group(1) == 'l' else '1'))
    syn_ev = collections.defaultdict(list)
    for node, lst in leaf_on.items():
        syn_ev[suf.find(node)].extend(lst)
    syn_const = {suf.find(node): v for node, v in const_at}

    problems = []
    # ---- post-layout netlist
    ftop, fports, _, fcells = parse(final_v)
    assert ftop == top
    dropped = collections.Counter()
    cells = {}
    for n, (t, pins) in fcells.items():
        if PHYSICAL.search(t) and n not in synleaf:
            dropped[t.split('__')[-1]] += 1
            continue
        cells[n] = (t, pins)
    owner = {}
    for n in cells:
        o = n.rsplit('/', 1)[0] if '/' in n else ''
        if o not in inst:
            sys.exit(f'cell {n}: no synthesis instance {o}')
        owner[n] = o
    net_pins = collections.defaultdict(list)
    for n, (t, pins) in cells.items():
        for q, net in pins.items():
            net_pins[net].append((n, q))
    topnets = set()
    for pn, (_, rng) in fports.items():
        if rng:
            lo, hi = min(rng), max(rng)
            topnets.update(f'{pn}[{i}]' for i in range(lo, hi + 1))
        else:
            topnets.add(pn)

    # classes: nets joined through buffers OpenROAD inserted
    fuf = UF()
    inserted = [n for n in cells if n not in synleaf]
    for n in inserted:
        t, pins = cells[n]
        if IDENT.search(t) and 'I' in pins and 'Z' in pins:
            fuf.union(pins['I'], pins['Z'])
    # Inserted buffers are wires for every masking model (and for convert_netlist_verif):
    # drop them and name each buffered net after its root, so a signal crosses
    # an instance boundary on one net only.
    driven_by_buf = set()
    nbuf = 0
    for n in inserted:
        t, pins = cells[n]
        if IDENT.search(t) and 'I' in pins and 'Z' in pins:
            driven_by_buf.add(pins['Z'])
            del cells[n]
            nbuf += 1
    groups = collections.defaultdict(list)
    for net in set(net_pins) | topnets:
        groups[fuf.find(net)].append(net)
    rep = {}
    for g in groups.values():
        roots = [x for x in g if x in topnets] or [x for x in g if x not in driven_by_buf] or g
        r = sorted(roots)[0]
        for x in g:
            rep[x] = r
    for n, (t, pins) in cells.items():
        for q in pins:
            pins[q] = rep.get(pins[q], pins[q])

    # Input pins OpenROAD swapped (equivalent inputs of a cell, e.g. A1/A2 of
    # an xor2): find each cell's permutation from the nets' drivers, and use
    # the post-layout pin names in the synthesis evidence from here on.
    OUTP = {'Z', 'ZN', 'Q', 'Y'}
    drv_net = {}
    for node, lst in syn_ev.items():
        for c, q in lst:
            if q in OUTP and c in cells and q in cells[c][1]:
                drv_net[node] = cells[c][1][q]
    perm = {}
    for p_, m_ in inst.items():
        for cn, c in S[m_]['cells'].items():
            full = f'{p_}/{cn}' if p_ else cn
            if c['type'] in usermods or full not in cells:
                continue
            fpins = cells[full][1]
            ins = {q: drv_net.get(suf.find((p_, b[0]))) for q, b in c['connections'].items()
                   if q not in OUTP and b and isinstance(b[0], int) and q in fpins}
            mp = {}
            for q, n in ins.items():
                if n is None or fpins.get(q) == n:
                    continue
                alt = [q2 for q2 in ins if fpins.get(q2) == n and ins[q2] != n]
                if len(alt) == 1:
                    mp[q] = alt[0]
            # a pin whose own net has no known driver (e.g. a removed buffer)
            # takes the place left by the pin that moved
            if len(mp) == 1:
                (a, b), = mp.items()
                if b not in mp and b in ins and ins[b] is None:
                    mp[b] = a
            if mp and sorted(mp) == sorted(mp.values()):
                perm[full] = mp
    for node, lst in syn_ev.items():
        syn_ev[node] = [(c, perm[c].get(q, q)) if c in perm else (c, q) for c, q in lst]
    swapped = len(perm)

    # Synthesis buffers OpenROAD removed: put them back. Where one sat on a
    # module port (yosys writes `assign out = in` as a buffer), removing it
    # merged the input and output nets, which no port binding can split again.
    reinstated = 0
    origin = {}
    for full, t in synleaf.items():
        if full in fcells or not IDENT.search(t):
            continue
        p, leaf = (full.rsplit('/', 1) if '/' in full else ('', full))
        con = S[inst[p]]['cells'][leaf]['connections']
        gi, gz = suf.find((p, con['I'][0])), suf.find((p, con['Z'][0]))
        src = {cells[c][1][q] for c, q in syn_ev[gi] if c in cells and q in cells[c][1]}
        if len(src) != 1:
            problems.append(f'removed buffer {full}: input on {len(src)} nets')
            continue
        src = src.pop()
        znet = full + ':Z'
        # chains of removed buffers: their loads all sit on the first one's
        # input net, whichever of them is put back first
        origin[znet] = origin.get(src, src)
        for c, q in syn_ev[gz]:
            if c in cells and cells[c][1].get(q) in (src, origin[znet]):
                cells[c][1][q] = znet
        cells[full] = (t, {'I': src, 'Z': znet})
        owner[full] = p
        reinstated += 1

    # Synthesis tie cells: OpenROAD replaced each by one tie cell per load,
    # named after (and so placed into the module of) the load. Where the
    # constant came through module ports, that would move it into the module.
    # Put the synthesis tie cell back in its own module, drive all its loads
    # from it again, and drop the per-load tie cells left without loads.
    tie_drv = {}
    for n, (t, pins) in cells.items():
        m = re.search(r'__tie([lh])$', t)
        if m and n not in synleaf:
            tie_drv[next(iter(pins.values()))] = (n, m.group(1))
    ties_back = 0
    for full, t in synleaf.items():
        m = re.search(r'__tie([lh])$', t)
        if full in fcells or not m:
            continue
        p, leaf = (full.rsplit('/', 1) if '/' in full else ('', full))
        (q, bits), = S[inst[p]]['cells'][leaf]['connections'].items()
        net = full + ':' + q
        moved = 0
        for c, cq in syn_ev[suf.find((p, bits[0]))]:
            if c == full or c not in cells:
                continue
            cur = cells[c][1].get(cq)
            if cur in tie_drv and tie_drv[cur][1] == m.group(1):
                cells[c][1][cq] = net
                moved += 1
        if moved:
            cells[full] = (t, {q: net})
            owner[full] = p
            ties_back += 1
    used = {net for _, (t, pins) in cells.items() for net in pins.values() if not re.search(r'__tie[lh]$', t)}
    ties_dropped = 0
    for net, (n, _) in tie_drv.items():
        if net not in used:
            del cells[n]
            ties_dropped += 1
    net_pins = collections.defaultdict(list)
    for n, (t, pins) in cells.items():
        for q, net in pins.items():
            net_pins[net].append((n, q))
    inserted = [n for n in cells if n not in synleaf]
    fuf = UF()
    cls_nets = collections.defaultdict(list)
    for net in set(net_pins) | topnets:
        cls_nets[net].append(net)

    def owners(net):
        return {owner[c] for c, _ in net_pins.get(net, ())}

    def inside(o, p):
        return p == '' or o == p or o.startswith(p + '/')

    def crosses(net, p):
        os_ = owners(net)
        ins = any(inside(o, p) for o in os_)
        out = net in topnets or any(not inside(o, p) for o in os_)
        return ins and out

    # ---- bind every port bit of every instance (the top: its own nets)
    stats = collections.Counter()
    bind = {}          # (path, port, idx) -> (inner net or None, outer net or None)
    for p, m in inst.items():
        if p == '':
            continue
        for pn, port in S[m]['ports'].items():
            for i, b in enumerate(port['bits']):
                ev = syn_ev.get(suf.find((p, b)), [])
                fn = {cells[c][1].get(q) for c, q in ev if c in cells}
                fn.discard(None)
                cand = {net for f in fn for net in cls_nets[fuf.find(f)]}
                cross = sorted(net for net in cand if crosses(net, p))
                if len(cross) == 1:
                    bind[(p, pn, i)] = (cross[0], cross[0], None); stats['crossing'] += 1
                elif not cross:
                    # Used on one side only: the instance ignores an input, or
                    # nothing outside reads an output, or the signal is a
                    # constant and OpenROAD gave every load its own tie cell.
                    # The used side keeps its net; an unused input is fed the
                    # parent's net or the synthesis constant, an output with no
                    # inside net is driven by the synthesis constant.
                    const = syn_const.get(suf.find((p, b)))
                    ins = sorted(n for n in cand if any(inside(o, p) for o in owners(n)))
                    outs = sorted(n for n in cand if n in topnets or any(not inside(o, p) for o in owners(n)))
                    if port['direction'] == 'input':
                        # the synthesis constant if there is one; otherwise a
                        # net the parent itself sees (an outside net may live
                        # entirely inside a sibling instance)
                        par = p.rsplit('/', 1)[0] if '/' in p else ''
                        vis = [n for n in outs if par in owners(n) or (par and crosses(n, par))
                               or (not par and n in topnets)]
                        if const is not None:
                            bind[(p, pn, i)] = (None, None, const)
                        elif vis:
                            bind[(p, pn, i)] = (None, vis[0], None)
                        else:
                            bind[(p, pn, i)] = (None, None, None)
                            stats['input unused inside, left open'] += 1
                            continue
                        stats['input unused inside'] += 1
                    elif ins:
                        bind[(p, pn, i)] = (ins[0], None, None); stats['output unused outside'] += 1
                    else:
                        bind[(p, pn, i)] = (None, None, const); stats['output constant'] += 1
                        if const is None:
                            problems.append(f'{p}.{pn}[{i}]: output with no driver')
                else:
                    # prefer the net that holds synthesis evidence on both sides
                    both = [n for n in cross if n in fn]
                    pick = both[0] if len(both) == 1 else None
                    if pick is None:
                        problems.append(f'{p}.{pn}[{i}]: crossing nets {cross[:4]}')
                        pick = cross[0]
                    bind[(p, pn, i)] = (pick, pick, None); stats['crossing, chosen'] += 1

    # every crossing net must be bound to a port of that instance
    bound_in = collections.defaultdict(lambda: collections.defaultdict(list))
    for (p, pn, i), (ni, no, _) in bind.items():
        if ni is not None:
            bound_in[p][ni].append((pn, i))
    for net, pl in net_pins.items():
        os_ = {owner[c] for c, _ in pl}
        anc = set()
        for o in os_:
            parts = o.split('/') if o else []
            for k in range(1, len(parts) + 1):
                anc.add('/'.join(parts[:k]))
        for p in anc:
            if crosses(net, p) and net not in bound_in[p]:
                problems.append(f'net {net} crosses {p} but no port carries it')
    multi = sum(1 for p in bound_in for n, l in bound_in[p].items() if len(l) > 1)

    print(f'{len(cells)} cells kept, {sum(dropped.values())} physical dropped, '
          f'{nbuf} inserted buffers removed, {reinstated} removed synthesis buffers put back, '
          f'{ties_back} synthesis tie cells put back ({ties_dropped} per-load tie cells dropped), '
          f'{len(inserted)} other inserted cells kept, {swapped} cells with swapped input pins, '
          f'{len(set(synleaf) - set(cells))} synthesis cells removed')
    print('port bits:', ', '.join(f'{v} {k}' for k, v in stats.items()),
          f'; {multi} nets feed several input port bits of one instance')
    for x in problems[:30]:
        print('PROBLEM', x)
    if problems:
        sys.exit(f'{len(problems)} problems')
    write(out_v, S, inst, top, cells, owner, bind, bound_in, topnets, fports, perm)


def write(out_v, S, inst, top, cells, owner, bind, bound_in, topnets, fports, perm):
    own = collections.defaultdict(list)
    for n in cells:
        own[owner[n]].append(n)
    children = collections.defaultdict(list)
    for p in inst:
        if p:
            par = p.rsplit('/', 1)[0] if '/' in p else ''
            children[par].append(p)
    out = open(out_v, 'w')
    out.write('// hierarchical post-layout netlist, rebuilt by reconstruct_hierarchy.py\n')
    for p, m in sorted(inst.items(), key=lambda x: -x[0].count('/')):
        ports = S[m]['ports']
        local = {}                          # flat net -> expression in this module
        if p == '':
            for net in topnets:
                local[net] = vid(net.split('[')[0]) + (net[net.index('['):] if '[' in net else '')
        else:
            for pn, port in ports.items():
                w = len(port['bits'])
                for i in range(w):
                    ni = bind[(p, pn, i)][0]
                    if ni is not None and ni not in local:
                        local[ni] = vid(pn) + (f'[{i}]' if w > 1 else '')
        wires = {}
        # a net that reaches several input port bits (the parent feeds one
        # signal to several ports): each pin inside goes to the port it was
        # connected to in synthesis
        shared = {}
        if p:
            for net, l in bound_in[p].items():
                if len(l) > 1:
                    shared[net] = {tuple(x) for x in l}
        port_of_bit = {}
        for pn, port in ports.items():
            for i, b in enumerate(port['bits']):
                port_of_bit.setdefault(b, (pn, i))
        def ref(net, sbit=None):
            if net in shared and sbit in port_of_bit and port_of_bit[sbit] in shared[net]:
                pn, i = port_of_bit[sbit]
                return vid(pn) + (f'[{i}]' if len(ports[pn]['bits']) > 1 else '')
            if net in local:
                return local[net]
            w = vid(net if p == '' else 'n:' + net)
            wires[net] = w
            local[net] = w
            return w
        body = []
        # port bits bound to a net another port bit of this module already names
        if p:
            for pn, port in ports.items():
                w = len(port['bits'])
                for i in range(w):
                    ni, _, const = bind[(p, pn, i)]
                    me = vid(pn) + (f'[{i}]' if w > 1 else '')
                    if ni is None and const is not None and port['direction'] == 'output':
                        body.append(f"  assign {me} = 1'b{const};")
                    if ni is not None and local[ni] != me:
                        if ni in shared and (pn, i) in shared[ni]:
                            continue
                        if port['direction'] == 'output':
                            body.append(f'  assign {me} = {local[ni]};')
                        else:
                            sys.exit(f'{p}: input {me} shares net {ni} with {local[ni]}')
        for c in sorted(own[p]):
            t, pins = cells[c]
            leaf = c.rsplit('/', 1)[1] if '/' in c else c
            sc = dict(S[m]['cells'].get(leaf, {}).get('connections', {}))
            for q1, q2 in perm.get(c, {}).items():
                sc[q2] = S[m]['cells'][leaf]['connections'][q1]
            con = ', '.join(f'.{q}({ref(n, (sc.get(q) or [None])[0])})' for q, n in sorted(pins.items()))
            body.append(f'  {t} {vid(leaf)} ({con});')
        nunc = 0
        for ch in sorted(children[p]):
            cm = inst[ch]
            con = []
            sc = S[m]['cells'][ch.rsplit('/', 1)[-1]]['connections']
            for pn, port in S[cm]['ports'].items():
                bits = []
                for i in reversed(range(len(port['bits']))):
                    _, no, const = bind[(ch, pn, i)]
                    if no is None:
                        bits.append(f"1'b{const}" if const is not None and port['direction'] == 'input' else None)
                    else:
                        bits.append(ref(no, sc[pn][i]))
                if all(b is None for b in bits):
                    continue
                for k, b in enumerate(bits):
                    if b is None:
                        w = vid(f'unconnected:{ch.rsplit("/", 1)[-1]}.{pn}[{len(bits) - 1 - k}]')
                        wires[w] = w
                        bits[k] = w
                con.append(f'.{vid(pn)}(' + (bits[0] if len(bits) == 1 else '{' + ', '.join(bits) + '}') + ')')
            body.append(f'  {vid(cm)} {vid(ch.rsplit("/", 1)[-1])} ({", ".join(con)});')
        out.write(f'module {vid(m)} ({", ".join(vid(pn) for pn in ports)});\n')
        for pn, port in ports.items():
            w = len(port['bits'])
            d = port['direction']
            if p == '' and pn in fports:
                d = fports[pn][0]
            out.write(f'  {d} ' + (f'[{w - 1}:0] ' if w > 1 else '') + vid(pn) + ';\n')
        for w in sorted(set(wires.values())):
            out.write(f'  wire {w};\n')
        out.write('\n'.join(body) + '\nendmodule\n\n')
    out.close()


def synth_leaf_names(S):
    user = {n for n, m in S.items() if 'blackbox' not in m['attributes']}
    used = {c['type'] for n in user for c in S[n]['cells'].values()}
    top, = user - used
    out = set()
    def walk(m, p):
        for cn, c in S[m]['cells'].items():
            full = f'{p}/{cn}' if p else cn
            if c['type'] in user:
                walk(c['type'], full)
            else:
                out.add(full)
    walk(top, '')
    return out


def check(final_v, synth_json, flat_json):
    syn = synth_leaf_names(json.load(open(synth_json))['modules'])
    _, fports, _, fcells = parse(final_v)
    parent = {}
    def find(x):
        while parent.get(x, x) != x:
            x = parent[x]
        return x
    ref = {}
    for n, (t, pins) in fcells.items():
        if PHYSICAL.search(t) and n not in syn:
            continue
        if n not in syn and IDENT.search(t) and 'I' in pins and 'Z' in pins:
            a, b = find(pins['I']), find(pins['Z'])
            if a != b:
                parent[a] = b
            continue
        ref[n.replace('/', '.')] = (t, pins)
    # tie cells: reconstruct_hierarchy regroups them per synthesis constant; compare their
    # nets as the constants they are
    const = {}
    for n in [n for n, (t, _) in ref.items() if re.search(r'__tie[lh]$', t)]:
        t, pins = ref.pop(n)
        const[find(next(iter(pins.values())))] = 'const' + t[-1]
    refpins = {}
    for n, (t, pins) in ref.items():
        for q, net in pins.items():
            refpins[(n, q)] = const.get(find(net), find(net))
    for pn, (_, rng) in fports.items():
        if rng:
            for i in range(min(rng), max(rng) + 1):
                refpins[('<top>', f'{pn}[{i}]')] = find(f'{pn}[{i}]')
        else:
            refpins[('<top>', pn)] = find(pn)

    J = json.load(open(flat_json))['modules']
    top = next(n for n, m in J.items() if m['attributes'].get('top'))
    M = J[top]
    # newer Yosys flatten leaves one $scopeinfo cell per flattened instance
    M["cells"] = {n: c for n, c in M["cells"].items() if c["type"] != "$scopeinfo"}
    got = {}
    gotpins = {}
    # synthesis buffers reconstruct_hierarchy put back (removed by place-and-route) are wires too
    gp = {}
    def gfind(x):
        while gp.get(x, x) != x:
            x = gp[x]
        return x
    putback = 0
    for n, c in M['cells'].items():
        if n not in ref and IDENT.search(c['type']):
            a, b = gfind(c['connections']['I'][0]), gfind(c['connections']['Z'][0])
            if a != b:
                gp[a] = b
            putback += 1
    gconst = {}
    for n, c in M['cells'].items():
        if re.search(r'__tie[lh]$', c['type']):
            gconst[gfind(next(iter(c['connections'].values()))[0])] = 'const' + c['type'][-1]
    for n, c in M['cells'].items():
        if n not in ref and IDENT.search(c['type']) or re.search(r'__tie[lh]$', c['type']):
            continue
        got[n] = c['type']
        for q, bits in c['connections'].items():
            for b in bits:
                b = gfind(b) if isinstance(b, int) else b
                gotpins[(n, q)] = gconst.get(b, b)
    for pn, port in M['ports'].items():
        w = len(port['bits'])
        for i, b in enumerate(port['bits']):
            gotpins[('<top>', f'{pn}[{i}]' if w > 1 else pn)] = gfind(b) if isinstance(b, int) else b

    errs = []
    if set(got) != set(ref):
        errs.append(f'cells: {len(set(ref) - set(got))} missing, {len(set(got) - set(ref))} extra, '
                    f'e.g. {sorted(set(ref) - set(got))[:3]} {sorted(set(got) - set(ref))[:3]}')
    errs += [f'type of {n}: {got[n]} vs {ref[n][0]}' for n in set(got) & set(ref) if got[n] != ref[n][0]][:5]
    # same partition: pin -> net in one must be a bijection onto the other
    if set(gotpins) != set(refpins):
        errs.append(f'pins: {len(set(refpins) - set(gotpins))} missing, {len(set(gotpins) - set(refpins))} extra, '
                    f'e.g. {sorted(set(refpins) - set(gotpins))[:3]} {sorted(set(gotpins) - set(refpins))[:3]}')
    fwd, bwd = {}, {}
    bad = 0
    for k in set(gotpins) & set(refpins):
        a, b = refpins[k], gotpins[k]
        if isinstance(b, str) and not b.startswith('const'):
            bad += 1
            continue
        if fwd.setdefault(a, b) != b or bwd.setdefault(b, a) != a:
            bad += 1
    if bad:
        errs.append(f'{bad} pins on different nets')
    print(f'{len(ref)} cells, {len(refpins)} pins, {len(fwd)} nets compared '
          f'({putback} put-back synthesis buffers as wires)')
    if errs:
        for e in errs:
            print('MISMATCH', e)
        sys.exit(1)
    print('identical: flattened rebuilt netlist == post-layout netlist '
          '(buffers inserted or removed by place-and-route as wires, tie cells as constants)')


GATES = {'AND': ('$_AND_', ['A', 'B'], 'Y'), 'OR': ('$_OR_', ['A', 'B'], 'Y'),
         'XOR': ('$_XOR_', ['A', 'B'], 'Y'), 'NOT': ('$_NOT_', ['A'], 'Y'),
         'BUF': ('$_BUF_', ['A'], 'Y'), 'MUX': ('$_MUX_', ['A', 'B', 'S'], 'Y')}


def directions(J, ctype, cell):
    if ctype in J and J[ctype]['ports']:
        return {p: v['direction'] for p, v in J[ctype]['ports'].items()}
    return cell.get('port_directions', {})


def comb(J, name, side):
    """The module with flops and instances cut into extra ports."""
    m = J[name]
    ports = {p: dict(v) for p, v in m['ports'].items()}
    cells = {}
    sig = {'ffs': set(), 'insts': {}}
    for cn, c in m['cells'].items():
        t = c['type']
        if t in GATES:
            g, ins, out = GATES[t]
            cells[f'{side}:{cn}'] = {'type': g, 'port_directions': {**{i: 'input' for i in ins}, out: 'output'},
                         'connections': c['connections'], 'parameters': {}, 'attributes': {}}
        elif t == 'DFF':
            sig['ffs'].add(cn)
            ports[f'q:{cn}'] = {'direction': 'input', 'bits': c['connections']['Q']}
            ports[f'd:{cn}'] = {'direction': 'output', 'bits': c['connections']['D']}
        else:
            dirs = directions(J, t, c)
            sig['insts'][cn] = t
            for p, bits in c['connections'].items():
                d = dirs.get(p)
                if d is None:
                    raise SystemExit(f'{name}: no direction for {t}.{p}')
                key = f'{"o" if d == "output" else "i"}:{cn}.{p}'
                ports[key] = {'direction': 'input' if d == 'output' else 'output', 'bits': bits}
    # outputs may carry constants or repeat a bit; give each output its own wire
    nxt = 1 + max([b for v in ports.values() for b in v['bits'] if isinstance(b, int)]
                  + [b for c in cells.values() for bs in c['connections'].values()
                     for b in bs if isinstance(b, int)] + [1])
    for p, v in ports.items():
        if v['direction'] == 'output':
            nb = []
            for b in v['bits']:
                cells[f'{side}:obuf{nxt}'] = {'type': '$_BUF_', 'port_directions': {'A': 'input', 'Y': 'output'},
                                       'connections': {'A': [b], 'Y': [nxt]}, 'parameters': {}, 'attributes': {}}
                nb.append(nxt)
                nxt += 1
            v['bits'] = nb
    # keep the names of cell output nets: convert_netlist_verif names nets after the cell
    # pins they come from (<cell>.<pin>), the two netlists share the cells, so
    # equiv_make pairs them and every proof stays local. Input-pin names are
    # left out: place-and-route swaps the inputs of commutative cells.
    nets = {n: {'bits': v['bits']} for n, v in m['netnames'].items()
            if n not in ports and '$' not in n and re.search(r'\.(Z|ZN|Q)$', n)
            and all(isinstance(b, int) for b in v['bits'])}
    return {'ports': ports, 'cells': cells, 'netnames': nets, 'attributes': {}}, sig


def equiv(gold, gate, yosys='yosys'):
    G = json.load(open(gold))['modules']
    T = json.load(open(gate))['modules']
    user = [n for n in G if G[n]['cells'] and 'blackbox' not in G[n]['attributes']]
    missing = [n for n in user if n not in T]
    if missing:
        raise SystemExit(f'{len(missing)} modules missing in {gate}: {missing[:3]}')
    errors = []
    batches, cur, size = [], [], 0
    for n in sorted(user):
        if {p: (v['direction'], len(v['bits'])) for p, v in G[n]['ports'].items()} != \
           {p: (v['direction'], len(v['bits'])) for p, v in T[n]['ports'].items()}:
            errors.append(f'{n}: ports differ')
            continue
        g, gs = comb(G, n, 'g')
        t, ts = comb(T, n, 't')
        if gs['ffs'] != ts['ffs']:
            errors.append(f'{n}: flip-flops differ ({len(gs["ffs"] ^ ts["ffs"])})')
            continue
        if gs['insts'] != ts['insts']:
            errors.append(f'{n}: instances differ')
            continue
        cur.append((n, g, t))
        size += len(g['cells']) + len(t['cells'])
        if size > 120000 or len(cur) >= 250:
            batches.append(cur); cur, size = [], 0
    if cur:
        batches.append(cur)
    proven = 0
    for k, batch in enumerate(batches):
        with tempfile.TemporaryDirectory() as d:
            mods = {}
            script = [f'read_json {d}/b.json']
            for i, (n, g, t) in enumerate(batch):
                mods[f'g{i}'] = g
                mods[f't{i}'] = t
                script.append(f'equiv_make g{i} t{i} e{i}')
            script += ['hierarchy -check', 'equiv_struct', 'equiv_simple -short', 'equiv_simple', 'tee -o ' + f'{d}/status equiv_status']
            json.dump({'modules': mods}, open(f'{d}/b.json', 'w'))
            open(f'{d}/b.ys', 'w').write('\n'.join(script) + '\n')
            r = subprocess.run([yosys, '-q', '-l', f'{d}/log', '-s', f'{d}/b.ys'],
                               capture_output=True, text=True)
            if r.returncode != 0 or not os.path.exists(f'{d}/status'):
                errors.append(f'batch {k}: yosys failed: ' + (r.stderr or open(f'{d}/log').read())[-500:])
                continue
            # 'Found N $equiv cells in eK:' ... 'Unproven $equiv ...: A B'
            cur, bad, ok = None, collections.defaultdict(list), set()
            for line in open(f'{d}/status'):
                m = re.search(r'\$equiv cells (?:in|found in) (e\d+)[:.]', line)
                if m:
                    cur = int(m.group(1)[1:])
                    if line.startswith('No '):
                        ok.add(cur)
                elif 'Equivalence successfully proven' in line:
                    ok.add(cur)
                elif 'Unproven $equiv' in line:
                    bad[cur].append(line.split(':', 2)[-1].strip())
            for i, (n, _, _) in enumerate(batch):
                if i in ok and i not in bad:
                    proven += 1
                else:
                    l = bad.get(i) or ['no result']
                    errors.append(f'{n}: {len(l)} unproven, e.g. {l[0]}')
        print(f'batch {k + 1}/{len(batches)}: {len(batch)} modules', flush=True)
    print(f'{proven} of {len(user)} modules proven equivalent')
    for e in errors[:20]:
        print('FAIL', e)
    sys.exit(1 if errors else 0)



if __name__ == '__main__':
    cmd = sys.argv[1] if len(sys.argv) > 1 else ''
    fn = {'build': main, 'check': check, 'equiv': equiv}.get(cmd)
    if fn is None:
        sys.exit(__doc__)
    fn(*sys.argv[2:])
