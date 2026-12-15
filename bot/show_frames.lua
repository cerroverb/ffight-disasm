-- Shows each sprite frame of FRAME_LIST on the player 1 object and snapshots it, to see what a frame of
-- tools/frame_catalog.py is. bot/bot.lua plays for SHOW_START frames first to reach a stage.
-- FRAME_LIST lines "ADDRESS [STAGE PALETTE]" (hex, decimal, hex); STAGE and PALETTE show the stage's colours.
-- env: FRAME_LIST, SHOW_START, SHOW_HOLD (frames per picture, default 6)
dofile("bot/bot.lua")
local mem = manager.machine.devices[":maincpu"].spaces["program"]
local P1 = 0xFF8568
local PALETTES = 0x064536          -- stage_palettes_obj_data: a long per stage to 32 palettes of 16 words
local list = {}
for line in io.lines(os.getenv("FRAME_LIST")) do
  local a, stage, palette = line:match("^%s*(%x+)%s*(%d*)%s*(%x*)")
  if a then list[#list + 1] = {tonumber(a, 16), tonumber(stage), tonumber(palette, 16) or 0} end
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
  local frame, stage, palette = list[k][1], list[k][2], list[k][3]
  if stage then   -- load the 32 object palettes of that stage
    local table = mem:read_u32(PALETTES + 4 * stage)
    for i = 0, 0x3fe, 2 do mem:write_u16(0x914000 + i, mem:read_u16(table + i)) end
  end
  mem:write_u8(P1 + 0x2f, palette)                        -- obj_palette: overrides the stage palette when not 0
  mem:write_u32(P1 + 0x24, frame)                         -- obj_anim_frame
  -- the long at +0x2a and the word at +0x30 as obj_anim_step copies them from the frame
  mem:write_u32(P1 + 0x2a, mem:read_u32(frame + 2))
  mem:write_u16(P1 + 0x30, mem:read_u16(frame + 6))
  mem:write_u8(P1 + 0x28, 0x40)                           -- obj_frame_time: long enough that the script does not step
  if (f - start - 60) % hold == hold - 2 then manager.machine.video:snapshot() end
end)
