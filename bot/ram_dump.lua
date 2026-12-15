-- Dumps 68000 and Z80 RAM every DUMP_EVERY frames while TAP_BOT plays. Same bot and seed give the same
-- file, so comparing dumps of the original and a changed ROM shows when the game state starts to differ.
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
