-- bot/bot.lua plus the MAME cheats "P1 Infinite Lives" (maincpu.pb@FF85E8=09) and
-- "P1 Infinite Energy" (maincpu.pb@FF8581=90) from zengfr/romhack ffight/ffight.xml,
-- written every frame as their script state="run" does. Used for the trace that reaches
-- the last boss and the ending; the cheats change the game state, so its trace says so in its name.
dofile("bot/bot.lua")
local mem = manager.machine.devices[":maincpu"].spaces["program"]
cheat_sub = emu.add_machine_frame_notifier(function()
  mem:write_u8(0xFF85E8, 0x09)
  mem:write_u8(0xFF8581, 0x90)
end)
