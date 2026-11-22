"""Turns chunkgen.py's output into the mod's chunk library:
Game/creative_chunk_lib_names.lua + Game/creative_chunk_lib_NN.lua, plain Lua
data the game loads by itself (decoded by Game/game_creative_chunklib.lua).

    creative_chunk_names = { "XAR_AIR_BASIC", ... }   -- every block / ent / monster name
    (NOT the file's own name: the engine makes a module table named after each
    Game/*.lua file and looks for hooks in it - overwriting that with a list
    crashed the game on load)
    creative_chunk_lib = creative_chunk_lib or {}
    local L = creative_chunk_lib
    L["XAR_FOO"]="<palette>|<sample>|<sample>|..."

Format v3. Everything is a list of unsigned numbers written as base64 digits
(A-Z a-z 0-9 + /): 5 bits per digit, low bits first; digits 32..63 mean
"more digits follow", 0..31 end the number.
  palette = name indices (0-based, into creative_chunk_names) of the
            blocks the samples use
  sample  = <cells>;<ents>;<monsters>   (one per different result the game's
            generator gave in different contexts; a type without randomness
            has one)
  cells   = first sample: the scan order (0..5, see ORDERS), then ops until
            4096 cells: n even = one cell of palette index n/2; n odd = copy
            (n-1)/2 + 2 cells from <next number> + 1 cells back. Later samples
            use the first one's order and may copy from it (it comes before
            them, as if the two were one stream).
  ents    = count, then x y z name-index zigzag(param) per interactable
  monsters= count, then zigzag(round(x*100)) y z name-index texture radius
            per monster; texture = name-index + 1 of its picture
            (__tex_override), 0 = none; radius = round(r*100) + 1 of its own
            __radius (the generator's, e.g. small yin yangs), 0 = the type's
Monsters / pictures: the recorder kept the PreMEnt's "__offset", which is the
default (the chunk centre) for most of them - their real spot is
"__grounded_offset" - and no picture image. ment_fixes.json (next to this
file; per type, per sample, per monster [ [x, y, z] or null, texture or null,
radius or null ])
has the real position and the __tex_override, worked out separately by running
the generators from FBW.exe offline; null = keep what the recorder saved.
Reads Output/chunk_library/chunks_offline.jsonl (types the in-game recorder
never did - made offline from FBW.exe's generators, monsters with their real
position + picture texture as a 5th field), chunks.jsonl (v1) and
chunks_v2.jsonl, the later one winning per type.
    python build_library.py [out_dir]
"""
import json, os, glob, sys, collections

HERE = os.path.dirname(os.path.abspath(__file__))
MOD = os.path.abspath(os.path.join(HERE, "..", ".."))
OUT = os.path.abspath(os.path.join(MOD, "..", "..", "..", "Output", "chunk_library"))
# (later files win per type: the in-game recordings over the offline ones)
SOURCES = [os.path.join(OUT, "chunks_offline.jsonl"), os.path.join(OUT, "chunks.jsonl"), os.path.join(OUT, "chunks_v2.jsonl")]
GAME = sys.argv[1] if len(sys.argv) > 1 else os.path.join(MOD, "Game")
FILE_FMT = os.path.join(GAME, "creative_chunk_lib_%02d.lua")
NAMES_FILE = os.path.join(GAME, "creative_chunk_lib_names.lua")
MENT_FIXES = os.path.join(HERE, "ment_fixes.json")
FILE_MAX = 950_000              # bytes per file, header included (the old library kept them under 1,000,000)

DIG = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
# scan orders: the axes from slowest to fastest
ORDERS = ["xyz", "xzy", "yxz", "yzx", "zxy", "zyx"]


def ok_name(s):
    return bool(s) and all(c.isalnum() or c == "_" for c in s)


def num(n, out):
    assert n >= 0
    while n >= 32:
        out.append(DIG[32 + (n & 31)])
        n >>= 5
    out.append(DIG[n])


def zig(v):
    return v * 2 if v >= 0 else -v * 2 - 1


def cells_of(pal, rle):
    out = []
    for tok in rle.split(","):
        n, _, v = tok.partition("x")
        if v:
            out += [pal[int(v)]] * int(n)
        else:
            out.append(pal[int(n)])
    assert len(out) == 4096
    return out


def reorder(cells, order):
    """cells (x*256 + y*16 + z) -> list in the given scan order"""
    ax = {"x": 0, "y": 1, "z": 2}
    a, b, c = (ax[ch] for ch in order)
    out = []
    p = [0, 0, 0]
    for i in range(16):
        p[a] = i
        for j in range(16):
            p[b] = j
            for k in range(16):
                p[c] = k
                out.append(cells[p[0] * 256 + p[1] * 16 + p[2]])
    return out


def numlen(n):
    k = 1
    while n >= 32:
        n >>= 5
        k += 1
    return k


def lz(data, start, out):
    """encode data[start:] (palette indices) with matches back into data[:]"""
    heads = collections.defaultdict(list)          # 3-symbol prefix -> positions
    def add(i):
        if i + 2 < len(data):
            heads[(data[i], data[i + 1], data[i + 2])].append(i)
    for i in range(start):
        add(i)
    i, n = start, len(data)
    while i < n:
        best_len, best_off = 0, 0
        cands = set()
        for off in (1, 2, 3, 4, 15, 16, 17, 32, 255, 256, 257, 512, 4096):
            if i - off >= 0:
                cands.add(i - off)
        if i + 2 < n:
            cands.update(heads.get((data[i], data[i + 1], data[i + 2]), [])[-24:])
        for j in cands:
            l = 0
            while i + l < n and data[j + l] == data[i + l]:
                l += 1
            if l > best_len or (l == best_len and l and i - j < best_off):
                best_len, best_off = l, i - j
        # a copy only if it is shorter than the cells one by one
        if best_len >= 2:
            cost = numlen((best_len - 2) * 2 + 1) + numlen(best_off - 1)
            lit = sum(numlen(data[i + q] * 2) for q in range(best_len))
            if cost < lit:
                num((best_len - 2) * 2 + 1, out)
                num(best_off - 1, out)
                for q in range(best_len):
                    add(i + q)
                i += best_len
                continue
        num(data[i] * 2, out)
        add(i)
        i += 1


def main():
    entries = {}
    for src in SOURCES:
        if not os.path.exists(src):
            continue
        with open(src, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                it = json.loads(line)
                if "error" in it:
                    continue
                entries[it["name"]] = it.get("samples") or [{"pal": it["pal"], "rle": it["rle"]}]

    fixes = {}
    if os.path.exists(MENT_FIXES):
        with open(MENT_FIXES, encoding="utf-8") as f:
            fixes = json.load(f)

    # every name, the most used first (= the shortest numbers)
    use = collections.Counter()
    decoded = {}
    for name, samples in entries.items():
        ds = []
        for si, s in enumerate(samples):
            for nm in s["pal"]:
                assert ok_name(nm), (name, nm)
            cells = cells_of(s["pal"], s["rle"])
            ents = [e for e in s.get("bents", []) if ok_name(e[3])]
            fx = (fixes.get(name) or [])
            fx = fx[si] if si < len(fx) else []
            mons = []
            for mi, m in enumerate(s.get("ments", [])):
                if not ok_name(m[3]):
                    continue
                f = (fx[mi] if mi < len(fx) else None) or [None, None, None]
                pos, tex, rad = (list(f) + [None, None, None])[:3]
                if not tex and len(m) > 4:
                    tex = m[4]
                if not rad and len(m) > 5:
                    rad = m[5]
                x, y, z = pos if pos else (m[0], m[1], m[2])
                mons.append((x, y, z, m[3], tex if tex and ok_name(tex) else None, rad if rad and rad > 0 else None))
            for c in set(cells):
                use[c] += 1
            for e in ents:
                use[e[3]] += 1
            for m in mons:
                use[m[3]] += 1
                if m[4]:
                    use[m[4]] += 1
            ds.append((cells, ents, mons))
        decoded[name] = ds
    names = [n for n, _ in sorted(use.items(), key=lambda kv: (-kv[1], kv[0]))]
    index = {n: i for i, n in enumerate(names)}

    lines = {}
    for name in sorted(decoded):
        ds = decoded[name]
        pal = []
        for cells, _, _ in ds:                    # palette: first sample's blocks first
            for c in cells:
                if c not in pal:
                    pal.append(c)
        pal.sort(key=lambda c: -sum(cells.count(c) for cells, _, _ in ds))   # common blocks = small numbers
        pidx = {c: k for k, c in enumerate(pal)}
        parts = []
        out = []
        for c in pal:
            num(index[c], out)
        parts.append("".join(out))
        # first sample: the scan order that encodes shortest
        first = [pidx[c] for c in ds[0][0]]
        best = None
        for o, order in enumerate(ORDERS):
            data = reorder(first, order)
            out = []
            num(o, out)
            lz(data, 0, out)
            if best is None or len(out) < len(best[1]):
                best = (o, out, data)
        o, cells_out, first_data = best
        for si, (cells, ents, mons) in enumerate(ds):
            if si == 0:
                cs = "".join(cells_out)
            else:
                data = first_data + reorder([pidx[c] for c in cells], ORDERS[o])
                out = []
                lz(data, 4096, out)
                cs = "".join(out)
            out = []
            num(len(ents), out)
            for e in ents:
                for v in (e[0], e[1], e[2]):
                    num(v, out)
                num(index[e[3]], out)
                num(zig(int(e[4])), out)
            es = "".join(out)
            out = []
            num(len(mons), out)
            for m in mons:
                for v in (m[0], m[1], m[2]):
                    num(zig(int(round(float(v) * 100))), out)
                num(index[m[3]], out)
                num(index[m[4]] + 1 if m[4] else 0, out)
                num(int(round(m[5] * 100)) + 1 if m[5] else 0, out)
            ms = "".join(out)
            parts.append(cs + ";" + es + ";" + ms)
        lines[name] = 'L["%s"]="%s"\n' % (name, "|".join(parts))

    os.makedirs(GAME, exist_ok=True)
    for old in glob.glob(FILE_FMT.replace("%02d", "*")):
        os.remove(old)
    head = ("-- Creative Menu chunk library (generated by Tools/chunk_library/build_library.py:\n"
            "-- the game's own generators run for every built-in block type). Data only - the\n"
            "-- format is in build_library.py, the decoder in game_creative_chunklib.lua.\n"
            "creative_chunk_lib = creative_chunk_lib or {}\nlocal L = creative_chunk_lib\n")
    files, buf, size = [], [], len(head)
    for name in sorted(lines):
        line = lines[name]
        if buf and size + len(line) > FILE_MAX:
            files.append(buf)
            buf, size = [], len(head)
        buf.append(line)
        size += len(line)
    if buf:
        files.append(buf)
    total = 0
    for i, ls in enumerate(files, 1):
        with open(FILE_FMT % i, "w", encoding="utf-8", newline="\n") as f:
            f.write(head)
            f.writelines(ls)
        total += os.path.getsize(FILE_FMT % i)
    with open(NAMES_FILE, "w", encoding="utf-8", newline="\n") as f:
        f.write("-- Creative Menu chunk library: the block / interactable / monster names its\n"
                "-- entries refer to by number (generated by Tools/chunk_library/build_library.py).\n")
        f.write("creative_chunk_names = {\n")
        for k in range(0, len(names), 8):
            f.write("    " + " ".join('"%s",' % n for n in names[k:k + 8]) + "\n")
        f.write("}\n")
    total += os.path.getsize(NAMES_FILE)
    multi = sum(len(d) > 1 for d in decoded.values())
    print(f"{len(lines)} block types ({multi} with several samples), {len(names)} names -> "
          f"{len(files)} files + names, {total / 1e6:.2f} MB")


if __name__ == "__main__":
    main()
