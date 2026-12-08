-- Attract mode run that enters the player 2 input code checked by p2_code_check (p2_code_table:
-- up, up, down, down, left, right, left, right, button 2, button 1, each pressed alone with a release
-- in between), which starts bookkeeping_draw. The code is sent over and over, 4 frames pressed and
-- 4 released per input, so it completes whenever the attract screen that checks it is up.
-- No coins are inserted.
-- env: BOT_SNAP (s)
local p = manager.machine.ioport.ports
local function F(name) return p[":IN1"].fields[name] end
local code = { F("P2 Up"), F("P2 Up"), F("P2 Down"), F("P2 Down"), F("P2 Left"), F("P2 Right"),
               F("P2 Left"), F("P2 Right"), F("P2 Button 2"), F("P2 Button 1") }
local fields = { F("P2 Up"), F("P2 Down"), F("P2 Left"), F("P2 Right"), F("P2 Button 1"), F("P2 Button 2") }
local snap = 60 * tonumber(os.getenv("BOT_SNAP") or "60")

local f = 0
sub = emu.add_machine_frame_notifier(function()
  f = f + 1
  local t = f % (8 * #code)
  local pressed = t % 8 < 4 and code[t // 8 + 1] or nil
  for _, x in ipairs(fields) do x:set_value(x == pressed and 1 or 0) end
  if f % snap == 0 then manager.machine.video:snapshot() end
end)
