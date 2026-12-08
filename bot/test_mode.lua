-- Test mode walker for coverage runs; use with bot/cfg/test_mode.cfg (DIP "Game Mode" set to Test).
-- test_mode_start picks the test task from the player 1 buttons held at boot: button 1 test_task_b1
-- (scroll viewer), button 2 test_task_b2 (object pattern test), none test_task_main (test mode menu).
-- After boot it presses a seeded random sequence of player 1 and player 2 inputs, one every 40 frames,
-- held 8 frames, so the menus and viewers are walked the same way on every run.
-- env: TEST_HOLD (0, 1 or 2: player 1 button held at boot), BOT_SEED, BOT_SNAP (s)
local p = manager.machine.ioport.ports
local function F(port, name) return p[port].fields[name] end
local fields = {}
for _, n in ipairs({"P1 Up", "P1 Down", "P1 Left", "P1 Right", "P1 Button 1", "P1 Button 2",
                    "P2 Up", "P2 Down", "P2 Left", "P2 Right", "P2 Button 1", "P2 Button 2"}) do
  fields[n] = F(":IN1", n)
end
fields["1 Player Start"] = F(":IN0", "1 Player Start")
fields["2 Players Start"] = F(":IN0", "2 Players Start")
local actions = {
  {"P1 Up"}, {"P1 Down"}, {"P1 Left"}, {"P1 Right"}, {"P1 Button 1"}, {"P1 Button 2"},
  {"P1 Button 1", "P1 Button 2"}, {"1 Player Start"},
  {"P2 Up"}, {"P2 Down"}, {"P2 Left"}, {"P2 Right"}, {"P2 Button 1"}, {"P2 Button 2"}, {"2 Players Start"},
}
local hold = tonumber(os.getenv("TEST_HOLD") or "0")
local boot_button = hold ~= 0 and ("P1 Button " .. hold) or nil
local snap = 60 * tonumber(os.getenv("BOT_SNAP") or "60")
math.randomseed(tonumber(os.getenv("BOT_SEED") or "1"))

local BOOT = 400   -- frames: the self test runs first, boot_task reads the buttons after it
local f, current = 0, {}
sub = emu.add_machine_frame_notifier(function()
  f = f + 1
  local want = {}
  if f <= BOOT then
    if boot_button then want[boot_button] = true end
  else
    local t = (f - BOOT) % 40
    if t == 0 then current = actions[math.random(#actions)] end
    if t < 8 then for _, n in ipairs(current) do want[n] = true end end
  end
  for n, x in pairs(fields) do x:set_value(want[n] and 1 or 0) end
  if f % snap == 0 then manager.machine.video:snapshot() end
end)
