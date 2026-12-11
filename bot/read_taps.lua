-- Logs which instructions read given ROM ranges, to find the readers of data.
-- Runs the script of TAP_BOT first when set (for example bot/bot.lua), then puts a read tap on every
-- range of the file TAP_RANGES (lines "ADDRESS LENGTH", hex address, decimal length; "#" comments)
-- and writes the distinct "RANGE_START PC ADDRESS" triples to TAP_OUT once a second of game time.
-- env: TAP_RANGES, TAP_OUT, TAP_BOT, TAP_CPU (device tag, default ":maincpu"; ":audiocpu" for the Z80)
if os.getenv("TAP_BOT") then dofile(os.getenv("TAP_BOT")) end
local tag = os.getenv("TAP_CPU") or ":maincpu"
local cpu = manager.machine.devices[tag]
local wide = tag == ":maincpu"          -- 16-bit data bus: taps on word boundaries
local space = cpu.spaces["program"]
local seen, dirty = {}, false
tap_handles = {}      -- global: a tap is removed when its handle is collected
for line in io.lines(os.getenv("TAP_RANGES")) do
  local a, n = line:match("^(%x+)%s+(%d+)")
  if a then
    local start = tonumber(a, 16)
    local last = start + tonumber(n) - 1
    -- the 68000 space takes taps on word boundaries: the tap covers whole words, the range filters
    local first, final = start, last
    if wide then first, final = start & ~1, last | 1 end
    tap_handles[#tap_handles + 1] = space:install_read_tap(first, final, "tap_" .. a, function(offset, data, mask)
      -- mask says which bytes of the word are read (0xff00 the even address, 0x00ff the odd one)
      local lo, hi = offset, offset
      if wide then
        lo = offset + ((mask & 0xff00) ~= 0 and 0 or 1)
        hi = offset + ((mask & 0x00ff) ~= 0 and 1 or 0)
      end
      if hi < start or lo > last then return end
      local key = string.format("%06X %06X %06X", start, cpu.state[wide and "CURPC" or "PC"].value, math.max(lo, start))
      if not seen[key] then seen[key] = true; dirty = true end
    end)
  end
end
local frames = 0
tap_sub = emu.add_machine_frame_notifier(function()
  frames = frames + 1
  if dirty and frames % 60 == 0 then
    local f = io.open(os.getenv("TAP_OUT"), "w")
    for key in pairs(seen) do f:write(key, "\n") end
    f:close()
    dirty = false
  end
end)
