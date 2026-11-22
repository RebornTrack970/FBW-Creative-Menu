-- Creative mode (game side): the chunk library behind the BLOCKS tab's
-- PREVIEW (Windows/win_creative_blockview.lua) and WORLDGEN's
-- create_xar_chunk for the built-in XAR_* blocks.
--
-- Their insides are made by FBW.exe's compiled generators, which mod Lua
-- can't run (ga_worldgen_main_dummy only takes block_* types). So
-- Tools/chunk_library ran the game's own generators for every built-in type
-- in a few different contexts and stored the different results in
-- Game/creative_chunk_lib_NN.lua (+ the names they use: creative_chunk_names,
-- in Game/creative_chunk_lib_names.lua):
--     creative_chunk_lib["XAR_FOO"] = "<palette>|<sample>|<sample>|..."
--     sample = "<cells>;<ents>;<monsters>"
-- all of it numbers in base64 digits, the cells compressed (format: see
-- Tools/chunk_library/build_library.py).
-- A type without randomness has one sample; for the others the seed picks
-- one (the seed of the chunk you're in for the preview, WORLDGEN's SEED box
-- there).
-- See game_creative_core.lua for how the files share things.
creative_g = creative_g or {}           -- shared by all game_creative*.lua files (one game Lua state)
creative_g.state = creative_g.state or {}
local C, S = creative_g, creative_g.state

local sbyte = string.byte

-- air = nothing to draw (same test as the schematics: engine block flags)
local function empty(name)
    if C.block_is_empty then return C.block_is_empty(name) end
    return type(name) ~= "string" or name == "" or name == C.AIR
end

local function lib()
    local l = rawget(_G, "creative_chunk_lib")
    if type(l) == "table" then return l end
    return nil
end
local function names()
    local n = rawget(_G, "creative_chunk_names")
    if type(n) == "table" then return n end
    return nil
end

-- base64 digit -> 0..63
local DIG = {}
do
    local cs = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
    for i = 1, 64 do DIG[sbyte(cs, i)] = i - 1 end
end

-- a reader of the numbers in s: each call returns the next one
local function reader(s)
    local pos, len = 1, #s
    return function()
        local v, shift = 0, 0
        while pos <= len do
            local d = DIG[sbyte(s, pos)]
            pos = pos + 1
            if d == nil then break end
            if d >= 32 then
                v = v | ((d - 32) << shift)
                shift = shift + 5
            else
                return v | (d << shift)
            end
        end
        error("chunk library: bad entry", 0)
    end
end
local function unzig(v)
    if v % 2 == 0 then return v // 2 end
    return -((v + 1) // 2)
end

-- scan orders (axes slowest to fastest): position in the stream -> cell index
local ORDERS = { "xyz", "xzy", "yxz", "yzx", "zxy", "zyx" }
local order_maps = {}
local function order_map(o)
    local m = order_maps[o]
    if m then return m end
    local ax = { x = 1, y = 2, z = 3 }
    local s = ORDERS[o + 1] or error("chunk library: bad scan order", 0)
    local a, b, c = ax[s:sub(1, 1)], ax[s:sub(2, 2)], ax[s:sub(3, 3)]
    m = {}
    local p, t = { 0, 0, 0 }, 0
    for i = 0, 15 do
        p[a] = i
        for j = 0, 15 do
            p[b] = j
            for k = 0, 15 do
                p[c] = k
                m[t] = p[1] * 256 + p[2] * 16 + p[3]
                t = t + 1
            end
        end
    end
    order_maps[o] = m
    return m
end

-- cell ops from rd into buf[from .. from + 4095] (copies may reach back
-- into buf below from: an earlier sample)
local function read_cells(rd, buf, from)
    local pos, stop = from, from + 4096
    while pos < stop do
        local v = rd()
        if v % 2 == 0 then
            buf[pos] = v // 2
            pos = pos + 1
        else
            local n = (v - 1) // 2 + 2
            local src = pos - (rd() + 1)
            if src < 0 or pos + n > stop then error("chunk library: bad copy", 0) end
            for q = 0, n - 1 do buf[pos + q] = buf[src + q] end
            pos = pos + n
        end
    end
end

-- the parts of bt's entry, decoded as far as every sample needs:
-- { pal = names, samples = { strings }, order, first = cells of sample 1 }
local parsed_bt, parsed = nil, nil
local function parse(bt)
    if bt == parsed_bt then return parsed end
    local l, nm = lib(), names()
    local s = l and l[bt]
    if type(s) ~= "string" or nm == nil then return nil end
    local parts = {}
    for part in string.gmatch(s, "[^|]+") do parts[#parts + 1] = part end
    if #parts < 2 then return nil end
    local pal, v, shift = {}, 0, 0                -- (the palette: numbers up to the end of the part)
    local ps = parts[1]
    for i = 1, #ps do
        local d = DIG[sbyte(ps, i)] or error("chunk library: bad entry", 0)
        if d >= 32 then
            v = v | ((d - 32) << shift)
            shift = shift + 5
        else
            v = v | (d << shift)
            pal[#pal + 1] = nm[v + 1] or error("chunk library: bad name number", 0)
            v, shift = 0, 0
        end
    end
    local p = { pal = pal, samples = {} }
    for i = 2, #parts do p.samples[#p.samples + 1] = parts[i] end
    parsed_bt, parsed = bt, p
    return p
end

local function decode(p, k)
    local nm = names()
    local sample = p.samples[k]
    local cs, es, ms = string.match(sample, "^([^;]*);([^;]*);([^;]*)$")
    if cs == nil then error("chunk library: bad sample", 0) end
    -- cells (later samples continue the first one's stream)
    local buf, base = {}, 0
    if k == 1 then
        local rd = reader(cs)
        p.order = rd()
        read_cells(rd, buf, 0)
    else
        if p.first == nil then decode(p, 1) end
        for i = 0, 4095 do buf[i] = p.first[i] end
        read_cells(reader(cs), buf, 4096)
        base = 4096
    end
    if k == 1 then
        local f = {}
        for i = 0, 4095 do f[i] = buf[i] end
        p.first = f
    end
    local map = order_map(p.order)
    local solid = {}
    for i, name in ipairs(p.pal) do solid[i - 1] = (not empty(name)) and name or false end
    local blocks, n = {}, 0
    for t = 0, 4095 do
        local name = solid[buf[base + t]]
        if name then
            blocks[map[t]] = name
            n = n + 1
        end
    end
    -- in the schematic ent format, so C.schem_ent_meshes can draw them
    local ents, mons = {}, {}
    local rd = reader(es)
    for _ = 1, rd() do
        local x, y, z = rd(), rd(), rd()
        local t = nm[rd() + 1]
        local pi = unzig(rd())
        if t then ents[#ents + 1] = { x = x, y = y, z = z, t = t, pi = pi, ps = "" } end
    end
    rd = reader(ms)
    for _ = 1, rd() do
        local x, y, z = unzig(rd()) / 100, unzig(rd()) / 100, unzig(rd()) / 100
        local t = nm[rd() + 1]
        local ti = rd()                                   -- (a picture's image: name number + 1, 0 = none)
        local tex = (ti > 0 and nm[ti]) or ""
        local ri = rd()                                   -- (its own __radius * 100 + 1, 0 = the type's)
        local r = (ri > 0) and (ri - 1) / 100 or nil
        if t then mons[#mons + 1] = { x = x, y = y, z = z, t = t, hp = 0, fz = false, tex = tex, r = r } end
    end
    -- (bents stays the WORLDGEN index -> name table; the library's ents are
    -- in lib_ents / lib_mons)
    return { def = C.AIR, blocks = blocks, bents = {}, lib_ents = ents, lib_mons = mons, n = n }
end

-- which sample a seed picks (the type's name is mixed in, so one seed
-- doesn't pick sample 1 of every type)
local function pick(bt, n, seed)
    if n <= 1 then return 1 end
    local h = 0
    for i = 1, #bt do h = (h * 31 + string.byte(bt, i)) % 1000003 end
    seed = math.floor(tonumber(seed) or 0)
    return (h + seed) % n + 1
end

-- the world seed (xar reads it the same way: game_worldseed.lua)
function C.world_seed()
    local ok, v = pcall(ga_get_sys_i, "game.package.seed")
    if ok and type(v) == "number" then return v end
    return 0
end

-- the seed of the chunk the player is in (world seed + where it is; xar
-- reads chunk seeds the same way, with the same id >= 0 check:
-- game_journal_english_i2_fanatic_spire.lua). The BLOCKS preview picks
-- samples with it, so they change from place to place. The world seed
-- when it can't be read.
function C.location_seed()
    local ok, id = pcall(ga_get_viewer_chunk_id)
    if ok and type(id) == "number" and id >= 0 then
        local ok2, v = pcall(ga_chunk_id_to_seed, id)
        if ok2 and type(v) == "number" then return v end
    end
    return C.world_seed()
end

-- bt's library chunk for a seed as a WORLDGEN chunk table
-- (win_creative_worldgen.lua: { def, blocks = { [x*256 + y*16 + z] = block
-- name }, bents }) + lib_ents / lib_mons (schematic ent format), n = blocks
-- that aren't air, samples = how many the type has, sample = which one this
-- is. nil when the library has no entry for it (or it can't be read).
-- seed nil = the world seed.
local cache_key, cache_chunk = nil, nil
function C.clib_chunk(bt, seed)
    local ok, p = pcall(parse, bt)
    if not ok or p == nil or #p.samples == 0 then return nil end
    local k = pick(bt, #p.samples, seed == nil and C.world_seed() or seed)
    local key = bt .. "#" .. k
    if key == cache_key then return cache_chunk end
    local ok2, chunk = pcall(decode, p, k)
    if not ok2 then
        ga_console_print("creative chunk library: " .. tostring(bt) .. ": " .. tostring(chunk))
        return nil
    end
    chunk.samples, chunk.sample = #p.samples, k
    cache_key, cache_chunk = key, chunk
    return chunk
end

-- how many block types the library has
local count = nil
function C.clib_count()
    if count == nil then
        count = 0
        for _ in pairs(lib() or {}) do count = count + 1 end
    end
    return count
end
