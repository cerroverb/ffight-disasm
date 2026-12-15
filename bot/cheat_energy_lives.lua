-- bot/bot.lua plus the MAME cheats "P1 Infinite Lives" and "P1 Infinite Energy" (zengfr/romhack ffight.xml),
-- for the trace that reaches the ending. The cheats change game state, so that trace names them.
dofile("bot/bot.lua")
local mem = manager.machine.devices[":maincpu"].spaces["program"]
cheat_sub = emu.add_machine_frame_notifier(function()
  mem:write_u8(0xFF85E8, 0x09)
  mem:write_u8(0xFF8581, 0x90)
end)
