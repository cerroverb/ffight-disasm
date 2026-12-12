-- Shows sprite frames of the 68000 ROM on the player 1 object and takes one MAME snapshot of each, to
-- look at what a frame of tools/frame_catalog.py is. Runs bot/bot.lua until the game is in a stage
-- (SHOW_START frames, default 2400), releases the inputs, then puts each frame address of the file
-- FRAME_LIST (one hex address per line; other words on the line are ignored) into the animation fields of
-- the object: obj_anim_frame (+0x24) = the frame, the long at +0x2a and the word at +0x30 as
-- obj_anim_step copies them from the frame, obj_frame_time (+0x28) = 0x40 so that the script does not
-- step. The frame is drawn with the palette the player object has, so the colours are right only for
-- frames of that character. Snapshots are numbered in the order of the list.
-- env: FRAME_LIST, SHOW_START, SHOW_HOLD (frames per picture, default 6)
dofile("bot/bot.lua")
local mem = manager.machine.devices[":maincpu"].spaces["program"]
local P1 = 0xFF8568
local list = {}
for line in io.lines(os.getenv("FRAME_LIST")) do
  local a = line:match("^%s*(%x+)")
  if a then list[#list + 1] = tonumber(a, 16) end
end
local start, hold = tonumber(os.getenv("SHOW_START") or "2400"), tonumber(os.getenv("SHOW_HOLD") or "6")
local f = 0
show_sub = emu.add_machine_frame_notifier(function()
  f = f + 1
  if f == start then
    sub:unsubscribe()
    for _, port in pairs(manager.machine.ioport.ports) do
      for _, field in pairs(port.fields) do pcall(function() field:set_value(0) end) end
    end
  end
  if f < start + 60 then return end
  local k = (f - start - 60) // hold + 1
  if k > #list then manager.machine:exit() return end
  local frame = list[k]
  mem:write_u32(P1 + 0x24, frame)
  mem:write_u32(P1 + 0x2a, mem:read_u32(frame + 2))
  mem:write_u16(P1 + 0x30, mem:read_u16(frame + 6))
  mem:write_u8(P1 + 0x28, 0x40)
  if (f - start - 60) % hold == hold - 2 then manager.machine.video:snapshot() end
end)
