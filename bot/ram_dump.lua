-- Writes the 68000 work RAM (FF0000-FFFFFF) and the Z80 RAM (D000-D7FF) to DUMP_OUT every DUMP_EVERY
-- frames (default 120), after running the script of TAP_BOT when set. Two runs of the same bot with the
-- same seed give the same file; comparing the files of an original and a changed ROM shows from which
-- second on the game state differs.
-- env: DUMP_OUT, DUMP_EVERY, TAP_BOT
if os.getenv("TAP_BOT") then dofile(os.getenv("TAP_BOT")) end
local main = manager.machine.devices[":maincpu"].spaces["program"]
local z80 = manager.machine.devices[":audiocpu"].spaces["program"]
local every = tonumber(os.getenv("DUMP_EVERY") or "120")
local out = assert(io.open(os.getenv("DUMP_OUT"), "wb"))
local frames = 0
dump_sub = emu.add_machine_frame_notifier(function()
  frames = frames + 1
  if frames % every == 0 then
    out:write(main:read_range(0xff0000, 0xffffff, 8), z80:read_range(0xd000, 0xd7ff, 8))
    out:flush()
  end
end)
