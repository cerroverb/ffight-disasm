-- Logs what an address register holds when given instructions start, to find which record their
-- "(offset,aN)" operands address. Needs the MAME debugger (-debug).
-- REG_LIST lines "ADDRESS REGISTER" (e.g. "00A29C a4"); REG_OUT lines "ADDRESS REGISTER VALUE CLASS TYPE".
-- Breakpoints pause after REG_HITS stops and resume every REG_PERIOD frames, so stops sample the whole run.
-- env: REG_LIST, REG_OUT, TAP_BOT, REG_HITS, REG_PERIOD
if os.getenv("TAP_BOT") then dofile(os.getenv("TAP_BOT")) end
local cpu = manager.machine.devices[":maincpu"]
local space = cpu.spaces["program"]
local dbg = manager.machine.debugger
local max_hits = tonumber(os.getenv("REG_HITS") or "40")
local period = tonumber(os.getenv("REG_PERIOD") or "1200")
local seen, dirty = {}, false
local regs_at, id_at, hits, off = {}, {}, {}, {}
for line in io.lines(os.getenv("REG_LIST")) do
  local a, r = line:match("^(%x+)%s+(a%d)")
  if a then
    local pc = tonumber(a, 16)
    regs_at[pc] = regs_at[pc] or {}
    table.insert(regs_at[pc], r:upper())
  end
end
-- breakpoints are set with debugger commands on the first poll; the debugger numbers them from 1
local ready = false
reg_poll = emu.register_periodic(function()
  if not ready then
    ready = true
    local number = 0
    for pc in pairs(regs_at) do
      number = number + 1
      dbg:command(string.format("bpset %x", pc))
      id_at[pc] = number
      hits[pc] = 0
    end
  end
  if dbg.execution_state ~= "stop" then return end
  local pc = cpu.state["CURPC"].value
  local regs = regs_at[pc]
  if regs then
    for _, r in ipairs(regs) do
      local v = cpu.state[r].value & 0xffffff
      local c, t = 0, 0
      -- object slot class and type, when the register points into work RAM
      if v >= 0xff0000 and v < 0xffff00 then c, t = space:read_u8(v + 0x12), space:read_u8(v + 0x13) end
      local key = string.format("%06X %s %06X %02X %02X", pc, r:lower(), v, c, t)
      if not seen[key] then seen[key] = true; dirty = true end
    end
    hits[pc] = hits[pc] + 1
    if hits[pc] >= max_hits then dbg:command(string.format("bpdisable %x", id_at[pc])); off[#off + 1] = pc end
  end
  dbg.execution_state = "run"
end)
local frames = 0
reg_sub = emu.add_machine_frame_notifier(function()
  frames = frames + 1
  if frames % period == 0 then
    for _, pc in ipairs(off) do dbg:command(string.format("bpenable %x", id_at[pc])); hits[pc] = 0 end
    off = {}
  end
  if dirty and frames % 60 == 0 then
    local f = io.open(os.getenv("REG_OUT"), "w")
    for key in pairs(seen) do f:write(key, "\n") end
    f:close()
    dirty = false
  end
end)
