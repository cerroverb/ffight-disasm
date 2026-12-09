-- Final Fight player bot for coverage runs.
-- Reads object slots (layout from mame-rr beatemup-hitboxes.lua: 0xC0-byte objects,
-- players/enemies at 0xFF8568, bosses at 0xFF9528, HP at +0x18) plus fields found by
-- RAM dump: +0x00 active, +0x06 X, +0x0A depth.
-- Walks to the nearest enemy, attacks when lined up, otherwise walks right.
-- Keeps inserting coins and pressing start so it continues forever.
-- With BOT_PLAYERS=2 player 2 (object 0xFF8628) joins and plays the same way.
-- env: BOT_CHAR (0 Guy, 1 Cody, 2 Haggar), BOT_CHAR2 (player 2, default 1), BOT_PLAYERS (1 or 2),
--      BOT_SNAP (s), BOT_SEED
local p = manager.machine.ioport.ports
local function F(port, name) return p[port].fields[name] end
local mem = manager.machine.devices[":maincpu"].spaces["program"]

local function player(n, obj_addr, cursor_addr, char)
  local P = "P" .. n .. " "
  return { n = n, obj = obj_addr, cursor = cursor_addr, char = char,
           coin = F(":IN0", "Coin " .. n), start = F(":IN0", n == 1 and "1 Player Start" or "2 Players Start"),
           R = F(":IN1", P .. "Right"), L = F(":IN1", P .. "Left"),
           U = F(":IN1", P .. "Up"), D = F(":IN1", P .. "Down"),
           atk = F(":IN1", P .. "Button 1"), jmp = F(":IN1", P .. "Button 2"),
           stuck = 0, lastx = 0 }
end

local players = { player(1, 0xFF8568, 0xFF1525, tonumber(os.getenv("BOT_CHAR") or "0")) }
if os.getenv("BOT_PLAYERS") == "2" then
  -- player 2 select cursor at FF152D (ram_select_screen +0x19 in tools/ram.txt)
  players[2] = player(2, 0xFF8628, 0xFF152D, tonumber(os.getenv("BOT_CHAR2") or "1"))
end
local snap = 60 * tonumber(os.getenv("BOT_SNAP") or "60")
math.randomseed(tonumber(os.getenv("BOT_SEED") or "1"))

local function s16(v) if v >= 0x8000 then return v - 0x10000 end return v end
local function obj(a)
  return { on = mem:read_u8(a) ~= 0, x = mem:read_u16(a + 6), y = s16(mem:read_u16(a + 0x0A)),
           hp = s16(mem:read_u16(a + 0x18)) }
end

local f = 0
local function control(pl, set)
  local c = f % 300
  if c < 4 then set(pl.coin) end
  -- character select: FF1514 is 1 only on that screen, FF1525 is the cursor (0 Guy, 2 Cody, 4 Haggar);
  -- Right is tapped (held input does not repeat) until the cursor sits on the wanted character,
  -- the periodic Start press then confirms it. No other button is pressed there, a button confirms.
  local selecting = mem:read_u8(0xFF1514) == 1
  local cursor_short = selecting and mem:read_u8(pl.cursor) < pl.char * 2
  if c >= 30 and c < 34 and not cursor_short then set(pl.start) end
  if cursor_short and f % 8 < 2 then set(pl.R) end
  if f <= 600 or selecting then return end
  -- The player object is off during the continue countdown. There the lever changes the character
  -- and a new button press skips a count step (p1_continue_button_check), so only coin and start go in.
  local me = obj(pl.obj)
  if not me.on then return end
  local best, bd
  local function consider(a)
    local e = obj(a)
    if e.on and e.hp > 0 then
      local d = math.abs(e.x - me.x) + 3 * math.abs(e.y - me.y)
      if not bd or d < bd then best, bd = e, d end
    end
  end
  for i = #players == 2 and 2 or 1, 14 do consider(0xFF8568 + i * 0xC0) end
  for i = 0, 7 do consider(0xFF9528 + i * 0xC0) end

  if best then
    local dx, dy = best.x - me.x, best.y - me.y
    if math.abs(dy) > 4 then if dy > 0 then set(pl.D) else set(pl.U) end end
    if math.abs(dx) > 0x28 then
      if dx > 0 then set(pl.R) else set(pl.L) end
    elseif math.abs(dy) <= 6 then
      if f % 16 < 2 then if dx > 0 then set(pl.R) else set(pl.L) end end   -- face it
      if f % 6 < 2 then set(pl.atk) end
    end
  else
    if f % 200 < 190 then set(pl.R) end
  end
  -- unstick: if X has not changed for 3 s, jump and wander
  if me.x == pl.lastx then pl.stuck = pl.stuck + 1 else pl.stuck = 0 end
  pl.lastx = me.x
  if pl.stuck > 180 then
    if f % 60 < 6 then set(pl.jmp) end
    if f % 120 < 60 then set(pl.U) else set(pl.D) end
  end
  if f % 1500 < 4 then set(pl.atk); set(pl.jmp) end   -- special now and then
end

sub = emu.add_machine_frame_notifier(function()
  f = f + 1
  local want = {}
  local function set(field) want[field] = true end
  for _, pl in ipairs(players) do control(pl, set) end
  for _, pl in ipairs(players) do
    for _, x in ipairs({pl.coin, pl.start, pl.R, pl.L, pl.U, pl.D, pl.atk, pl.jmp}) do x:set_value(want[x] and 1 or 0) end
  end
  if f % snap == 0 then manager.machine.video:snapshot() end
end)
